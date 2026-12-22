"""Read-only, cancellable DRR navigation and common-reference review."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
import time

import numpy as np

from core.drr_baseline_candidates import parse_drr_acquisition_conditions, spectral_grids_match
from core.drr_inventory import drr_source_paths, is_background_name, measurement_group_key
from core.drr_sources import (
    SAME_BATCH_SECONDS, extract_wavelength_center_nm, inspect_csv_gate_profile, inspect_csv_spectral_grid,
)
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


def _stamp(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def review_inventory(folder: str) -> tuple:
    """Cheap, immutable change token. Never open a CSV or log while polling."""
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
        logs.update(directory.glob('*.experiment.events.jsonl'))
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
        if (end.get('event') != 'file_completed' or not end.get('csv_closed', True)
                or not rows or any(n is not None and n != rows for n in counts)):
            rows = 0
        run = (event.get('experiment_id', path), event.get('run_id', path))
        settings = tuple(context.get(k) for k in
                         ('center_nm', 'exposure_ms', 'accumulations', 'measurement_setup'))
        start = _timestamp(event.get('started_utc') or event.get('utc'))
        finished = end.get('finished_utc') or end.get('utc')
        midpoint = (start + _timestamp(finished)) / 2 if finished else start
        if midpoint < start:
            rows = 0
        capture = _Capture(start, midpoint, run, context.get('sequence', 1),
                           context.get('condition', ''), context.get('repetition', 1),
                           context.get('repetition_total', 1), rows, settings, not end and key not in interrupted)
        result.append((target, capture))
    if _stamp(path) != (size, mtime):
        raise ValueError('Capture log changed')
    return tuple(result)


def read_review_catalog(folder, inventory=None):
    root = Path(folder).resolve()
    csvs, logs = inventory if inventory is not None else review_inventory(folder)
    captures = {}
    last_start = {}
    for log in logs:
        check_load_cancelled()
        try:
            records = _read_log(*log)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f'Cannot verify capture log {log[0].name}. Retry after acquisition.') from exc
        for path, entry in records:
            last_start[entry.run] = max(entry.start, last_start.get(entry.run, entry.start))
            if not path.is_relative_to(root) or '..' in path.parts:
                continue
            previous = captures.get(path)
            if previous is None or previous.start < entry.start:
                captures[path] = entry
            elif previous.start == entry.start:
                raise ValueError(f'Ambiguous capture records for {path.name}.')
    items = {}
    for path, size, mtime in csvs:
        check_load_cancelled()
        capture = captures.get(path)
        if capture is None:
            if any(log.parent in (path.parent, path.parent.parent) for log, *_ in logs):
                continue
            stamp = mtime / 1e9
            # Legacy exports without logs: avoid files that may still be growing.
            if time.time() - stamp < 5:
                continue
            capture = _Capture(stamp, stamp, (), 1, '', 1, 1, None, ())
        if capture.rows != 0 and size:
            items[path] = capture
    active = {p: c for p, c in captures.items() if c.pending and c.start == last_start[c.run]}
    return root, items, active


_ROLE = re.compile(r'(?<![a-z0-9])(bn|p|n)[ _-]*back(?:ground)?\d*(?![a-z0-9])', re.I)


def _kind(path):
    roles = {role.lower() for role in _ROLE.findall(path.stem)}
    if len(roles) == 1:
        return roles.pop()
    return 'unknown' if roles or is_background_name(path.name) else ''


@lru_cache(maxsize=256)
def _profile(path, stamp):
    profile = inspect_csv_gate_profile(path, max_rows=None)
    if not profile.grid_complete or _stamp(path) != stamp:
        raise ValueError(f'Incomplete or changing CSV: {path.name}')
    return profile


def _inspect(path, capture, *, reference=False):
    check_load_cancelled()
    profile = _profile(path, _stamp(path))
    if (profile.varies is None or profile.varies == reference
            or (capture.rows is not None and profile.frame_count != capture.rows)):
        raise ValueError(f'Unexpected gate sweep or frame count in {path.name}')
    return profile


@lru_cache(maxsize=1024)
def _conditions(path):
    mode = re.search(r'K(PL|REF)(?=_|$)', path.stem, re.I)
    return (parse_drr_acquisition_conditions(path.name), extract_wavelength_center_nm(path.name),
            mode[1].lower() if mode else None)


@dataclass(frozen=True)
class _ReferenceMatch:
    # Populated only for a BN fallback, in measurement/reference order.
    different_counts: tuple[str, str] | None = None


def _match_reference(path, entry, measurement, sample):
    """Check the filename and acquisition log together, including pending BN."""
    conditions, center, mode = _conditions(path)
    target, target_center, target_mode = _conditions(measurement)
    if (center, mode) != (target_center, target_mode):
        return None
    if _kind(path) != 'bn':
        return _ReferenceMatch() if conditions == target and entry.settings == sample.settings else None

    # A BN spot is physically separate. Its filename may reuse the sample's
    # point label, so neither agreement nor disagreement is evidence.
    if (replace(conditions, position=None, accumulation=None)
            != replace(target, position=None, accumulation=None)):
        return None
    # Logged settings are (center_nm, exposure_ms, accumulations, setup).
    # Legacy files without a log have an empty tuple. Never relax exposure.
    ref, selected = entry.settings, sample.settings
    if ref[:2] != selected[:2] or ref[3:] != selected[3:]:
        return None
    counts = (target.accumulation, conditions.accumulation)
    if selected and selected[2] != ref[2]:
        counts = (selected[2], ref[2])
    if counts[0] == counts[1]:
        return _ReferenceMatch()
    if target.exposure is None and not (selected and selected[1]):
        return None
    if not all(str(n).isdecimal() and int(n) > 0 for n in counts):
        return None
    return _ReferenceMatch((str(counts[0]), str(counts[1])))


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
    return profile


def _groups(catalog):
    # The same condition may restart at repetition 1 later in one run. A
    # reference between repetitions, however, does not end the measurement.
    groups, latest = [], {}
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
    return bool(match.different_counts), not same_run, not logged, short, unstable, gap > 3600, gap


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
    _, different_run, unlogged, _, _, _, gap = priority
    same_run, logged = not different_run, not unlogged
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


def recommend_backgrounds(folder: str, files: tuple[str, ...], *, snapshot=None,
                          first_only=False) -> tuple[Recommendation, ...]:
    """Rank compatible references. For preview, defer strictly worse alternatives."""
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
        except (OSError, ValueError, csv.Error, IndexError, StopIteration):
            continue
        priority, noise, summary, warnings, review = _rank(path, entry, measurements, quality, match)
        if best is None or priority < best:
            best = priority
        recommendation = Recommendation(path.relative_to(root).as_posix(), kind, summary, warnings, review,
                                        gap_minutes=round(priority[-1] / 60, 1))
        ranked.append((priority, noise, path.name, recommendation))
    ranked.sort(key=lambda row: row[:3])
    tied = len(ranked) >= 2 and ranked[1][0] == best
    return tuple(replace(item, needs_review=True, warnings=(*item.warnings, 'Equal timing rank.'))
                 if tied and priority == best else item for priority, _, _, item in ranked)
