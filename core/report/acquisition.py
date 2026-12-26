"""Detector, center wavelength and exposure as written in the source file names."""
from __future__ import annotations

import re

FIELDS = ("detector", "center_wavelength_nm", "integration_seconds", "accumulations")
# Accepted by the website since server v37. With False nothing of these is stored or published.
WEBSITE_READY = True
NEW_FIELDS = ("fixed_bg_v", "fixed_tg_v", "excitation_nm", "excitation_power_uw", "shg_planned_points", "shg_missing_points")
_DETECTORS = (("PIXIS", r"PIXIS"), ("Andor InGaAs", r"Andor[_\- ]?InGaAs"), ("InGaAs", r"InGaAs"), ("Andor", r"Andor"))


def published():
    return FIELDS + NEW_FIELDS if WEBSITE_READY else FIELDS


def _detector(name):
    found = []
    for label, pattern in _DETECTORS:
        name, count = re.subn(rf"(?i)(?<![a-z0-9]){pattern}(?![a-z0-9])", "", name)
        if count:
            found.append(label)
    return found[0] if len(found) == 1 else ""


def _read(name):
    from core.drr_baseline_candidates import parse_drr_acquisition_conditions
    from core.drr_sources import extract_wavelength_center_nm

    conditions = parse_drr_acquisition_conditions(name)
    try:
        seconds = float((conditions.exposure or "").removesuffix("s"))
    except ValueError:
        seconds = None
    count = conditions.accumulation or ""
    return dict(detector=_detector(name), center_wavelength_nm=extract_wavelength_center_nm(name),
                integration_seconds=seconds, accumulations=int(count) if count.isdigit() else None)


def shared(names):
    """Values every source agrees on. Anything missing or different is left out."""
    rows = [_read(name) for name in names if name]
    if not rows or len(rows) != len(names):
        return {}
    return {key: value for key, value in rows[0].items() if value and all(row[key] == value for row in rows)}


def label(fields):
    center = fields.get("center_wavelength_nm")
    return " ".join(filter(None, (fields.get("detector"), f"{center:g} nm" if center else "")))
