"""Lightweight PL source discovery and saved-processing metadata lookup."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import List, Sequence

from core.file_ops import _nat_key
from core.load_cancellation import check_load_cancelled
from core.source_identity import SourceIdentityIndex


def list_pl_source_files(folder: str, *, stats=None) -> List[str]:
    """Return raw PL inputs plus saved PL DAT results as portable paths."""
    root = Path(folder)
    names = set()
    # Windows directory enumeration already returns the size and timestamps.
    # Keep them for the picker instead of reopening every file for a stat.
    raw = {".csv", ".xlsx", ".dat"}
    pending = [(root, "", raw, False), (root / "Initial Data", "Initial Data/", raw, True),
               (root / "Processed Data" / "PL", "Processed Data/PL/", {".dat"}, True)]
    while pending:
        directory, prefix, suffixes, recursive = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    check_load_cancelled()
                    name = prefix + entry.name
                    try:
                        if recursive and entry.is_dir(follow_symlinks=False):
                            pending.append((entry.path, name + "/", suffixes, True))
                        elif os.path.splitext(entry.name)[1].lower() in suffixes and entry.is_file():
                            if stats is not None:
                                stats[name] = entry.stat()
                            names.add(name)
                    except OSError:
                        continue
        except OSError:
            continue
    return sorted(names, key=_nat_key)


_PL_SOURCE_MARKER_RE = re.compile(
    r"(?:^|[_\-\s])(?P<kind>PL|REF)(?=$|[_\-\s])"
    r"|(?P<temperature>\d+(?:\.\d+)?)K(?P<attached>PL|REF)(?=$|[_\-\s])",
    re.IGNORECASE,
)


def classify_pl_source(source: str | Path) -> str:
    """Classify a raw PL filename conservatively as PL, REF, or Unknown."""
    suffix = Path(source).suffix.lower()
    if suffix == ".dat":
        return "DAT"
    if suffix not in {".csv", ".xlsx"}:
        return "Unknown"
    kinds = {
        (match.group("kind") or match.group("attached")).upper()
        for match in _PL_SOURCE_MARKER_RE.finditer(Path(source).stem)
    }
    return next(iter(kinds)) if len(kinds) == 1 else "Unknown"


def discover_pl_processing_status(
    experiment_root: str | Path, sources: Sequence[str], *,
    ambiguous_sources: set[str] | None = None,
) -> dict[str, str]:
    """Map raw PL sources to the newest matching export-metadata timestamp."""
    root = Path(experiment_root)
    metadata_root = root / "Processed Data" / "PL"
    if not metadata_root.is_dir():
        return {}
    raw_sources = [
        str(source)
        for source in sources
        if not str(source).replace("\\", "/").casefold().startswith("processed data/pl/")
    ]
    index = SourceIdentityIndex(root, raw_sources)
    status: dict[str, str] = {}
    ambiguous: set[str] = set()
    try:
        metadata_files = metadata_root.rglob("*.metadata.json")
        for metadata_path in metadata_files:
            check_load_cancelled()
            try:
                payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            workflow = str(payload.get("workflow", payload.get("operation", ""))).casefold()
            if workflow != "pl":
                continue
            created = str(payload.get("created_utc", "")).strip()
            if not created:
                try:
                    created = datetime.fromtimestamp(
                        metadata_path.stat().st_mtime, timezone.utc
                    ).isoformat()
                except OSError:
                    created = "processed"
            descriptors = payload.get("sources", payload.get("inputs", []))
            if not isinstance(descriptors, list):
                continue
            for descriptor in descriptors:
                if not isinstance(descriptor, dict):
                    continue
                matched, uncertain = index.match(
                    relative_path=str(descriptor.get("source_relative_path", "")),
                    path=str(descriptor.get("source_path", descriptor.get("path", ""))),
                    legacy_name=str(descriptor.get("name", descriptor.get("source_file", descriptor.get("filename", "")))),
                )
                ambiguous.update(uncertain)
                if matched is not None and created > status.get(matched, ""):
                    status[matched] = created
    except OSError:
        return status
    ambiguous.difference_update(status)
    if ambiguous_sources is not None:
        ambiguous_sources.update(ambiguous)
    return status
