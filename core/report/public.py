"""Read-only JSON projection of a report, independent of the host and transport."""

import math
import re

from . import acquisition, backgrounds, data_files, gate_maps, measured_light
from .render import _page_data


_IMAGE = re.compile(r"images/[a-f0-9]{64}\.png")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_WIDTH = re.compile(r" · (\d+(?:\.\d+)?)×$")
_PRIVATE = re.compile(
    r"(?i)(?:[a-z]:[/\\]|\\|(?:^|\s)(?:[~/]|\.\.?/)\S|://|(?:javascript|data|file|mailto):|<[/!?a-z][^>]*>)"
)


def _image(path):
    if not isinstance(path, str) or not _IMAGE.fullmatch(path):
        raise ValueError("Expected a content-addressed report image.")
    return path


def _text(value):
    return value if isinstance(value, str) and not _PRIVATE.search(value) else ""


def _name(value):
    if not isinstance(value, str) or "://" in value:
        return ""
    return _text(value.replace("\\", "/").rsplit("/", 1)[-1])


def _number(value, default=None):
    return value if type(value) in (int, float) and math.isfinite(value) else default


def _versions(row, versions):
    # Only ordinary DRR edits of one export share a known numerical source.
    # An average, re-export or replacement may have different data at each step.
    ordinary = (row.get("workflow") == "DRR" and not row.get("exports")
                and not row.get("average_id") and not row.get("kind")
                and all((v.get("average_count") or 0) in (0, 1) and not v.get("export_id")
                        and v.get("dat_sha256", row.get("dat_sha256")) == row.get("dat_sha256")
                        for v in [row, *row["versions"]]))
    for original, version in zip(row["versions"], versions, strict=True):
        version["src"] = _image(version["src"])
        if "full_src" in version:
            version["full_src"] = _image(version["full_src"])
        version["when"] = _text(version.get("when"))
        if "source" in version:
            version["source"] = _name(version["source"])
        if "average_count" in version:
            version["average_count"] = _number(version["average_count"], 0)
        # The latest export in an older multi-export card is still identifiable
        # when its exact archived PNG matches the row's numerical binding.
        matched_latest = (original is row["versions"][-1] and row.get("workflow") == "DRR"
                          and version["src"] == f'images/{row.get("png_sha256")}.png')
        digest = original.get("dat_sha256", row.get("dat_sha256") if ordinary or matched_latest else None)
        if isinstance(digest, str) and _DIGEST.fullmatch(digest):
            version["dat_sha256"] = digest
        if data_file := data_files.public(original.get("data_file")):
            version["data_file"] = dict(data_file, name=_name(data_file["name"]))
        if acquisition.WEBSITE_READY:
            version.update({k: v for k, v in (original.get("shg") or {}).items() if k in measured_light.SHG_FIELDS})
    return versions


def _projection(report, published=(), withheld=()) -> dict:
    """Return detached JSON values. No image reads, token creation or writes."""
    keep = set(published)
    grown = True
    while grown:  # The continuation of a published figure belongs to it.
        more = {row["id"] for row in report.data["figures"] if row.get("continues") in keep} - keep
        keep |= more
        grown = bool(more)
    model = report._page_model(keep, withheld)
    # Published figures keep their positions. New ones follow.
    place = {key: i for i, key in enumerate(published)}
    model["figures"].sort(key=lambda row: place.get(row["id"], len(place)))
    used = {row["section"] for row in model["figures"] if row["section"]}
    model["sections"] = [s for s in model["sections"] if s["title"] in used or s.get("anchor") in used]
    data = _page_data(model)
    result = {k: _text(data.get(k)) for k in ("report_id", "device", "title", "description")}
    if "status" in data:
        result["status"] = data["status"]
    if data.get("synced_utc"):
        result["synced_utc"] = _text(data["synced_utc"])
    result.update(format="dptk-report", schema=1, revision=_number(data["revision"], 0),
                  map=_image(data["map"]) if data["map"] else "", figures=[])
    if data["map"] and data["map"] == report.data.get("map_placeholder"):
        result["map_placeholder"] = True
    result["sections"] = [{k: _text(v) for k, v in s.items()} for s in data["sections"]]
    result["points"] = [
        dict(name=_text(p.get("name")), x=_number(p.get("x")), y=_number(p.get("y")),
             layers=[_text(layer) for layer in p.get("layers", [])])
        for p in data["points"]
    ]
    result["zh"] = {k: v for k, v in data.get("zh", {}).items() if _text(k) and _text(v)}
    newest_batches = gate_maps.newest_batches(model["figures"])
    for row, item in zip(model["figures"], data["figures"], strict=True):
        figure = {k: _text(item.get(k)) for k in (
            "id", "product", "workflow", "point", "position", "temperature", "field", "angle",
            "scan", "date", "title", "note", "section"
        )}
        product = figure["product"]
        figure["device"] = result["device"]
        if item.get("date_source") in ("acquisition", "filename", "modified_utc", "created_utc",
                                      "png_mtime", "csv_mtime"):
            figure["date_source"] = item["date_source"]
        width = _WIDTH.search(product)
        figure.update(kind=_WIDTH.sub("", product), width=float(width[1]) if width else 1,
                      priority=_number(item.get("priority")), average_count=_number(item.get("average_count"), 0),
                      source=_name(item.get("source")), versions=_versions(row, item["versions"]))
        if card := _text(item.get("card")):
            figure["card"] = card
        if earlier := _text(item.get("earlier_for")):
            figure["earlier_for"] = earlier
        if item.get("drr_background") in ("BN", "N", "P", "P+N", "First", "Last", "Fitted"):
            figure["drr_background"] = item["drr_background"]
        # Present only in automatic reports and for Megasweep. An unknown value has no key.
        figure.update({k: v for k, v in (row.get("acquisition") or {}).items() if k in acquisition.published()})
        figure.update({k: v for k, v in (row.get("gate_map") or {}).items() if k in gate_maps.FIELDS + gate_maps.NEW_FIELDS})
        if key := gate_maps.batch_key(row.get("gate_map") or {}):
            figure["slice_batch_latest"] = newest_batches[key] == (row["gate_map"].get("slice_batch_utc", ""), row["id"])
        if "gate" in item:
            figure["gate"] = item["gate"]
        if backgrounds.enabled(report):
            backgrounds.public_fields(row, figure)
        result["figures"].append(figure)
    return result


# Keep scientific labels such as DR/R, P+N and d²(DR/R)/dE² intact.
_PRIVATE_LINE = re.compile(
    r"(?i)(?:\b(?:Initial Data|Processed Data|Users|AppData|Documents)/"
    r"|(?:^|[\s=(])(?:[\w. -]+/)+[^/\n]*\.(?:png|csv|dat|json|xlsx|txt|html?)\b"
    r"|[=(]/[^\s]+|\bwww\.|\b(?:[\w-]+\.)+(?:com|org|net|edu|gov|cn|io|dev|local)\b"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+|/)"
    r"|(?:\b(?:api[_ -]?key|access[_ -]?key|password|passwd|secret|token|authorization)|密钥|密码)\s*[:=：]"
    r"|\bbearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|gh[pousr]_|AKIA)[\w-]{10,})"
)


def _redact(value):
    if isinstance(value, str):
        if not _PRIVATE_LINE.search(value):
            return value
        return "\n".join(line for line in value.splitlines() if not _PRIVATE_LINE.search(line)).strip()
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, dict):
        # Protocol identifiers and content-addressed paths are not free text.
        fixed = {"map", "src", "full_src", "report_id", "device", "id", "card", "earlier_for"}
        return {k: v if k in fixed else _redact(v) for k, v in value.items()}
    return value


def _clean_public_text(model):
    # Translation keys are exact copies of the original prose. Redact both
    # directions identically. Drop ambiguous keys after removing private lines.
    translations = model["zh"]
    safe = _redact({k: v for k, v in model.items() if k != "zh"})
    zh = {}
    for key, value in translations.items():
        source, target = _redact(key), _redact(value)
        if source and target:
            zh[source] = target if zh.get(source, target) == target else ""
    safe["zh"] = {k: v for k, v in zh.items() if v}
    return safe


def public_report(report, published=(), withheld=()) -> dict:
    """Return a detached public model. Keep the local layout and source notes intact.

    ``published`` lists the figure IDs of the last published index, in order.
    ``withheld`` figures vanished from it and wait for a check against the original.
    """
    return _clean_public_text(_projection(report, published, withheld))


def continuation_links(report, model) -> dict:
    """Pending ``continues_figure_id`` values: figure ID -> the figure directly before it.

    Not part of report.json yet. A predecessor outside the report has no link, whether it
    was never published or its history is unknown. An earlier figure must not take its place.
    """
    present = {figure["id"] for figure in model["figures"]}
    return {row["id"]: row["continues"] for row in report.data["figures"]
            if row["id"] in present and row.get("continues") in present}


def check_history(previous, model):
    """The website accepts new versions only after the published ones."""
    figures = {figure["id"]: figure["versions"] for figure in model["figures"]}
    for figure in previous["figures"]:
        versions = figures.get(figure["id"], [])
        if len(versions) < len(figure["versions"]) or any(
                old.get(k) != new.get(k) for old, new in zip(figure["versions"], versions)
                for k in ("src", "when", "dat_sha256", "data_file") if k in old):
            raise ValueError(f'The published history of "{figure.get("title") or figure["id"]}" would change. '
                             "The previous NAS report was kept.")


def check_publishable(model):
    """Refuse what the website rejects, so the last accepted report stays online."""
    if not model.get("map"):
        raise ValueError("Add a device map before publishing to NAS. The previous NAS report was kept.")
    for point in model["points"]:
        if any(type(point.get(k)) not in (int, float) or not 0 <= point[k] <= 1 for k in ("x", "y")):
            raise ValueError(f'Place "{point.get("name")}" on the map before publishing to NAS. '
                             "The previous NAS report was kept.")
    ids = [figure["id"] for figure in model["figures"]]
    if len(set(ids)) != len(ids) or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key) for key in ids):
        raise ValueError("A figure has an invalid or repeated ID. The previous NAS report was kept.")
    for figure in model["figures"]:
        if not 1 <= len(figure["versions"]) <= 256:
            raise ValueError(f'"{figure["title"]}" needs 1 to 256 versions. The previous NAS report was kept.')


def needs_text_migration(report):
    """A previously visible path must be removed under a *new* revision."""
    old = _projection(report)
    return _clean_public_text(old) != old
