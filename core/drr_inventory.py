"""DRR file discovery and filename hints, independent of numerical inspection."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import os
from pathlib import Path
import re
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISREG

from core.load_cancellation import check_load_checkpoint
from core.measurement_names import split_group_and_sort_key


SUPPORTED_DRR_SUFFIXES = {".csv", ".xlsx"}
_BACKGROUND_TOKEN = re.compile(
    r"(?:^|[_\-\s])(?:[np]?back(?:ground)?\d*|bg\d*|dark|i0|reference|ref)"
    r"(?=$|[_\-\s(\[])",
    re.IGNORECASE,
)
_BN_NAME = re.compile(r'(?<![a-z0-9])bn[ _-]*back(?:ground)?(?=$|[^a-z])', re.I)
_ROLE = re.compile(
    r"(?<![A-Za-z0-9])(?P<role>[PN])back(?:ground)?\d*(?=$|[_\-\s(\[])",
    re.IGNORECASE,
)


# A catalog check asks about every file name again; the answers never change.
@lru_cache(maxsize=16384)
def is_background_name(name: str) -> bool:
    return bool(_BACKGROUND_TOKEN.search(Path(name).stem))


@lru_cache(maxsize=16384)
def measurement_group_key(name: str) -> str:
    key, _sort = split_group_and_sort_key(Path(name).name)
    key = re.sub(
        r"(?:[_\-](?:run|scan|repeat|part)\d+)$",
        "",
        key,
        flags=re.IGNORECASE,
    )
    return key.strip(" _-") or Path(name).stem


def is_measured_bn_name(filename) -> bool:
    """Recognize BNback/BNbackground tokens, including 'BN back'."""
    return bool(_BN_NAME.search(Path(str(filename)).stem))


def detect_pn_role(filename: str | Path) -> str | None:
    """Recognize explicit Pback/Pbackground or Nback/Nbackground tokens.

    BNbackground, a position such as p2n1, and ambiguous names containing both
    role tokens are deliberately not accepted.
    """
    roles = {match.group("role").upper() for match in _ROLE.finditer(Path(filename).stem)}
    return next(iter(roles)) if len(roles) == 1 else None


_METADATA_LISTINGS: ContextVar[dict | None] = ContextVar("drr_metadata_listings", default=None)


@contextmanager
def shared_metadata_listings():
    """Let the steps of one catalog check read a saved-results tree once.

    A check looks at the same tree for its inventory, its rows and its history
    stamp. Within this scope they share one listing until a step that has to
    see later changes calls ``fresh_metadata_listings``.
    """
    if _METADATA_LISTINGS.get() is not None:
        yield
        return
    token = _METADATA_LISTINGS.set({})
    try:
        yield
    finally:
        _METADATA_LISTINGS.reset(token)


def fresh_metadata_listings() -> None:
    """Make the next listing in this scope read the filesystem again."""
    known = _METADATA_LISTINGS.get()
    if known is not None:
        known.clear()


def metadata_file_entries(history: str | Path, check=None):
    """Find ``*.metadata.json`` below ``history`` as ``Path.rglob`` would.

    Yields ``(relative name parts, entry, entries of the same directory by
    normalized name)``. The directory listing already holds each size and
    modification time on Windows, so callers need no per-file ``stat`` call.
    """
    known = _METADATA_LISTINGS.get()
    if known is None:
        yield from _list_metadata_entries(history, check)
        return
    key = os.path.normcase(os.fspath(history))
    listing = known.get(key)
    if listing is None:
        # Only a complete listing is shared; a cancelled one raises above.
        listing = known[key] = list(_list_metadata_entries(history, check))
    yield from listing


def _list_metadata_entries(history, check=None):
    pending = [(os.fspath(history), ())]
    while pending:
        directory, parts = pending.pop()
        if check is not None:
            check()
        try:
            scanner = os.scandir(directory)
        except OSError:
            continue
        siblings = {}
        with scanner:
            for entry in scanner:
                try:
                    descend = entry.is_dir(follow_symlinks=False)
                except OSError:
                    descend = False
                if descend:
                    pending.append((entry.path, (*parts, entry.name)))
                siblings[os.path.normcase(entry.name)] = entry
        suffix = os.path.normcase(".metadata.json")
        for name, entry in siblings.items():
            if name.endswith(suffix):
                yield (*parts, entry.name), entry, siblings


def _drr_source_entries(experiment_root: Path, include_all: bool, found) -> None:
    """Pass the directory entry of every DRR input below ``experiment_root`` to ``found``."""

    def scan(directory, *, partition="", descend=False, missing_ok=False):
        selected = None
        children = []
        check_load_checkpoint()
        try:
            entries = os.scandir(directory)
        except (FileNotFoundError, NotADirectoryError):
            if missing_ok:
                return selected, children
            raise
        with entries:
            for entry in entries:
                check_load_checkpoint()
                if os.path.splitext(entry.name)[1].lower() in SUPPORTED_DRR_SUFFIXES and entry.is_file():
                    found(entry)
                    continue
                if partition and selected is None and entry.name.casefold() == partition and entry.is_dir():
                    selected = entry.path
                # As with Path.rglob, a directly selected partition may be a
                # symlink, but recursive discovery does not enter symlink dirs.
                if descend and entry.is_dir(follow_symlinks=False):
                    children.append(entry.path)
        return selected, children

    initial_root, _ = scan(experiment_root, partition="initial data")
    if initial_root is not None:
        ref_root, pending = scan(initial_root, partition="ref", descend=True)
        if not include_all and ref_root is not None:
            pending = [ref_root]
        while pending:
            # An acquisition folder can disappear between listing and opening it.
            _, children = scan(pending.pop(), descend=True, missing_ok=True)
            pending.extend(children)


def _plain_file(entry) -> bool:
    try:
        leaf = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return S_ISREG(leaf.st_mode) and not (getattr(leaf, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def drr_source_paths(
    root: str | Path, *, include_all: bool = False, stats: dict[Path, os.stat_result] | None = None,
    plain_files: set[Path] | None = None,
) -> list[Path]:
    """List DRR inputs and optionally collect metadata and ordinary file paths."""
    experiment_root = Path(root).resolve()
    if not experiment_root.is_dir():
        return []
    candidates = set()

    def found(entry):
        path = Path(entry.path)
        if path in candidates:
            return
        if stats is not None:
            try:
                stats[path] = entry.stat()
            except OSError:
                # Leave missing metadata for the caller's usual
                # strict or best-effort stat handling.
                pass
        if plain_files is not None and _plain_file(entry):
            plain_files.add(path)
        candidates.add(path)

    _drr_source_entries(experiment_root, include_all, found)
    return sorted(candidates)


def drr_source_rows(
    root: str | Path, *, include_all: bool = False, missing_ok: bool = False,
    plain_files: set[str] | None = None,
) -> list[list[object]]:
    """Inventory the files of ``drr_source_paths`` as sorted [name, size, mtime_ns].

    Names are relative to the resolved root with forward slashes. Working on
    the listed names alone keeps a recheck of a large experiment brief; a file
    that vanished is skipped with ``missing_ok`` and reported otherwise.
    """
    experiment_root = Path(root).resolve()
    if not experiment_root.is_dir():
        return []
    prefix = os.fspath(experiment_root)
    start = len(prefix) + (0 if prefix.endswith((os.sep, os.altsep or os.sep)) else 1)
    rows = []
    seen = set()

    def found(entry):
        path = entry.path
        identity = os.path.normcase(path)
        if identity in seen:
            return
        seen.add(identity)
        try:
            stat = entry.stat()
        except FileNotFoundError:
            if missing_ok:
                return
            raise
        if plain_files is not None and _plain_file(entry):
            plain_files.add(path)
        name = path[start:]
        rows.append([name.replace(os.sep, "/") if os.sep != "/" else name, stat.st_size, stat.st_mtime_ns])

    _drr_source_entries(experiment_root, include_all, found)
    rows.sort()
    return rows
