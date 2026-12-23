"""Separate immutable DRR source inspections from saved-result history overlays."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from core.drr_sources import (
    DrrSource, DrrSourceCache, discover_drr_sources, drr_history_store, drr_source_paths,
    refresh_drr_source_history,
    preview_drr_sources,
)
from core.drr_inventory import drr_source_rows, fresh_metadata_listings, metadata_file_entries
from core.load_cancellation import check_load_checkpoint
from core.resolved_paths import remember_plain_files, resolved_path_scope
from core.source_catalog_cache import SourceCatalogCache


def drr_raw_inventory(folder: str | Path, *, include_all: bool = False) -> list[list[object]]:
    root = Path(folder).resolve()
    if not root.is_dir():
        raise OSError(f"Source directory is unavailable: {root}")
    plain = set()
    # Discovery keeps lexical inventory paths rooted at the experiment,
    # including supported directory and file aliases.
    records = drr_source_rows(root, include_all=include_all, plain_files=plain)
    # The listing already tells links from regular files; the rest of this
    # scan need not ask for each regular file's final name again.
    remember_plain_files(plain)
    return records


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
    defer_write: Callable[[Callable[[], None]], None] | None = None,
) -> list[DrrSource]:
    """Preview persisted history, then update only the layer that changed.

    With ``defer_write`` the caller persists rebuilt layers after it has shown
    the result; each job writes a snapshot already checked against its inventory.
    """
    root = Path(folder).resolve()
    suffix = "-all" if include_all else ""
    initial_raw_inventory = None

    listed = False

    def history_inventory():
        nonlocal initial_raw_inventory, listed
        if listed:
            # The check after a rebuild must see what changed meanwhile.
            fresh_metadata_listings()
        listed = True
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
        sources = raw.refresh(build_raw, force=force, defer_write=defer_write)
        return refresh_drr_source_history(root, sources)

    # Discovery, history and composite markers name the same files.
    with resolved_path_scope(), drr_history_store(cache_root, defer_write=defer_write):
        return history.refresh(build_history, force=force, publish_cached=publish_cached,
                               defer_write=defer_write)
