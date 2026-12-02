"""Conservative readers for existing Compare export metadata."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from core.source_identity import SourceIdentityIndex


def _same_source(index: SourceIdentityIndex, expected: str, recorded: str) -> bool:
    normalize = lambda value: str(value).replace("\\", "/").casefold()
    if normalize(expected) == normalize(recorded):
        return True
    path_text = str(recorded)
    matched, _uncertain = index.match(
        relative_path=path_text if "/" in path_text.replace("\\", "/") and not Path(path_text).is_absolute() else "",
        path=path_text if Path(path_text).is_absolute() else "",
        legacy_name=path_text,
    )
    return matched is not None and normalize(matched) == normalize(expected)


def _source_from_descriptor(index: SourceIdentityIndex, descriptor: dict) -> str | None:
    matched, _uncertain = index.match(
        relative_path=str(descriptor.get("source_relative_path", "")),
        path=str(descriptor.get("source_path", descriptor.get("path", ""))),
        legacy_name=str(descriptor.get("name", descriptor.get("filename", ""))),
    )
    return matched


def _record_sources(record: dict, index: SourceIdentityIndex) -> dict[str, str]:
    # Resolved roles depend only on the record and the candidates, so one index
    # answers every mapping checked against it.  The record is kept beside the
    # result so its id cannot be reused while the entry is alive.
    cached = index.memo.get(("compare_record_sources", id(record)))
    if cached is not None and cached[0] is record:
        return cached[1]
    result: dict[str, str] = {}
    index.memo[("compare_record_sources", id(record))] = (record, result)
    descriptors = record.get("sources", record.get("inputs", []))
    if not isinstance(descriptors, list):
        return result
    for descriptor in descriptors:
        if not isinstance(descriptor, dict):
            continue
        role = str(descriptor.get("role", ""))
        source = _source_from_descriptor(index, descriptor)
        if source is not None:
            result[role] = source
    return result


def compare_history_for_selection(
    records: Sequence[dict],
    experiment_root: str | Path,
    mapping: dict[str, str],
    *,
    view: str,
    sources: Sequence[str] | SourceIdentityIndex = (),
) -> list[dict]:
    """Return saved Compare records relevant to the active mapping/view.

    Records with future ``processing.compare_source_mapping`` prove a matching
    combination. Legacy per-panel records are retained with an explicit
    ``individual_panel`` scope and never prove a combined selection.

    ``sources`` may be a prebuilt :class:`SourceIdentityIndex` when many
    mappings are checked against the same candidates.
    """
    active = {str(key): str(value) for key, value in mapping.items() if value}
    if isinstance(sources, SourceIdentityIndex) and sources.covers(active.values()):
        index = sources
    else:
        names = sources.sources if isinstance(sources, SourceIdentityIndex) else map(str, sources)
        index = SourceIdentityIndex(experiment_root, list(dict.fromkeys([*names, *active.values()])))
    wanted_view = "VP" if str(view).casefold() in {"vp", "valley polarization"} else "Intensity"
    matches: list[dict] = []
    for raw in records:
        if not isinstance(raw, dict):
            continue
        operation = str(raw.get("operation", raw.get("workflow", "")))
        if operation.casefold() == "pl" or not operation.casefold().startswith("compare/"):
            continue
        processing = raw.get("processing", {})
        if not isinstance(processing, dict):
            processing = {}
        record_view = "VP" if operation.casefold() == "compare/vp" else "Intensity"
        if record_view != wanted_view:
            continue
        record_sources = _record_sources(raw, index)
        combo = processing.get("compare_source_mapping")
        if isinstance(combo, dict):
            combo = {str(key): str(value) for key, value in combo.items() if value}
            if wanted_view == "VP":
                if active.get("KK") and active.get("KKp") and all(
                    key in combo and _same_source(index, active[key], combo[key])
                    for key in ("KK", "KKp")
                ):
                    result = dict(raw); result["history_scope"] = "combination"; matches.append(result)
            elif active and all(
                key in combo and _same_source(index, active[key], combo[key])
                for key in active
            ):
                result = dict(raw); result["history_scope"] = "combination"; matches.append(result)
            continue
        # Legacy VP records have role-specific source descriptors and are safe
        # to match only as an exact same-record pair.
        if wanted_view == "VP":
            if active.get("KK") and active.get("KKp") and record_sources.get("source_KK") == active.get("KK") and record_sources.get("source_KKp") == active.get("KKp"):
                result = dict(raw); result["history_scope"] = "combination"; matches.append(result)
            continue
        channel = operation.split("/", 1)[1]
        expected = active.get(channel)
        if expected and record_sources.get("source") == expected:
            result = dict(raw); result["history_scope"] = "individual_panel"; result["channel"] = channel; matches.append(result)
    return matches
