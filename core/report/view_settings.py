"""Portable display settings embedded in a report edit, without GUI dependencies."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json


VIEW_KEY = "DPTK.Views"
VIEW_LIMIT = 10
FIELDS = ("xlim", "ylim", "cmap", "log_scale", "center_zero", "clip_outliers",
          "split_scale", "vmin", "vmax", "png_width_scale")


def view_source(report_id, figure_id, dat_digest):
    return sha256(json.dumps([report_id, figure_id, dat_digest]).encode()).hexdigest()


def read_views(data, source):
    """Accept only edits bound to this report, figure and numerical version."""
    from PIL import Image

    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        raw = image.info.get(VIEW_KEY)
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) > 65536:
        raise ValueError("The report PNG has no DPTK display settings. Check the link before saving.")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("version") != 1 or payload.get("source") != source:
        raise ValueError("The report PNG belongs to another data version. Check its source before saving.")
    views = payload.get("views")
    if (not isinstance(views, list) or not 1 <= len(views) <= VIEW_LIMIT + 1
            or any(not isinstance(view, dict) or set(view) != set(FIELDS) for view in views)):
        raise ValueError("Invalid DPTK report display history.")
    return tuple(views)
