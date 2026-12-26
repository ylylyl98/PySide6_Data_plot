"""Which completed PL maps are saved unattended, and what was saved so far.

A file is taken only when its experiment record and its name both say PL, its
gate sweep is measured to the end, it was finished after the switch was turned
on, and no result newer than the measurement exists. DR/R never takes a file
whose name says PL, so no file gets both. One hidden file beside the results
remembers what was saved: a result that a person deleted does not come back.
Nothing here changes a measurement or an existing result.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
from threading import RLock
from time import time
from uuid import uuid4

from core import measurement_kind as kinds
from core.drr_auto_ledger import FolderLease
from core.drr_run_records import IN_PROGRESS

NAME = ".pl_shg_auto.json"
VERSION = 1
SETTLE_SECONDS = 5
WAITING = frozenset((IN_PROGRESS, kinds.WAITS_FOR_RUN))   # reasons that end by themselves
_LOCK = RLock()


class Lease(FolderLease):
    """One DPTK window at a time saves PL and SHG here. DR/R has its own lock."""
    NAME = ".pl_shg_auto.lock"

    def _file(self, folder):
        # Not in Processed Data/DRR: that folder tells DR/R that a sample was measured in reflection.
        return Path(folder) / "Processed Data" / self.NAME


class Busy(Exception):
    """Another DPTK window is saving this folder."""


@dataclass(frozen=True)
class Item:
    root: Path
    path: Path
    size: int
    mtime_ns: int
    finished: float
    excitation_nm: float | None = None

    @property
    def name(self):
        return self.path.relative_to(self.root).as_posix()

    @property
    def stamp(self):
        return self.size, self.mtime_ns


@dataclass(frozen=True)
class Survey:
    root: Path
    token: object = None          # compare with list_folder(). None: look again at the next check
    item: Item | None = None
    skipped: tuple = ()           # ((file, reason), ...)
    recheck: float | None = None  # look again at this time even if no file changed


def _ledger(root):
    return Path(root) / "Processed Data" / NAME


def read(root) -> dict:
    """What was saved unattended: relative CSV name -> entry. ValueError for a damaged file, which stays as it is."""
    try:
        data = json.loads(_ledger(root).read_text(encoding="utf-8"))
        files = data["files"]
        if data["version"] != VERSION or not all(isinstance(e, dict) and "size" in e and "finished" in e for e in files.values()):
            raise ValueError
        return files
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Cannot read {NAME}. Restore or remove it, then PL is saved again.") from exc


def _remember(item, kind, paths):
    with _LOCK:
        files = read(item.root)
        files[item.name] = dict(kind=kind, size=item.size, mtime_ns=item.mtime_ns, finished=item.finished,
                                saved_utc=datetime.now(timezone.utc).isoformat(), outputs=[p.name for p in paths])
        path = _ledger(item.root)
        temporary = path.with_name(f"{NAME}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(dict(version=VERSION, files=files), indent=1), encoding="utf-8")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _saved(entry, item):
    """Whether this measurement was saved before. A copy of the file only gets another time."""
    return entry is not None and entry["size"] == item.size and (
        entry.get("mtime_ns") == item.mtime_ns or abs(entry["finished"] - item.finished) < 2.)


def _newer_result(root, items):
    """Names of the files with a PL result that was made after their measurement, by a person or unattended."""
    from core.pl_sources import discover_pl_processing_status
    found = set()
    status = discover_pl_processing_status(root, [item.name for item in items])
    for item in items:
        try:
            created = datetime.fromisoformat(status[item.name].replace("Z", "+00:00"))
        except KeyError:
            continue
        except ValueError:
            found.add(item.name)  # A result without a time. It is not known to be older.
            continue
        if (created if created.tzinfo else created.replace(tzinfo=timezone.utc)).timestamp() >= item.finished:
            found.add(item.name)
    return found


def survey(folder, *, since, postponed=None, listed=None) -> Survey:
    """The next file to save in this sample, oldest first, and why others are not.

    ``postponed`` maps (root, name) of failed files to (stamp, time of the next attempt).
    """
    from core.load_cancellation import check_load_cancelled
    from core.measurement_review import list_folder, open_folder
    from core.pl_completion import ERRORS, gate_sweep
    from core.pl_sources import classify_pl_source
    listed = listed or list_folder(folder)
    root, csvs, now = listed[0], listed[1], time()
    done = read(root)
    named = {p: classify_pl_source(p.name) for p, *_ in csvs}
    # A file is never written after its measurement ended earlier. Most checks end here without opening a file.
    candidates = [Item(root, p, size, mtime, mtime / 1e9) for p, size, mtime in csvs
                  if mtime / 1e9 >= since and named[p] != "REF"]
    candidates = [x for x in candidates if not (e := done.get(x.name)) or (e["size"], e.get("mtime_ns")) != x.stamp]
    if not candidates:
        return Survey(root, listed)
    fresh = any(now - x.finished < SETTLE_SECONDS for x in candidates)
    opened = open_folder(folder, listed)
    skipped, ready, recheck = [(root.name, text) for text in opened.problems], [], opened.recheck
    for item in candidates:
        check_load_cancelled()
        path = item.path
        try:
            record = kinds.record_of(path, opened.records, opened.runs.get(path, ""))
            kind = kinds.classify(path, record, [p for p, *_ in csvs if p.parent == path.parent])
            if kind.kind != kinds.PL and not (kind.problem and named[path] == "PL"):
                continue
            state = gate_sweep(path, opened.items.get(path), opened.reasons.get(path, ""), record, opened.records, opened.logged)
        except OSError:
            skipped.append((item.name, "It cannot be opened now, trying again."))
            recheck = min(now + 60, recheck or now + 60)
            continue
        except ERRORS as exc:
            skipped.append((item.name, f"It cannot be read: {exc}"))
            continue
        capture = state.capture or opened.items.get(path)
        # The record keeps its time when the file is copied.
        finished = 2 * capture.midpoint - capture.start if capture is not None and capture.run else item.finished
        before = min(finished, item.finished) < since
        item = Item(root, path, item.size, item.mtime_ns, finished, kind.excitation_nm)
        if before or _saved(done.get(item.name), item):
            continue
        why = kind.problem or (state.text if not state.ready else kinds.unattended_pl(path, kind, record))
        if why:
            skipped.append((item.name, why))
        elif now - item.mtime_ns / 1e9 >= SETTLE_SECONDS:
            ready.append(item)
    newer = _newer_result(root, ready) if ready else ()
    for item in sorted(ready, key=lambda x: x.finished):
        stamp, due = (postponed or {}).get((str(root), item.name), (None, 0.))
        if item.name in newer:
            continue
        if stamp == item.stamp and due > now:
            recheck = min(due, recheck or due)
            continue
        return Survey(root, None, item, tuple(skipped))
    return Survey(root, None if fresh else listed, None, tuple(skipped), recheck)


def save_pl(lease, item, cube, params, metadata, *, check=None):
    """Save the Linear and Log maps of one file under new names. None if it is no longer needed.

    ``lease`` is used by one thread only. ``params`` has the display of "linear" and "log".
    ``check`` raises if the measurement was changed after it was loaded.
    """
    from core.export import PL_STAGING, export_pl_beside
    if not lease.hold(item.root, create=True):
        raise Busy
    try:
        if _saved(read(item.root).get(item.name), item) or _newer_result(item.root, [item]):
            return None  # Another window or a person was faster.
        for left in (item.root / "Processed Data").glob(PL_STAGING + "*"):
            shutil.rmtree(left, ignore_errors=True)  # From a DPTK that ended while it was saving. Only the holder of the lock uses them.
        light = dict(measured_with=dict(excitation_nm=item.excitation_nm)) if item.excitation_nm else {}
        paths = export_pl_beside(
            str(item.root), item.path.name, processed_name=str(Path("Processed Data") / "PL"),
            check=check, cube_linear=cube, cube_log=cube,
            params_linear=params["linear"], params_log=params["log"], include_original_png=True,
            metadata_input_files=(("measurement", item.name),), metadata_extra={**metadata, **light, "saved_by": "Auto Save"})
        _remember(item, "PL", paths.values())
        return paths
    finally:
        lease.release()
