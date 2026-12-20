"""Read run-level acquisition metadata without opening raw measurements."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import stat


def inventory(root: Path) -> tuple:
    """Only metadata changes trigger a status check. No CSV or per-frame polling."""
    initial = root / "Initial Data"
    items = []
    for directory in (root, initial, initial / "REF", initial / "PL"):
        if not directory.is_dir() or directory.resolve() != directory:
            continue
        for path in directory.glob("*.experiment.metadata.json"):
            if path.name.startswith("."):
                continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and path.resolve() == path:
                items.append((path, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(sorted(items))


def _utc(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("Missing acquisition timezone.")
    return dt


def _run(record, device):
    nested = record.get("device")
    ids = [v.casefold() for v in (record.get("device_id"),
           nested.get("device_id") if isinstance(nested, dict) else None)
           if isinstance(v, str) and v]
    if device.casefold() not in ids:
        return None
    if len(set(ids)) != 1:
        raise ValueError("Conflicting device identifiers.")
    started = _utc(record["started_utc"])
    identity = (record["experiment_id"], record["run_id"])
    if not all(isinstance(key, str) and key.strip() for key in identity):
        raise ValueError("Missing acquisition identity.")
    state = record.get("status")
    result = record.get("result") or {}
    ended = record.get("completed_utc")
    public = None
    if result.get("status", state) == state:
        if state == "running" and not ended:
            public = "running"
        elif state == "completed" and ended and _utc(ended) >= started:
            public = "finished"
    return started, identity, public


def measurement_status(root: Path, device: str) -> str | None:
    """Select a unique latest run by acquisition start, never by file age or plot activity."""
    if not device:
        return None
    try:
        files = inventory(root)
        runs = {}
        for path, *_ in files:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
            run = _run(record, device)
            if run is None:
                continue
            started, identity, state = run
            if runs.setdefault(identity, (started, state)) != (started, state):
                return None
        if inventory(root) != files:
            raise OSError("Acquisition metadata changed during read. Retry.")
        if not runs:
            return None
        latest = max(start for start, _ in runs.values())
        candidates = [state for start, state in runs.values() if start == latest]
        # A second unresolved run could be concurrent or left over from a crash.
        if len(candidates) != 1 or any(s == "running" and t != latest for t, s in runs.values()):
            return None
        return candidates[0]
    except (RuntimeError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
        # Invalid records give no usable state. I/O errors propagate to the
        # watcher so a short-lived file lock never marks this scan complete.
        return None
