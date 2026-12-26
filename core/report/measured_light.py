"""Excitation and SHG results of a saved figure, as an automatic report states them.

What is unknown has no key. The power is the one written in the filename, never
a measured one.
"""
from __future__ import annotations

import math
from pathlib import Path
import re

SHG_FIELDS = ("shg_fit_status", "shg_xc_deg", "shg_xc_error_deg", "shg_r_squared", "shg_angle_multiplier", "shg_window_nm",
              "shg_twist_candidates_deg", "shg_twist_error_deg")
# "5uW", "1.947uw930nm", "900_18mWnm", "40uWx0.5s"
_POWER = re.compile(r"(?<![\d.])(\d+(?:[.p]\d+)?)\s*([munµμ])W(?=nm|x\d|[^a-z]|$)", re.I)
_MICROWATTS = dict(m=1e3, u=1., n=1e-3)


def _number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def power_uw(name):
    """The one power in a filename in µW, or None."""
    found = {round(float(v.replace("p", ".").replace("P", ".")) * _MICROWATTS[u.casefold().translate({181: "u", 956: "u"})], 9)
             for v, u in _POWER.findall(Path(name).stem)}
    value = found.pop() if len(found) == 1 else None
    return value or None


def excitation(names, recorded=None) -> dict:
    """The light of all these files. ``recorded`` is a wavelength that the export itself states."""
    from core.measurement_kind import light_in_name
    if not names:
        return {}
    light = [light_in_name(name) for name in names]
    named = light[0][0] if len(light[0]) == 1 and all(x == light[0] for x in light) else None
    powers = {power_uw(name) for name in names}
    values = dict(excitation_nm=_number(recorded) or named, excitation_power_uw=powers.pop() if len(powers) == 1 else None)
    return {k: v for k, v in values.items() if v is not None and v > 0}


def _sample(payload):
    """The dataset of the only sweep, or of the sample in a comparison."""
    rows = [x for x in payload.get("datasets") or () if isinstance(x, dict) and x.get("role") in ("single", "sample")]
    return rows[0] if len(rows) == 1 else {}


def shg_conditions(payload, names) -> dict:
    """What was measured: the same for every image of one analysis."""
    source = (_sample(payload).get("analysis") or {}).get("source") or {}
    found = excitation(names, source.get("excitation_nm"))
    planned, missing = source.get("planned_points"), source.get("missing_points")
    if type(planned) is int and type(missing) is int and planned > 0 <= missing:
        found.update(shg_planned_points=planned, shg_missing_points=missing)
    return found


def shg_results(payload) -> dict:
    """What the analysis of one export found."""
    data = _sample(payload)
    analysis, fit = data.get("analysis") or {}, data.get("angular_fit") or {}
    if not analysis.get("fit_status"):
        return {}  # Saved by an earlier DPTK.
    status = analysis["fit_status"]
    window = [_number(x) for x in analysis.get("window_nm") or ()]
    twist = payload.get("twist_fit") or {}
    candidates = [_number(x) for x in twist.get("possible_twist_angles_deg") or ()]
    angle, error = _number(fit.get("x_center_deg")), _number(fit.get("x_center_uncertainty_deg"))
    unclear = analysis.get("multiplier_method") == "automatic" and (analysis.get("lobes") is None or status == "no_peak")
    values = dict(
        shg_fit_status=str(status), shg_xc_deg=angle, shg_xc_error_deg=error if angle is not None else None,
        shg_r_squared=_number(analysis.get("r_squared")),
        shg_angle_multiplier=None if unclear else _number(analysis.get("angle_multiplier")),
        shg_window_nm=window if len(window) == 2 and None not in window and status != "no_peak" else None,
        shg_twist_candidates_deg=candidates if len(candidates) == 2 and None not in candidates else None,
        shg_twist_error_deg=_number(twist.get("twist_uncertainty_deg")) if candidates else None)
    return {k: v for k, v in values.items() if v is not None}
