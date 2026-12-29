"""Read-only, cancellable DRR navigation and common-reference review."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import time

import numpy as np

from core import average_conditions
from core.drr_baseline_candidates import spectral_grids_match
from core.drr_inventory import drr_source_paths, is_background_name, measurement_group_key
from core.drr_reference_match import averages, compare, name_conditions
from core.drr_sources import (
    SAME_BATCH_SECONDS, inspect_csv_gate_profile, inspect_csv_spectral_grid,
)
from core import drr_run_records as run_records
from core.load_cancellation import check_load_cancelled
from core.spectral_header import parse_spectral_column_name


@dataclass(frozen=True)
class Recommendation:
    source: str
    kind: str
    summary: str
    warnings: tuple[str, ...]
    needs_review: bool = False
    # Largest time between the reference and one measurement, in minutes.
    gap_minutes: float | None = field(default=None, compare=False)
    # D2E comparison. Excluded from identity: it ranks, but never changes, a reference.
    residual: float | None = field(default=None, compare=False)
    reason: str = field(default="", compare=False)
    uncertain: bool = field(default=False, compare=False)
    same_run: bool = field(default=False, compare=False)

    @property
    def near(self):
        """Measured in the run of the scan and within an hour of it."""
        return self.same_run and self.gap_minutes is not None and self.gap_minutes <= 60


IN_PROGRESS = run_records.IN_PROGRESS


@dataclass(frozen=True)
class _Proof:
    """Why a CSV missing from the event log counts as complete. Checked before use."""
    run: str = ""
    points: frozenset | None = None  # completed points of its pair record
    total: int | None = None         # points of the whole run
    siblings: tuple = ()             # files of the same run and detector, this one included
    regular: bool = False            # nothing but the file itself: require an even sweep
    partners: tuple = ()             # the other detector's CSV of the same scan
    span: tuple = ()                 # start and finish of the experiment
    evidence: tuple = ()             # (path, size, mtime_ns) of every record relied on


class LogChanged(ValueError):
    """The acquisition wrote to its log while it was read. The next look reads it again."""


class NoCompleteGroup(ValueError):
    """The folder may still be receiving its first complete measurement."""


@dataclass(frozen=True)
class _Capture:
    start: float
    midpoint: float
    run: tuple
    sequence: int
    condition: str
    repeat: int
    total: int
    rows: int | None
    settings: tuple
    pending: bool = False
    problem: str = ""  # why ``rows`` is zero
    proof: _Proof | None = None
    open: bool = False  # its run still measures other scans
    label: str = ""  # condition in the plan of a run that is not complete
    planned: tuple = ()  # every condition of that plan
    note: str = ""  # why the plan of its run cannot be used
    due: float = 0.  # when an unchanged file may count as complete


def _stamp(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns


_EVENTS_SUFFIX = '.experiment.events.jsonl'


def review_inventory(folder: str) -> tuple:
    """Cheap, immutable change token: CSV files, then acquisition records.

    Never open a CSV or log while polling.
    """
    check_load_cancelled()
    root = Path(folder).resolve()
    stats = {}
    paths = drr_source_paths(root, include_all=True, stats=stats)
    csvs = tuple((p, stats[p].st_size, stats[p].st_mtime_ns) for p in paths
                 if p.suffix.lower() == '.csv' and p in stats)
    directories = {root}
    if root.name.casefold() in ('ref', 'pl'):
        directories.add(root.parent)
    for path, *_ in csvs:
        directories.add(path.parent)
        if path.parent != root:
            directories.add(path.parent.parent)
    logs = set()
    for directory in directories:
        check_load_cancelled()
        try:
            with os.scandir(directory) as entries:
                logs.update(Path(e.path) for e in entries if e.name.lower().endswith(
                    (_EVENTS_SUFFIX, run_records.RUN_SUFFIX, run_records.PAIRS_SUFFIX)))
        except (FileNotFoundError, NotADirectoryError):
            continue
    return csvs, tuple((path, *_stamp(path)) for path in sorted(logs))


def _timestamp(value):
    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()


@lru_cache(maxsize=128)
def _read_log(path, size, mtime):
    starts, ends = {}, {}
    interrupted = set()
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            check_load_cancelled()
            if not line.strip():
                continue
            event = json.loads(line)
            action = event.get('event')
            if action == 'run_interrupted':
                interrupted.update(item.get('file_id') for item in event.get('active_files', ()))
            if action not in ('file_started', 'file_completed', 'file_failed', 'file_stopped'):
                continue
            key = event.get('file_id') or event.get('output', {}).get('file')
            if not key:
                raise ValueError('Missing file identifier')
            (starts if action == 'file_started' else ends)[key] = event
    result = []
    for key, event in starts.items():
        context = event.get('context', {})
        name = event.get('output', {}).get('file') or context.get('csv_path')
        if not name:
            raise ValueError('Missing capture filename')
        target = path.parent / name.replace('\\', '/')
        end = ends.get(key, {})
        rows = end.get('csv_rows', end.get('completed_points'))
        counts = (event.get('planned_points'), context.get('frame_total'),
                  end.get('planned_points'), end.get('completed_points'))
        problem = ""
        if not end:
            problem = ("The log says this acquisition was interrupted." if key in interrupted
                       else "The log has no completion record.")
        elif end.get('event') != 'file_completed':
            problem = f"The log says this acquisition {'failed' if end['event'] == 'file_failed' else 'was stopped'}"
            done, wanted = end.get('completed_points', rows), end.get('planned_points', event.get('planned_points'))
            problem += f" after {done} of {wanted} points." if type(done) is int and type(wanted) is int and done < wanted else "."
        elif not end.get('csv_closed', True):
            problem = "The log says the CSV was not closed."
        elif not rows:
            problem = "The log records no completed rows."
        elif any(n is not None and n != rows for n in counts):
            wanted = next(n for n in counts if n is not None and n != rows)
            problem = f"The log records {rows} rows but expects {wanted}."
        if problem:
            rows = 0
        run = (event.get('experiment_id', path), event.get('run_id', path))
        settings = tuple(context.get(k) for k in
                         ('center_nm', 'exposure_ms', 'accumulations', 'measurement_setup'))
        start = _timestamp(event.get('started_utc') or event.get('utc'))
        finished = end.get('finished_utc') or end.get('utc')
        midpoint = (start + _timestamp(finished)) / 2 if finished else start
        if midpoint < start:
            rows, problem = 0, problem or "The log's finish time is before its start time."
        capture = _Capture(start, midpoint, run, context.get('sequence', 1),
                           context.get('condition', ''), context.get('repetition', 1),
                           context.get('repetition_total', 1), rows, settings, not end and key not in interrupted, problem)
        result.append((target, capture))
    if _stamp(path) != (size, mtime):
        raise LogChanged('Capture log changed')
    return tuple(result)


@dataclass(frozen=True)
class CatalogReview:
    snapshot: tuple
    skipped: tuple[tuple[str, str], ...]  # (file, reason), newest first
    recheck: float | None = None          # when an unchanged file may count as complete


def read_review_catalog(folder, inventory=None):
    return review_catalog(folder, inventory).snapshot


@dataclass(frozen=True)
class _Later:
    """A reason that may end without any file changing."""
    reason: str
    due: float


def _unreadable(path):
    return _Later(f"{path.name} could not be read yet, it may be in use. Trying again.", time.time() + run_records.RETRY_SECONDS)


def _paired_capture(path, changed, head, run, runs, pair_files, others, unreadable):
    """A scan of the paired writer: a capture, or why its evidence is not complete.

    The experiment record, the pair record and both CSVs must exist and agree.
    Quiet files prove nothing. :func:`_check_proof` compares every row later.
    """
    if run is None:
        if unreadable:
            return _unreadable(unreadable)
        # Experiments list their files at their end, shortly after the last point.
        if time.time() - changed < run_records.STABLE_SECONDS:
            return _Later(IN_PROGRESS, changed + run_records.STABLE_SECONDS)
        if any(run_records.file_key(path) in r.files for r in runs):
            return "The experiment record that lists this file is of another measurement: it does not cover the first point."
        return "No experiment record lists this file, so completion is not confirmed."
    if not head.identified:
        return "The CSV does not name the run, point, detector and time of its first row, so completion is not confirmed."
    if run.points is None:
        return "The run record has no point count, so completion is not confirmed."
    file, pairs = run_records.pairs_of(path, head, [r for r in pair_files if run_records.file_key(r[0]) in run.files], run)
    if file is None:
        return "The pair record of this scan is missing."
    name = file[0].name
    if pairs is None:
        return f"The pair record {name} could not be read, so completion is not confirmed."
    if pairs.run != head.run:
        return f"The pair record {name} belongs to another scan: its run_id differs from the CSV."
    if pairs.unfinished or not pairs.complete:
        return f"The pair record has {pairs.unfinished} unfinished point{'s' * (pairs.unfinished != 1)}."
    if not pairs.dual:
        return f"The pair record {name} does not name its run and two detectors for every point."
    if any(len(names) > 1 for names in pairs.files):
        # A changed wavelength axis starts another CSV. No single one is the whole scan.
        return "The points of this scan are split over several CSV files. Process them by hand."
    if pairs.files and not pairs.holds(path):
        return f"The pair record {name} does not list this CSV."
    partners = _partners(path, head, file, pairs, others, run.files)
    if len(partners) != 1:
        return "The CSV of the other detector is missing or not listed by the experiment record."
    # Each scan counts once, although two detectors measured it.
    total, scans = 0, [r for r in pair_files if run_records.file_key(r[0]) in run.files]
    if len(scans) != sum(key.endswith(run_records.PAIRS_SUFFIX) for key in run.files):
        return "A pair record of this experiment is missing."
    for scan in scans:
        found = run_records.read_pairs(*scan)
        if found is not None and not _of_experiment(found, run):
            # Its old points are gone. Without them a scan that lost its end would look complete.
            return (f"The pair record {scan[0].name} does not belong to this experiment any more, for example after a repeat "
                    f"under the same name. Its total of {run.points} points cannot be confirmed.")
        if found is None or found.unfinished or not found.dual:
            return f"The pair record {scan[0].name} of the same experiment is not complete."
        total += len(found.complete)
    if total != run.points:
        return f"The run record reports {run.points} points, its pair records hold {total}."
    return _Proof(head.run, pairs.complete, partners=(partners[0][0],), span=(run.started, run.finished),
                  evidence=(run.record, *scans, *partners))


def _partners(path, head, file, pairs, others, listed=None):
    """(path, size, mtime_ns) of the other detector's CSVs of the same scan."""
    return [(p, *stamp) for p, h, *stamp in others if p.parent == path.parent and h.run == head.run
            and h.identified and h.detector != head.detector and (listed is None or run_records.file_key(p) in listed)
            and (pairs.holds(p) if pairs.files else run_records.same_scan(p, file[0]))]


def _planned_capture(path, capture, head, run, runs, scans, others):
    """One scan of a run that still measures or was cancelled, judged by itself.

    It is complete with every planned point confirmed for both detectors, once
    the next scan has begun or the run has ended. Without a plan that names this
    scan and its points, it waits for the end of the run.
    """
    waiting = replace(capture, rows=0, pending=True, problem="The run record still says it is running.")
    unknown = waiting if run.running else (
        f"The run record does not confirm completion (status: {run.status}), and its plan does not tell the points of this scan"
        + (f" ({run.plan.problem})." if run.plan.problem else "."))
    if run.stopped and run_records.file_key(path) not in run.files:
        return "The run was cancelled and its record does not list this file."
    index = next((i for i, (_, pairs) in enumerate(scans) if pairs is not None and pairs.run == head.run
                  and pairs.holds(path)), None)
    if not run.plan.scans:
        return replace(waiting, note=run.plan.problem) if run.running else unknown
    if index is None:
        return unknown  # Its first point is not complete yet.
    (file, pairs), planned = scans[index], run.plan.scan(scans[index][0][0], index)
    if planned is None:
        return replace(waiting, note=f"no planned scan fits {scans[index][0][0].name}") if run.running else unknown
    done = len(pairs.complete)
    capture = replace(capture, label=planned.label, planned=tuple(p.label for p in run.plan.scans))
    waiting = replace(waiting, label=capture.label, planned=capture.planned)
    if any(len(names) > 1 for names in pairs.files):
        return waiting if run.running else "The points of this scan are split over several CSV files. Process them by hand."
    if done < planned.points:
        return waiting if run.running else f"Stopped after {done} of {planned.points} points."
    if pairs.unfinished or done > planned.points or not pairs.dual or not head.identified:
        return unknown
    partners = _partners(path, head, file, pairs, others, None if run.running else run.files)
    if len(partners) != 1:
        return waiting if run.running else "The CSV of the other detector is missing or not listed by the experiment record."
    changed = max(file[2], partners[0][2]) / 1e9
    if (run.running and index + 1 == len(scans) and not any((r.started or 0.) > run.started for r in runs)
            and time.time() - changed < run_records.STABLE_SECONDS):
        return replace(waiting, due=changed + run_records.STABLE_SECONDS)  # The program may have ended without a record.
    proof = _Proof(head.run, pairs.complete, partners=(partners[0][0],),
                   span=(run.started, run.finished if run.finished is not None else float("inf")),
                   evidence=tuple((p, *_stamp(p)) for p in (file[0], partners[0][0])))  # The run record changes at the end of the run, this scan does not.
    return replace(capture, rows=planned.points, proof=proof, open=run.running)


def _of_experiment(pairs, run):
    """Whether the points of a pair record were measured during this experiment."""
    slack = run_records.CLOCK_SECONDS
    return (None not in (pairs.started, run.started, run.finished)
            and run.started - slack <= pairs.started <= run.finished + 1)  # Written after the last point, in whole seconds.


def _recorded_captures(paths, records, logged_runs, scoped):
    """Captures of CSVs the event log does not list: path -> capture, reason or _Later."""
    runs, unreadable, pair_files = [], None, []
    for path, size, mtime in records:
        name = path.name.lower()
        if name.endswith(run_records.PAIRS_SUFFIX):
            pair_files.append((path, size, mtime))
        elif name.endswith(run_records.RUN_SUFFIX):
            try:
                run = run_records.read_run(path, size, mtime)
            except (OSError, ValueError):
                run = None
            if run is None:
                unreadable = path
            else:
                runs.append(run)
    found, heads, owners, same, scans = {}, {}, {}, {}, {}
    listed = frozenset().union(*(r.files for r in runs if r.done))
    for path, size, mtime in paths:
        check_load_cancelled()
        try:
            # Read a file again before its record can confirm it, but not at every point it grows by.
            read = run_records.read_head if run_records.file_key(path) in listed else run_records.growing_head
            head = heads[path] = read(path, size, mtime)
        except OSError:
            found[path] = _unreadable(path)
            continue
        run, _ = owners[path] = run_records.run_of(path, head, runs)
        if head is not None:
            same.setdefault((run.id if run is not None else head.run, head.detector), []).append(path)
    others = [(p, heads[p], size, mtime) for p, size, mtime in paths if heads.get(p) is not None]
    for path, size, mtime in paths:
        if path in found:
            continue
        head, changed = heads[path], mtime / 1e9
        run, named = owners[path]
        if head is None and scoped(path) or head is not None and (
                head.run in logged_runs or named and run is not None and run.id in logged_runs):
            # This acquisition does record its files, but not this one.
            found[path] = "Not listed in the acquisition log."
            continue
        start = head.started if head is not None and head.started is not None else changed
        finish = max(start, changed if run is None or run.finished is None else min(changed, run.finished))
        name = (run.experiment, run.id) if run is not None else ("", head.run) if head is not None else ()
        capture = _Capture(start, (start + finish) / 2, name, 1, '', 1, 1, None,
                           head.settings if head is not None else ())
        if run is not None and not run.done:
            if head is not None and head.paired and (run.running or run.stopped):
                try:
                    if run.id not in scans:
                        scans[run.id] = run_records.scans_of(run, runs, pair_files)
                    found[path] = _planned_capture(path, capture, head, run, runs, scans[run.id], others)
                except OSError as exc:
                    found[path] = _unreadable(Path(exc.filename) if exc.filename else path)
            elif run.running:
                found[path] = replace(capture, rows=0, pending=True, problem="The run record still says it is running.")
            else:
                found[path] = ("The run record has no completion time." if run.status in ("completed", "complete")
                               else f"The run record does not confirm completion (status: {run.status or 'missing'}).")
            continue
        try:
            if head is not None and head.paired:
                proof = _paired_capture(path, changed, head, run, runs, pair_files, others, unreadable)
                found[path] = (replace(capture, rows=len(proof.points), proof=proof)
                               if isinstance(proof, _Proof) else proof)
                continue
            if run is None and head is not None and unreadable:
                found[path] = _unreadable(unreadable)
                continue
            if named and run is None:
                found[path] = "The run records that list this file do not cover its first point."
                continue
            file, pairs = run_records.pairs_of(path, head, pair_files, run)
        except OSError as exc:
            found[path] = _unreadable(Path(exc.filename) if exc.filename else path)
            continue
        if file is not None and (pairs is None or head is not None and pairs.run and pairs.run != head.run):
            found[path] = f"The pair record {file[0].name} could not be read, so completion is not confirmed."
            continue
        if pairs is not None and (pairs.unfinished or not pairs.complete):
            found[path] = f"The pair record has {pairs.unfinished} unfinished point{'s' * (pairs.unfinished != 1)}."
            continue
        if run is None and time.time() - changed < run_records.STABLE_SECONDS:
            found[path] = _Later(IN_PROGRESS, changed + run_records.STABLE_SECONDS)
            continue
        proof = _Proof() if head is None else _Proof(
            head.run, pairs.complete if pairs is not None else None, run.points if run is not None else None,
            tuple(sorted(same[run.id if run is not None else head.run, head.detector])))
        if pairs is not None:
            found[path] = replace(capture, rows=len(pairs.complete), proof=proof)
        elif run is not None:
            found[path] = (replace(capture, proof=proof) if run.points is not None else
                           "The run record has no point count, so completion is not confirmed.")
        else:
            found[path] = replace(capture, proof=_Proof(head.run if head else "", regular=True))
    # Repeats of one scan in one run are averaged together, as with a full log.
    repeats = {}
    for path, item in found.items():
        if isinstance(item, _Capture) and item.run and item.rows != 0 and re.search(r'_rep\d+(?:_\d+)?$', path.stem, re.I):
            repeats.setdefault((path.parent, measurement_group_key(path.name), item.run), []).append(path)
    for group in repeats.values():
        for i, path in enumerate(sorted(group, key=lambda p: found[p].start), 1):
            found[path] = replace(found[path], repeat=i, total=len(group))
    return found


def _check_proof(path, profile, proof, *, reference):
    """Compare the records with every row, once, before the data is used."""
    if proof.regular:
        if not reference and not run_records.regular_sweep(profile):
            raise ValueError(f"No acquisition record confirms {path.name} and its gate steps are uneven.")
        return
    for file in (path, *proof.partners) if proof.run else ():
        ids, points, times = run_records.read_points(file, _stamp(file), whole=bool(proof.partners))
        if ids != {proof.run} or len(set(points)) != len(points):
            raise ValueError(f"Mixed or repeated points in {file.name}")
        if proof.points and proof.points != set(points):
            raise ValueError(f"{file.name} and its pair record hold different points.")
        slack = run_records.CLOCK_SECONDS
        if proof.span and not (times and proof.span[0] - slack <= times[0] and times[1] <= proof.span[1] + slack):
            raise ValueError(f"{file.name} holds points outside the time of its experiment record.")
    if proof.total is not None:
        rows = sum(_profile(p, _stamp(p)).frame_count for p in proof.siblings)
        if rows != proof.total:
            raise ValueError(f"The run record reports {proof.total} points, its files hold {rows}.")


def evidence(snapshot, files) -> tuple:
    """(path, size, mtime_ns) of every record that confirms these files."""
    root, catalog, _ = snapshot
    found = (catalog.get(root / name) for name in files)
    return tuple(dict.fromkeys(x for c in found if c is not None and c.proof is not None for x in c.proof.evidence))


def _outdated(path, size, mtime, capture):
    """Whether the log entry of a file describes an earlier measurement of the same name."""
    finish = 2 * capture.midpoint - capture.start
    if not capture.rows or mtime / 1e9 <= finish:
        return False  # Nobody wrote after the logged finish. No need to open it.
    head = run_records.read_head(path, size, mtime)
    return head is not None and head.started is not None and head.started > finish


def review_catalog(folder, inventory=None) -> CatalogReview:
    """The review catalog with the reason for every CSV it leaves out."""
    root = Path(folder).resolve()
    csvs, records = inventory if inventory is not None else review_inventory(folder)
    logs = [item for item in records if item[0].name.lower().endswith(_EVENTS_SUFFIX)]
    listing = set()  # directories whose logs do list their files
    captures = {}
    last_start = {}
    for log in logs:
        check_load_cancelled()
        try:
            entries = _read_log(*log)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise (LogChanged if isinstance(exc, LogChanged) else ValueError)(f'Cannot verify capture log {log[0].name}. Retry after acquisition.') from exc
        if entries:
            listing.add(log[0].parent)
        for path, entry in entries:
            last_start[entry.run] = max(entry.start, last_start.get(entry.run, entry.start))
            if not path.is_relative_to(root) or '..' in path.parts:
                continue
            previous = captures.get(path)
            if previous is None or previous.start < entry.start:
                captures[path] = entry
            elif previous.start == entry.start:
                raise ValueError(f'Ambiguous capture records for {path.name}.')
    reasons, recheck = {}, None
    for path, size, mtime in csvs:
        if path in captures:
            try:
                if not _outdated(path, size, mtime, captures[path]):
                    continue
                del captures[path]
                if not run_records.read_head(path, size, mtime).paired:
                    reasons[path] = "The acquisition log describes an earlier measurement of this file."
            except OSError:
                later = _unreadable(path)
                del captures[path]
                reasons[path], recheck = later.reason, min(later.due, recheck or later.due)

    def near(path, directories):
        return path.parent in directories or path.parent.parent in directories

    def recorded(item):
        """Whether its writer keeps records. A dual-detector file is known by itself, also without any."""
        if near(item[0], events):
            return True
        try:
            head = run_records.growing_head(*item)
        except OSError:
            return True  # Unknown. It gets its reason and is read again.
        return head is not None and (head.paired or near(item[0], near_records))
    events, near_records = {log.parent for log, *_ in logs}, {path.parent for path, *_ in records}
    # Other files in folders without an event log keep the simple rule for older exports below.
    unlisted = _recorded_captures([item for item in csvs if item[0] not in captures and item[0] not in reasons
                                   and recorded(item)],
        records, {str(entry.run[1]) for entry in captures.values()}, lambda path: near(path, listing))
    items = {}
    for path, size, mtime in csvs:
        check_load_cancelled()
        if path in reasons:
            continue
        capture = captures.get(path)
        if capture is None and path in unlisted:
            capture = unlisted[path]
            if isinstance(capture, _Later):
                recheck = min(capture.due, recheck or capture.due)
                capture = capture.reason
            if isinstance(capture, str):
                reasons[path] = capture
                continue
            if capture.run:
                last_start[capture.run] = max(capture.start, last_start.get(capture.run, capture.start))
            if capture.pending:
                captures[path] = capture
                if capture.due:
                    recheck = min(capture.due, recheck or capture.due)
        elif capture is None:
            stamp = mtime / 1e9
            # Legacy exports without logs: avoid files that may still be growing.
            if time.time() - stamp < 5:
                reasons[path] = IN_PROGRESS
                recheck = min(stamp + 5, recheck or stamp + 5)
                continue
            capture = _Capture(stamp, stamp, (), 1, '', 1, 1, None, ())
        if capture.rows != 0 and size:
            items[path] = capture
        else:
            reasons[path] = capture.problem or "The CSV is empty."
    active = {p: c for p, c in captures.items() if c.pending and c.start == last_start[c.run]}
    # Only the newest acquisition of all can still be running.
    newest = max(last_start.values(), default=0.)
    running = {entry.run for entry in active.values() if entry.start == newest}
    for path, entry in captures.items():
        if path in reasons and entry.pending and entry.run in running:
            reasons[path] = IN_PROGRESS
    for path in items:
        if _kind(path) == 'unknown':
            reasons[path] = ("The name reads as a background (" + _background_word(path)
                             + "), but not as one type: BN, P or N.")
    for paths in _groups(items):
        if not _complete(paths, items):
            entry = items[paths[-1]]
            open_ended = entry.run in running or entry.start == newest
            text = IN_PROGRESS if open_ended else f"Only {len(paths)} of {items[paths[0]].total} repeats are complete."
            reasons.update(dict.fromkeys(paths, text))
    stamps = {path: mtime for path, _, mtime in csvs}
    skipped = tuple((path.relative_to(root).as_posix(), reasons[path])
                    for path in sorted(reasons, key=lambda p: (-stamps.get(p, 0), p)))
    return CatalogReview((root, items, active), skipped, recheck)


_ROLE = re.compile(r'(?<![a-z0-9])(bn|p|n)[ _-]*back(?:ground)?\d*(?![a-z0-9])', re.I)


def _kind(path):
    roles = {role.lower() for role in _ROLE.findall(path.stem)}
    if len(roles) == 1:
        return roles.pop()
    return 'unknown' if roles or is_background_name(path.name) else ''


def _background_word(path):
    from core.drr_inventory import _BACKGROUND_TOKEN
    words = _ROLE.search(path.stem) or _BACKGROUND_TOKEN.search(path.stem)
    return words.group().strip('_- ') if words else path.stem


@lru_cache(maxsize=256)
def _profile(path, stamp):
    profile = inspect_csv_gate_profile(path, max_rows=None)
    if profile.frame_count is None:
        raise OSError(f'{path.name} is in use or cannot be read.')
    if not profile.grid_complete or _stamp(path) != stamp:
        raise ValueError(f'Incomplete or changing CSV: {path.name}')
    return profile


def _inspect(path, capture, *, reference=False):
    check_load_cancelled()
    profile = _profile(path, _stamp(path))
    if (profile.varies is None or profile.varies == reference
            or (capture.rows is not None and profile.frame_count != capture.rows)):
        raise ValueError(f'Unexpected gate sweep or frame count in {path.name}')
    if capture.proof is not None:
        _check_proof(path, profile, capture.proof, reference=reference)
    return profile


def _conditions(path):
    return name_conditions(path.name)


@dataclass(frozen=True)
class _ReferenceMatch:
    # Populated only for a BN fallback, in measurement/reference order.
    different_counts: tuple[str, str] | None = None


def _match_reference(path, entry, measurement, sample):
    """Check the filename and acquisition log together, including pending BN."""
    found = compare(path.name, measurement.name, entry.settings, sample.settings, bn=_kind(path) == 'bn')
    return _ReferenceMatch(found.counts) if found.usable else None


def reference_gate_problem(path, entry) -> str:
    """Why the frames of a finished reference cannot be used, or an empty text."""
    try:
        if entry.proof is None:
            return _reference_problem(path, _stamp(path), entry.rows)
        # Other files belong to the proof of a dual-detector file. Its check is not kept.
        return _reference_problem.__wrapped__(path, _stamp(path), entry.rows, entry)
    except OSError:
        return ''  # In use. That says nothing about it.


@lru_cache(maxsize=4096)
def _reference_problem(path, stamp, rows, entry=None):
    """The checks of recommend_backgrounds for one file."""
    errors = ValueError, csv.Error, IndexError, StopIteration
    try:
        entry = entry or _Capture(0., 0., (), 1, '', 1, 1, rows, ())
        frames = _inspect(path, entry, reference=True).frame_count
    except errors:
        try:
            varies = _profile(path, stamp).varies
        except errors:
            varies = None
        return 'Gate voltages change' if varies else 'Incomplete frames'
    try:
        return '' if _quality(path, stamp)[0] == frames else 'Incomplete frames'
    except errors:
        return 'Signal missing or not positive'


def _validate_group(paths, catalog):
    if not paths or any(p not in catalog or _kind(p) for p in paths):
        raise ValueError('Select completed measurement CSV files.')
    first = paths[0]
    profile = _inspect(first, catalog[first])
    for path in paths[1:]:
        other = _inspect(path, catalog[path])
        if (_conditions(first) != _conditions(path) or catalog[first].settings != catalog[path].settings
                or not spectral_grids_match(profile, other) or profile.gate_labels != other.gate_labels
                or profile.frame_count != other.frame_count
                or not np.allclose(profile.gate_grid, other.gate_grid, rtol=1e-9, atol=1e-10)):
            raise ValueError('Measurements have incompatible conditions, gates or spectral grids.')
    # Also repeats of one run can have been measured with another power.
    if len(paths) > 1 and (found := average_conditions.compare(
            [average_conditions.state(p, catalog[p].settings) for p in paths])).different:
        raise ValueError(average_conditions.warning(found))
    return profile


def certain(paths, catalog):
    """Whether files that no common run planned as repeats were certainly measured alike."""
    return average_conditions.confirmed([(p, catalog[p].settings) for p in paths], _stated(catalog))


def _stated(catalog):
    return average_conditions.stated(p.name for p in catalog if not _kind(p))


def _groups(catalog):
    # The same condition may restart at repetition 1 later in one run. A
    # reference between repetitions, however, does not end the measurement.
    groups, latest, used = [], {}, None
    for path in sorted(catalog, key=lambda p: catalog[p].start):
        check_load_cancelled()
        if _kind(path):
            continue
        capture = catalog[path]
        key = (path.parent, measurement_group_key(path.name), capture.run,
               capture.sequence, capture.condition)
        # Without a log only the name and the time can tell two batches apart.
        distant = (key in latest and not capture.run
                   and capture.start - catalog[latest[key][-1]].start > SAME_BATCH_SECONDS)
        if key in latest and not distant and not capture.run:
            # Nothing but the name says that these are repeats. It has to state the conditions.
            used = _stated(catalog) if used is None else used
            distant = not average_conditions.confirmed(
                [(p, catalog[p].settings) for p in (latest[key][0], path)], used)
        if key not in latest or distant or (capture.run and capture.repeat == 1):
            latest[key] = []
            groups.append(latest[key])
        latest[key].append(path)
    return sorted(groups, key=lambda group: catalog[group[-1]].start)


def _complete(paths, catalog):
    first = catalog[paths[0]]
    if not first.run:
        return True
    return (first.total == len(paths) and all(catalog[p].total == first.total for p in paths)
            and sorted(catalog[p].repeat for p in paths) == list(range(1, first.total + 1)))


def warm_review_spectrum(path):
    """Fill the normal signature-checked raw cache, never a processed result."""
    from core.processing_run import _RAW_PARSE_VERSION, _RAW_SPECTRUM_CACHE, _parse_raw_spectrum
    if _RAW_SPECTRUM_CACHE.max_bytes:
        _RAW_SPECTRUM_CACHE.load(path, _RAW_PARSE_VERSION, _parse_raw_spectrum)


def navigate_group(folder: str, current: tuple[str, ...], direction: str, *, snapshot=None,
                   prefetch=None) -> tuple[str, ...]:
    """Find a whole group, checking CSV bodies only for prospective destinations."""
    if direction not in ('previous', 'next', 'latest'):
        raise ValueError('Choose latest, previous or next.')
    root, catalog, _ = snapshot or read_review_catalog(folder)
    ordered = _groups(catalog)
    if direction == 'latest' or not current:
        choices = reversed(ordered)
    else:
        selected = {root / name for name in current}
        index = next((i for i, paths in enumerate(ordered) if selected.issubset(paths)), None)
        if index is None:
            raise ValueError('Current selection is not one measurement group. Choose Latest.')
        choices = reversed(ordered[:index]) if direction == 'previous' else ordered[index + 1:]
    for paths in choices:
        check_load_cancelled()
        if not _complete(paths, catalog):
            continue
        if prefetch is not None and catalog[paths[0]].run:
            # Only the first logged, closed candidate. Validation below remains
            # authoritative even if the speculative read fails or is cancelled.
            prefetch(paths[0])
            prefetch = None
        try:
            _validate_group(paths, catalog)
        except (OSError, ValueError, csv.Error):
            continue
        return tuple(p.relative_to(root).as_posix() for p in paths)
    raise NoCompleteGroup('No complete measurement group in this direction.')


@lru_cache(maxsize=32)
def _spectral_indices(header, delimiter):
    labels = next(csv.reader([header], delimiter=delimiter))
    return tuple(i for i, label in enumerate(labels) if parse_spectral_column_name(label) is not None)


@lru_cache(maxsize=256)
def _quality(path, stamp):
    """Relative scatter and absolute first-to-last drift of frame mean intensities."""
    with path.open(encoding='utf-8-sig', newline='') as stream:
        header = next(line for line in stream if line.strip())
        delimiter = max((',', ';', '\t'), key=header.count)
        indices = _spectral_indices(header, delimiter)
        if not indices:
            raise ValueError('No spectral columns.')
        interval = slice(indices[0], indices[-1] + 1) if indices[-1] - indices[0] + 1 == len(indices) else None
        levels = []
        spectrum = np.zeros(len(indices))
        for row in csv.reader(stream, delimiter=delimiter):
            check_load_cancelled()
            if not row:
                continue
            if len(row) <= indices[-1]:
                raise ValueError('Incomplete reference frame.')
            frame = np.asarray(row[interval] if interval else [row[i] for i in indices], dtype=float)
            spectrum += frame
            levels.append(frame.mean())
    if (_stamp(path) != stamp or not levels or not np.isfinite(spectrum).all()
            or np.any(spectrum <= 0) or min(levels) <= 0):
        raise ValueError('Invalid reference signal.')
    width = max(1, min(5, len(levels) // 2))
    mean = np.mean(levels)
    scatter = 100 * np.std(levels) / mean
    drift = 100 * abs(np.mean(levels[-width:]) - np.mean(levels[:width])) / mean
    return len(levels), scatter, drift


def _priority(entry, measurements, match, *, short=False, unstable=False):
    logged = bool(entry.run and all(c.run for c in measurements))
    same_run = logged and all(entry.run == c.run for c in measurements)
    gap = max(abs(entry.midpoint - c.midpoint) for c in measurements)
    return bool(match.different_counts), not (same_run and gap <= 3600), not logged, gap, short, unstable


def _rank(path, entry, measurements, quality, match):
    frames, scatter, drift = quality
    warnings = []
    conditions, center, _ = _conditions(path)
    bn = _kind(path) == 'bn'
    missing = [name for name, value in vars(conditions).items()
               if value is None and not (bn and name == 'position')]
    if bn:
        warnings.append('BN point label ignored. The physical reference spot is unverified.')
    if center is None:
        missing.append('center')
    if missing:
        warnings.append('Unknown: ' + ', '.join(missing))
    priority = _priority(entry, measurements, match, short=frames < 3, unstable=scatter > 1 or drift > 2)
    gap, logged = priority[3], not priority[2]
    same_run = logged and all(entry.run == c.run for c in measurements)
    if not logged:
        warnings.append('Unverified completion and timing (file modification time).')
    elif not same_run:
        warnings.append('Different capture run. Verify optical settings.')
    if gap > 3600:
        warnings.append('Maximum midpoint gap exceeds the 60 min review threshold.')
    if frames < 3:
        warnings.append('Too few frames to assess stability reliably.')
    elif scatter > 1 or drift > 2:
        warnings.append('Large frame scatter or drift. Inspect reference.')
    basis = 'same run' if same_run else 'different run' if logged else 'mtime'
    stability = (f'CV {scatter:.2f}%, drift {drift:.2f}%' if frames > 1
                 else 'stability unknown')
    summary = f'{basis}, max gap {gap / 60:.1f} min, {frames} frames, {stability}'
    if match.different_counts:
        sample_count, bn_count = match.different_counts
        summary = f'BN ×{bn_count}, sample ×{sample_count} · {summary}'
        warnings.append('Different accumulation counts. Verify that intensities are averaged. No rescaling applied.')
    # Review heuristics only. Prefer stable, local references; no inferred
    # physical equivalence between BN, P and N, and no averaging across them.
    review = (bool(match.different_counts) or not same_run or gap > 3600 or frames < 3 or scatter > 1 or drift > 2
              or not conditions.sample or (not bn and not conditions.position))
    return priority, scatter + drift, summary, tuple(warnings), review


def pending_backgrounds(folder: str, files: tuple[str, ...], *, snapshot=None) -> tuple[str, ...]:
    """Show recent matching starts, even before the CSV exists. Never use their frames."""
    root, catalog, active = snapshot or read_review_catalog(folder)
    paths = tuple(root / name for name in files)
    profile = _validate_group(paths, catalog)
    first = paths[0]
    result = []
    for path, entry in active.items():
        check_load_cancelled()
        if (_kind(path) not in ('bn', 'p', 'n') or path.suffix.lower() != '.csv'
                or _match_reference(path, entry, first, catalog[first]) is None):
            continue
        last_activity = entry.start
        if path.is_file():
            info = path.stat()
            last_activity = max(entry.start, info.st_mtime)
            if info.st_size:
                try:
                    grid = inspect_csv_spectral_grid(path)
                except ValueError:
                    # A producer may not have finished writing the header yet.
                    grid = ()
                if grid and not spectral_grids_match(profile, replace(profile, spectral_grid=grid)):
                    continue
        if abs(time.time() - last_activity) <= 1800:
            result.append(path.relative_to(root).as_posix())
    return tuple(sorted(result))


def _differences(path, entry, first, sample):
    """(other conditions, center, exposure and frames) that keep a reference from fitting. None for another detector."""
    (other, center, mode), (target, target_center, target_mode) = _conditions(path), _conditions(first)
    if mode != target_mode or run_records.detector_words(path.stem) != run_records.detector_words(first.stem):
        return None
    bn, apart = _kind(path) == 'bn', []
    conditions = [f.name.replace('_', ' ') for f in fields(target)
                  if f.name not in ('exposure', 'accumulation') and not (bn and f.name == 'position')
                  and getattr(target, f.name) != getattr(other, f.name)]
    a, b = entry.settings, sample.settings
    logged = bool(a and b)
    for name, unit, i, there, here in (('center wavelength', ' nm', 0, center, target_center),
                                       ('exposure', ' ms', 1, other.exposure, target.exposure),
                                       ('number of averages', '', 2, other.accumulation, target.accumulation)):
        if logged and a[i] != b[i]:
            there, here = (f'{x:g}{unit}' if isinstance(x, (int, float)) else str(x) for x in (a[i], b[i]))
        elif there != here and i == 0:
            there, here = (f'{x:g} nm' if x is not None else 'unknown' for x in (there, here))
        if there != here and not (i == 2 and (bn or averages(path.name) and averages(first.name))):
            apart.append(f'{name} {there or "unknown"} instead of {here or "unknown"}')
    return conditions, apart


def unused_references(folder, files, used, snapshot) -> tuple:
    """((reference, reason), ...): the closest one of each kind not in ``used``, and why it cannot be used.

    Silent about references that belong to another spot or condition of another experiment.
    """
    root, catalog, _ = snapshot
    first = root / files[0]
    sample, found = catalog[first], {}
    for path, entry in catalog.items():
        kind = _kind(path)
        if kind not in ('bn', 'p', 'n') or kind in used or (apart := _differences(path, entry, first, sample)) is None:
            continue
        if not apart[0] or entry.run and entry.run[0] and entry.run[:1] == sample.run[:1]:
            found.setdefault(kind, []).append((len(apart[0]), len(apart[1]), abs(entry.start - sample.start), path.name, path, apart))
    result = []
    for candidates in found.values():
        *_, path, (conditions, apart) = min(candidates, key=lambda x: x[:4])
        reason = ', '.join([*apart, *(['different ' + ', '.join(conditions)] if conditions else ())])
        try:
            if not reason and _match_reference(path, catalog[path], first, sample) is None:
                reason = 'different acquisition settings'
            elif not reason and _profile(path, _stamp(path)).varies:
                reason = 'its gate voltages change during the measurement'
            elif not reason and not spectral_grids_match(_profile(first, _stamp(first)),
                                                         _inspect(path, catalog[path], reference=True)):
                reason = 'different spectral axis'
        except OSError:
            continue
        except ValueError as exc:
            reason = str(exc)
        if reason:
            result.append((path.relative_to(root).as_posix(), reason[0].upper() + reason[1:]))
    return tuple(result)


def recommend_backgrounds(folder: str, files: tuple[str, ...], *, snapshot=None,
                          first_only=False, strict=False) -> tuple[Recommendation, ...]:
    """Rank compatible references. For preview, defer strictly worse alternatives.

    ``strict`` raises OSError for a reference in use instead of ranking without it.
    """
    root, catalog, _ = snapshot or read_review_catalog(folder)
    paths = tuple(root / name for name in files)
    profile = _validate_group(paths, catalog)
    first = paths[0]
    measurements = [catalog[p] for p in paths]
    candidates = []
    for path, entry in catalog.items():
        check_load_cancelled()
        kind = _kind(path)
        if kind not in ('bn', 'p', 'n') or entry.total != 1:
            continue
        match = _match_reference(path, entry, first, measurements[0])
        if match is None:
            continue
        candidates.append((_priority(entry, measurements, match), path, entry, kind, match))
    # Only stop if even perfect stability cannot change the winner. Inspect
    # every potential tie and never hide a different physical reference type.
    fast = first_only and len({item[3] for item in candidates}) == 1
    ranked = []
    best = None
    for lower_bound, path, entry, kind, match in sorted(candidates):
        check_load_cancelled()
        if fast and best is not None and lower_bound > best:
            break
        try:
            stamp = _stamp(path)
            reference = _inspect(path, entry, reference=True)
            if not spectral_grids_match(profile, reference):
                continue
            quality = _quality(path, stamp)
            if quality[0] != reference.frame_count or _stamp(path) != stamp:
                continue
        except OSError:
            if strict:
                raise
            continue
        except (ValueError, csv.Error, IndexError, StopIteration):
            continue
        priority, noise, summary, warnings, review = _rank(path, entry, measurements, quality, match)
        if best is None or priority < best:
            best = priority
        recommendation = Recommendation(path.relative_to(root).as_posix(), kind, summary, warnings, review,
                                        gap_minutes=round(priority[3] / 60, 1),
                                        same_run=bool(entry.run) and all(entry.run == c.run and c.run for c in measurements))
        ranked.append((priority, noise, path.name, recommendation))
    ranked.sort(key=lambda row: row[:3])
    tied = len(ranked) >= 2 and ranked[1][0] == best
    return tuple(replace(item, needs_review=True, warnings=(*item.warnings, 'Equal timing rank.'))
                 if tied and priority == best else item for priority, _, _, item in ranked)
