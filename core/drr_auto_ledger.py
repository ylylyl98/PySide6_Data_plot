"""Which automatically saved background is the default for each DRR group.

One hidden file beside the exports is the only authority. Export metadata stays
unchanged when a default changes. Automatic saving never removes or rewrites a
result: replaced ones stay on disk and are only listed as superseded.
"""
from __future__ import annotations

from copy import deepcopy
import errno
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4

NAME = ".drr_auto.json"
# Versions that moved replaced results to the Recycle Bin read only 1. They stop
# at this record instead of recycling what is kept here now.
VERSION = 2
# "self" has always meant the last frame. Old records keep their meaning.
FRAMES = {"self": "Self Last", "self-first": "Self First"}
_LOCK = RLock()
# What the system reports when another window holds the lock.
_HELD = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}


class FolderLease:
    """Lets one DPTK window at a time save automatically into an experiment.

    The operating system drops the lock when its process ends, also after a
    crash. Only one thread may use an instance.
    """
    NAME = ".drr_auto.lock"

    def __init__(self):
        self._stream = self._folder = None

    def _file(self, folder):
        return _path(folder).with_name(self.NAME)

    def hold(self, folder, *, create=False):
        """True when held, False when another window holds it, None before the first save.

        Raises OSError if the lock cannot be used, also on a drive without locks.
        That never counts as held: two windows could then save the same group.
        """
        if self._stream is not None and self._folder == folder:
            return True
        self.release()
        path = self._file(folder)
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.parent.is_dir():
            return None
        try:
            stream = path.open("a+b")
        except OSError as exc:
            raise OSError(f"The lock file {path} could not be opened, trying again. {exc.strerror or exc}") from exc
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            if exc.errno in _HELD:
                return False
            raise OSError("Auto Save cannot run in this folder because its drive does not lock files. "
                          f"Save by hand here. ({exc.strerror or exc})") from exc
        self._stream, self._folder = stream, folder
        return True

    def release(self):
        stream, self._stream, self._folder = self._stream, None, None
        if stream is not None:
            stream.close()


def _path(folder):
    return Path(folder) / "Processed Data" / "DRR" / NAME


def temporary(kind) -> bool:
    """A frame of the measurement itself, used until a reference is measured."""
    return str(kind or "").startswith("self")


def owned(entry) -> frozenset[str]:
    """Metadata names of the results a person saved in this group.

    An older record of a personal choice does not tell which files were saved by
    hand. Then all of them count as such.
    """
    if "own" in entry:
        return frozenset(entry["own"])
    return frozenset(n for r in entry["results"].values() for n in r["metadata"]) if entry.get("manual") else frozenset()


def _part_names(entry):
    """Metadata names of maps whose background is not completely saved yet."""
    return [n for part in entry.get("parts", {}).values() for n in part["metadata"].values()]


def announce(folder, key, kind, plan, product, name):
    """Record one map before its file appears, so an interruption never makes it look saved by hand."""
    def change(entry):
        parts = dict(entry.get("parts", {}))
        old = parts.get(kind, {})
        if old.get("plan") != plan:  # Saved from another state of the files. Never continued.
            entry["superseded"] = list(dict.fromkeys((*entry.get("superseded", ()), *old.get("metadata", {}).values())))
            old = {}
        return {**entry, "parts": {**parts, kind: dict(plan=plan, metadata={**old.get("metadata", {}), product: name})}}
    update(folder, key, change)


def close_parts(entry, kinds=None):
    """Move the maps of these backgrounds (default all) to the replaced results."""
    parts = dict(entry.get("parts", {}))
    names = [n for k in list(parts) if kinds is None or k in kinds for n in parts.pop(k)["metadata"].values()]
    entry = {**entry, "superseded": list(dict.fromkeys((*entry.get("superseded", ()), *names)))}
    return {**entry, "parts": parts} if parts else {k: v for k, v in entry.items() if k != "parts"}


def automatic(folder) -> frozenset[str]:
    """Metadata names of every automatic result, current or replaced."""
    with _LOCK:
        groups = _groups(folder)
    return frozenset(name for e in groups.values()
                     for name in (*e.get("superseded", ()), *_part_names(e), *(n for r in e["results"].values() for n in r["metadata"]))
                     if name not in owned(e))


def group_id(files) -> str:
    names = sorted(str(name).replace("\\", "/").casefold() for name in files)
    return sha256(json.dumps(names).encode()).hexdigest()[:24]


@lru_cache(maxsize=16)
def _parse(path, _size, _mtime):
    data = json.loads(path.read_text(encoding="utf-8"))
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, dict) or data.get("version") not in (1, VERSION):
        raise ValueError("Unsupported automatic DRR record.")
    for entry in groups.values():
        if (not isinstance(entry, dict) or not isinstance(entry.get("results"), dict)
                or not isinstance(entry.get("files"), list)
                or any(not isinstance(r, dict) or not isinstance(r.get("metadata"), list)
                       for r in entry["results"].values())):
            raise ValueError("Damaged automatic DRR record.")
    return groups


def _groups(folder):
    path = _path(folder)
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    return _parse(path, info.st_size, info.st_mtime_ns)


def read(folder) -> dict:
    """Detached copy. Raises ValueError for a damaged file, never discards it."""
    with _LOCK:
        return deepcopy(_groups(folder))


def _write(folder, groups):
    path = _path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{NAME}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(dict(version=VERSION, groups=groups), indent=1), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _published(entry):
    """Results a report may show: every measured background, or Self First and Last without one."""
    return [name for kind, result in (entry or {}).get("results", {}).items()
            if not temporary(kind) or temporary(entry.get("default")) for name in result["metadata"]]


def update(folder, key, change):
    """Atomically replace one group. ``change`` receives the current entry or None."""
    with _LOCK:
        groups = read(folder)
        before = _published(groups.get(key))
        entry = change(groups.get(key))
        if entry is None:
            return None
        # These may already be in a report, which then needs their DAT.
        shown = (*before, *_published(entry))
        if shown:
            entry["shown"] = list(dict.fromkeys((*entry.get("shown", ()), *shown)))
        groups[key] = entry
        _write(folder, groups)
        return deepcopy(entry)


def begin(folder, files) -> str:
    """Announce files about to be exported. Reports wait for :func:`finish`."""
    key = group_id(files)
    update(folder, key, lambda e: {**(e or dict(files=list(files), results={}, superseded=[], complete=False)),
                                   "saving": True})
    return key


def finish(folder, key):
    with _LOCK:
        groups = read(folder)
        entry = groups.get(key)
        if entry is not None and entry.pop("saving", None):
            if not entry["results"] and not _part_names(entry):
                del groups[key]
            _write(folder, groups)


def unfinished(folder) -> dict[str, frozenset[str]]:
    """Groups being saved, or interrupted: key -> metadata of their recorded default."""
    with _LOCK:
        groups = _groups(folder)
    return {key: frozenset(e["results"].get(e.get("default"), {}).get("metadata", ()))
            for key, e in groups.items() if e.get("saving") and not e.get("manual")}


def series_of(folder, files) -> str:
    """The series an automatic average of these files continues, oldest first."""
    with _LOCK:
        groups = _groups(folder)
    found = [(e.get("since", ""), e.get("series") or key) for key, e in groups.items()
             if e.get("average") and not e.get("manual") and e["results"]
             and not set(e["files"]).isdisjoint(files)]
    return min(found)[1] if found else uuid4().hex[:24]


def results(folder) -> dict[str, dict]:
    """Every current result: metadata name -> its group, type and the group's default."""
    with _LOCK:
        groups = _groups(folder)
    return {name: dict(group=key, kind=kind, default=entry.get("default"), order=i)
            for key, entry in groups.items() for kind, result in entry["results"].items()
            for i, name in enumerate(result["metadata"])}


def averages(folder, *, every=False) -> dict[str, dict]:
    """Default (or every) result of automatic averages: metadata name -> series and batches."""
    with _LOCK:
        groups = _groups(folder)
    return {name: dict(series=entry.get("series") or key, batches=tuple(entry.get("batches", ())))
            for key, entry in groups.items() if entry.get("average")
            for kind, result in entry["results"].items() if every or kind == entry.get("default")
            for name in result["metadata"]}


def absorb(folder, key) -> list[str]:
    """Let one automatic average replace the older ones that share its files.

    Returns their metadata names. Averages chosen by a user are not touched.
    """
    with _LOCK:
        groups = read(folder)
        entry, names = groups[key], []
        for other in [k for k, e in groups.items() if k != key and e.get("average") and not e.get("manual")
                      and not set(e["files"]).isdisjoint(entry["files"])]:
            old = groups.pop(other)
            names.extend(n for r in old["results"].values() for n in r["metadata"])
            names.extend((*old.get("superseded", ()), *_part_names(old)))
            if own := owned(old):
                entry["own"] = sorted(own | owned(entry))
            entry["shown"] = list(dict.fromkeys((*entry.get("shown", ()), *old.get("shown", ()))))
        names = [n for n in names if n not in owned(entry)]
        if names:
            entry["superseded"] = list(dict.fromkeys((*entry.get("superseded", ()), *names)))
            _write(folder, groups)
        return names


def set_default(folder, files, kind, *, metadata=()):
    """Record a user's choice. Later automatic comparisons keep it."""
    def change(entry):
        if entry is None or (kind not in entry["results"] and not metadata):
            return None
        if (temporary(kind) and not metadata and not entry.get("manual")
                and all(temporary(k) for k in entry["results"])):
            # Comparing the frames must not keep a later reference from taking over.
            return {**entry, "default": kind}
        own = owned(entry) | set(metadata)
        result = entry["results"].setdefault(kind, dict(source="", metadata=[]))
        result["metadata"] = list(dict.fromkeys((*result["metadata"], *metadata)))
        entry["own"] = sorted(own)
        return {**entry, "default": kind, "manual": True}
    return update(folder, group_id(files), change)


def outputs_of(folder, name) -> tuple[Path, ...]:
    """PNGs, then DAT, then metadata of one saved result. Empty if uncertain."""
    base = _path(folder).parent
    try:
        payload = json.loads((base / name).read_text(encoding="utf-8"))
        listed = payload["outputs"]
        dat = name[:-len(".metadata.json")] + ".dat"
        if (not name.endswith(".metadata.json") or dat not in listed
                or any(not isinstance(n, str) or Path(n).name != n for n in (name, *listed))):
            return ()
    except (OSError, ValueError, KeyError, TypeError):
        return ()
    names = [n for n in listed if n.lower().endswith(".png")] + [dat, name]
    return tuple(base / n for n in dict.fromkeys(names) if (base / n).is_file())


def alternates(folder, *, strict=False, every=False) -> frozenset[str]:
    """Metadata filenames of saved results that are not their group's default.

    An alternate stays visible to history when its default no longer exists.
    ``strict`` raises for an unreadable record. Publishing cannot be undone, so
    a report waits instead of showing every background. ``every`` hides only
    replaced results and temporary Self results beside a measured background.
    """
    try:
        with _LOCK:
            groups = _groups(folder)
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError(f"Cannot read {NAME}. Restore or remove it before updating the report.") from exc
        return frozenset()
    base, hidden = _path(folder).parent, set()
    for entry in groups.values():
        hidden.update(set(_part_names(entry)) - owned(entry))
        default = entry["results"].get(entry.get("default"), {}).get("metadata", ())
        if any((base / name).is_file() for name in default):
            hidden.update(name for kind, result in entry["results"].items()
                          if kind != entry["default"] and (
                              not every or temporary(kind) and not temporary(entry["default"]))
                          for name in result["metadata"] if name not in default)
            hidden.update(set(entry.get("superseded", ())) - set(default))
    return frozenset(hidden)
