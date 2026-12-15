"""MCD source paths and saved-processing metadata without scientific imports."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import List

from collections import OrderedDict
from threading import RLock

from core.file_ops import _nat_key, list_root_csvs
from core.source_identity import SourceIdentityIndex


# Every picker scan used to parse all saved-settings files again, twice. Keep
# only the fields the history lookups read, for the exact file version seen.
_HISTORY_FIELDS = ("workflow", "sources", "source_relative_path", "source_path", "source_file",
                   "filename", "created_utc", "windows", "mcd_b")
_HISTORY_SETTINGS: OrderedDict = OrderedDict()
_HISTORY_SETTINGS_LOCK = RLock()


def read_history_settings(path: str | Path) -> dict | None:
    """Return the history fields of one saved-settings file; treat as read-only.

    ``None`` means the file does not hold a JSON object. Errors are raised as
    by reading and decoding the file directly.
    """
    path = Path(path)
    stat = path.stat()
    key, signature = str(path), (stat.st_mtime_ns, stat.st_size)
    with _HISTORY_SETTINGS_LOCK:
        cached = _HISTORY_SETTINGS.get(key)
        if cached is not None and cached[0] == signature:
            _HISTORY_SETTINGS.move_to_end(key)
            return cached[1]
    payload = json.loads(path.read_text(encoding="utf-8"))
    fields = {name: payload[name] for name in _HISTORY_FIELDS if name in payload} if isinstance(payload, dict) else None
    with _HISTORY_SETTINGS_LOCK:
        _HISTORY_SETTINGS[key] = (signature, fields)
        _HISTORY_SETTINGS.move_to_end(key)
        while len(_HISTORY_SETTINGS) > 8192:
            _HISTORY_SETTINGS.popitem(last=False)
    return fields


def list_mcd_csv_files(folder: str) -> List[str]:
    """Return MCD acquisition CSVs, preferring the dedicated ``mcd`` folder.

    Acquisition writes MCD sweeps below ``<experiment>/mcd``.  Relative paths
    are returned so the existing loaders and export metadata remain portable.
    Root-level CSVs are retained as a fallback for older experiment folders.
    """
    root = Path(folder)
    if not root.exists() or not root.is_dir():
        return []
    try:
        mcd_roots = [
            child
            for child in root.iterdir()
            if child.is_dir() and child.name.casefold() == "mcd"
        ]
        candidates = [
            path
            for mcd_root in mcd_roots
            for path in mcd_root.rglob("*.csv")
            if path.is_file()
        ]
    except OSError:
        candidates = []
    if not candidates:
        return list_root_csvs(folder)
    names = {path.relative_to(root).as_posix() for path in candidates}
    return sorted(names, key=_nat_key)


def discover_mcd_processing_status(
    experiment_root: str | Path,
    sources: list[str] | tuple[str, ...],
    *, ambiguous_sources: set[str] | None = None,
) -> dict[str, str]:
    """Map raw MCD sources to the newest matching saved-analysis timestamp."""
    from core.load_cancellation import check_load_cancelled

    root = Path(experiment_root)
    metadata_root = root / "Processed Data" / "MCD"
    if not metadata_root.is_dir():
        return {}
    identities = SourceIdentityIndex(root, sources)
    status: dict[str, str] = {}
    ambiguous: set[str] = set()
    try:
        settings_files = metadata_root.rglob("*_MCD_settings*.json")
        for settings_path in settings_files:
            check_load_cancelled()
            try:
                payload = read_history_settings(settings_path)
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            if str(payload.get("workflow", "")).casefold() != "mcd":
                continue
            descriptor = payload.get("sources", [])
            if isinstance(descriptor, list) and descriptor:
                descriptor = next((item for item in descriptor if isinstance(item, dict) and str(item.get("role", "")).casefold() == "measurement"), {})
            elif not isinstance(descriptor, dict):
                descriptor = {}
            matched, uncertain = identities.match(
                relative_path=str(payload.get("source_relative_path", descriptor.get("source_relative_path", "") if descriptor else "")),
                path=str(payload.get("source_path", descriptor.get("source_path", "") if descriptor else "")),
                legacy_name=str(payload.get("source_file", descriptor.get("source_file", descriptor.get("filename", "")) if descriptor else payload.get("filename", ""))),
            )
            ambiguous.update(uncertain)
            if matched is None:
                continue
            created = str(payload.get("created_utc", "")).strip()
            if not created:
                try:
                    created = datetime.fromtimestamp(
                        settings_path.stat().st_mtime, timezone.utc
                    ).isoformat()
                except OSError:
                    created = "processed"
            if created > status.get(matched, ""):
                status[matched] = created
    except OSError:
        return status
    ambiguous.difference_update(status)
    if ambiguous_sources is not None:
        ambiguous_sources.update(ambiguous)
    return status
