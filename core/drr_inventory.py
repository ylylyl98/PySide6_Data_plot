"""DRR file discovery and filename hints, independent of numerical inspection."""
from __future__ import annotations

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


def is_background_name(name: str) -> bool:
    return bool(_BACKGROUND_TOKEN.search(Path(name).stem))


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


def metadata_file_entries(history: str | Path, check=None):
    """Find ``*.metadata.json`` below ``history`` as ``Path.rglob`` would.

    Yields ``(relative name parts, entry, entries of the same directory by
    normalized name)``. The directory listing already holds each size and
    modification time on Windows, so callers need no per-file ``stat`` call.
    """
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


def drr_source_paths(
    root: str | Path, *, include_all: bool = False, stats: dict[Path, os.stat_result] | None = None,
    plain_files: set[Path] | None = None,
) -> list[Path]:
    """List DRR inputs and optionally collect metadata and ordinary file paths."""
    experiment_root = Path(root).resolve()
    if not experiment_root.is_dir():
        return []
    candidates = set()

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
                    path = Path(entry.path)
                    if path not in candidates:
                        if stats is not None:
                            try:
                                stats[path] = entry.stat()
                            except OSError:
                                # Leave missing metadata for the caller's usual
                                # strict or best-effort stat handling.
                                pass
                        if plain_files is not None:
                            try:
                                leaf = entry.stat(follow_symlinks=False)
                            except OSError:
                                pass
                            else:
                                if S_ISREG(leaf.st_mode) and not (
                                        getattr(leaf, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
                                    plain_files.add(path)
                        candidates.add(path)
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
    return sorted(candidates)
