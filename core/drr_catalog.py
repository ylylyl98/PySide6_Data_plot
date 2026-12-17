"""Separate immutable DRR source inspections from saved-result history overlays."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from core.drr_sources import (
    DrrSource, DrrSourceCache, discover_drr_sources, drr_history_store, drr_source_paths,
    refresh_drr_source_history,
    preview_drr_sources,
)
from core.drr_inventory import metadata_file_entries
from core.load_cancellation import check_load_checkpoint
from core.resolved_paths import resolved_path_scope
from core.source_catalog_cache import SourceCatalogCache


def drr_raw_inventory(folder: str | Path, *, include_all: bool = False) -> list[list[object]]:
    root = Path(folder).resolve()
    if not root.is_dir():
        raise OSError(f"Source directory is unavailable: {root}")
    records = []
    stats = {}
    root_depth = len(root.parts)
    for path in drr_source_paths(root, include_all=include_all, stats=stats):
        check_load_checkpoint()
        stat = stats.get(path) or path.stat()
        # Discovery keeps lexical inventory paths rooted at the experiment,
        # including supported directory and file aliases.
        records.append(["/".join(path.parts[root_depth:]), stat.st_size, stat.st_mtime_ns])
    return sorted(records)


def drr_history_inventory(folder: str | Path, *, include_all: bool = False) -> list[list[object]]:
    """Metadata plus raw identity; PNG/DAT writes do not invalidate this layer."""
    root = Path(folder).resolve()
    records = drr_raw_inventory(root, include_all=include_all)
    history = root / "Processed Data" / "DRR"
    if history.is_dir():
        for parts, entry, _ in metadata_file_entries(history, check_load_checkpoint):
            if entry.is_file():
                stat = entry.stat()
                records.append(["/".join(("Processed Data", "DRR", *parts)), stat.st_size, stat.st_mtime_ns])
    return sorted(records)


def load_drr_catalog(
    folder: str | Path,
    cache: DrrSourceCache,
    *,
    force: bool = False,
    include_all: bool = False,
    parallel_inspection: bool = False,
    cache_root: str | Path | None = None,
    publish_cached: Callable[[list[DrrSource]], None] | None = None,
    publish_inventory: Callable[[list[DrrSource]], None] | None = None,
) -> list[DrrSource]:
    """Preview persisted history, then update only the layer that changed."""
    root = Path(folder).resolve()
    suffix = "-all" if include_all else ""
    initial_raw_inventory = None

    def history_inventory():
        nonlocal initial_raw_inventory
        records = drr_history_inventory(root, include_all=include_all)
        if initial_raw_inventory is None:
            initial_raw_inventory = [row for row in records if not row[0].casefold().endswith(".metadata.json")]
        return records

    def raw_inventory():
        nonlocal initial_raw_inventory
        if initial_raw_inventory is not None:
            # Use the raw part of the outer layer's initial inventory once.
            # Subsequent checks read the filesystem again before persisting.
            records, initial_raw_inventory = initial_raw_inventory, None
            check_load_checkpoint()
            return records
        return drr_raw_inventory(root, include_all=include_all)

    raw = SourceCatalogCache(str(root), "DRR-raw-v3-composite" + suffix,
                             cache_root=cache_root, inventory_provider=raw_inventory)
    history = SourceCatalogCache(str(root), "DRR-history-v3-composite" + suffix,
                                 cache_root=cache_root, inventory_provider=history_inventory)

    def build_raw():
        # Avoid loading the much larger per-file inspection cache on a hit in
        # either catalog layer. A forced refresh still reuses valid inspections.
        cache.load()
        try:
            if publish_inventory is not None:
                publish_inventory(preview_drr_sources(root, include_all=include_all, cache=cache))
            return discover_drr_sources(root, cache=cache, include_history=False,
                                        include_all=include_all, parallel_inspection=parallel_inspection)
        finally:
            # Closing or superseding a scan must not discard completed files.
            # A full inventory is certified separately only after discovery ends.
            cache.save(only_dirty=True)

    def build_history():
        sources = raw.refresh(build_raw, force=force)
        return refresh_drr_source_history(root, sources)

    # Discovery, history and composite markers name the same files.
    with resolved_path_scope(), drr_history_store(cache_root):
        return history.refresh(build_history, force=force, publish_cached=publish_cached)
