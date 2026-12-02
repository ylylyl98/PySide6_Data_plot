"""Coherent Compare measurement groups with their saved-history status.

The Compare workspace and the shared source picker both list the same groups.
Keeping the rules here means they cannot drift apart, and lets either caller
run them on a worker thread: nothing in this module touches Qt.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

from core.compare_history import compare_history_for_selection
from core.source_identity import SourceIdentityIndex

CHANNELS = ("KK", "KKp", "KpK", "KpKp")


def read_compare_records(root: str | Path, check: Callable[[], None] | None = None) -> list[dict]:
    """Read the saved Compare export records below ``Processed Data``."""
    records: list[dict] = []
    processed = Path(root) / "Processed Data"
    if not processed.is_dir():
        return records
    for path in processed.rglob("*.metadata.json"):
        if check is not None:
            check()
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if isinstance(record, dict) and str(record.get("operation", record.get("workflow", ""))).casefold().startswith("compare/"):
            records.append(record)
    return records


def history_mapping(mapping: dict[str, str], wanted: Iterable[str]) -> dict[str, str]:
    """Keep the channels whose saved history matters for the active view."""
    return {key: mapping[key] for key in wanted if key in mapping}


def history_uncertain(records: Sequence[dict], mapping: dict[str, str], index: SourceIdentityIndex, *, vp: bool) -> bool:
    """Return whether legacy basename evidence makes this mapping ambiguous."""
    for record in records:
        operation = str(record.get("operation", record.get("workflow", "")))
        if not operation.casefold().startswith("compare/") or (operation.casefold() == "compare/vp") != vp:
            continue
        processing = record.get("processing", {})
        combo = processing.get("compare_source_mapping") if isinstance(processing, dict) else None
        if isinstance(combo, dict):
            descriptors = {str(key): str(value) for key, value in combo.items() if key in mapping and value}
        else:
            channel = operation.split("/", 1)[1]
            descriptors = {}
            for descriptor in record.get("sources", ()) if isinstance(record.get("sources", ()), list) else ():
                if not isinstance(descriptor, dict):
                    continue
                role = str(descriptor.get("role", ""))
                role = role.removeprefix("source_") if vp else channel if role == "source" else role
                if role in mapping:
                    descriptors[role] = descriptor
        for key, recorded in descriptors.items():
            kwargs = (dict(relative_path=str(recorded.get("source_relative_path", "")),
                           path=str(recorded.get("source_path", recorded.get("path", ""))),
                           legacy_name=str(recorded.get("name", recorded.get("filename", ""))))
                      if isinstance(recorded, dict) else dict(legacy_name=str(recorded)))
            matched, uncertain = index.match(**kwargs)
            if matched is None and mapping[key] in uncertain:
                return True
    return False


def compare_group_rows(
    folder: str | Path,
    candidates: Sequence[str],
    records: Sequence[dict],
    modified: dict[str, float],
    *,
    vp: bool,
    wanted: Iterable[str],
    groups: Sequence,
    index: SourceIdentityIndex | None = None,
) -> list[dict]:
    """Describe each coherent group, newest first.

    ``groups`` is the result of ``group_compare_sources`` for ``candidates``;
    callers pass it in so they can cache that filename-only step.
    """
    folder = str(folder)
    wanted = tuple(wanted)
    if index is None:
        index = SourceIdentityIndex(folder, candidates)
    view = "VP" if vp else "Intensity"
    rows: list[dict] = []
    for group in groups:
        mapping = history_mapping(group.mapping, wanted)
        matches = compare_history_for_selection(records, folder, mapping, view=view, sources=index)
        status = ("unknown" if len(mapping) < 2 else
                  "processed" if any(item.get("history_scope") == "combination" for item in matches)
                  else "mixed" if matches else "unknown" if history_uncertain(records, mapping, index, vp=vp) else "new")
        stamp = max((modified.get(name, 0.) for name in group.sources), default=0.)
        label = group.label.rsplit(" / ", 1)[-1]
        parent = Path(group.sources[0]).parent if group.sources else None
        if parent is not None and str(parent).casefold() != folder.casefold():
            label = parent.name + " / " + label
        rows.append(dict(key=group.key, label=label, fullLabel=group.label, sources=list(group.sources),
            mapping=dict(group.mapping), duplicates=dict(group.duplicates), status=status,
            modified=stamp, modifiedText=datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M") if stamp else "date unavailable"))
    rows.sort(key=lambda row: -row["modified"])
    return rows
