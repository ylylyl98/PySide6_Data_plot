"""File-system helpers for root-level CSV workflows.

These helpers intentionally avoid raising for routine UI actions so pages can
show user-friendly messages instead of stack traces.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List


def _nat_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def source_directory_stamp(folder, partition):
    """Detect additions between starting a folder scan and opening its picker."""
    root = Path(folder)
    stamps = []
    for directory in (root, root / partition):
        try:
            stamps.append(directory.stat().st_mtime_ns)
        except FileNotFoundError:
            stamps.append(None)
        except OSError:
            # A transient error cannot establish that a pending scan is current.
            return None
    return tuple(stamps)


def list_root_csvs(user_folder: str) -> List[str]:
    """Return CSV filenames in the folder root, naturally sorted."""
    p = Path(user_folder)
    if not p.exists() or not p.is_dir():
        return []
    try:
        return sorted([f.name for f in p.glob("*.csv")], key=_nat_key)
    except OSError:
        return []


def archive_all(user_folder: str, archive_name: str) -> int:
    """Move all root CSV files into `<user_folder>/<archive_name>`."""
    p = Path(user_folder)
    if not p.exists() or not p.is_dir():
        return 0
    dst_root = p / archive_name
    try:
        dst_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0

    n = 0
    try:
        root_csvs = list(p.glob("*.csv"))
    except OSError:
        return 0

    for f in root_csvs:
        try:
            f.replace(dst_root / f.name)
            n += 1
        except OSError:
            pass
    return n


def restore_all(user_folder: str, archive_name: str) -> int:
    """Move archived CSV files back to the folder root."""
    p = Path(user_folder)
    if not p.exists() or not p.is_dir():
        return 0

    src_root = p / archive_name
    if not src_root.exists() or not src_root.is_dir():
        return 0

    n = 0
    try:
        archived_csvs = list(src_root.glob("*.csv"))
    except OSError:
        return 0

    for f in archived_csvs:
        try:
            f.replace(p / f.name)
            n += 1
        except OSError:
            pass
    return n


def archive_selected(user_folder: str, file_names: List[str], archive_name: str) -> int:
    """Move selected root CSV files into `<user_folder>/<archive_name>`."""
    p = Path(user_folder)
    if not p.exists() or not p.is_dir():
        return 0
    dst_root = p / archive_name
    try:
        dst_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0

    n = 0
    seen = set()
    for name in file_names:
        try:
            nm = str(name).strip()
        except Exception:
            continue
        if not nm or nm in seen:
            continue
        seen.add(nm)
        if Path(nm).is_absolute() or Path(nm).name != nm or nm in {".", ".."}:
            continue
        src = p / nm
        if (not src.exists()) or (not src.is_file()):
            continue
        # Keep behavior conservative: move CSV-like names only.
        if src.suffix.lower() != ".csv":
            continue
        dst = dst_root / src.name
        if dst.exists():
            stem = dst.stem
            suf = dst.suffix
            k = 1
            while True:
                cand = dst_root / f"{stem}_{k:02d}{suf}"
                if not cand.exists():
                    dst = cand
                    break
                k += 1
        try:
            src.replace(dst)
            n += 1
        except OSError:
            pass
    return n
