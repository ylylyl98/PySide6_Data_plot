"""What tells the saved two-dimensional gate maps of one scan apart."""
from __future__ import annotations

import csv
import math
import re

FIELDS = ("map_quantity", "map_coordinates", "energy_ev", "energy_range_ev", "lever_arm_ratio", "lever_arm_convention",
          "map_background")
_AT_ENERGY = {"rc_energy"}
_IN_RANGE = {"rc_p2p", "rc_peak", "intensity"}
_QUANTITIES = _AT_ENERGY | _IN_RANGE | {"peak", "ibias", "resistance"}
_ROLES = {"custom": "Custom", "p": "P", "n": "N", "bn": "BN"}


def center_wavelength(names):
    """The detector center, which the 2-D acquisition writes as "~760nm_0.1sx20~" in its file names."""
    found = {match and match[1] for match in (re.search(r"~(\d+(?:\.\d+)?)nm_\d+(?:[.p]\d+)?sx\d+~", name) for name in names)}
    value = found.pop() if len(found) == 1 else None
    return {"center_wavelength_nm": float(value)} if value else {}


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _coordinates(table):
    """The axes as named by the first two columns of the saved map."""
    from core.megasweep.megasweep_analysis import classify_axis_role
    try:
        with table.open(encoding="utf-8-sig", newline="") as stream:
            roles = {classify_axis_role(name) for name in next(csv.reader(stream), [])[:2]}
    except (OSError, ValueError, csv.Error):
        return ""
    return "BG-TG" if roles == {"bg", "tg"} else "D-E" if roles == {"doping", "efield"} else ""


def fields(png, payload):
    """Values that the settings of one Megasweep map state. Unknown ones are left out."""
    if payload.get("kind") != "map" or not isinstance(payload.get("parameters"), dict):
        return {}
    values = payload["parameters"]
    view = values.get("view")
    if not isinstance(view, str) or view not in _QUANTITIES:
        return {}
    found = dict(map_quantity=view, map_coordinates=_coordinates(png.with_suffix(".csv")))
    if view in _AT_ENERGY:
        found["energy_ev"] = _number(values.get("energy_target"))
    elif view in _IN_RANGE:
        bounds = [_number(values.get(key)) for key in ("energy_min", "energy_max")]
        found["energy_range_ev"] = None if None in bounds else sorted(bounds)
    if values.get("transformed") is True:
        found["lever_arm_ratio"] = _number(values.get("ratio"))
        found["lever_arm_convention"] = values.get("convention") if values.get("convention") in ("TG+rBG", "rTG+BG") else None
    if payload.get("mode") == "Reflection" and view.startswith("rc_"):
        found["map_background"] = _ROLES.get(payload.get("background_role"))
    return {key: value for key, value in found.items() if value}
