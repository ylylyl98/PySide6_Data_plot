"""Lightweight Megasweep inventory; numerical validation happens on load."""
from __future__ import annotations

import csv
import os
from pathlib import Path

from core.load_cancellation import check_load_cancelled
from core.spectral_header import parse_spectral_column_name


_EXCLUDED = {"processed data", ".git", ".venv", "build", "dist", "archive", "__pycache__"}


def _allowed_directory(name):
    return name.casefold() not in _EXCLUDED and not name.startswith(".") and not name.casefold().endswith("_outputs")


def source_paths(folder, recursive=True, *, stats=None, watch_dirs=None):
    root = Path(folder).resolve()
    pending = [str(root)]
    while pending:
        directory = pending.pop()
        files = []
        try:
            with os.scandir(directory) as entries:
                if watch_dirs is not None:
                    watch_dirs.append(directory)
                for entry in entries:
                    check_load_cancelled()
                    try:
                        if entry.is_dir():
                            if recursive and _allowed_directory(entry.name) and not entry.is_symlink():
                                pending.append(entry.path)
                        elif entry.name.lower().endswith(".csv"):
                            path = Path(entry.path)
                            if stats is not None:
                                stats[path] = entry.stat()
                            files.append(path)
                    except OSError:
                        continue
        except OSError:
            continue
        yield from sorted(files, key=lambda path: path.name)


def inventory(folder, cancellation=None, *, recursive=True, watch_dirs=None):
    root = Path(folder).resolve()
    rows = []
    stats = {}
    for path in source_paths(root, recursive=recursive, stats=stats, watch_dirs=watch_dirs):
        if cancellation:
            cancellation.check()
        stat = stats.pop(path)
        rows.append([path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns])
    return sorted(rows)


def scan(folder, cancellation=None, *, recursive=True):
    root = Path(folder).resolve()
    rows = []
    watch_dirs = []
    for relative, size, modified_ns in inventory(root, cancellation, recursive=recursive, watch_dirs=watch_dirs):
        if cancellation:
            cancellation.check()
        path = root / relative
        kind, detail = "CSV", "CSV candidate; compatibility is validated when loaded."
        try:
            with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
                # Header discovery is bounded and never reads the numerical matrix.
                for _ in range(100):
                    line = handle.readline(1024 * 1024)
                    if not line:
                        break
                    if not line.strip() or line.lstrip().startswith("#"):
                        continue
                    columns = next(csv.reader([line]))
                    spectral = 0
                    for column in columns:
                        value = parse_spectral_column_name(column)
                        spectral += int(value is not None and value > 0)
                    kind = "Optical" if spectral >= 2 else "Transport"
                    detail = (f"{spectral} spectral channels" if spectral >= 2 else "Scalar CSV candidate")
                    detail += " · " + ", ".join(columns[:6])
                    break
        except OSError:
            detail = "File unavailable; retry after acquisition releases it."
        rows.append(dict(id=str(path.resolve()), source=relative, name=path.name, kind=kind,
                         status="unknown", saved=False, modified=modified_ns / 1e9, size=size,
                         processedAt="", background=False, detail=detail))
    return dict(files=sorted(rows, key=lambda row: (-row["modified"], row["source"].casefold())),
                groups=[], sources=(), watch_dirs=watch_dirs)
