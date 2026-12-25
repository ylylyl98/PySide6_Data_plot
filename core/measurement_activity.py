"""When a sample was last measured. Shared by automatic saving and automatic reports."""
from __future__ import annotations

import os
from pathlib import Path
import time

RECENT_DAYS = 7
_DAY = 86400
_RECORDS = (".experiment.metadata.json", ".experiment.events.jsonl")


def is_recent(finished, now=None) -> bool:
    """Whether any finish time (seconds) lies in the last days. A wrong clock is no evidence."""
    now = time.time() if now is None else now
    return any(now - RECENT_DAYS * _DAY <= moment <= now + _DAY for moment in finished)


def _records(sample):
    for parent, directories, files in os.walk(Path(sample) / "Initial Data"):
        directories[:] = [name for name in directories if not name.startswith(".")]
        for name in files:
            if name.lower().endswith(_RECORDS) and not name.startswith("."):
                path = Path(parent) / name
                try:
                    info = path.stat()
                except OSError:
                    continue
                yield path, info.st_size, info.st_mtime_ns


def _finishes(path, size, mtime):
    """Finish times that one acquisition record confirms."""
    from core import drr_quick_review, drr_run_records
    try:
        if path.name.lower().endswith(_RECORDS[0]):
            run = drr_run_records.read_run(path, size, mtime)
            return [run.finished] if run is not None and run.done else []
        return [2 * capture.midpoint - capture.start for _, capture in drr_quick_review._read_log(path, size, mtime)
                if capture.rows]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []  # Being written, locked or damaged: no evidence now.


def measured_recently(sample, now=None, *, records=None) -> bool:
    """Whether an acquisition record confirms a measurement finished in the last days.

    CSV times are no evidence: copying or touching an old file renews them. A sample
    without records therefore never counts and waits for the user. ``records`` are the
    (path, size, mtime_ns) of a listing that was already made.
    """
    now = time.time() if now is None else now
    # A record is written after the finish it confirms, so an old file needs no reading.
    fresh = sorted((r for r in (_records(sample) if records is None else records)
                    if r[0].name.lower().endswith(_RECORDS) and r[2] / 1e9 >= now - RECENT_DAYS * _DAY),
                   key=lambda r: r[2], reverse=True)
    return any(is_recent(_finishes(*r), now) for r in fresh)


def saved_recently(sample, now=None) -> bool:
    """Whether Auto Save has saved a scan that its records confirm as finished in the last days.

    The run it belongs to may still measure other scans, or may have been cancelled.
    """
    from core import drr_auto_ledger
    from core.drr_quick_review import review_catalog
    try:
        entries = [x for x in drr_auto_ledger.read(sample).values() if x.get("complete")]
        root, catalog, _ = review_catalog(sample).snapshot if entries else (None, {}, {})
        for entry in entries:
            paths = [root / name for name in entry["files"]]
            captures = [catalog.get(path) for path in paths]
            if (all(c is not None and c.run and (c.proof is None or c.proof.evidence) for c in captures)
                    and [[i.st_size, i.st_mtime_ns] for i in (path.stat() for path in paths)] == entry.get("stamps")
                    and is_recent([max(2 * c.midpoint - c.start for c in captures)], now)):
                return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # Being written, locked or damaged: no evidence now.
    return False
