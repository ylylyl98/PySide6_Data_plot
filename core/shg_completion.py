"""Whether an SHG angle sweep is measured to its end and whole enough for an angular fit.

Motion sweeps log every exposure but never a finished file. Their end is known
from the experiment record and from ``<name>_manifest.json`` beside the CSV, or
from a file that has not changed for ten minutes. What counts is the turn that was
measured, not whether the experiment was completed, failed or stopped. What is
missing is named.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import time

from core.drr_run_records import STABLE_SECONDS
from core.shg_angle import turn

MIN_POINTS, MIN_SPAN_DEG = 6, 45.
STOPPED_SPAN_DEG = 90.   # a sweep that was not completed must show one whole lobe
LATE_SECONDS = 60        # a file written longer after an end was not closed by that end
MANIFEST_SUFFIX = "_manifest.json"
_ENDED = {"complete", "completed", "failed", "stopped", "cancelled", "canceled", "partial"}
_DONE = {"complete", "completed"}


@dataclass(frozen=True)
class Completion:
    ready: bool
    text: str                     # why it is ready or not
    full: bool = False            # a full turn of the motor
    missing: int = 0              # planned points that were not measured
    recheck: float | None = None  # when an unchanged file may count as complete
    evidence: tuple = ()          # paths of the records relied on
    planned: int | None = None    # planned points, if a record names them
    covered: float | None = None  # degrees, if the sweep ended before a full turn

    @property
    def note(self):
        """A short remark for the image, empty if nothing is missing."""
        turned = [f"{self.covered:.0f}° of a full turn"] if self.covered is not None else []
        return ", ".join(turned + ([f"{self.missing} point{'s' * (self.missing != 1)} missing"] if self.missing else []))


def read_manifest(path):
    """(path, status, acquisition status, planned points) of the manifest beside one CSV, or None."""
    path = Path(path)
    file = path.with_name(path.stem + MANIFEST_SUFFIX)
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        return None
    count = data.get("count")
    return (file, str(data.get("status") or "").strip().casefold(), str(data.get("acquisition_status") or "").strip().casefold(),
            count if type(count) is int and count > 0 else None)


@lru_cache(maxsize=256)
def _broken_rows(path, _size, _mtime):
    """What is wrong with the rows of a CSV that was cut off, or an empty text."""
    from core.shg import _guess_separator
    with path.open("rb") as stream:
        stream.seek(0, 2)
        if not stream.tell():
            return "The CSV is empty."
        stream.seek(-1, 2)
        closed = stream.read(1) in b"\r\n"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter=_guess_separator(path))
        width = len(next(rows, ()))
        widths = [len(row) for row in rows if row]
    if not widths:
        return "The CSV holds no points."
    if any(n != width for n in widths) or not closed:
        return "Its last row is not written to the end." if all(n == width for n in widths[:-1]) else "Its rows differ in length."
    return ""


def completion(path, record, motion, *, now=None) -> Completion:
    """Judge one sweep. ``record`` is its :class:`~core.measurement_kind.Record` or None, ``motion`` its angles."""
    path, now, evidence = Path(path), time.time() if now is None else now, []
    info = path.stat()
    try:
        manifest = read_manifest(path)
    except (OSError, ValueError):
        return Completion(False, "Its manifest cannot be read yet.", recheck=now + 30)
    ended, said, planned, end = False, [], None, None
    if manifest is not None:
        file, status, acquired, planned = manifest
        evidence.append(file)
        said.append(f"manifest {status or '?'}/{acquired or '?'}")
        if acquired == "not_started":
            return Completion(False, "The manifest says that the measurement was not started.", evidence=tuple(evidence))
        ended = status in _ENDED
        try:
            end = file.stat().st_mtime
        except OSError:
            pass
    done = manifest is not None and manifest[1] in _DONE and manifest[2] in _DONE
    if record is not None:
        run = record.run
        evidence.append(run.record[0])
        said.append(f"record {run.status or '?'}")
        done = done or manifest is None and run.done
        if manifest is None:
            ended = run.finished is not None and not run.running
            end = run.finished
    rows, shape = motion.rows, turn(motion.angles)
    count = f"{rows} of {planned}" if planned else str(rows)
    said = ", ".join(said) or "neither record nor manifest"
    problem = _broken_rows(path, info.st_size, info.st_mtime_ns)
    # A full turn that was planned with one more angle at its end is named by the plan.
    missing = max(0, planned - rows) if planned else shape.missing if shape.full else 0
    values = dict(full=shape.full, missing=missing, evidence=tuple(evidence), planned=planned)
    if not ended or end is not None and info.st_mtime > end + LATE_SECONDS:
        due = info.st_mtime + STABLE_SECONDS
        if now < due:
            return Completion(False, f"Still being measured, or stopped without a final record ({count} points, {said}).",
                              **values, recheck=due)
        said += ", unchanged for ten minutes"
    if problem:
        return Completion(False, f"{problem} ({count} points, {said})", **values)
    if shape.full:
        return Completion(True, f"A full turn, {count} points ({said}).", **values)
    if done and not missing and rows >= MIN_POINTS and shape.span >= MIN_SPAN_DEG:
        return Completion(True, f"All {rows} points, {shape.span:g}° of a turn ({said}).", **values)
    if rows >= MIN_POINTS and shape.covered >= STOPPED_SPAN_DEG:
        return Completion(True, f"Ended after {shape.covered:.0f}° of a full turn, {count} points ({said}).", **values, covered=shape.covered)
    return Completion(False, f"Too short for an angular fit: ended after {shape.covered:.0f}° with {count} points ({said}).", **values)
