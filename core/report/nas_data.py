"""Finished results must be complete on the NAS before a report refers to them.

Each new report version names one DAT. Its DAT, metadata and original PNG are read
once, checked against that version, and compared with the copy in the measurement
folder on the NAS. The report only advances when all of them match.

The measurement backup writes to the same places. Both writers check the content first
and never replace a file, so whichever comes second finds the file and does not send it
again. A different file under the same name goes to ``_versions/<sha256>/``, as in the backup.
Raw acquisition files are never read or uploaded here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import time
from uuid import uuid4

from .project import encode, read_json, write

PENDING, READY = "pending", "ready"
_BUSY = (5, 32, 33)
_BUSY_DELAYS = (.1, .4, 1.2)


class DataNotReady(ValueError):
    """The previous NAS report stays online. Trying again later is expected."""


@dataclass
class _File:
    path: Path
    name: str  # Relative to the parent of the measurement folder, as in the backup.
    size: int
    digest: str
    mtime_ns: int


def handoff_path(config_path, rid):
    return config_path.with_name(f"nas-handoff-{rid}.json")


def _cache_path(config_path, rid):
    return config_path.with_name(f"nas-data-verified-{rid}.json")


def directory(nas, root, avoid=()):
    """The NAS copy of the experiment folder, or None when the check is not enabled."""
    value = nas.get("data_directory")
    if value is None:
        return None
    target = Path(value)
    if (not target.is_absolute() or target.name.casefold() != root.name.casefold()
            or any(target.is_relative_to(p) or p.is_relative_to(target) for p in (root, *avoid))):
        raise ValueError("Use the NAS copy of the experiment folder for measurement data.")
    if not target.is_dir() or target.resolve() != target:
        raise DataNotReady("The measurement folder on the NAS is not available.")
    return target


def _read(path, root):
    """One consistent read of a finished local file."""
    if path.resolve() != path or not path.is_relative_to(root / "Processed Data"):
        raise DataNotReady("A result is outside the processed data folder.")
    try:
        before = path.stat()
        data = path.read_bytes()
        after = path.stat()
    except OSError as error:
        raise DataNotReady(f'"{path.name}" cannot be read yet.') from error
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(data) != after.st_size:
        raise DataNotReady(f'"{path.name}" is still being written.')
    item = _File(path, (Path(root.name) / path.relative_to(root)).as_posix(), len(data),
                 sha256(data).hexdigest(), after.st_mtime_ns)
    return item, data


def _picture(metadata, content, root, version, dat):
    """The original PNG this version shows, as listed in the metadata next to its DAT."""
    try:
        figures = json.loads(content.decode("utf-8-sig"))["figures"]
        if not isinstance(figures, dict):
            raise ValueError
        # A saved figure can be rebound between cataloging and upload.
        # Older sidecars without a binding can only identify their own sibling DAT.
        fallback = dat.name if metadata == dat.with_suffix(".metadata.json") else None
        names = [name for name, figure in figures.items()
                 if Path(name).name == name and name.lower().endswith(".png")
                 and isinstance(figure, dict) and metadata.parent == dat.parent
                 and figure.get("data_file", fallback) == dat.name]
    except (ValueError, KeyError, TypeError):
        raise DataNotReady(f'"{metadata.name}" is incomplete.') from None
    wanted = version["src"].removeprefix("images/").removesuffix(".png")
    for name in reversed(names):  # A redraw is listed last.
        path = metadata.with_name(name)
        if path.is_file():
            picture, _ = _read(path, root)
            if picture.digest == wanted:
                return picture
    return None


def _data_file(root, stored):
    """CSV or workbook, settings and PNG of a version without a DAT."""
    paths = [root / stored["data_file"]["files"][name] for name in ("data", "metadata", "png")]
    items = [_read(path, root)[0] for path in paths]
    wanted = stored["data_file"]["sha256"], stored["src"].removeprefix("images/").removesuffix(".png")
    if (items[0].digest, items[2].digest) != wanted:
        raise DataNotReady(f'"{paths[0].name}" does not match its report version.')
    return items


def _lost(root, row, stored):
    """A file that was complete when it was imported is gone or replaced. Waiting would not bring it back.

    The figure itself is safe in the report, so it is published without waiting. DR/R keeps waiting.
    """
    if row.get("workflow") == "DRR":
        return False
    picture = stored["src"].removeprefix("images/").removesuffix(".png")
    if found := stored.get("data_file"):
        wanted = {found["files"]["data"]: found["sha256"], found["files"]["metadata"]: None, found["files"]["png"]: picture}
    else:
        wanted = {row["dat"]: stored.get("dat_sha256"), row["metadata"]: None}
        if not stored.get("edited"):
            wanted[row["png"]] = picture
    for path, digest in wanted.items():
        try:
            if sha256((root / path).read_bytes()).hexdigest() != digest and digest:
                return True
        except FileNotFoundError:
            return True
        except OSError:
            pass
    return False


def _files(root, row, version, stored):
    """The data, metadata and PNG of one version. All must belong together."""
    if stored.get("data_file"):
        return _data_file(root, stored)
    title = row.get("title") or row["id"]
    candidates = []
    if row.get("dat") and row.get("metadata"):
        candidates.append((root / row["dat"], root / row["metadata"]))
    if not candidates or _digest_of(candidates[0][0]) != version["dat_sha256"]:
        # An average moved on to another DAT before this version was published.
        folder = candidates[0][0].parent if candidates else root / "Processed Data"
        candidates = [(path, path.with_suffix(".metadata.json")) for path in sorted(folder.rglob("*.dat"))
                      if _digest_of(path) == version["dat_sha256"]]
    for dat, metadata in candidates:
        if not metadata.is_file():
            continue
        sidecar, content = _read(metadata, root)
        if stored.get("edited"):  # Drawn in the report. Its picture is only there.
            data, _ = _read(dat, root)
            if data.digest == version["dat_sha256"]:
                return data, sidecar
            continue
        if picture := _picture(metadata, content, root, version, dat):
            data, _ = _read(dat, root)
            if data.digest == version["dat_sha256"]:
                return data, sidecar, picture
    raise DataNotReady(f'The DAT, metadata and PNG of "{title}" do not match this version yet.')


def _digest_of(path):
    try:
        with path.open("rb") as stream:
            return sha256(stream.read()).hexdigest()
    except OSError:
        return None


def new_versions(report, model, known):
    """Versions whose data the NAS index does not state yet, each with its local record.

    This includes published versions that only now learn which file they show."""
    seen = {figure["id"]: figure["versions"] for figure in known["figures"]} if known else {}
    rows = {row["id"]: row for row in report.data["figures"]}
    found = []
    for figure in model["figures"]:
        row, before = rows[figure["id"]], seen.get(figure["id"], [])
        for i, version in enumerate(figure["versions"]):
            stated = [k for k in ("dat_sha256", "data_file") if version.get(k)]
            if stated and (i >= len(before) or any(k not in before[i] for k in stated)):
                found.append((row, version, row["versions"][i]))
    return found


def _stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
        raise ValueError("Unexpected link in the NAS measurement folder.")
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _matches(path, item, verified):
    """True for the same content, False for other content, None if there is no file."""
    stamp = _stamp(path)
    if stamp is None:
        return None
    if verified.get(str(path)) == [item.digest, stamp]:
        return True
    if stamp[0] != item.size or _digest_of(path) != item.digest or _stamp(path) != stamp:
        return False
    verified[str(path)] = [item.digest, stamp]
    return True


def _upload(path, item, check):
    """Check a staging copy first, then give it its name. An existing file always wins."""
    data = item.path.read_bytes()
    if sha256(data).hexdigest() != item.digest:
        raise DataNotReady(f'"{item.path.name}" is still changing.')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".dptk-{uuid4().hex}.partial")
    try:
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.utime(temp, ns=(time.time_ns(), item.mtime_ns))
        if _digest_of(temp) != item.digest:
            raise OSError("The NAS copy differs from the local file.")
        check()
        for delay in (*_BUSY_DELAYS, None):
            try:
                if os.name == "nt":
                    temp.rename(path)  # Windows refuses to replace an existing file.
                else:
                    os.link(temp, path)
                return
            except FileExistsError:
                return  # The backup was faster. The caller compares its content.
            except PermissionError as error:
                if delay is None or getattr(error, "winerror", None) not in _BUSY:
                    raise
                time.sleep(delay)
                check()
    finally:
        temp.unlink(missing_ok=True)


def _settle(target, item, verified, check, upload):
    """Return the NAS copy of one file. Send it only if neither place has it."""
    base = target.parent
    places = base / item.name, base / "_versions" / item.digest / item.name
    sent = 0
    for path in places:
        state = _matches(path, item, verified)
        if state is None and upload:
            _upload(path, item, check)
            sent = item.size
            state = _matches(path, item, verified)
        if state:
            return path, sent
        if state is None:
            break  # Not there yet. A later version of it cannot be expected either.
        # Another file has this name. It stays, and this one goes to its own version folder.
    raise DataNotReady(f'"{item.path.name}" is not complete on the NAS yet.')


def _load(path, target):
    try:
        value = read_json(path)
        if value["directory"] == str(target) and isinstance(value["files"], dict):
            return value["files"]
    except (OSError, ValueError, KeyError):
        pass
    return {}


def _save(path, value):
    data = encode(value)
    try:
        if path.read_bytes() == data:
            return
    except FileNotFoundError:
        pass
    write(path, data)


class Gate:
    """Make the files of all new versions available. ``confirm`` runs just before the index moves."""

    def __init__(self, config_path, rid, report, root, target, *, upload, check):
        self.config_path, self.rid, self.report = config_path, rid, report
        self.root, self.target, self.upload, self.check = root, target, upload, check
        self.placed = {}
        self.sent = self.bytes = 0

    def _handoff(self, state, revision, rows, problems):
        path = handoff_path(self.config_path, self.rid)
        value = dict(format="dptk-nas-handoff", schema=1, device=self.report.device, report_id=self.rid,
                     revision=revision, state=state, uploader="dptk" if self.upload else "backup",
                     target=str(self.target.parent), files=sorted(rows.values(), key=lambda r: (r["path"], r["sha256"])),
                     problems=problems)
        try:
            old = read_json(path)
            if {k: v for k, v in old.items() if k != "updated_utc"} == value:
                return
        except (OSError, ValueError):
            pass
        write(path, encode(dict(value, updated_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))))

    def prepare(self, model, known):
        rows, problems, items = {}, [], {}
        for row, version, stored in new_versions(self.report, model, known):
            self.check()
            try:
                files = _files(self.root, row, version, stored)
            except DataNotReady as error:
                if _lost(self.root, row, stored):
                    continue
                problems.append(dict(figure=row["id"], reason=str(error)))
                continue
            for item in files:
                # One shared sidecar may be read twice while it grows. Keep both contents.
                key = item.name, item.digest
                items[key] = item
                rows[key] = dict(path=item.name, sha256=item.digest, size=item.size, state=PENDING)
        if not items and not problems:
            return
        # Durable before the first transfer: the backup can see what is on its way.
        self._handoff(PENDING, model["revision"], rows, problems)
        cache = _cache_path(self.config_path, self.rid)
        verified = _load(cache, self.target)
        failure = None
        for key, item in items.items():
            self.check()
            try:
                path, sent = _settle(self.target, item, verified, self.check, self.upload)
            except (DataNotReady, OSError) as error:
                failure = failure or error
                problems.append(dict(file=item.name, reason=(str(error) if isinstance(error, DataNotReady)
                                                             else type(error).__name__)))
                continue
            self.sent += sent > 0
            self.bytes += sent
            self.placed[path] = verified[str(path)]
            rows[key].update(state=READY, remote=path.relative_to(self.target.parent).as_posix())
        # Remember only current files, so the record does not grow without limit.
        _save(cache, dict(directory=str(self.target), files={str(p): verified[str(p)] for p in self.placed}))
        self._handoff(PENDING if problems else READY, model["revision"], rows, problems)
        if isinstance(failure, OSError):
            raise failure
        if problems:
            raise DataNotReady(f"{len(problems)} results are not complete on the NAS yet. {problems[0]['reason']} "
                               "The previous NAS report was kept.")

    def confirm(self):
        for path, (digest, stamp) in self.placed.items():
            # The backup may link equal files, which changes the stamp but not the content.
            if _stamp(path) != stamp and _digest_of(path) != digest:
                raise DataNotReady(f'"{path.name}" changed on the NAS. The previous NAS report was kept.')
