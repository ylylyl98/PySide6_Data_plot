"""Save every measured background for each completed DRR group, unattended.

Existing results are never moved, renamed or rewritten: every automatic file gets
a new name, and a better background only changes the recorded default.

Workers read, compare and export. The GUI thread only resolves display ranges,
on a detached display state that cannot change the user's current view.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache, partial
from itertools import islice
import json
import logging
import os
from pathlib import Path
from time import time

from PySide6.QtCore import QTimer, Qt

from core.drr_auto_ledger import FolderLease
from core.measurement_activity import measured_recently
from core.sample_folder import sample_root

_QUIET_SECONDS = 60      # Leave the disk to a running measurement: older groups wait for this pause.
_MEASURING_SECONDS = 600  # A started file without any activity for this long is no longer measured.
_RETRY_AFTER = 60, 300, 1800  # Seconds until a failed group is tried again. The last one repeats.
UNREAD = "The plan of this run cannot be read. Its maps are saved when the whole run has ended."
UNPLANNED = "This run has no recorded plan of points. Its maps are saved when the whole run has ended."
_BUSY = "Another DPTK window is saving this folder. Waiting for it."


@dataclass(frozen=True)
class Survey:
    token: tuple
    files: tuple[str, ...] = ()
    snapshot: object = None
    backlog: int = 0
    progress: str = ""  # what is measured now and how much of its run is saved
    fresh: bool = False
    anchor: str = ""  # set for an average: the group whose reference is used
    restored: str = ""  # surveyed under the stricter rules for a restored folder
    notice: str = ""  # why nothing in this folder can be processed
    old: bool = False  # ``files`` were finished before Auto Save was turned on
    recent: bool = False  # measured recently enough to save older groups unasked
    paused: bool = False  # older groups wait for a running measurement
    recheck: float | None = None  # look again at this time even if no file changed
    skipped: tuple = ()  # ((file, reason), ...) left out of processing, newest first
    others: int = 0  # measurements that are not reflection
    busy: bool = False  # another DPTK window is saving this folder
    unread: tuple = ()  # ((file, reason), ...) of a running experiment whose plan cannot be used
    signature: tuple = ()  # everything ``files`` were accepted from, to notice a repair


@dataclass(frozen=True)
class Prepared:
    folder: str
    files: tuple[str, ...]
    results: tuple       # ((kind, recommendation, products), ...), default first
    manual: bool
    seen: tuple[str, ...]
    errors: tuple[str, ...]
    stamps: tuple = ()   # measurement size and time when loading began
    kept: tuple = ()     # ((kind, recommendation), ...) already saved from this reference
    matches: tuple = ()  # distant batches of the same measurement with an equal D2E map
    replacing: bool = False  # only references changed since the last automatic save
    average: bool = False    # agreeing batches of one measurement
    batches: tuple = ()      # ledger keys of the averaged batches
    own: tuple = ()          # ((kind, metadata names), ...) saved by a person, never written here
    frame: tuple = ()        # detector and (kind, time) of the frame last saved by hand for it
    presets: tuple = ()      # region boundaries a person confirmed for this series
    failed: tuple = ()       # kinds that could not be calculated
    evidence: tuple = ()     # (path, size, mtime_ns) of the records that confirm all files used
    known: tuple = ()        # what was saved for these files when preparation began, see _saved_state
    renewed: bool = False    # the saved results belong to an earlier measurement of the same name
    unused: tuple = ()       # ((reference, reason), ...) that fit the group almost, but cannot be used
    resumed: bool = False    # ``kept`` was saved beside a default whose own export failed


class DetachedSettings:
    """Read the user's display preferences without ever saving over them."""
    def __init__(self, settings):
        self._settings = settings

    def value(self, *args, **kwargs):
        return self._settings.value(*args, **kwargs)

    def setValue(self, *_):
        pass

    def remove(self, *_):
        pass

    def sync(self):
        pass


def _identity(folder, files):
    from core.drr_sources import resolve_source_path
    return frozenset(str(resolve_source_path(folder, name)).casefold() for name in files)


def _stamps(folder, files):
    infos = [(Path(folder) / name).stat() for name in files]
    return [[i.st_size, i.st_mtime_ns] for i in infos]


def _reference_stamp(folder, source):
    """Name, size and time: a repeated reference can reuse its filename."""
    info = (Path(folder) / source).stat()
    return f"{source}|{info.st_size}|{info.st_mtime_ns}"


def _plan(folder, files, default, item):
    """What the maps of one save share: the measurement and the default that set their D2E kernel."""
    stamp = _reference_stamp(folder, item.source) if item.source else ""
    return json.dumps([default, stamp, _stamps(folder, files)])


def _planned(entry):
    """The default a save intended. Another one stands in while the export of that one has failed."""
    row = entry["results"].get(entry["default"], {})
    return entry["default"] if entry.get("complete") or not row.get("plan") else json.loads(row["plan"])[0]


def _references(root, catalog):
    from core.drr_quick_review import _kind
    return tuple(sorted(_reference_stamp(root, p.relative_to(root).as_posix())
                        for p in catalog if _kind(p) in ("bn", "p", "n")))


def _unseen(references, entry):
    # Earlier records hold plain names.
    seen = set(entry.get("seen", ()))
    return {r for r in references if r not in seen and r.split("|", 1)[0] not in seen}


def _change(entry, candidates, new):
    """(whether a saved group is saved again, {kind: newer reference it is only told about}).

    ``candidates`` are ordered, ``new`` are the sources not looked at before.
    A saved background gives way only to one of its own run within an hour, and
    only if it is not such a one itself.
    """
    first, saved = {}, {x.source: x for x in candidates}
    for item in candidates:
        first.setdefault(item.kind, item)
    change, newer = False, {}
    for kind, item in first.items():
        row = entry["results"].get(kind)
        if row is None:
            change = True
        elif item.source in new and item.source != row.get("source"):
            old = saved.get(row.get("source"))
            if old is not None and not old.near and item.near:
                change = True
            else:
                newer[kind] = item.source
    return change, newer


def _held(entry, items, new):
    """The references to compare: a saved one keeps its place unless ``_change`` replaces it."""
    wanted = entry.get("wanted") or {}
    keep = {kind: wanted.get(kind, entry["results"][kind].get("source")) for kind in entry["results"]}
    first = {}
    for item in items:
        first.setdefault(item.kind, item)
    old = {x.source: x for x in items}
    for kind, item in first.items():
        if kind in keep and kind not in wanted and item.source in new and item.near and (
                saved := old.get(keep[kind])) is not None and not saved.near:
            del keep[kind]
    found = {x.source for x in items}
    return tuple(x for x in items if keep.get(x.kind) not in found or x.source == keep[x.kind])


def _subfolders(folder, limit=200):
    try:
        with os.scandir(folder) as entries:
            return [e for e in islice(entries, 2000) if e.is_dir(follow_symlinks=False)][:limit]
    except OSError:
        return []


def _holds_samples(folder, *, empty):
    """Whether measurements belong to folders below this one, not to the folder itself."""
    from core.load_cancellation import check_load_cancelled
    if Path(folder).name.casefold() == "ref":
        return False
    for child in _subfolders(folder):
        check_load_cancelled()
        name = child.name.casefold()
        if name == "ref":
            return True
        if name in ("processed data", "initial data"):
            continue
        if any(e.name.casefold() in ("ref", "initial data") for e in _subfolders(child.path)):
            return True
        if empty:
            try:
                with os.scandir(child.path) as entries:
                    if any(e.name.lower().endswith(".csv") for e in islice(entries, 2000)):
                        return True
            except OSError:
                pass
    return False


def _last_reflection(sample):
    """When a reflection file was last started in a sample folder. Lists nothing."""
    newest = 0.
    for name in ("Initial Data/REF", "REF"):
        try:
            newest = max(newest, (Path(sample) / name).stat().st_mtime)
        except OSError:
            pass
    return newest


def temporary_choice(kind):
    """One frame of the measurement itself as its background."""
    from core.drr_auto_ledger import FRAMES
    from core.drr_quick_review import Recommendation
    return Recommendation("", kind, FRAMES[kind] + " · temporary, no external reference",
                          (f"The {'first' if kind == 'self-first' else 'last'} frame may contain sample signal.",), True)


def _frame_kind(record):
    """Which single frame a saved result used as its background, or nothing."""
    if record.baseline_files or record.assignment_metadata_present and not record.assignment_metadata_valid:
        return ""
    modes = {a.baseline_mode for a in record.member_assignments} or {record.baseline_selection}
    return {"Self (first frame)": "self-first", "Self (last frame)": "self"}.get(modes.pop(), "") if len(modes) == 1 else ""


@lru_cache(maxsize=4096)
def _source_times(path, _saved):
    """When each measurement had last been written, as recorded by one saved result."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    sources = data.get("sources", data.get("inputs")) if isinstance(data, dict) else None
    return tuple(datetime.fromisoformat(x["modified_utc"]).timestamp() for x in sources or ()
                 if isinstance(x, dict) and x.get("role") == "measurement" and x.get("modified_utc"))


def _earlier(record, starts):
    """Whether a result was saved from an earlier measurement that used the same filename.

    ``starts`` are the logged starts of the present files. Without them, or if
    anything is unclear, the result counts for the present measurement.
    """
    if not starts or None in starts:
        return False
    if record.saved_time < min(starts):
        return True
    try:
        times = _source_times(record.metadata_path, record.saved_time)
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return bool(times) and max(times) < min(starts)


def _present_records(folder, catalog, records):
    """Saved results without those of earlier measurements of the same name."""
    from core.drr_sources import resolve_source_path
    starts = {}  # logged start of each measurement, looked up once
    for name in {n for r in records for n in r.measurement_files}:
        capture = catalog.get(resolve_source_path(folder, name))
        starts[name] = capture.start if capture is not None and capture.run else None
    return [r for r in records if not _earlier(r, [starts[n] for n in r.measurement_files])]


def _finished(paths, catalog):
    """When the last of these files was complete. Copying or touching it changes nothing."""
    return max(min(p.stat().st_mtime, 2 * c.midpoint - c.start) if (c := catalog.get(p)) is not None and c.run
               else p.stat().st_mtime for p in paths)


def _signature(folder, files, snapshot, references):
    from core.drr_quick_review import evidence
    return tuple(map(tuple, _stamps(folder, files))), evidence(snapshot, files), references


def _saved_state(folder, files, records, automatic, entry):
    """What a person may change while a group is being prepared."""
    identity = _identity(folder, files)
    return (tuple(sorted(Path(r.metadata_path).name for r in records if Path(r.metadata_path).name not in automatic
                         and _identity(folder, r.measurement_files) == identity)),
            (entry.get("default"), bool(entry.get("manual")),
             tuple(sorted((k, *r["metadata"]) for k, r in entry["results"].items()))) if entry and entry["results"] else ())


def _own_frames(folder, files, records, automatic, catalog):
    """Frames a person saved for exactly these files, or None if anything else was saved too.

    ``records`` hold results of the present measurement only.
    """
    identity, frames = _identity(folder, files), {}
    measured = _finished([Path(folder).resolve() / name for name in files], catalog)
    for record in records:
        name = Path(record.metadata_path).name
        if name in automatic or _identity(folder, record.measurement_files) != identity:
            continue
        kind = _frame_kind(record)
        # Saved before the measurement was complete.
        if not kind or record.saved_time < measured:
            return None
        frames.setdefault(kind, []).append(name)
    return frames


def _detector(folder, files):
    """The detector named inside these files. Filenames and wavelengths prove nothing."""
    from core.drr_run_records import read_head
    names = set()
    for name in files:
        path = Path(folder) / name
        try:
            info = path.stat()
        except OSError:
            return ""
        try:
            head = read_head(path, info.st_size, info.st_mtime_ns)
        except OSError:
            return ""
        names.add(head.detector if head else "")
    return names.pop() if len(names) == 1 else ""


def frame_choice(folder, files, remembered):
    """The detector of these files and (kind, time) of the frame a person last saved for it.

    ``remembered`` holds the choices from other folders. Last is used without any.
    """
    from core import drr_auto_ledger as ledger
    from core.drr_sources import _read_all_drr_metadata
    detector = _detector(folder, files)
    best = tuple(remembered.get(detector, ("self", 0.)))
    if not detector:
        return "", ("self", 0.)
    automatic = ledger.automatic(folder)
    _, records = _read_all_drr_metadata(Path(folder), require_drr_operation=True)
    recent = [r for r in records if r.saved_time > best[1] and Path(r.metadata_path).name not in automatic
              and _frame_kind(r)]
    for record in sorted(recent, key=lambda r: r.saved_time, reverse=True)[:200]:
        if _detector(folder, record.measurement_files) == detector:
            return detector, (_frame_kind(record), record.saved_time)
    return detector, best


_UNREFERENCED = {}


def _unreferenced(folder, files, references, snapshot):
    """Whether no measured background can be used for these files."""
    from core.drr_quick_review import recommend_backgrounds
    key = str(folder), files, str(_stamps(folder, files)), references
    if key not in _UNREFERENCED:
        if len(_UNREFERENCED) > 4096:
            _UNREFERENCED.clear()
        try:
            _UNREFERENCED[key] = not recommend_backgrounds(folder, files, snapshot=snapshot, strict=True)
        except ValueError:
            return False
    return _UNREFERENCED[key]


def _last_activity(path, capture):
    try:
        # Directory listings can lag behind a file that is still open on Windows.
        return max(capture.start, path.stat().st_mtime)
    except OSError:
        return capture.start


def _progress(root, snapshot, entries, saved, now):
    """The scan being measured, and how many of its run already have saved maps. Empty without one."""
    from core.drr_quick_review import _kind
    from core.drr_run_plan import NO_SCHEDULE
    _, catalog, active = snapshot
    path = max((p for p, c in active.items() if _last_activity(p, c) > now - _MEASURING_SECONDS),
               key=lambda p: active[p].start, default=None)
    if path is None:
        return ""
    current = active[path]
    if current.note:
        return UNPLANNED if current.note == NO_SCHEDULE else UNREAD
    if not current.label:
        return f"Measuring {path.stem}"
    done = {_identity(root, e["files"]) for e in entries.values() if e.get("complete")} | set(saved)
    # Two detectors measure one scan. Backgrounds have no maps of their own.
    scans = {}
    for path, capture in catalog.items():
        if capture.run == current.run and not _kind(path):
            scans.setdefault(capture.proof.run if capture.proof else path, []).append(path)
    finished = {p for group in done for p in group}
    count = sum(all(str(p).casefold() in finished for p in paths) for paths in scans.values())
    total = sum(not _kind(Path(label)) for label in current.planned)
    return f"Saved {count} of {total} scans · Measuring {current.label}"


def survey(folder, *, since, backlog, skipped, restored="", catch_up=False, inventory=None):
    """Find one group to process. Newest completed work comes first.

    ``restored`` marks a folder reopened at startup: "drr" if DR/R used it last,
    "any" if another workflow may have. Then only measurements that are clearly
    reflection are processed. A parent folder is refused in both cases.
    ``backlog`` processes every older group now, ``catch_up`` only those of a
    sample in recent use, and only while nothing is being measured.
    ``skipped`` holds (signature, time of the next attempt) of failed groups.
    ``inventory`` is a listing that was made just now.
    """
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import (_complete, _groups, certain, recommend_backgrounds,
                                       review_catalog, review_inventory, unused_references)
    from core.drr_batches import average_sets
    from core.drr_sources import _read_all_drr_metadata, split_by_time
    from core.load_cancellation import check_load_cancelled
    from core.pl_sources import classify_pl_source
    if not Path(folder).is_dir():
        raise FileNotFoundError(f"{folder} is not available. Checking again.")
    inventory = review_inventory(folder) if inventory is None else inventory
    if (restored or not inventory[0]) and _holds_samples(folder, empty=not inventory[0]):
        return Survey(inventory, restored=restored,
                      notice="This is a parent folder. Choose the sample's folder in DR/R.")
    fresh = any(time() - stamp / 1e9 < 5 for _, _, stamp in inventory[0])
    review = review_catalog(folder, inventory)
    snapshot = root, catalog, active = review.snapshot
    entries = ledger.read(folder)
    _, records = _read_all_drr_metadata(Path(folder), require_drr_operation=True)
    records = _present_records(folder, catalog, records)
    saved = {}
    for record in records:
        saved.setdefault(_identity(folder, record.measurement_files), []).append(record)
    times = {str(p).casefold(): stamp / 1e9 for p, _, stamp in inventory[0]}

    def one_batch(group):
        # An average over distant batches does not stand in for each of them.
        return len(split_by_time([times[x] for x in group if x in times], lambda t: t)) < 2
    averages = [group for group in saved if len(group) > 1 and one_batch(group)]
    automatic = ledger.automatic(folder)
    now, recheck = time(), review.recheck
    recent = measured_recently(folder, now, records=inventory[1])
    measuring = (any(now - stamp < _QUIET_SECONDS for stamp in times.values())
                 or any(_last_activity(p, c) > now - _MEASURING_SECONDS for p, c in active.items()))
    writing = (any(now - stamp < _QUIET_SECONDS for stamp in times.values())
               or any(_last_activity(p, c) > now - _QUIET_SECONDS for p, c in active.items()))
    references = _references(root, catalog)
    reflection = restored != "any" or root.name.casefold() == "ref" or (root / "Processed Data" / "DRR").is_dir()

    def eligible(path):
        kind = classify_pl_source(path.name)
        return kind == "REF" or kind != "PL" and (reflection or path.parent.name.casefold() == "ref")

    def postponed(key, files):
        """Whether these files failed and nothing they depend on has changed since."""
        nonlocal recheck
        signature, due = skipped.get(key, (None, 0.))
        if due <= now or signature != _signature(folder, files, snapshot, references):
            return False
        recheck = min(due, recheck or due)
        return True
    present = {Path(r.metadata_path).name: r.saved_time for r in records}

    def touched(files, paths, entry):
        """Whether a finished measurement only got another file time, for example by copying."""
        sizes = [size for size, _ in entry.get("stamps", ())]
        names = [n for r in entry["results"].values() for n in r["metadata"]]
        return (sizes == [size for size, _ in _stamps(folder, files)]
                and all(catalog[p].proof is not None and catalog[p].proof.evidence for p in paths)
                and all(present.get(n, 0.) >= _finished(paths, catalog) for n in names))
    ready, earlier, extend, excluded = [], [], [], 0
    active_runs = set()
    for paths in reversed(_groups(catalog)):
        check_load_cancelled()
        if not eligible(paths[0]):
            excluded += 1
            continue
        if not _complete(paths, catalog):
            continue
        finished = max(2 * catalog[p].midpoint - catalog[p].start for p in paths)
        run = catalog[paths[0]].run
        # A log path is the review catalog's fallback when run_id is absent.
        # It cannot prove that two acquisitions belong to the same run.
        if finished >= since and run and isinstance(run[1], str) and run[1].strip():
            # A later group may already be saved when a new survey starts.
            active_runs.add(run)
        files = tuple(p.relative_to(root).as_posix() for p in paths)
        key = ledger.group_id(files)
        if postponed(key, files):
            continue
        entry = entries.get(key)
        if entry is not None:
            finished_before = entry.get("complete") and (not entry.get("saving") or entry.get("manual"))
            if finished_before and entry.get("stamps") != _stamps(folder, files) and touched(files, paths, entry):
                entry = ledger.update(folder, key, lambda e: {**e, "stamps": _stamps(folder, files)})
            # A repeated acquisition can reuse the same filename.
            if not finished_before or entry.get("stamps") != _stamps(folder, files):
                ready.append(files)
            elif entry.get("wanted"):
                ready.append(files)
            elif not entry.get("manual") or ledger.temporary(entry.get("default")):
                if not entry.get("frames") and all(map(ledger.temporary, entry["results"])):
                    # Saved before both frames were: one of them is missing.
                    ready.append(files) if finished >= since else earlier.append((None, files))
                elif _unseen(references, entry):
                    extend.append((key, files, entry))
            continue
        # Runs of repeats are often saved together as one larger average.
        identity = _identity(folder, files)
        if any(identity <= group for group in averages):
            continue
        if identity in saved:
            # A person compared one frame only. Add the other one, unless a
            # reference was measured: then the choice was made knowing it.
            own = _own_frames(folder, files, saved[identity], automatic, catalog) if len(files) == 1 else None
            if not own or len(own) > 1:
                continue
            try:
                if not _unreferenced(folder, files, references, snapshot):
                    continue
            except OSError:
                recheck = min(now + 60, recheck or now + 60)
                continue
        if finished >= since:
            ready.append(files)
        else:
            earlier.append((run, files))

    # Prefer new work. Recover earlier unsaved groups only in a verified run
    # spanning activation. Other history still requires Process unsaved.
    old = []
    for run, files in earlier:
        (ready if run in active_runs else old).append(files)

    notice = ""
    if not inventory[0]:
        notice = "No measurements in this folder yet."
    elif excluded and not (ready or old or entries):
        notice = "No reflection (REF) measurements in this folder."
        notice += " Open DR/R to process it anyway." if restored == "any" else ""

    skipped_files = [(name, reason) for name, reason in review.skipped if eligible(root / name)]
    paused = bool(old) and catch_up and recent and measuring and not backlog
    if paused:
        recheck = min(now + _QUIET_SECONDS, recheck or now + _QUIET_SECONDS)

    def result(files=(), **flags):
        # Say once per background why the groups saved so far do without it.
        without = {}
        for entry in entries.values():
            if all(root / name in catalog for name in entry["files"]):
                for source, reason in entry.get("unused", ()):
                    if root / source in catalog:
                        without.setdefault((source, reason), []).append(Path(entry["files"][0]).name)
        named = [*skipped_files, *((source, f"Not used as a background for {groups[0]}"
                                    + (f" and {len(groups) - 1} more" if len(groups) > 1 else "") + f": {reason}.")
                                   for (source, reason), groups in without.items())]
        return Survey(inventory, files, snapshot, len(old), _progress(root, snapshot, entries, saved, now), fresh, restored=restored, notice=notice,
                      unread=tuple((p.name, c.note) for p, c in active.items() if c.note),
                      recent=recent, paused=paused, recheck=recheck, skipped=tuple(named), others=excluded,
                      signature=_signature(folder, files, snapshot, references) if files else (), **flags)
    if ready:
        return result(ready[0])  # The first maps never wait, also not for a reference.
    for key, files, entry in extend:
        check_load_cancelled()
        try:
            candidates = recommend_backgrounds(folder, files, snapshot=snapshot, strict=True)
        except OSError:
            recheck = min(now + 60, recheck or now + 60)  # A reference is in use. It was not compared yet.
            continue
        except ValueError:
            continue
        change, newer = _change(entry, candidates, {r.split("|", 1)[0] for r in _unseen(references, entry)})
        newer = {**entry.get("newer", {}), **newer}
        if change:
            if writing:
                recheck = min(now + _QUIET_SECONDS, recheck or now + _QUIET_SECONDS)
                continue  # Once for everything that is measured now.
            ledger.update(folder, key, lambda e: {**e, "newer": newer} if e else None)
            return result(files)
        # Nothing is replaced here. Remember that these were checked.
        unused = [list(x) for x in unused_references(folder, files, {x.kind for x in candidates}, snapshot)]
        ledger.update(folder, key, lambda e: {**e, "seen": list(references), "unused": unused, "newer": newer} if e else None)
        entries[key] = {**entry, "unused": unused}
    if old and (backlog or catch_up and recent and not measuring):
        return result(old[0], old=True)
    entries = ledger.read(folder)
    for anchor, files in average_sets(entries):
        paths = tuple(root / name for name in files)
        key, identity = ledger.group_id(files), _identity(folder, files)
        if any(p not in catalog for p in paths) or postponed(key, files) or not certain(paths, catalog):
            continue
        entry = entries.get(key)
        wanted = [f"{kind}|{source}" for kind, source in _average_references(entries[anchor])]
        if entry is not None and entry.get("complete") and not entry.get("saving") and entry.get("stamps") == _stamps(folder, files) and (
                entry.get("manual") or entry.get("seen") == wanted):
            continue
        if entry is None and any(identity <= group for group in saved):
            continue  # The user already saved an average of these files.
        return replace(result(files), anchor=anchor)
    return result()


def _leased_survey(lease, folder, *, inventory=None, **options):
    """Survey under the folder's lock, and keep it while a group is being saved."""
    held = lease.hold(folder)
    try:
        found = survey(folder, inventory=inventory, **options) if held is not False else None
        if held is None and found.files:
            # Another window may have started on the same new folder. Look again.
            held = lease.hold(folder, create=True)
            found = survey(folder, **options) if held else None
    except BaseException:
        lease.release()
        raise
    if found is None or not found.files:
        lease.release()
    return found if found is not None else Survey((), busy=True)


def _average_references(entry):
    """The anchor's measured references, default first, as ((kind, source), ...)."""
    kinds = sorted(("n", "p", "bn"), key=lambda k: k != entry["default"])
    return tuple((k, entry["results"][k].get("source", "")) for k in kinds if k in entry["results"])


def _load_all(request, items):
    """Load one product per reference. The first one sets the D2E kernel for all."""
    from core.drr_reference_score import _fixed
    from ui_qt.quick.drr_review import _preview_product
    results, errors, failed = [], [], []
    for kind, item in items:
        if kind.startswith("self") and any(not k.startswith("self") for k, *_ in results):
            continue
        try:
            product = _preview_product(request, item, True, None, verify=False)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{kind.upper()}: {exc}")
            failed.append(kind)
            continue
        if results and results[0][2].d2e is not None and product.d2e is not None:
            reason = "Same D2E settings as this group's default background."
            product = replace(product, d2e=replace(product.d2e, reason=reason))
        elif product.d2e is not None:
            # Every later background uses this kernel, so maps stay comparable.
            kernel = _fixed(product.d2e)
            request = replace(request, d2e_mode=kernel.mode, gaussian_sigma_mev=kernel.sigma_mev,
                              window=kernel.window, polyorder=kernel.polyorder)
        results.append((kind, item, product))
    if not results:
        raise ValueError("No background could be calculated. " + " ".join(errors))
    return results, errors, tuple(failed)


def _saved_for(folder, files, catalog):
    """(records of the present measurement, automatic names, ledger entry, _saved_state)."""
    from core import drr_auto_ledger as ledger
    from core.drr_sources import _read_all_drr_metadata
    _, records = _read_all_drr_metadata(Path(folder), require_drr_operation=True)
    automatic, entry = ledger.automatic(folder), ledger.read(folder).get(ledger.group_id(files))
    return _present_records(folder, catalog, records), automatic, entry, _saved_state(folder, files, records, automatic, entry)


def prepare_average(folder, request, files, anchor, snapshot):
    """Average agreeing batches with every reference saved for the anchor group."""
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import Recommendation
    *_, known = _saved_for(folder, files, snapshot[1])
    entry = ledger.read(folder)[anchor]
    references, items = _average_references(entry), []
    for kind, source in references:
        row = entry["results"][kind]
        items.append((kind, Recommendation(source, kind, row.get("summary", ""), tuple(row.get("warnings", ())),
            row.get("quality", "ok") != "ok", gap_minutes=row.get("gap_minutes"), residual=row.get("residual"),
            reason=f"Average of {len(files)} files whose D2E maps agree.")))
    request = replace(request, files=tuple(str(Path(folder) / name) for name in files), backgrounds=(),
                      background_mode="self-last", background_frame="last", background_recipe=None,
                      raw_derivative=None, second_derivative=2)
    stamps = _stamps(folder, files)
    results, errors, failed = _load_all(request, items)
    # Only an export failed before: keep what that save finished.
    old, plan = ledger.read(folder).get(ledger.group_id(files), {}), _plan(folder, files, *results[0][:2])
    kept = () if old.get("complete") else tuple((k, item) for k, item in items if k != results[0][0]
                                               and old.get("results", {}).get(k, {}).get("plan") == plan)
    failed = tuple(k for k in failed if k not in dict(kept))
    from core.drr_quick_review import evidence
    from core.drr_region_presets import presets
    return Prepared(folder, files, tuple(results), False, tuple(f"{k}|{s}" for k, s in references),
                    tuple(errors), stamps, kept, replacing=True, average=True, resumed=bool(kept), presets=presets(folder, files),
                    batches=(anchor, *(ledger.group_id(m["files"]) for m in entry["matches"])), failed=failed,
                    evidence=evidence(snapshot, (*files, *(s for _, s in references if s))), known=known)


def prepare(folder, request, files, snapshot, *, preferred="", forced=None, remembered=None):
    """Compare references by D2E, then load one complete result per background.

    A group that is already saved is compared in memory first. Results whose
    reference is still the choice are kept and not written again.
    """
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import evidence, recommend_backgrounds, unused_references
    from core.drr_reference_score import KINDS, D2eChoice, _fixed, rank_references
    request = replace(request, files=tuple(str(Path(folder) / name) for name in files), backgrounds=(),
                      background_mode="self-last", background_frame="last", background_recipe=None,
                      raw_derivative=None, second_derivative=2)
    stamps = _stamps(folder, files)
    root, catalog, _ = snapshot
    records, automatic, entry, known = _saved_for(folder, files, catalog)
    items = recommend_backgrounds(folder, files, snapshot=snapshot, strict=True)
    if forced is None and entry and entry.get("complete") and entry.get("stamps") == stamps and (
            entry.get("wanted") or not entry.get("manual") or ledger.temporary(entry.get("default"))):
        items = _held(entry, items, {r.split("|", 1)[0] for r in _unseen(_references(root, catalog), entry)})
    ranked = rank_references(folder, files, items, preferred=preferred, y_axis=request.y_axis,
        choice=D2eChoice(request.d2e_mode, request.gaussian_sigma_mev, request.window, request.polyorder))
    unused = unused_references(folder, files, {x.kind for x in items}, snapshot)
    names = {n for r in entry["results"].values() for n in r["metadata"]} if entry else set()
    # Results of an earlier measurement stay as they are. This one starts its own entry.
    renewed = bool(names and entry.get("stamps") != stamps
                   and names.isdisjoint(Path(r.metadata_path).name for r in records)
                   and all((root / "Processed Data" / "DRR" / n).is_file() for n in names))
    if renewed:
        entry = None
    chosen = {}
    picked, forced = (forced.kind, None) if forced is not None and ledger.temporary(forced.kind) else ("", forced)
    if forced is not None:
        chosen[forced.kind] = next((x for x in ranked if x.source == forced.source), forced)
    for item in ranked:
        if item.kind in KINDS:
            chosen.setdefault(item.kind, item)
    if entry and entry.get("wanted") and entry.get("default") in chosen:  # Asked for one background, not for another default.
        chosen = {k: chosen[k] for k in sorted(chosen, key=lambda k: k != entry["default"])}
    # Both frames are saved for comparison, only while no measured reference can be used.
    frame, fallback, own = (), {k: temporary_choice(k) for k in ledger.FRAMES}, {}
    if not chosen:
        own = _own_frames(folder, files, records, automatic, catalog) or {}
        frame = frame_choice(folder, files, remembered or {})
        first = (next(iter(own)) if len(own) == 1 else picked
                 or (_planned(entry) if entry and ledger.temporary(entry.get("default")) else frame[1][0]))
        chosen = {k: fallback[k] for k in sorted(fallback, key=lambda k: k != first)}
    references = _references(root, catalog)
    replacing = bool(names and entry and forced is None and entry.get("stamps") == stamps
                     and (not entry.get("complete") or not entry.get("manual") or entry.get("wanted")
                          or ledger.temporary(entry.get("default"))))
    used = evidence(snapshot, (*files, *(x.source for x in chosen.values() if x.source)))
    resumed, default = False, next(iter(chosen))
    kept = {k: replace(chosen[k], summary=ledger.FRAMES[k] + " · saved by hand") for k in chosen if k in own}

    def saved(kind, item):
        """Whether this group already has a result from exactly this reference."""
        row = entry["results"].get(kind)
        return row is not None and row.get("source", "") == item.source and (
            not item.source or row.get("source_stamp", s := _reference_stamp(folder, item.source)) == s)
    if replacing:
        for kind, item in chosen.items():
            if saved(kind, item):
                kept.setdefault(kind, item)
        # A frame saved by hand stays the default beside measured references.
        if default not in kept and not entry.get("complete"):
            # The export of this default failed. What was saved beside it already uses its kernel.
            plan = _plan(folder, files, default, chosen[default])
            kept = {k: x for k, x in kept.items() if entry["results"].get(k, {}).get("plan") == plan}
            resumed = bool(kept)
        elif default != entry.get("default") and not entry.get("manual") or default not in kept:
            kept = {}  # A new default sets the kernel and ranges for every map.
        if len(kept) == len(chosen):
            return Prepared(folder, files, (), False, references, (), stamps, tuple(kept.items()), replacing=True,
                            own=tuple(own.items()), frame=frame, evidence=used, known=known, unused=unused)
        chosen = {k: x for k, x in chosen.items() if k == default or k not in kept}
    results, errors, failed = _load_all(request, {**chosen, **{k: x for k, x in fallback.items() if k not in chosen}}.items())
    if failed and not kept and entry and entry.get("stamps") == stamps and forced is None and (
            results[0][0] == entry.get("default") or ledger.temporary(results[0][0]) and ledger.temporary(entry.get("default"))):
        # The better default failed again. What was saved instead is still right.
        kept = {kind: item for kind, item, _ in results if saved(kind, item)}
    elif kept and results[0][0] != default and (resumed or results[0][0] not in kept):
        raise ValueError("The saved default could not be read again. " + " ".join(errors))
    matches = ()
    _, item, product = results[0]
    if item.source and product.d2e is not None and product.second is not None:
        from core.drr_batches import matching_batches
        try:
            matches = tuple(matching_batches(folder, files, product.second, source=item.source, choice=_fixed(product.d2e),
                energies=product.lit_range, snapshot=snapshot, y_axis=request.y_axis))
        except (OSError, ValueError):
            pass  # Only a hint. It must never prevent saving.
    from core.drr_region_presets import presets
    return Prepared(folder, files, tuple(results), forced is not None and results[0][0] == forced.kind,
                    references, tuple(errors), stamps, tuple(kept.items()), matches, replacing,
                    own=tuple(own.items()), frame=frame, presets=presets(folder, files), failed=failed,
                    evidence=used, known=known, renewed=renewed, resumed=resumed, unused=unused)


def _release_colors(display, product):
    for region in ("", "left_", "middle_", "right_"):
        for limit in ("vmin", "vmax"):
            display._memory.release("numbers", f"{product}.{region}{limit}")


def _center_second(display):
    """Keep zero curvature on the neutral color in every region of a D2E map."""
    if display._flags["log"]:
        return
    for region in (("",), ("left_", "right_"), ("left_", "middle_", "right_"))[display._choices["regionCount"]]:
        keys = f"second.{region}vmin", f"second.{region}vmax"
        if any(display._flags.get("fix." + key) for key in keys):
            continue
        limit = max(abs(display._numbers[key]) for key in keys)
        for key, value in zip(keys, (-limit, limit)):
            display._numbers[key] = value
    display.refresh()


def display_params(settings, prepared, *, width=1.):
    """Resolve plot ranges exactly as a preview does. GUI thread only.

    All maps share the default background's ranges and regions. Each one scales
    its own colors: strong reference features would otherwise hide weak ones.
    """
    from ui_qt.quick.drr_display_state import DrrDisplayState
    display = DrrDisplayState(settings=DetachedSettings(settings))
    try:
        params = []
        for index, (_, _, product) in enumerate(prepared.results):
            with display.batch_refresh(preview=product):
                display.sync_cube(product.raw, product.second, preserve_view=index > 0,
                                  axis_coordinates=getattr(product.raw, "gate_coordinates", {}))
                if not index:
                    display.set_memory_status("", available=True)
                    display.restore_candidates(product.history_candidates, folder=prepared.folder,
                        files=product.request.files, y_axis_spec=product.request.y_axis)
                    display.apply_preview_trim()
                    # New maps join saved ones only in the ranges those already use.
                    joining = prepared.kept and (product.history_candidates or {}).get("exact")
                    if not joining:
                        # Boundaries found per map, or left over from another
                        # one, would jump between the figures of a series.
                        display.apply_region_preset(())
                        display.apply_lit_range(product.lit_range)
                        display.apply_region_preset(prepared.presets)
                # Remembered limits come from another map, often of another
                # reference or a narrower energy range. Only a Fix is kept.
                _release_colors(display, "second")
                display._second_auto_scale = True
                if display.apply_preview_contrast():
                    _center_second(display)
                _release_colors(display, "raw")
                display._auto_product("raw", all_regions=True)
            raw = display.heatmap_params(product.raw)
            second = display.heatmap_params(product.second, "second") if product.second is not None else None
            params.append((replace(raw, png_width_scale=width),
                           replace(second, png_width_scale=width) if second is not None else None))
        return params
    finally:
        display.close()
        display.deleteLater()


def _row(item):
    from core.drr_reference_score import quality
    return dict(residual=item.residual, gap_minutes=item.gap_minutes, quality=quality(item),
                summary=item.summary, warnings=list(item.warnings), reason=item.reason)


def _unchanged(prepared):
    """Whether the measurement and its records are still what was prepared."""
    try:
        return (_stamps(prepared.folder, prepared.files) == prepared.stamps
                and all((i := path.stat()).st_size == size and i.st_mtime_ns == mtime
                        for path, size, mtime in prepared.evidence))
    except FileNotFoundError:
        return False


def save(prepared, params):
    """Save one group. Reports ignore its new files until all of them are recorded.

    Returns None without writing if a person saved this group, or if its
    measurement changed, since it was prepared. Then it has to be judged again.
    """
    from core import drr_auto_ledger as ledger
    from core.drr_sources import _read_all_drr_metadata
    key = ledger.group_id(prepared.files)
    if not _unchanged(prepared):
        return None
    # From here on the ledger notes every manual save of this group. Look for those before.
    ledger.begin(prepared.folder, prepared.files)
    try:
        _, records = _read_all_drr_metadata(Path(prepared.folder), require_drr_operation=True)
        if _saved_state(prepared.folder, prepared.files, records, ledger.automatic(prepared.folder),
                        ledger.read(prepared.folder)[key]) != prepared.known:
            return None
        return _save(prepared, params)
    finally:
        ledger.finish(prepared.folder, key)


def _save(prepared, params):
    """Export the default first, so an interruption never leaves only alternates."""
    from core import drr_auto_ledger as ledger
    from core.load_cancellation import check_load_cancelled
    from ui_qt.quick.drr_workflow import export_drr
    key, errors, default, paths = ledger.group_id(prepared.files), list(prepared.errors), None, ()
    kept, failed = dict(prepared.kept), list(prepared.failed)
    def restarted(entry):
        """Leave the results of an earlier measurement behind, also those chosen by a person."""
        if not prepared.renewed or entry.get("stamps") == prepared.stamps:
            return entry
        own = ledger.owned(entry)
        entry = ledger.close_parts(entry)
        old = (n for r in entry["results"].values() for n in r["metadata"] if n not in own)
        return {**entry, "results": {}, "manual": False, "own": sorted(own), "default": None,
                "superseded": list(dict.fromkeys((*entry.get("superseded", ()), *old)))}
    if prepared.own:
        def adopt(entry):
            entry = restarted(entry)
            # Record what a person saved. Its files are never written.
            for kind, names in prepared.own:
                old = entry["results"].get(kind, {}).get("metadata", ())
                entry["superseded"] = list(dict.fromkeys((*entry.get("superseded", ()), *(n for n in old if n not in names))))
                entry["results"][kind] = dict(source="", metadata=list(names), **_row(kept[kind]))
            entry["own"] = sorted(ledger.owned(entry).union(*(names for _, names in prepared.own)))
            return {**entry, "stamps": prepared.stamps, "default": prepared.own[0][0] if len(prepared.own) == 1 else entry.get(
                "default") or next(iter(kept)), "manual": True}
        ledger.update(prepared.folder, key, adopt)
    series = ledger.series_of(prepared.folder, prepared.files) if prepared.average else ""
    if kept:
        if not prepared.resumed:
            default = next(iter(kept))
        ledger.update(prepared.folder, key, lambda e: {**e, "results": {
            k: {**r, **_row(kept[k])} if k in kept else r for k, r in e["results"].items()}})

    def by_hand(entry, kind):
        """Files a person saved for this background of the present measurement."""
        own = ledger.owned(entry)
        return [n for n in restarted(entry)["results"].get(kind, {}).get("metadata", ()) if n in own]
    plan = _plan(prepared.folder, prepared.files, *prepared.results[0][:2]) if prepared.results else ""
    for (kind, item, product), (raw, second) in zip(prepared.results, params, strict=True):
        check_load_cancelled()
        if kind in kept:
            continue  # Loaded only to give new maps the saved kernel and ranges.
        if by_hand(ledger.read(prepared.folder)[key], kind):
            default = default or kind
            continue
        try:
            if not _unchanged(prepared):
                raise ValueError("The measurement or its records changed while it was saved.")
            stamp = _reference_stamp(prepared.folder, item.source) if item.source else ""
            own_plan = json.dumps([plan, stamp])
            # Maps of this background that an earlier attempt finished before another one failed.
            done, part = {}, ledger.read(prepared.folder)[key].get("parts", {}).get(kind, {})
            for name, metadata in part.get("metadata", {}).items() if part.get("plan") == own_plan else ():
                found = ledger.outputs_of(prepared.folder, metadata)
                if {p.suffix for p in found} == {".png", ".dat", ".json"}:
                    done[name] = metadata
                    paths = (*paths, *found[:-1])
            outputs = export_drr(product, folder=prepared.folder, raw_params=raw, second_params=second,
                                 view="pair" if product.second is not None else "raw", fresh=True, done=tuple(done),
                                 announce=partial(ledger.announce, prepared.folder, key, kind, own_plan))
        except (OSError, ValueError) as exc:
            errors.append(f"{kind.upper()}: {exc}")
            failed.append(kind)
            continue
        names = [*done.values(), *(Path(p).with_suffix(".metadata.json").name
                                   for k, p in outputs.items() if k in ("raw_dat", "second_dat"))]
        row = dict(source=item.source, source_stamp=stamp, metadata=names, plan=plan, **_row(item))
        first = default is None
        if first:
            default = kind
        paths = (*paths, *outputs.values())

        def change(entry):
            entry = entry or dict(files=list(prepared.files), results={}, superseded=[])
            own, hand = ledger.owned(entry), by_hand(entry, kind)
            entry.get("parts", {}).pop(kind, None)  # Now a complete background.
            entry = restarted(entry)
            replaced = list(entry["results"].get(kind, {}).get("metadata", ()))
            if first and prepared.average and not entry.get("manual"):
                if not prepared.resumed:
                    replaced = [n for r in entry["results"].values() for n in r["metadata"]]
                    entry["results"] = {}
                entry["average"] = True
                entry["batches"] = sorted(set(prepared.batches))
                entry.setdefault("series", series)
                entry.setdefault("since", datetime.now(timezone.utc).isoformat(timespec="microseconds"))
            if hand:
                replaced = names  # A person saved this background meanwhile. Theirs stays.
            else:
                entry["results"][kind] = row
            entry["superseded"] = list(dict.fromkeys(
                n for n in (*entry.get("superseded", ()), *replaced) if n not in own and (hand or n not in names)))
            # A user may have chosen another default while this was running.
            if first and not entry.get("manual"):
                entry.update(default=kind, manual=prepared.manual)
            entry.setdefault("complete", False)
            # An interrupted save continues with what is missing.
            return {**entry, "stamps": prepared.stamps}
        ledger.update(prepared.folder, key, change)
    if default is None and not kept:
        raise ValueError("No background could be saved. " + " ".join(errors))

    def close(entry):
        entry = ledger.close_parts(entry, set(entry.get("parts", ())) - set(failed))
        missing = [k for k in dict.fromkeys(failed) if not by_hand(entry, k)]
        entry.update(complete=not missing, missing=missing, stamps=prepared.stamps,
                     frames=set(entry["results"]) == set(ledger.FRAMES))
        if not missing:
            entry["seen"] = list(prepared.seen)
            # The others were left as they are. They are looked at again only for a newer reference.
            entry["newer"] = {k: s for k, s in entry.get("newer", {}).items() if k not in entry.get("wanted", {})
                              and s != entry["results"].get(k, {}).get("source")}
            if entry.pop("wanted", None):  # A person asked for it. Nothing replaces it unasked.
                entry.setdefault("own", [])
                entry["manual"] = True
        if prepared.results:
            entry["matches"] = list(prepared.matches)
        entry.setdefault("matches", [])
        entry["unused"] = [list(x) for x in prepared.unused]
        return entry
    entry = ledger.update(prepared.folder, key, close)
    if prepared.average:
        ledger.absorb(prepared.folder, key)
        entry = ledger.read(prepared.folder)[key]
    return entry, paths, tuple(errors)


def last_kind(folder):
    """Type of the most recent background the user saved, ignoring automatic saves."""
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import _kind
    from core.drr_sources import _read_all_drr_metadata
    automatic = ledger.automatic(folder)
    _, records = _read_all_drr_metadata(Path(folder), require_drr_operation=True)
    for record in sorted(records, key=lambda r: r.saved_time, reverse=True):
        if Path(record.metadata_path).name in automatic:
            continue
        kinds = {_kind(Path(name)) for name in record.baseline_files}
        if len(kinds) == 1 and (kind := kinds.pop()) in ("bn", "p", "n"):
            return kind
    return ""


def _match_text(entry):
    times = [f"{datetime.fromtimestamp(m['finished']):%m-%d %H:%M}" for m in entry.get("matches", ())]
    return f" · D2E agrees with batch {', '.join(times)}" if times else ""


class DrrAutoMixin:
    def _auto_init(self):
        if not self.settings.contains("drr/auto_save"):
            # On by default. Groups finished before this moment count as older.
            self.settings.setValue("drr/auto_save", True)
            self.settings.setValue("drr/auto_save_since", time())
        self._auto_enabled = self.settings.value("drr/auto_save", True, type=bool)
        self._auto_lease = FolderLease()  # used by the worker thread only
        self._auto_executor = None
        self._auto_job = None
        self._auto_folder = ""  # always the sample folder, also if its raw data were selected
        self._auto_source = ""  # the DR/R selection it was taken from
        self._auto_restored = ""  # see survey(). Empty once the folder was opened in DR/R
        self._auto_other = ""  # the sample last chosen on another page
        self._auto_restore_notice = ""
        self._auto_entries = {}
        self._auto_picks = {}
        self._auto_region_key, self._auto_region_text = None, ""
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(3000)
        self._auto_timer.timeout.connect(self._auto_tick)
        self.autoReady.connect(self._auto_finished, Qt.ConnectionType.QueuedConnection)
        self._auto_catch_up = True  # until the user stops it, for the rest of this session
        self._auto_stage = ""
        self._auto_logged = set()
        self._auto_forget()
        if self._auto_enabled:
            self._auto_timer.start()

    def _auto_forget(self):
        self._auto_backlog = False
        self._auto_count = 0
        self._auto_token = None
        self._auto_catching = False  # saving older groups without having been asked to
        self._auto_recheck = None
        self._auto_skipped = {}   # group -> (signature, time of the next attempt)
        self._auto_attempts = {}  # group -> (signature, number of failures)
        self._auto_signature = ()
        self._auto_failed = {}    # group -> (file, reason)
        self._auto_excluded = ()  # ((file, reason), ...) from the last survey
        self._auto_others = 0
        self._auto_checked = self._auto_paused = False
        self._auto_progress = ""
        self._auto_message = ""
        self._auto_error = ""
        self._auto_survey_failed = False
        self._auto_notice = ""

    def _auto_restoring(self, folder):
        self._auto_restore_notice = f"Checking the last folder {folder}"
        self._publish()

    def _auto_restore_failed(self, folder):
        notice = f"The last folder {folder} is not available."
        if self._auto_enabled:
            notice += " Checking again every 30 s."
        if notice != self._auto_restore_notice:
            self._auto_restore_notice = notice
            self._message(notice)

    def _auto_restore_dropped(self):
        if self._auto_restore_notice:
            self._auto_restore_notice = ""
            self._publish()

    def _auto_restored_folder(self, folder, *, drr):
        """Process the last sample without waiting until DR/R is opened."""
        self._auto_restore_dropped()
        if self._auto_folder:
            return
        self._auto_forget()
        self._auto_folder = str(sample_root(folder))
        self._auto_restored = "drr" if drr else "any"
        self._publish()

    def _auto_consider(self, folder):
        """A sample chosen on another page is followed once its reflection is the one being measured."""
        root = str(sample_root(folder))
        if root != self._auto_folder:
            self._auto_other = root

    def _auto_switch(self, folder):
        """Follow the sample measured last. The one left can become the newest again."""
        self._auto_other, self._auto_source = self._auto_folder, ""
        self._auto_cancel()
        self._auto_forget()
        self._auto_folder, self._auto_restored, self._auto_restore_notice = folder, "any", ""
        self._publish()

    def _auto_follow(self, folder):
        """Move to the sample accepted in DR/R at once, not only at the next tick."""
        if folder != self._auto_source:
            self._auto_source, root = folder, str(sample_root(folder))
            if root != self._auto_folder:
                self._auto_cancel()
                self._auto_forget()
                self._auto_folder = root
                self._auto_restore_notice = self._auto_other = ""
        self._auto_restored = ""

    def _auto_close(self):
        self._auto_timer.stop()
        self._auto_cancel()
        if self._auto_executor is not None:
            self._auto_executor.shutdown(wait=False)

    def _auto_cancel(self):
        if self._auto_job is not None:
            self._auto_job.cancel()
            self._auto_job = None
            if self._auto_executor is not None:
                # Runs after the cancelled step has really stopped writing.
                self._auto_executor.submit(self._auto_lease.release)

    def _auto_submit(self, stage, operation, subject=None):
        from core.load_cancellation import LoadCancellation, load_scope
        if self._auto_executor is None:
            # One worker of its own: saving never delays the user's loads.
            self._auto_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-drr-auto")
        job, self._auto_stage = LoadCancellation(), stage
        self._auto_job = job
        job.folder = self._auto_folder  # Its result belongs there, whatever is selected later.

        def run():
            try:
                with load_scope(job):
                    result = operation()
            except BaseException:
                self._auto_lease.release()
                raise
            if stage == "save":
                self._auto_lease.release()
            return result

        def done(task):
            try:
                result, error = task.result(), ""
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__
            if not self._closed:
                self.autoReady.emit(job, stage, subject, result, error)
        self._auto_executor.submit(run).add_done_callback(done)

    def _auto_tick(self):
        if self._closed or not (self._auto_enabled or self._auto_backlog):
            self._auto_timer.stop()
            return
        if self._workflow == "drr" and self._folder:
            if self._folder != self._auto_source:
                self._remember_drr_folder(self._folder)
            self._auto_follow(self._folder)
        if not (self._auto_folder or self._auto_other) or self._auto_job is not None:
            return
        folder, backlog = self._auto_folder, self._auto_backlog
        since = self._auto_since() if self._auto_enabled else float("inf")
        token, skipped = self._auto_token, dict(self._auto_skipped)
        restored, lease, recheck = self._auto_restored, self._auto_lease, self._auto_recheck
        catch_up = self._auto_enabled and self._auto_catch_up
        other = self._auto_other if self._workflow != "drr" and not backlog else ""

        def look():
            from core.drr_quick_review import review_inventory
            if other and _last_reflection(other) > max(_last_reflection(folder) if folder else 0., time() - _QUIET_SECONDS * 60):
                return other
            if not folder:
                return None
            inventory = None
            if token is not None and (recheck is None or time() < recheck):
                inventory = review_inventory(folder)
                if token == (restored, inventory):
                    return None
            found = _leased_survey(lease, folder, inventory=inventory, since=since, backlog=backlog, skipped=skipped,
                                   restored=restored, catch_up=catch_up)
            if found.files:
                # The GUI thread needs these next. Import them here instead.
                import matplotlib.figure  # noqa: F401
                import ui_qt.quick.drr_display_state, ui_qt.quick.drr_review, ui_qt.quick.drr_workflow  # noqa: E401, F401
            return found
        self._auto_submit("survey", look)

    def _auto_since(self):
        """When Auto Save was turned on. A missing or damaged value means now, never everything."""
        try:
            return float(self.settings.value("drr/auto_save_since"))
        except (TypeError, ValueError):
            now = time()
            self.settings.setValue("drr/auto_save_since", now)
            return now

    def _auto_finished(self, job, stage, subject, result, error):
        if self._auto_job is not job:
            if stage == "save" and result:
                self._auto_report(result[1], job.folder)  # It was complete before the switch.
            return
        self._auto_job = None
        if error:
            if stage == "survey":
                if self._auto_survey_failed and self._auto_error == error:
                    return
                self._auto_error, self._auto_survey_failed = error, True
                self._auto_log(((self._auto_folder, "The folder could not be checked: " + error),))
                self._auto_token = None
            else:
                self._auto_skip(subject, error)
                self._auto_error = f"{Path(subject[0]).name}: {error}"
                self._message("Auto Save skipped a group. " + self._auto_error)
            self._publish()
            if stage != "survey":
                self._auto_tick()
            return
        if isinstance(result, str):
            self._auto_switch(result)
            self._auto_tick()
        elif stage == "survey":
            if self._auto_survey_failed:
                self._auto_error, self._auto_survey_failed = "", False
                self._publish()
            self._auto_surveyed(result)
        elif stage == "prepare":
            self._auto_remember_frame(*(result.frame or ("", ())))
            try:
                params = display_params(self.settings, result, width=self._png_export_width())
            except (ValueError, IndexError, TypeError, KeyError) as exc:
                self._auto_finished_error(subject, exc)
                return
            self._auto_submit("save", lambda: save(result, params), subject)
        elif result is None:
            self._auto_tick()  # Something changed since the preparation. Judge the group again.
        else:
            self._auto_saved(subject, *result)

    def _auto_finished_error(self, files, exc):
        self._auto_skip(files, str(exc) or type(exc).__name__)
        self._auto_error = f"{Path(files[0]).name}: {exc}"
        self._message("Auto Save skipped a group. " + self._auto_error)
        # Nothing is saved now. Closing the window must not leave the folder locked.
        (self._auto_executor.submit if self._auto_executor is not None else lambda release: release())(self._auto_lease.release)
        self._auto_tick()

    def _auto_skip(self, files, reason):
        from core.drr_auto_ledger import group_id
        self._auto_failed[group_id(files)] = files[0], "Processing failed: " + reason
        self._auto_log(((files[0], "Processing failed: " + reason),))
        self._auto_postpone(group_id(files))

    def _auto_postpone(self, key):
        """Try this group again after a growing pause, or as soon as its files or records change."""
        signature, count = self._auto_attempts.get(key, ((), 0))
        count = count if signature == self._auto_signature else 0
        self._auto_attempts[key] = self._auto_signature, count + 1
        self._auto_skipped[key] = self._auto_signature, time() + _RETRY_AFTER[min(count, len(_RETRY_AFTER) - 1)]

    def _auto_surveyed(self, found):
        if found is None:
            return
        if found.busy:
            if self._auto_message != _BUSY:
                self._auto_message = _BUSY
                self._publish()
            return  # Look again at the next tick.
        previous = self._auto_status()
        self._auto_count, self._auto_notice, self._auto_recheck = found.backlog, found.notice, found.recheck
        self._auto_catching = found.old and not self._auto_backlog
        self._auto_checked, self._auto_paused, self._auto_progress = True, found.paused, found.progress
        self._auto_excluded, self._auto_others = found.skipped, found.others
        self._auto_log(found.skipped)
        self._auto_log((name, f"It waits for the end of its run, because {why}.")
                       for name, why in found.unread)
        if not found.files:
            # Poll again only after a change, a settling file or a finished wait.
            self._auto_token = None if found.fresh else (found.restored, found.token)
            self._auto_backlog = False
            if self._auto_message.startswith(("Processing", _BUSY)):
                self._auto_message = ""
            if previous != self._auto_status():
                self._publish()
            return
        from core.drr_auto_ledger import group_id
        folder, files = self._auto_folder, found.files
        self._auto_signature = found.signature
        self._auto_message = f"Processing {Path(files[0]).name}"
        self._ensure_drr_display()
        self._drr_display.setActive(self._workflow == "drr")
        request = replace(self._drr_request(), experiment_folder=folder)
        if found.anchor:
            self._auto_submit("prepare", lambda: prepare_average(folder, request, files, found.anchor,
                                                                  found.snapshot), files)
            self._publish()
            return
        forced = self._auto_picks.get((folder, group_id(files)))
        preferred, remembered = self._auto_preferred(folder), self._auto_frames()
        self._auto_submit("prepare", lambda: prepare(folder, request, files, found.snapshot,
            preferred=preferred or last_kind(folder), forced=forced, remembered=remembered), files)
        self._publish()

    def _auto_log(self, skipped):
        """Write each file and reason to the application log once per session."""
        from core.drr_run_records import IN_PROGRESS
        groups = {}
        for name, reason in skipped:
            key = self._auto_folder, name, reason
            if reason != IN_PROGRESS and key not in self._auto_logged:
                self._auto_logged.add(key)
                groups.setdefault(reason, []).append(name)
        for reason, names in groups.items():
            shown = ", ".join(names[:20]) + (f" and {len(names) - 20} more" if len(names) > 20 else "")
            logging.getLogger("dptk").warning("DR/R Auto Save skipped %d file%s in %s. %s Files: %s", len(names),
                                              "s" * (len(names) != 1), self._auto_folder, reason, shown)

    def _auto_problems(self):
        """Files that were skipped, failed groups first. Running measurements are not a problem."""
        from core.drr_run_records import IN_PROGRESS
        return (*self._auto_failed.values(), *(x for x in self._auto_excluded if x[1] != IN_PROGRESS))

    def _auto_status(self):
        """What every page of the window shows about Auto Save. Reads no files."""
        path = Path(self._auto_folder or self._folder or "")
        folder = path.name if path.name.casefold() != "ref" else f"{path.parent.name}/{path.name}"
        problems, tone = self._auto_problems(), ""
        older = f"{self._auto_count} older group{'s' * (self._auto_count != 1)}"
        if not self._auto_enabled and not self._auto_backlog:
            text, tone = "Auto Save is off. New groups are not saved.", "off"
        elif self._auto_error:
            text, tone = self._auto_error, "warning"
        elif self._auto_restore_notice:
            text = self._auto_restore_notice
        elif not self._auto_folder:
            text = "Choose a sample folder in DR/R to start."
        elif self._auto_message == _BUSY or self._auto_message.startswith(("Processing", "Stopping")):
            text = self._auto_message
        elif not self._auto_checked:
            text = "Checking this folder…"
        elif self._auto_notice:
            text, tone = self._auto_notice, "warning"
        elif self._auto_progress:
            text = self._auto_progress + (f" · {older} wait until the measurement pauses." if self._auto_paused else "")
        elif self._auto_paused:
            text = f"{older} wait until the measurement pauses."
        elif self._auto_count:
            text = f"{older} not saved."
        elif self._auto_message:
            text = self._auto_message
        else:
            text = "Checked. No older data to process."
        if problems:
            tone = tone or "warning"
        return dict(enabled=self._auto_enabled, folder=folder if self._auto_folder else "",
                    path=self._auto_folder, text=text, tone=tone, backlog=self._auto_count,
                    running=self._auto_backlog or self._auto_catching, skipped=len(problems),
                    first=f"{Path(problems[0][0]).name}: {problems[0][1]}" if problems else "")

    def _auto_details(self):
        """Every skipped file with its reason, then files still being measured."""
        from core.drr_run_records import IN_PROGRESS
        rows = [dict(file=name, reason=reason) for name, reason in
                (*self._auto_problems(), *(x for x in self._auto_excluded if x[1] == IN_PROGRESS))]
        if self._auto_others:
            rows.append(dict(file=f"{self._auto_others} other measurement{'s' * (self._auto_others != 1)}",
                             reason="Not marked as reflection (REF)."))
        return rows

    def _auto_saved(self, files, entry, paths, errors):
        from core.drr_auto_ledger import FRAMES, temporary
        names = [FRAMES.get(kind, kind.upper()) for kind in entry["results"]]
        default = entry["results"][entry["default"]]
        self._auto_message = (f"Saved {len(names)} background{'s' * (len(names) != 1)} ({', '.join(names)}) · Default "
                              + (names[list(entry["results"]).index(entry["default"])])
                              + (", temporary" if temporary(entry["default"]) else ""))
        if default.get("reason"):
            self._auto_message += " · " + default["reason"]
        self._auto_message += _match_text(entry)
        from core.drr_auto_ledger import group_id
        self._auto_error = "; ".join(errors)
        self._auto_failed.pop(group_id(files), None)
        if entry.get("missing"):
            self._auto_failed[group_id(files)] = (
                files[0], "Some backgrounds are missing and will be tried again: " + self._auto_error)
            self._auto_postpone(group_id(files))
        if errors:
            self._auto_log(((files[0], "Some backgrounds could not be calculated: " + self._auto_error),))
        self._auto_entries.clear()
        self._message(f"{Path(files[0]).name}: {self._auto_message}")
        self._auto_report(paths)
        current = self._review_current
        if self._auto_entry() == entry and current is not None and (
                current.kind, current.source) == (entry["default"], default["source"]):
            self._review_saved, self._review_watch, self._review_error = True, False, ""
            self._publish()
        self._auto_tick()

    def _auto_report(self, paths, folder=None):
        # The report decides whether it shows only the default or every background.
        if paths and (self._report_bridge is not None or self._report_links is not None):
            self._reports().outputs(folder or self._auto_folder or self._folder, "drr", [Path(p) for p in paths], unattended=True)

    def _auto_entry(self):
        """Saved backgrounds of the displayed group, cached until one changes."""
        if self._workflow != "drr" or not self._folder or not self._sources:
            return None
        key = self._folder, self._sources
        if key not in self._auto_entries:
            from core import drr_auto_ledger as ledger
            try:
                files = [Path(name).resolve().relative_to(Path(self._folder).resolve()).as_posix()
                         for name in self._sources]
                entry = ledger.read(self._folder).get(ledger.group_id(files))
            except (OSError, ValueError):
                entry = None
            self._auto_entries = {key: entry if entry and (entry.get("complete") or entry.get("missing")) else None}
        return self._auto_entries[key]

    def _auto_items(self, entry):
        from core.drr_quick_review import Recommendation
        order = [entry["default"], *(k for k in ("n", "p", "bn", "self", "self-first") if k != entry["default"])]
        return tuple(Recommendation(row.get("source", ""), kind, row.get("summary", ""), tuple(row.get("warnings", ())),
                                    row.get("quality", "ok") != "ok", gap_minutes=row.get("gap_minutes"),
                                    residual=row.get("residual"), reason=row.get("reason", ""))
                     for kind in order if kind in ("n", "p", "bn", "self", "self-first")
                     and (row := entry["results"].get(kind)) is not None)

    def _auto_preferred(self, folder):
        from hashlib import sha256
        key = sha256(str(Path(folder).resolve()).casefold().encode()).hexdigest()[:24]
        return str(self.settings.value("drr/preferred_reference/" + key, "") or "")

    def _auto_frames(self):
        """Detector -> (kind, time) of the single frame last saved by hand as background."""
        try:
            stored = json.loads(self.settings.value("drr/self_frames", "{}") or "{}")
            return {str(d): (str(k), float(t)) for d, (k, t) in stored.items() if k in ("self", "self-first")}
        except (TypeError, ValueError, AttributeError):
            return {}

    def _auto_remember_frame(self, detector, choice):
        frames = self._auto_frames()
        if detector and choice and choice[1] > frames.get(detector, ("", 0.))[1]:
            self.settings.setValue("drr/self_frames", json.dumps({**frames, detector: choice}))

    def _auto_pick(self, choice):
        """A person's choice: remember its type and make it this group's default."""
        from hashlib import sha256
        from core import drr_auto_ledger as ledger
        folder = self._folder
        if choice.kind in ("bn", "p", "n"):
            key = sha256(str(Path(folder).resolve()).casefold().encode()).hexdigest()[:24]
            self.settings.setValue("drr/preferred_reference/" + key, choice.kind)
        try:
            files = [Path(n).resolve().relative_to(Path(folder).resolve()).as_posix() for n in self._sources]
        except ValueError:
            return
        self._auto_picks[(folder, ledger.group_id(files))] = choice
        entry = self._auto_entry()
        if entry is not None and entry["results"].get(choice.kind, {}).get("source") == choice.source:
            self._auto_default(folder, files, choice.kind)

    def _auto_default(self, folder, files, kind, metadata=()):
        from core import drr_auto_ledger as ledger
        base = Path(folder) / "Processed Data" / "DRR"
        try:
            entry = ledger.set_default(folder, files, kind, metadata=metadata)
        except (OSError, ValueError) as exc:
            self._message(f"Default background was not changed: {exc}")
            return
        self._auto_entries.clear()
        if entry is not None:
            self._auto_report([base / name.replace(".metadata.json", ".dat")
                               for name in entry["results"][kind]["metadata"]])

    def _auto_exported(self, products, outputs):
        """An ordinary Save overrides the automatic default of the same group."""
        request, folder = products.request, products.request.experiment_folder
        draft = getattr(request.background_recipe, "draft", None)
        kind = getattr(draft, "kind", "self" if request.background_mode.startswith("self") else "")
        if kind == "self" and (request.background_mode == "self-first" or getattr(draft, "which", "") == "first"):
            kind = "self-first"
        names = [Path(p).with_suffix(".metadata.json").name for k, p in outputs.items() if k in ("raw_dat", "second_dat")]
        try:
            files = [Path(n).resolve().relative_to(Path(folder).resolve()).as_posix() for n in request.files]
        except ValueError:
            return
        if kind.startswith("self"):
            self._auto_remember_frame(_detector(folder, files), (kind, time()))
        if kind and names:
            self._auto_default(folder, files, kind, names)

    def _auto_regions(self):
        """Confirmed boundaries of the displayed series, re-read only after a change."""
        if self._workflow != "drr" or not self._folder or not self._sources:
            return ""
        from core import drr_region_presets as regions
        try:
            stamp = regions._path(self._folder).stat().st_mtime_ns
        except OSError:
            return ""
        key = self._folder, self._sources, stamp
        if key != self._auto_region_key:
            try:
                items = regions.presets(self._folder, self._sources)
                text = "; ".join(", ".join(f"{x:.5g}" for x in cuts) + f" eV in {view[0]:.4g}–{view[1]:.4g}"
                                 for cuts, view in items)
            except (OSError, ValueError) as exc:
                text = str(exc)
            self._auto_region_key, self._auto_region_text = key, text
        return self._auto_region_text

    def _auto_region_action(self, action):
        from core import drr_region_presets as regions
        display = self._drr_display
        try:
            if action == "drr-clear-regions":
                done = regions.clear(self._folder, self._sources)
                self._message("Auto Save no longer splits this series." if done else "No confirmed regions here.")
            elif not display._choices["regionCount"]:
                self._message("Split the map into two or three regions first, then confirm them.")
            else:
                cuts = [display._numbers[f"boundary.x{i}"] for i in range(display._choices["regionCount"])]
                regions.confirm(self._folder, self._sources, cuts,
                                (display._numbers["axis.xmin"], display._numbers["axis.xmax"]))
                self._message("Auto Save will split new maps of this series at "
                              + ", ".join(f"{x:.5g} eV" for x in cuts) + ". Saved maps are unchanged.")
        except (OSError, ValueError) as exc:
            self._message(f"Regions were not confirmed: {exc}")
        self._auto_region_key = None

    def _auto_snapshot(self):
        status = self._auto_status()
        return dict(autoRegions=self._auto_regions(), autoSave=self._auto_enabled, autoRunning=status["running"],
                    autoBacklog=self._auto_count, autoMessage=status["text"], autoWarning=status["tone"] == "warning")

    def _auto_parameter(self, value):
        self._auto_enabled = bool(value)
        self.settings.setValue("drr/auto_save", self._auto_enabled)
        self._auto_token = None
        if self._auto_enabled:
            # Older groups are offered as a separate, explicit batch.
            self.settings.setValue("drr/auto_save_since", time())
            self._auto_timer.start()
            self._auto_tick()
        else:
            self._auto_backlog = self._auto_catching = False
            self._auto_cancel()
            self._auto_message = ""

    def _auto_newer(self, entry):
        """The newer references this group is only told about, as text."""
        return ", ".join(f"{kind.upper()} {Path(source).name}" for kind, source in (entry or {}).get("newer", {}).items())

    def _auto_use_newer(self):
        """Save the displayed group again with them. What it has now stays on disk."""
        from core import drr_auto_ledger as ledger
        entry = self._auto_entry()
        if not entry or not entry.get("newer") or not self._auto_enabled:
            return
        try:
            ledger.update(self._folder, ledger.group_id(entry["files"]),
                          lambda e: {**e, "wanted": e.get("newer", {}), "newer": {}} if e else None)
        except (OSError, ValueError) as exc:
            self._message(f"The newer background was not requested: {exc}")
            return
        self._auto_entries.clear()
        self._auto_token = None
        self._auto_tick()

    def _auto_process_unsaved(self):
        self._auto_backlog = not (self._auto_backlog or self._auto_catching)
        self._auto_token = None
        if self._auto_backlog:
            self._auto_skipped, self._auto_attempts, self._auto_failed = {}, {}, {}
            self._auto_error = ""
            self._auto_timer.start()
            self._auto_tick()
        else:
            self._auto_catch_up = self._auto_catching = False
            if self._auto_job is not None and self._auto_stage == "save":
                # A half-saved group would have to be finished later, unasked.
                self._auto_message = "Stopping after this group."
                return
            self._auto_cancel()
            self._auto_message = "Stopped. Finished groups are saved."
