"""Megasweep inventory. Two-dimensional scans are told apart by a few rows of each table."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import time

from core.load_cancellation import check_load_cancelled
from core.megasweep.scan_table import Peek, is_map, is_no_scan, planned_size, scan_key
from core.spectral_header import parse_spectral_column_name


_EXCLUDED = {"processed data", "processed_data", ".git", ".venv", "build", "dist", "archive", "__pycache__"}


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


def is_recent(modified):
    """Whether a table can still be growing. Clocks of network drives differ a little."""
    return time.time() - modified < 3600


def inventory(folder, cancellation=None, *, recursive=True, watch_dirs=None):
    root = Path(folder).resolve()
    rows = []
    stats = {}
    for path in source_paths(root, recursive=recursive, stats=stats, watch_dirs=watch_dirs):
        if cancellation:
            cancellation.check()
        stat = stats.pop(path)
        relative = path.relative_to(root).as_posix()
        if is_recent(stat.st_mtime) and not is_no_scan(relative):
            # Windows lists the former size of a file for as long as its writer keeps it open.
            try:
                stat = os.stat(path)
            except OSError:
                pass
        rows.append([relative, stat.st_size, stat.st_mtime_ns])
    return sorted(rows)


def _inspect(path):
    """(kind, detail, run) of one table: Optical is a spectral map, Transport a scalar table, Other neither."""
    try:
        peek = Peek(path)
    except (OSError, ValueError):
        return "CSV", "File unavailable; retry after acquisition releases it.", ""
    spectral = sum((value := parse_spectral_column_name(name)) is not None and value > 0 for name in peek.columns)
    scalars = [name for name in peek.columns if parse_spectral_column_name(name) is None]
    if spectral >= 2:
        found = is_map(peek)
        if found is None and len(scalars) >= 2:
            # Unknown column names. The record of the acquisition says what was scanned.
            from core.megasweep.acquisition import record_of
            found = record_of(path).get("type") == "gate_map_2d"
        kind = "Optical" if found else "Other"
    else:
        kind = "Transport" if peek.columns else "CSV"
    detail = f"{spectral} spectral channels" if spectral >= 2 else "Scalar CSV candidate"
    run = peek.rows[0][peek.columns.index("run_id")] if peek.rows and "run_id" in peek.columns else ""
    return kind, " · ".join([detail, ", ".join(scalars[:6])]), run


def _row(root, relative, size, modified_ns, found):
    """One picker row. Without ``found`` only the name is known."""
    path = root / relative
    if is_no_scan(relative):
        kind, detail, run = "Other", "Reference or point record", ""
    else:
        kind, detail, run = found or ("Optical" if planned_size(path.name) else "Other", "Checking file details…", "")
    return dict(id=str(path), source=relative, name=path.name, kind=kind,
                status="unknown" if found else "checking", saved=False, modified=modified_ns / 1e9, size=size,
                processedAt="", background=False, detail=detail, run=run)


def _arrange(rows):
    """Newest first, with the tables of all detectors of one scan next to each other."""
    from core.megasweep.acquisition import detector
    scans = {}
    for row in rows:
        folder = row["source"].rpartition("/")[0]
        if row["kind"] == "Optical":
            row["channel"] = detector(row["name"])
            key = folder, scan_key(row["name"]), row["run"]
        else:
            key = row["source"]
        row["scan"], row["group"] = folder, str(key)
        scans.setdefault(key, []).append(row)
    ordered = []
    for members in sorted(scans.values(), key=lambda m: (-max(r["modified"] for r in m), m[0]["source"].casefold())):
        members.sort(key=lambda row: row["name"].casefold(), reverse=True)
        for row in members:
            others = [r.get("channel") or r["name"] for r in members if r is not row]
            size = " × ".join(map(str, planned_size(row["name"]))) if row["kind"] == "Optical" else ""
            row["scan"] = " · ".join(filter(None, (row["scan"], size, "Same scan: " + ", ".join(others) if others else "")))
        ordered += members
    return ordered


def _load_cache(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data["files"] if data["version"] == 1 else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _store_cache(path, files):
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(dict(version=1, files=files)), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass  # The next look reads the headers again.


def scan(folder, cancellation=None, *, recursive=True, rows=None, cache_path=None, publish=None):
    """List the tables below a folder.

    ``rows`` is an inventory taken just before. ``cache_path`` keeps what was found in unchanged files.
    ``publish`` receives the list while the rest is still being checked.
    """
    from time import monotonic
    root = Path(folder).resolve()
    if any(part.casefold() in ("processed data", "processed_data") for part in root.parts):
        rows = []  # Exports only.
    watch_dirs = [str(root)]
    if rows is None:
        watch_dirs = []
        rows = inventory(root, cancellation, recursive=recursive, watch_dirs=watch_dirs)
    known = _load_cache(cache_path) if cache_path else {}
    found, waiting = {}, []
    for relative, size, modified_ns in rows:
        saved = known.get(relative)
        if saved and saved[:2] == [size, modified_ns] and saved[2][0] != "CSV":
            found[relative] = saved[2]
        elif not is_no_scan(relative):
            waiting.append((relative, modified_ns))

    def listed():
        return _arrange([_row(root, *row, found.get(row[0])) for row in rows])

    # Newest first, with names that announce a map before all others.
    waiting.sort(key=lambda item: (not planned_size(item[0].rpartition("/")[2]), -item[1]))
    if waiting:
        shown = monotonic()
        if publish and found:
            publish(dict(files=listed(), groups=[], sources=()))
        # Most of the time is spent waiting for a network drive.
        pool = ThreadPoolExecutor(min(8, len(waiting)), thread_name_prefix="dptk-megasweep-peek")
        try:
            tasks = {pool.submit(_inspect, root / relative): relative for relative, _ in waiting}
            for task in as_completed(tasks):
                if cancellation:
                    cancellation.check()
                found[tasks[task]] = list(task.result())
                if publish and monotonic() - shown > 1:
                    publish(dict(files=listed(), groups=[], sources=()))
                    shown = monotonic()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if cache_path:
            _store_cache(cache_path, {name: [size, modified, found[name]] for name, size, modified in rows if name in found})
    return dict(files=listed(), groups=[], sources=(), watch_dirs=watch_dirs)
