"""Whether one PL gate sweep is measured to its end.

The review catalog of DR/R decides wherever its logs and pair records list the
file. Older experiments have no event log. When others in the same folder have
one, the catalog cannot place their files. Their own record still can: it says
that the experiment was completed and lists each CSV.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass

ERRORS = ValueError, csv.Error, IndexError, KeyError, StopIteration


@dataclass(frozen=True)
class GateSweep:
    ready: bool
    text: str
    frames: int = 0
    capture: object = None   # the catalog's capture, or one made from the record alone


def _from_record(path, record, records, logged):
    """A capture for a file of an older experiment, if its record alone confirms it, or None."""
    from core import drr_run_records as run_records
    from core.drr_quick_review import _Capture
    if record is None or not record.run.done or not record.lists(path) or record.run.id in logged:
        return None
    info = path.stat()
    if run_records.read_head(path, info.st_size, info.st_mtime_ns) is not None:
        return None   # It names its own run. The catalog has already compared that.
    if any(r.run.running and (r.run.started or 0.) >= (record.run.started or 0.) for r in records):
        return None   # A repeat without a log could be writing this name again.
    start, finish = record.run.started or record.run.finished, record.run.finished
    return _Capture(start, (start + finish) / 2, (record.run.experiment, record.run.id), 1, "", 1, 1, None, ())


def gate_sweep(path, capture, reason, record=None, records=(), logged=()) -> GateSweep:
    """Judge one file. ``capture`` and ``reason`` are what the review catalog says about it, ``logged``
    the ids of all runs whose event log names files. An OSError says nothing about the file."""
    from core.drr_quick_review import _inspect
    if capture is None or reason:
        capture = _from_record(path, record, records, logged)
        if capture is None:
            return GateSweep(False, reason or "Its completion is not known.")
        said = "older format without events, its record is completed and lists it"
    elif capture.proof is not None and capture.proof.regular:
        return GateSweep(False, "Not certain: no record confirms its end.")
    elif capture.proof is not None:
        said = "record and pair record" if capture.proof.points is not None else "record"
    else:
        said = "event log" if capture.run else "older format without events, only the file itself"
    try:
        frames = _inspect(path, capture).frame_count
    except ERRORS as exc:
        return GateSweep(False, f"The records say it is complete, but the file does not fit. {exc}")
    return GateSweep(True, f"{frames} points ({said})", frames, capture)
