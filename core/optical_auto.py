"""Which completed PL and SHG measurements are saved unattended, and what was saved so far.

A PL file is taken only when its experiment record and its name both say PL, its
gate sweep is measured to the end, it was finished after the switch was turned
on, and no result newer than the measurement exists. DR/R never takes a file
whose name says PL, so no file gets both. One hidden file beside the results
remembers what was saved: a result that a person deleted does not come back.
An SHG angle sweep is taken when its record or its columns show one, and it
covers what a fit needs. Its images are saved also without a reliable angle.
Sweeps are never paired: a person chooses reference and sample.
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
    kind: str = kinds.PL
    written: float = 0.   # results made later than this hold the complete file
    scan: bool = False    # a two-dimensional scan, see core.megasweep.auto_export
    points: int | None = None   # that its record counted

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
    skipped: tuple = ()           # ((file, reason, kind), ...). The kind is empty if it concerns all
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
        raise ValueError(f"Cannot read {NAME}. Restore or remove it, then PL and SHG are saved again.") from exc


def _remember(item, paths):
    with _LOCK:
        files = read(item.root)
        files[item.name] = dict(kind=item.kind, size=item.size, mtime_ns=item.mtime_ns, finished=item.finished,
                                saved_utc=datetime.now(timezone.utc).isoformat(), outputs=[p.relative_to(item.root).as_posix() for p in paths])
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
    """Names of the files with a result of their own that was made after their measurement, by a person or unattended."""
    from core.pl_sources import discover_pl_processing_status
    from core.shg_history import scan_shg_history
    found, status = set(), {}
    if names := [item.name for item in items if item.kind == kinds.PL]:
        status.update(discover_pl_processing_status(root, names))
    if names := [item.name for item in items if item.kind == kinds.SHG]:
        # A comparison with another sweep does not replace the images of this one.
        status.update(scan_shg_history(root, names, roles=("single",)).processed_at)
    for item in items:
        try:
            created = datetime.fromisoformat(status[item.name].replace("Z", "+00:00"))
        except KeyError:
            continue
        except ValueError:
            found.add(item.name)  # A result without a time. It is not known to be older.
            continue
        if (created if created.tzinfo else created.replace(tzinfo=timezone.utc)).timestamp() >= item.written:
            found.add(item.name)
    return found


def _possible(path, named, since):
    """Whether a file can be of a kind that is switched on, by its name and folder alone."""
    if path.parent.name.casefold() == "motion_sweep" or "shg" in path.stem.casefold():
        return True  # There "ref" names the reference sample of a twist angle.
    return named != "REF" and (named != "PL" or kinds.PL in since)


def _pl_state(opened, item, record):
    """(whether it is complete, why, end of the measurement, time to look again) of one gate sweep."""
    from core.pl_completion import gate_sweep
    path = item.path
    state = gate_sweep(path, opened.items.get(path), opened.reasons.get(path, ""), record, opened.records, opened.logged)
    capture = state.capture or opened.items.get(path)
    return state.ready, state.text, 2 * capture.midpoint - capture.start if capture is not None and capture.run else None, None


def _shg_state(item, record, motion):
    from core.shg_completion import completion
    state = completion(item.path, record, motion)
    text = IN_PROGRESS if state.text.startswith("Still being measured") else state.text
    return state.ready, text, record.run.finished if record is not None else None, state.recheck


def survey(folder, *, since, postponed=None, listed=None) -> Survey:
    """The next file to save in this sample, oldest first, and why others are not.

    ``since`` maps each kind that is switched on to the time from which it is saved.
    ``postponed`` maps (root, name) of failed files to (stamp, time of the next attempt).
    """
    from core.load_cancellation import check_load_cancelled
    from core.measurement_review import list_folder, open_folder
    from core.pl_completion import ERRORS
    from core.pl_sources import classify_pl_source
    listed = listed or list_folder(folder)
    root, csvs, now = listed[0], listed[1], time()
    done = read(root)
    named = {p: classify_pl_source(p.name) for p, *_ in csvs}
    # A file is never written after its measurement ended earlier. Most checks end here without opening a file.
    candidates = [Item(root, p, size, mtime, mtime / 1e9) for p, size, mtime in csvs
                  if since and mtime / 1e9 >= min(since.values()) and _possible(p, named[p], since)]
    candidates = [x for x in candidates if not (e := done.get(x.name)) or (e["size"], e.get("mtime_ns")) != x.stamp]
    if not candidates:
        return Survey(root, listed)
    fresh = any(now - x.finished < SETTLE_SECONDS for x in candidates)
    opened = open_folder(folder, listed)
    skipped, ready, recheck = [(root.name, text, "") for text in opened.problems], [], opened.recheck
    if opened.growing:   # No problem of this sample. What was measured is judged when the log rests.
        skipped.append((root.name, IN_PROGRESS, ""))
        recheck = min(now + 30, recheck or now + 30)
    for item in candidates:
        check_load_cancelled()
        path = item.path
        try:
            record = kinds.record_of(path, opened.records, opened.runs.get(path, ""))
            kind = kinds.classify(path, record, [p for p, *_ in csvs if p.parent == path.parent])
            motion = kind.motion
            if kind.kind in (kinds.PL, kinds.SHG):
                what = kind.kind
            elif kind.problem and motion is not None and (motion.turning or motion.small):
                what = kinds.SHG
            elif kind.problem and named[path] == "PL" and motion is None:
                what = kinds.PL
            else:
                continue
            if what not in since:
                continue
            if what == kinds.PL:
                ready_now, text, finished, again = _pl_state(opened, item, record)
            else:
                ready_now, text, finished, again = _shg_state(item, record, motion)
            if again:
                recheck = min(again, recheck or again)
        except OSError:
            skipped.append((item.name, "It cannot be opened now, trying again.", ""))
            recheck = min(now + 60, recheck or now + 60)
            continue
        except ERRORS as exc:
            skipped.append((item.name, f"It cannot be read: {exc}", ""))
            continue
        # The record keeps its time when the file is copied.
        written = min(finished or item.finished, item.finished)
        item = Item(root, path, item.size, item.mtime_ns, finished or item.finished, kind.excitation_nm, what, written)
        if written < since[what] or _saved(done.get(item.name), item):
            continue
        why = kind.problem or (text if not ready_now else kinds.unattended_pl(path, kind, record) if what == kinds.PL else "")
        if why:
            skipped.append((item.name, why, what))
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


def _keep(lease, item, export):
    """Run ``export`` under the lock of this sample and remember its files. None if it is no longer needed.

    ``lease`` is used by one thread only.
    """
    if not lease.hold(item.root, create=True):
        raise Busy
    try:
        if _saved(read(item.root).get(item.name), item) or not item.scan and _newer_result(item.root, [item]):
            return None  # Another window or a person was faster.
        paths = export()
        _remember(item, paths.values())
        return paths
    finally:
        lease.release()


def save_scan(lease, item, export):
    """Save the slices and the map of one two-dimensional scan. ``export`` returns the paths of what was missing."""
    from core.megasweep.auto_export import missing
    return _keep(lease, item, lambda: {str(p): p for p in export()} if missing(item) else {})


def save_shg(lease, item, export):
    """Save the images of one angle sweep. ``export`` writes them into a new folder of their own."""
    return _keep(lease, item, export)


def save_pl(lease, item, cube, params, metadata, *, check=None):
    """Save the Linear and Log maps of one file under new names. None if it is no longer needed.

    ``params`` has the display of "linear" and "log". ``check`` raises if the
    measurement was changed after it was loaded.
    """
    from core.export import PL_STAGING, export_pl_beside

    def export():
        for left in (item.root / "Processed Data").glob(PL_STAGING + "*"):
            shutil.rmtree(left, ignore_errors=True)  # From a DPTK that ended while it was saving. Only the holder of the lock uses them.
        light = dict(measured_with=dict(excitation_nm=item.excitation_nm)) if item.excitation_nm else {}
        return export_pl_beside(
            str(item.root), item.path.name, processed_name=str(Path("Processed Data") / "PL"),
            check=check, cube_linear=cube, cube_log=cube,
            params_linear=params["linear"], params_log=params["log"], include_original_png=True,
            metadata_input_files=(("measurement", item.name),), metadata_extra={**metadata, **light, "saved_by": "Auto Save"})
    return _keep(lease, item, export)
