"""Completion evidence for scans whose event log does not list their files.

Dual-detector acquisitions write one ``plan_requested`` event and keep the rest
in ``<uuid>.experiment.metadata.json`` (one per experiment, finished at its end)
and ``*_pairs.jsonl`` (one ``writing`` and one ``complete`` line per point).
The ``run_id`` of a CSV and its pairs is not the one of the experiment. The
experiment's ``files`` connect them, listed when it ends. Until then, and for a
cancelled one, its plan tells which scan comes when and how many points it has.
Everything here reads whole records or the first two lines of a CSV, never a
growing table. A record that cannot be opened raises OSError. Nobody may take
that for a result.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import unicodedata

from core.spectral_header import parse_spectral_column_name

IN_PROGRESS = "Still being measured, or stopped without a final record."
RUN_SUFFIX = ".experiment.metadata.json"
PAIRS_SUFFIX = "_pairs.jsonl"
# Without any record, only a file nobody has touched for this long can be complete.
STABLE_SECONDS = 600
RETRY_SECONDS = 30   # Look again at a record that another program holds open.
CLOCK_SECONDS = 5    # Experiment records hold whole seconds.

_DONE = {"completed", "complete", "finished", "done"}
_STOPPED = {"cancelled", "canceled", "stopped"}
_RUNNING = {"running", "started", "active", "in_progress", "planned", "paused"}
_DETECTOR_WORDS = {"pixis", "andor", "ingaas"}


@dataclass(frozen=True)
class Run:
    id: str
    experiment: str
    status: str
    started: float | None
    finished: float | None
    points: int | None  # over every scan of the experiment
    files: frozenset = frozenset()  # keys of the CSVs and pair records it lists
    record: tuple = ()  # (path, size, mtime_ns) of the record itself
    plan: tuple = ()  # Planned scans in their order. Empty if unknown, or if scans take turns.

    @property
    def done(self):
        return self.status in _DONE and self.finished is not None

    @property
    def running(self):
        return self.status in _RUNNING

    @property
    def stopped(self):
        return self.status in _STOPPED and self.finished is not None


@dataclass(frozen=True)
class Planned:
    label: str  # condition in the filename
    points: int

    def names(self, path):
        """Whether a filename holds this condition, "=-1" not being "=-12"."""
        label, name = _plain(self.label), _plain(Path(path).stem)
        return bool(label) and f"_{label}_" in f"_{name}_"


@dataclass(frozen=True)
class Head:
    run: str
    detector: str
    started: float | None
    settings: tuple
    paired: bool = False  # written by the dual-detector writer, the only one that names its backend

    @property
    def identified(self):
        return bool(self.run and self.detector and self.started is not None)


@dataclass(frozen=True)
class Pairs:
    run: str
    complete: frozenset
    unfinished: int
    dual: bool = False  # every line names the run, and every completed point two detectors
    started: float | None = None  # first acquisition of any point
    files: tuple = ()  # for each detector the names of the CSVs that hold its points

    def holds(self, path):
        return any(file_key(path.name) in names for names in self.files)


def _time(value, *, aware=False):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        date = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if aware and not date.tzinfo:
        return None  # A local time cannot be compared with the records.
    return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def _plain(text):
    return re.sub(r"\s+", "_", unicodedata.normalize("NFC", str(text)).strip()).replace("\u2212", "-").casefold()


def _column(columns, *names):
    """Every value of one column of a stored table, or None if it is stored in an unknown way."""
    column = columns
    for name in names[:-1]:
        column = column[name]["columns"]
    column, count = column.get(names[-1]), columns["$count"]
    if not isinstance(column, dict):
        return None
    if column.get("kind") == "constant":
        return [column["value"]] * count
    if column.get("kind") == "runs":
        values = [value for number, value in column["runs"] for _ in range(number)]
        return values if len(values) == count else None
    return None


def _plan(data):
    """The planned scans of an experiment in their order, from its stored schedule of points.

    Nothing is guessed. A schedule that is missing, not understood or measures
    several scans in turns gives an empty plan.
    """
    try:
        table = data["settings"]["requested"]["executed_plan"]["acquisition_schedule"]["$table"]
        count = table["count"]
        if type(count) is not int or not 0 < count <= 1_000_000:
            return ()
        columns = {**table["columns"], "$count": count}
        label, total = _column(columns, "row", "condition_label"), _column(columns, "gate_point", "point_total")
        keys = [_column(columns, "row_i"), *(_column(columns, name) for name in ("seq_i", "repeat_i", "loop_context_i") if name in columns)]
        if None in (label, total, *keys):
            return ()
        blocks = []
        for i, key in enumerate(zip(*keys)):
            key = json.dumps(key)
            if not blocks or blocks[-1][0] != key:
                blocks.append([key, str(label[i]), 0, total[i]])
            blocks[-1][2] += 1
            if total[i] != blocks[-1][3]:
                return ()
    except (KeyError, TypeError, ValueError, AttributeError):
        return ()
    if len({b[0] for b in blocks}) != len(blocks) or any(points != planned for *_, points, planned in blocks):
        return ()
    return tuple(Planned(name, points) for _, name, points, _ in blocks)


def file_key(path) -> str:
    """One spelling for a path from a record and from the folder listing."""
    return unicodedata.normalize("NFC", os.path.normpath(str(path))).replace("\\", "/").casefold()


@lru_cache(maxsize=1024)
def read_run(path, _size, _mtime):
    """The Run of one experiment record, or None if it is none.

    A record that is locked or half written raises, so the failure is not cached.
    """
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not str(data.get("run_id") or "").strip():
        return None
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    states = [str(x).strip().casefold() for x in (data.get("status"), result.get("status")) if x]
    # Contradicting states are never taken for a completed run.
    status = next((s for s in states if s not in _DONE), states[0] if states else "")
    # ``acquisitions`` counts nothing when points are recorded per file.
    counts = {source["completed_points"] for source in (data, data.get("summary"), result, result.get("summary"))
              if isinstance(source, dict) and type(source.get("completed_points")) is int}
    if len(counts) > 1:
        status = "conflicting point counts"
    files = data.get("files") if isinstance(data.get("files"), list) else []
    names = [x["path"].replace("\\", "/") for x in files if isinstance(x, dict) and isinstance(x.get("path"), str)]
    return Run(str(data["run_id"]).strip(), str(data.get("experiment_id") or ""), status,
               _time(data.get("started_utc") or data.get("started_at")),
               _time(data.get("completed_utc") or data.get("completed_at") or result.get("completed_utc")),
               min(counts, default=None),
               frozenset(file_key(path.parent / x) for x in names if x.lower().endswith((".csv", PAIRS_SUFFIX))),
               (path, _size, _mtime), () if status in _DONE else _plan(data))


def run_of(path, head, runs):
    """The experiment a CSV belongs to: (Run or None, whether a record lists the file).

    A repeated measurement can reuse a filename. Only an experiment whose own
    time holds the first point of this file counts, never an earlier one.
    """
    key = file_key(path)
    named = [r for r in runs if key in r.files]
    start = None if head is None else head.started
    if start is None:
        return max(named, key=lambda r: r.started or 0., default=None), bool(named)
    begun = [r for r in runs if r.started is not None and r.started <= start + CLOCK_SECONDS]
    during = [r for r in begun if r.finished is None or start <= r.finished + CLOCK_SECONDS]
    last = max(during, key=lambda r: r.started, default=None)
    if last is not None and not last.done and last not in named:
        return last, False  # An experiment lists its files at its end. Until then only time connects them.
    fitting = [r for r in during if r in named] or [r for r in during if r.id == head.run]
    return max(fitting, key=lambda r: r.started, default=None), bool(named)


@lru_cache(maxsize=4096)
def read_head(path, _size, _mtime):
    """Identity of a CSV from its header and first row. None without run columns.

    A file of the dual-detector writer always has one, if incomplete, so that no
    simpler rule is applied to it.

    Raises OSError while the file cannot be opened. That says nothing about it.
    """
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream)
            names = [name.strip().casefold() for name in next(rows, ())]
            paired = "backend" in names
            if not paired and ("run_id" not in names or "point_id" not in names):
                return None
            row = next(rows, ())
    except (ValueError, csv.Error):
        return None
    cells = dict(zip(names, row))
    run = cells.get("run_id", "").strip() if cells.get("point_id", "").strip() or not paired else ""
    if not run and not paired:
        return None
    detector = cells.get("backend", "").strip()
    return Head(run, detector, _time(cells.get("started_at"), aware=True),
                (_number(cells.get("center_nm")), _number(cells.get("exposure_ms")),
                 _number(cells.get("frames")), detector or None), paired)


_GROWING = {}


def growing_head(path, size, mtime):
    """:func:`read_head`, opened once for a file that only grows between two looks.

    Good enough to describe a running measurement, not to confirm a finished one.
    """
    known = _GROWING.get(path)
    if known is not None and known[0] <= size and 0 <= mtime - known[1] <= 60_000_000_000:
        head = known[2]
    else:
        head = read_head(path, size, mtime)
    if head is not None and (head.identified or not head.paired):  # Its first row may not be written yet.
        if len(_GROWING) > 4096:
            _GROWING.clear()
        _GROWING[path] = size, mtime, head
    return head


@lru_cache(maxsize=2048)
def read_pairs(path, _size, _mtime):
    """Last state of every point in one pair record. None if its lines are not understood.

    Raises OSError while the record cannot be opened, so that is not remembered.
    """
    runs, success, torn, dual, started, files = set(), {}, 0, True, [], {}
    try:
        lines = [x for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    except ValueError:
        return None
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            torn += 1
            continue
        if not isinstance(item, dict):
            return None
        point = next((item[k] for k in ("point_id", "pair_id", "point", "point_index", "index")
                      if item.get(k) is not None), None)
        state = next((s for k in ("status", "state", "event", "phase", "stage")
                      if (s := str(item.get(k) or "").strip().casefold())), "")
        if point is None or not state:
            return None
        if item.get("run_id"):
            runs.add(str(item["run_id"]).strip())
        else:
            dual = False
        detectors = item.get("detectors") if isinstance(item.get("detectors"), dict) else {}
        started.extend(t for d in detectors.values() if isinstance(d, dict)
                       and (t := _time(d.get("started_at"), aware=True)) is not None)
        for name, d in detectors.items():
            if isinstance(d, dict) and isinstance(d.get("file"), str) and d["file"].strip():
                files.setdefault(name, set()).add(file_key(d["file"].replace("\\", "/").rsplit("/", 1)[-1]))
        if state in _DONE and (len(detectors) != 2 or not all(str(name).strip() and d for name, d in detectors.items())):
            dual = False
        # Anything but success leaves the point open, also when it was complete before.
        success[str(point).strip()] = state in _DONE
    if not lines or len(runs) > 1:
        return None
    complete = frozenset(p for p, done in success.items() if done)
    return Pairs(next(iter(runs), ""), complete, len(success) - len(complete) + torn,
                 dual, min(started, default=None), tuple(map(frozenset, files.values())))


def detector_words(stem):
    return set(stem.casefold().split("_")) & _DETECTOR_WORDS


def _words(stem):
    return set(stem.casefold().split("_")) - _DETECTOR_WORDS


def scans_of(run, runs, records):
    """((record, Pairs or None), ...) of an experiment that did not complete, in the order of their first points."""
    found = []
    for record in records:
        path, size, mtime = record
        if (run.started is None or mtime / 1e9 < run.started - CLOCK_SECONDS
                or not run.running and file_key(path) not in run.files):
            continue
        pairs = read_pairs(*record) if size else None  # An empty one was created for a scan that begins.
        start = pairs.started if pairs is not None and pairs.started is not None else mtime / 1e9
        owner = max((r for r in runs if r.started is not None and r.started <= start + CLOCK_SECONDS),
                    key=lambda r: r.started, default=None)
        if owner is run:
            found.append((start, path.name, record, pairs))
    return tuple((record, pairs) for _, _, record, pairs in sorted(found, key=lambda x: x[:2]))


def same_scan(path, record) -> bool:
    """Whether the name of a pair record holds every condition of this CSV."""
    return path.parent == record.parent and _words(path.stem) <= _words(record.name[:-len(PAIRS_SUFFIX)])


def pairs_of(path, head, records, run=None):
    """The pair record of this scan: it lists this file, or its name holds every condition of both files.

    Returns (record, Pairs), with None for a missing or unusable one. A record of
    another scan is returned as it is. The caller compares its run.
    """
    if run is not None and (listed := [r for r in records if file_key(r[0]) in run.files]):
        records = listed
        for record in records if head is not None else ():
            pairs = read_pairs(*record)
            if pairs is not None and pairs.run == head.run and pairs.holds(path):
                return record, pairs
    found = [(len(_words(r[0].name)), r[0].name, r) for r in records if same_scan(path, r[0])]
    first = None, None
    for _, _, record in sorted(found, key=lambda x: x[:2]):
        pairs = read_pairs(*record)
        if pairs is None or head is None or pairs.run == head.run:
            return record, pairs
        first = first if first[0] else (record, pairs)
    return first


@lru_cache(maxsize=256)
def read_points(path, _stamp, whole=False):
    """(run ids, point ids, first and last time) of all rows. Only for a file about to be processed.

    ``whole`` raises ValueError unless every row, also the last one, was written
    to its end, holds a number in every spectral column and names one detector.
    """
    runs, points, times, detectors = set(), [], [], set()
    if whole:
        with Path(path).open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - 1))
            if stream.read(1) != b"\n":
                raise ValueError(f"The last row of {Path(path).name} is not complete.")
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        names = [name.strip().casefold() for name in next(rows, ())]
        run, point = names.index("run_id"), names.index("point_id")
        moments = [names.index(n) for n in ("started_at", "finished_at") if n in names]
        spectrum = [i for i, n in enumerate(names) if parse_spectral_column_name(n) is not None] if whole else ()
        for row in rows:
            if row:
                if whole:
                    try:
                        if len(row) != len(names):
                            raise ValueError
                        for i in spectrum:
                            float(row[i])
                    except ValueError:
                        raise ValueError(f"Row {len(points) + 1} of {Path(path).name} is not complete.") from None
                    detectors.add(row[names.index("backend")].strip())
                runs.add(row[run].strip())
                points.append(row[point].strip())
                times.extend(t for i in moments if (t := _time(row[i], aware=True)) is not None)
    if whole and (len(detectors) != 1 or "" in detectors):
        raise ValueError(f"{Path(path).name} does not name one detector in every row.")
    return frozenset(runs), tuple(points), (min(times), max(times)) if times else ()


def regular_sweep(profile):
    """Whether the gates advance in equal steps, as in a scan without gaps."""
    import numpy as np
    grid = np.asarray(profile.gate_grid, float)
    if not profile.grid_complete or len(grid) != profile.frame_count or len(grid) < 3:
        return False
    names = [label.casefold() for label in profile.gate_labels]
    # Measured voltages scatter. Judge the requested ones when both exist.
    keep = [i for i, n in enumerate(names) if "set" in n] or range(grid.shape[1])
    steps = np.diff(grid[:, list(keep)], axis=0)
    typical = np.median(steps, axis=0)
    moving = np.abs(typical) > 0
    return bool(moving.any() and np.all(np.abs(steps - typical) <= 1e-6 + .05 * np.abs(typical).max()))
