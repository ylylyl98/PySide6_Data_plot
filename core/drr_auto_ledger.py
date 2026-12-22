"""Which automatically saved background is the default for each DRR group.

One hidden file beside the exports is the only authority. Export metadata stays
unchanged when a default changes, so identical results are still reused.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4

NAME = ".drr_auto.json"
_LOCK = RLock()


def _path(folder):
    return Path(folder) / "Processed Data" / "DRR" / NAME


def group_id(files) -> str:
    names = sorted(str(name).replace("\\", "/").casefold() for name in files)
    return sha256(json.dumps(names).encode()).hexdigest()[:24]


@lru_cache(maxsize=16)
def _parse(path, _size, _mtime):
    data = json.loads(path.read_text(encoding="utf-8"))
    groups = data.get("groups") if isinstance(data, dict) else None
    if data.get("version") != 1 or not isinstance(groups, dict):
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
        temporary.write_text(json.dumps(dict(version=1, groups=groups), indent=1), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _published(entry):
    """Results a report may show: every measured background, or the default Self Last."""
    return [name for kind, result in (entry or {}).get("results", {}).items()
            if kind == entry.get("default") or not kind.startswith("self") for name in result["metadata"]]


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
            if not entry["results"]:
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
            names.extend(old.get("superseded", ()))
            entry["shown"] = list(dict.fromkeys((*entry.get("shown", ()), *old.get("shown", ()))))
        if names:
            entry["superseded"] = list(dict.fromkeys((*entry.get("superseded", ()), *names)))
            _write(folder, groups)
        return names


def set_default(folder, files, kind, *, metadata=()):
    """Record a user's choice. Later automatic comparisons keep it."""
    def change(entry):
        if entry is None or (kind not in entry["results"] and not metadata):
            return None
        result = entry["results"].setdefault(kind, dict(source="", metadata=[]))
        result["metadata"] = list(dict.fromkeys((*result["metadata"], *metadata)))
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
    replaced results and a temporary Self Last beside a measured background.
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
        default = entry["results"].get(entry.get("default"), {}).get("metadata", ())
        if any((base / name).is_file() for name in default):
            hidden.update(name for kind, result in entry["results"].items()
                          if kind != entry["default"] and (not every or kind.startswith("self")) for name in result["metadata"] if name not in default)
            hidden.update(set(entry.get("superseded", ())) - set(default))
    return frozenset(hidden)
