"""Read-only JSON projection of a report, independent of the host and transport."""

import math
import re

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
    return versions


def public_report(report) -> dict:
    """Return detached JSON values. No image reads, token creation or writes."""
    model = report._page_model()
    used = {row["section"] for row in model["figures"] if row["section"]}
    model["sections"] = [s for s in model["sections"] if s["title"] in used]
    data = _page_data(model)
    result = {k: _text(data.get(k)) for k in ("report_id", "device", "title", "description")}
    result.update(format="dptk-report", schema=1, revision=_number(data["revision"], 0),
                  map=_image(data["map"]) if data["map"] else "", figures=[])
    result["sections"] = [{k: _text(v) for k, v in s.items()} for s in data["sections"]]
    result["points"] = [
        dict(name=_text(p.get("name")), x=_number(p.get("x")), y=_number(p.get("y")),
             layers=[_text(layer) for layer in p.get("layers", [])])
        for p in data["points"]
    ]
    result["zh"] = {k: v for k, v in data.get("zh", {}).items() if _text(k) and _text(v)}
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
        if "gate" in item:
            figure["gate"] = item["gate"]
        result["figures"].append(figure)
    return result
