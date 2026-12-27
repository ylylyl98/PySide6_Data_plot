"""What tells the saved two-dimensional gate maps of one scan apart."""
from __future__ import annotations

import csv
from hashlib import sha256
import json
import math
from pathlib import Path
import re

FIELDS = ("map_quantity", "map_coordinates", "energy_ev", "energy_range_ev", "lever_arm_ratio", "lever_arm_convention",
          "map_background")
# What later versions state in addition. Figures imported before keep what they have.
NEW_FIELDS = ("acquisition_id", "map_method", "map_feature", "map_baseline", "background_method", "background_version", "background_spectra", "background_floor", "background_confidence", "full_spectrum", "peak_energy_ev", "slice_fixed_axis", "slice_fixed_value", "slice_fixed_unit", "slice_varying_axis", "slice_varying_unit",
              "slice_quantity", "cmap", "log_scale", "vmin", "vmax", "slice_count", "slice_color_scale", "slice_batch_id", "slice_batch_utc",
              "slice_movie", "slice_movie_sha256")
SERIES = "dptk-megasweep-slices"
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


def series(folder):
    """The settings of a folder that holds an exported series of cuts, or None."""
    try:
        found = json.loads((Path(folder) / "settings.json").read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) and found.get("format") == SERIES else None


def lone_cut(png):
    """Whether a picture is a cut of a series whose settings cannot be read, as in a copy that is not finished.

    A cut that was exported alone has settings of its own.
    """
    return png.name.startswith("fixed_") and png.parent.name.startswith("fixed_") and not png.with_suffix(".json").is_file()


def _acquisition_id(payload, root):
    """The same for every figure of one scan, also for the tables of its other detectors. Shows no name or folder."""
    from core.megasweep.scan_table import scan_key
    source = str(payload.get("source_path") or "").replace("\\", "/")
    folder, _, name = source.rpartition("/")
    if not name:
        return None
    top = Path(root).name.casefold() if root is not None else ""
    parts = [part.casefold() for part in folder.split("/")]
    if top in parts:  # The experiment can lie elsewhere on another computer.
        parts = parts[len(parts) - parts[::-1].index(top):]
    else:
        parts = []
    return sha256(json.dumps(["megasweep", parts, scan_key(name)]).encode()).hexdigest()[:24]


def _axis(text):
    """Name and unit of a heading such as "BG (V)", with the names of the report."""
    match = re.fullmatch(r"(.*?)\s*\(([^()]*)\)\s*", text or "")
    name, unit = (match[1], match[2]) if match else ((text or "").strip(), "")
    from core.megasweep.axis_names import report_axis
    return report_axis(name), unit


def _cut(table):
    """The fixed and the varying axis as the table of a cut states them. Earlier tables have no such columns."""
    try:
        with table.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream)
            header, first = next(rows, []), next(rows, [])
        row = dict(zip(header, first))
        (fixed, unit), (varying, other) = _axis(row["fixed_axis"]), _axis(header[0])
        return dict(slice_fixed_axis=fixed, slice_fixed_value=_number(float(row["fixed_value"])), slice_fixed_unit=unit,
                    slice_varying_axis=varying, slice_varying_unit=other)
    except (OSError, ValueError, KeyError, IndexError, csv.Error):
        return {}


def _colors(values, limits=None):
    """Colors that somebody chose. The automatic ones follow from the data."""
    found = {}
    if values.get("cmap") and values["cmap"] != "RdBu_r":
        found["cmap"] = values["cmap"]
    if values.get("color_log"):
        found["log_scale"] = True
    if values.get("color_auto") is False:
        found.update(cmap=values.get("cmap"), vmin=_number(values.get("vmin")), vmax=_number(values.get("vmax")))
    elif limits:
        found.update(vmin=_number(limits[0]), vmax=_number(limits[1]))
    return found


def _slices(png, payload, values):
    view = payload.get("view") if payload.get("format") == SERIES else None
    second = values.get("derivative") == "second_derivative"
    reflection = payload.get("mode") == "Reflection"
    found = dict(slice_quantity=("D2E" if second else "DRR") if reflection else "PL_D2E" if second else "PL")
    if view is None:
        found.update(_cut(png.with_suffix(".csv")), **_colors(values))
        bounds = [_number(values.get(key)) for key in ("xmin", "xmax")] if values.get("x_auto") is False else [None]
    else:
        (fixed, unit), (varying, other) = ((_axis(axis["name"])[0], axis["unit"]) for axis in (payload["fixed"], payload["varying"]))
        scale = "manual" if values.get("color_auto") is False else "shared" if payload.get("same_scale") else "own"
        found.update(slice_fixed_axis=fixed, slice_fixed_unit=unit, slice_varying_axis=varying, slice_varying_unit=other,
                     slice_count=_number(payload.get("count")), slice_color_scale=scale, slice_batch_utc=payload.get("created_utc"),
                     slice_batch_id=sha256(json.dumps(payload["recipe"], sort_keys=True).encode()).hexdigest()[:24],
                     slice_movie=payload.get("movie"), slice_movie_sha256=payload.get("movie_sha256"),
                     **_colors(values, view.get("clim") if scale == "shared" else None))
        bounds = list(view["xlim"])
    if None not in bounds:
        found["energy_range_ev"] = sorted(bounds)
    if values.get("cut_type") in ("doping", "efield") and (view is None or payload.get("lever_arm_convention")):
        found.update(_ratio(values))
    if reflection:
        found["map_background"] = _ROLES.get(payload.get("background_role"))
    else:
        from core.megasweep.baseline import stated
        found.update(stated(payload))
    return found


def _ratio(values):
    return dict(lever_arm_ratio=_number(values.get("ratio")) or None,
                lever_arm_convention=values.get("convention") if values.get("convention") in ("TG+rBG", "rTG+BG") else None)


def batch_key(fields):
    """Series with the same key show the same cuts. The last one of them counts."""
    if not fields.get("slice_batch_id"):
        return None
    return tuple(fields.get(name) for name in ("acquisition_id", "slice_fixed_axis", "slice_quantity", "map_background"))


def newest_batches(rows):
    """The time and the figure of the last series for each :func:`batch_key`."""
    newest = {}
    for row in rows:
        fields = row.get("gate_map") or {}
        if key := batch_key(fields):
            newest[key] = max(newest.get(key, ("", "")), (fields.get("slice_batch_utc", ""), row["id"]))
    return newest


def fields(png, payload, root=None):
    """Values that the settings of one Megasweep map, cut or series state. Unknown ones are left out."""
    if payload.get("kind") == "slice" and payload.get("mode") in ("PL", "Reflection") and isinstance(payload.get("parameters"), dict):
        found = dict(_slices(png, payload, payload["parameters"]), acquisition_id=_acquisition_id(payload, root))
        return {key: value for key, value in found.items() if value not in (None, "")}
    if payload.get("kind") != "map" or not isinstance(payload.get("parameters"), dict):
        return {}
    values = payload["parameters"]
    view = values.get("view")
    if not isinstance(view, str) or view not in _QUANTITIES:
        return {}
    found = dict(map_quantity=view, map_coordinates=_coordinates(png.with_suffix(".csv")))
    if view in _AT_ENERGY:
        found["energy_ev"] = _number(values.get("energy_target"))
    elif view in _IN_RANGE or view == "peak" and values.get("peak_method") == "range":
        bounds = [_number(values.get(key)) for key in ("energy_min", "energy_max")]
        found["energy_range_ev"] = None if None in bounds else sorted(bounds)
    if view == "intensity" and isinstance(diagnostics := payload.get("diagnostics"), dict):
        found["full_spectrum"] = diagnostics.get("full_spectrum") is True
    if payload.get("mode") == "PL" and view in ("intensity", "peak"):
        from core.megasweep.baseline import stated
        found.update(stated(payload))
    if view == "rc_p2p":
        found["map_method"] = "tracked_peak" if values.get("p2p_mode") == "peak" else "fixed_range"
    elif view == "rc_peak":
        side = (payload.get("diagnostics") or {}).get("tracked_side") if isinstance(payload.get("diagnostics"), dict) else None
        found["map_method"] = {"track": "tracked_peak"}.get(values.get("rc_feature"), values.get("rc_feature"))
        if side:
            found["map_method"], found["map_feature"] = "tracked_peak", side
    elif view == "peak" and values.get("peak_method") == "range":
        found["map_method"] = "local_maximum"
    if found.get("map_method") == "tracked_peak":
        diagnostics = payload.get("diagnostics") if isinstance(payload.get("diagnostics"), dict) else {}
        found["peak_energy_ev"] = _number(diagnostics.get("tracked_peak_ev"))
        if view == "rc_p2p" and diagnostics.get("tracked_p2p", "direct") != "direct":
            found["map_baseline"] = "linear"
    if values.get("transformed") is True:
        found.update(_ratio(values))
    if payload.get("mode") == "Reflection" and view.startswith("rc_"):
        found["map_background"] = _ROLES.get(payload.get("background_role"))
    found["acquisition_id"] = _acquisition_id(payload, root)
    return {**{key: value for key, value in found.items() if value},
            **{key: value for key, value in _colors(values).items() if value is not None}}
