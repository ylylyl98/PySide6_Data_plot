"""Reopen verified Compare and Power measurements, without trusting paths in a report."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path


def _checked(root, path, extensions):
    path = root / path
    if (not path.is_relative_to(root) or ".." in path.parts or path.suffix.lower() not in extensions
            or any(":" in part for part in path.relative_to(root).parts)
            or path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError("Report input must be a regular file inside the linked experiment.")
    return path


def _read(root, path):
    data = json.loads(_checked(root, path, {".json"}).read_bytes())
    if not isinstance(data, dict):
        raise ValueError("Invalid report metadata.")
    return data


def _siblings(root, path):
    for sidecar in path.parent.glob("*.metadata.json"):
        if sidecar == path:
            continue
        try:
            item = _read(root, sidecar)
            if sidecar.name.removesuffix(".metadata.json") + ".png" in item["outputs"]:
                yield item
        except (OSError, TypeError, ValueError, KeyError):
            continue


def _sources(root, rows):
    indexed = {}
    for row in rows:
        source = _checked(root, row["name"], {".csv", ".xlsx"})
        digest = row["sha256"]
        if not digest or indexed.setdefault(source, digest) != digest:
            raise ValueError("Conflicting or missing measurement signatures.")
    if not indexed:
        raise ValueError("No original measurements were recorded.")
    return indexed


def _verify(signatures, expected):
    if {Path(item[0]): item[-1] for item in signatures} != expected:
        raise ValueError("An original measurement changed. Re-export it before reopening this plot.")


def _number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Non-finite report display setting.")
    return value


def _display(data, vp):
    from core.colormaps import CUSTOM_COLORMAPS, STANDARD_COLORMAPS

    plot = data["plot"]
    values = dict(autoBackground=False, background=_number(data["processing"]["background_constant"]),
                  split=False, vpMin=-1., vpMax=1., vmin=0., vmax=1., clip=True, cmap="turbo")
    for axis in "xy":
        lo, hi = map(_number, plot[axis+"lim"])
        values[axis+"min"], values[axis+"max"] = lo, hi
    low, high = _number(plot["vmin"]), _number(plot["vmax"])
    if vp:
        values.update(vpMin=low, vpMax=high)
    else:
        cmap = plot["cmap"]
        if cmap not in {*STANDARD_COLORMAPS, *(item[0] for item in CUSTOM_COLORMAPS)}:
            raise ValueError("Unknown exported color map.")
        values.update(vmin=low, vmax=high, cmap=cmap, clip=bool(plot.get("clip_outliers")))
        split = plot.get("split_scale")
        if split:
            values.update(split=True, splitX=_number(split["split_x"]), leftMin=_number(split["left_vmin"]),
                          leftMax=_number(split["left_vmax"]), rightMin=_number(split["right_vmin"]),
                          rightMax=_number(split["right_vmax"]), showBoundary=bool(split.get("show_boundary", True)))
    return values


def _compare(root, metadata, data):
    from core.data_io import CompareSelection, load_compare_cubes
    from .compare_bridge import CHANNELS, _PRESETS, _fingerprints

    panel = data["operation"].removeprefix("Compare/")
    vp = panel == "VP"
    processing = data["processing"]
    raw = processing["compare_source_mapping"]
    if (not data["operation"].startswith("Compare/") or not set(raw) <= set(CHANNELS)
            or (not vp and panel not in raw)):
        raise ValueError("Not a Compare channel export.")
    keys = ("KK", "KKp") if vp else tuple(k for k in CHANNELS if k in raw)
    paths = {k: _checked(root, raw[k], {".csv", ".xlsx"}) for k in keys}
    if len(set(paths.values())) != len(keys) or len(keys) < 2:
        raise ValueError("Compare needs distinct, verified measurements.")
    expected = _sources(root, data["sources"])
    if vp:
        for key in keys:
            rows = [s for s in data["sources"] if s["role"] == "source_"+key]
            if set(_sources(root, rows)) != {paths[key]}:
                raise ValueError("The saved VP channel mapping has changed.")
    else:
        if set(expected) != {paths[panel]}:
            raise ValueError("The saved channel mapping has changed.")
        # An intensity panel records a hash only for itself. Use metadata from
        # exactly the same channel assignment to authenticate the other inputs.
        for sibling in _siblings(root, metadata):
            if (sibling.get("processing") or {}).get("compare_source_mapping") != raw:
                continue
            key = sibling.get("operation", "").removeprefix("Compare/")
            if key not in paths or key == panel:
                continue
            match = _sources(root, sibling["sources"])
            if set(match) != {paths[key]} or expected.setdefault(paths[key], match[paths[key]]) != match[paths[key]]:
                raise ValueError("Conflicting Compare channel records.")
    mapping = {key: str(path) for key, path in paths.items()}
    signatures = _fingerprints(mapping.values())
    _verify(signatures, expected)
    values = _display(data, vp)
    axis = data.get("compare_y_axis") or {
        "TG (V)": "tg", "BG (V)": "bg", "Bias (V)": "bias", "TG+BG (V)": "linear:1,1,0",
        "TG-BG (V)": "linear:1,-1,0",
    }.get(data["plot"]["ylabel"], "auto")
    if axis in {"auto", "tg", "bg", "bias", "linear:1,1,0", "linear:1,-1,0"}:
        values.update(yAxis=axis)
    elif axis.startswith("linear:"):
        a, b, c = map(_number, axis[7:].split(","))
        values.update(yAxis="advanced", yA=a, yB=b, yC=c)
    else:
        raise ValueError("Unsupported saved Compare coordinate.")
    cubes = load_compare_cubes(str(root), CompareSelection.from_mapping(mapping), y_axis=axis)
    if signatures != _fingerprints(mapping.values()):
        raise ValueError("Compare measurements changed while loading.")
    if data["plot"]["ylabel"] != cubes["KK" if vp else panel].gate_label:
        raise ValueError("This older export did not record its custom Compare axis. Reopen the channels manually.")
    preset = next((name for name, active in _PRESETS.items() if active == keys), "custom")
    values.update(view="vp" if vp else "intensity", preset=preset, log=bool(data["plot"]["log_scale"]),
                  exportClippedData=processing.get("numeric_data_policy") == "display_clipped",
                  exportVP={"KK", "KKp"} <= set(keys), gate=float(next(iter(cubes.values())).gate[0]))

    def apply(child):
        child._clear_selection()
        child.setExperimentFolder(str(root))
        child._assignments = dict(mapping)
        child._manual_mapping, child._explicit_clear = True, False
        child._visible = {k: k in mapping for k in CHANNELS}
        child._pool = tuple(mapping.values())
        child._values.update(values)
        child._fixed = dict.fromkeys(child._fixed, False)
        child._cubes, child._loaded_mapping, child._signatures = cubes, tuple(sorted(mapping.items())), signatures
        child._refresh_products()
        child._message("Reopened verified Compare channels from the report.")
    return apply


def _power_panels(root, metadata, data, trend):
    """Use only recorded group IDs from the same Power package."""
    if trend:
        candidates = [s for s in _siblings(root, metadata) if s.get("operation") == "Power Dependent"]
        if not candidates:
            raise ValueError("The Power trend is missing its source map metadata.")
        data = candidates[0]
    else:
        candidates = [data]
    vp = data["operation"] == "Power Dependent VP"
    if vp:
        proc = data["processing"]
        return data, {"KK": (proc["kk_group_key"], [s for s in data["sources"] if s["role"] == "KK"]),
                      "KKp": (proc["kkp_group_key"], [s for s in data["sources"] if s["role"] == "KKp"])}
    if data["operation"] != "Power Dependent":
        raise ValueError("Not a Power export.")
    pair = data.get("comparison", {})
    # A single sweep can come from a group which also offered a second
    # channel. Only the paired exports give the group key a panel prefix.
    key = data["processing"]["group_key"]
    if not data["processing"].get("panel") and key not in {"KK_"+pair.get("KK_group", ""),
                                                         "KKp_"+pair.get("KKp_group", "")}:
        if len(candidates) != 1:
            raise ValueError("Ambiguous Power trend sources.")
        return data, {"Power": (data["processing"]["group_key"], data["sources"])}
    if not trend:
        candidates.extend(s for s in _siblings(root, metadata)
                          if s.get("operation") == "Power Dependent" and s.get("package") == data.get("package")
                          and s.get("comparison") == pair)
    panels = {}
    for item in candidates:
        key = item["processing"]["group_key"]
        role, = [k for k in ("KK", "KKp") if key in {pair[k+"_group"], k+"_"+pair[k+"_group"]}]
        if role in panels:
            raise ValueError("Ambiguous Power channel metadata.")
        panels[role] = pair[role+"_group"], item["sources"]
    return data, {role: panels[role] for role in ("KK", "KKp")}


def _trend(root, path, trend, products):
    from core.power_analysis_store import analysis_fingerprint
    from core.power_law_analysis import evaluate_ranges
    from core.power_multi_peaks import MultiPeakSettings, PeakSeed
    from .power_analysis import _settings_rows
    from .power_workflow import fit_peaks, refit

    if trend["schema"] != "power-analysis-export/2" or trend["background_constant"] != products["background"]:
        raise ValueError("The trend and map are from different Power analyses.")
    recorded = set()
    with _checked(root, path.with_suffix(".csv"), {".csv"}).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            recorded.add((row["channel"], row["source_file"]))
    actual = {(label, r.file_name) for label, records in products["records"].items() for r in records}
    if actual != recorded:
        raise ValueError("The Power trend no longer matches these measurements.")

    def settings(item):
        if not 1 <= len(item["peaks"]) <= 8:
            raise ValueError("Invalid number of saved peaks.")
        return MultiPeakSettings(tuple(PeakSeed(**p) for p in item["peaks"]), item["model"])

    model = settings(trend["settings"])
    rows = _settings_rows(model)
    cubes = products["cubes"]
    fits = fit_peaks(cubes, rows, model.model)
    for manual in trend.get("manual_refits", []):
        label = manual["channel"]
        index, = [i for i, value in enumerate(cubes[label].gate) if value == manual["power_uW"]]
        local = settings(manual["settings"])
        updated = list(fits[label])
        updated[index] = refit(cubes, label, index, _settings_rows(local), local.model)
        fits[label] = tuple(updated)
    metric = trend["intensity_metric"]
    if metric not in {"Full fitted area", "Integrated area", "Peak height"}:
        raise ValueError("Unknown trend intensity metric.")
    options = dict(model=model.model, metric=metric, areaMetric="full" if metric == "Full fitted area" else "legacy",
                   intensityLog=trend.get("intensity_axis") == "log", linewidthLog=trend.get("linewidth_axis") == "log")
    ranges = [dict(channel=r["channel"], peak=int(r["peak"]), lower=_number(r["lower"]),
                   upper=_number(r["upper"]), suggested=bool(r.get("suggested")))
              for r in trend.get("power_law_ranges", [])]
    laws = evaluate_ranges(fits, products["records"], ranges, options["areaMetric"]) if ranges else []
    entry = dict(results=fits, settings=model, ranges=ranges, laws=laws,
                 fingerprint=analysis_fingerprint(cubes, products["background"]))
    return rows, options, entry


def _power(root, path, metadata, payload):
    from core.data_io import get_power_series_sources, load_power_series_cube
    from .power_workflow import fingerprints, pairing_modes, products, source_files, verify_fingerprints

    trend = metadata == path.with_suffix(".json")
    data, panels = _power_panels(root, metadata, payload, trend)
    expected = _sources(root, [row for _, rows in panels.values() for row in rows])
    names = [p.relative_to(root).as_posix() for p in expected]
    signatures = fingerprints(root, names)
    _verify(signatures, expected)
    sources = get_power_series_sources(str(root), names)
    results = {}
    for label, (key, rows) in panels.items():
        if key not in sources or {root / n for n in source_files(sources, [key])} != set(_sources(root, rows)):
            raise ValueError("The recorded Power sweep does not match its source files.")
        results[label] = load_power_series_cube(str(root), names, group_key=key, sources=sources)
    vp = data["operation"] == "Power Dependent VP"
    values = _display(data, vp)
    mode = "vp" if vp else "single" if len(results) == 1 else "intensity"
    suggested, errors = pairing_modes(results)
    pairing = data["processing"].get("pairing_mode", suggested)
    if pairing not in {"stage", "power"}:
        raise ValueError("Unknown saved sweep pairing.")
    shown = products(results, mode, background=values["background"], auto_background=False, pairing=pairing)
    analysis = _trend(root, path, payload, shown) if trend else None
    verify_fingerprints(signatures)
    values.update(mode=mode, pairing=pairing, colorLog=bool(data["plot"]["log_scale"]),
                  powerLog=bool(data["plot"]["y_axis_log"]), gate=float(next(iter(shown["cubes"].values())).gate[0]))
    selection = dict(group="", mode=mode, pairing=pairing, manual=False,
                     **{("single" if k == "Power" else k): v[0] for k, v in panels.items()})

    def apply(child):
        child._clear()
        child._pending_file_role = None
        child._open_after_catalog = ""
        child._folder, child._extra = str(root), tuple(names)
        child._catalog, child._drafts, child._selected_group = None, {}, ""
        child._active_selection, child._raw_results, child._signatures = selection, results, signatures
        child._products, child._pair_errors, child._stage = shown, errors, "plot"
        child._fixed = dict.fromkeys(child._fixed, False)
        child._values.update(values)
        child._analysis_values["enabled"] = False
        child._analysis_data_changed()
        if analysis:
            child._peak_rows, options, entry = analysis
            child._analysis_values.update(options, enabled=True)
            child._analysis_adopt(child._analysis_key(), entry, persist=False)
        child._schedule_plot()
        child._request_catalog()
        child._message("Refitted the saved Power peaks." if analysis else "Reopened verified Power sweeps.")
    return apply


def prepare(root: Path, path: Path, metadata: Path | None, workflow: str):
    """Load and verify on the worker. The returned function only updates the native page."""
    try:
        root = Path(root).resolve(strict=True)
        path = _checked(root, Path(path), {".png"})
        meta = path.with_suffix(".metadata.json")
        if workflow == "power" and not meta.exists():
            meta = path.with_suffix(".json")
        if metadata is not None and Path(metadata) != meta:
            raise ValueError("The metadata is not paired with this image.")
        data = _read(root, meta)
        if meta.name.endswith(".metadata.json") and (
                not isinstance(data["outputs"], list) or path.name not in data["outputs"]):
            raise ValueError("The selected image is not listed in the export.")
        if workflow == "cmp":
            return _compare(root, meta, data)
        if workflow == "power":
            return _power(root, path, meta, data)
        raise ValueError("Unsupported channel workflow.")
    except (KeyError, IndexError, TypeError, AttributeError, OSError, OverflowError, RecursionError) as exc:
        raise ValueError("The saved report sources or settings are missing or invalid.") from exc
