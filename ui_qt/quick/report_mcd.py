"""Reopen native MCD reports from a verified export and its exact acquisition."""
from __future__ import annotations

from dataclasses import fields
import json
import math
from pathlib import Path, PureWindowsPath
import re

from core.energy_ranges import parse_energy_ranges
from core.mcd_settings import McdSettings
from ui_qt.quick.mcd_workflow import McdRequest, load_mcd


def _input(root, value):
    if not isinstance(value, str) or not value:
        raise ValueError("Missing original MCD input path.")
    raw = Path(value.replace("\\", "/"))
    path = root / raw
    if ((PureWindowsPath(value).drive and not raw.is_absolute())
            or not path.is_relative_to(root) or ".." in raw.parts or path.suffix.lower() != ".csv"
            or any(":" in name for name in path.relative_to(root).parts)
            or path.resolve() != path or not path.is_file()):
        raise ValueError("This MCD input is missing or outside the linked experiment.")
    return str(path)


def _read(path, metadata, peak):
    if peak:
        expected = path.with_suffix(".metadata.json")
    else:
        match = re.fullmatch(r"(?:MCD_map|MCD_vs_B(?:_w\d+)?|spectra|feature_energy|feature_shift|splitting)_(.+)", path.stem)
        if not match:
            raise ValueError("Unrecognized MCD figure.")
        expected = path.with_name(f"result_MCD_settings_{match[1]}.json")
    if (".." in path.parts or path.suffix.lower() != (".csv" if peak else ".png") or not path.is_file()
            or path.resolve() != path or expected.resolve() != expected
            or metadata is not None and metadata != expected):
        raise ValueError("This MCD export and settings file do not match.")
    payload = json.loads(expected.read_bytes())
    if peak:
        if payload.get("workflow") != "MCD Peak Shift" or payload.get("output") != path.name:
            raise ValueError("Missing Peak Shift CSV export record.")
        if "csv_sha256" in payload:
            from core.provenance import sha256_file
            if sha256_file(path) != payload["csv_sha256"]:
                raise ValueError("The Peak Shift CSV has changed since export.")
    elif (payload.get("workflow") != "MCD" or not isinstance(payload.get("outputs"), list)
          or path.name not in payload["outputs"]):
        raise ValueError("Missing MCD figure export record.")
    return payload


def _values(raw, peak):
    from .mcd_bridge import _CHOICES, _NUMBERS

    choices = {**_CHOICES, "background_selection": ("auto", "manual", "suggested")}
    numbers = dict(_NUMBERS)
    if peak:
        from .mcd_peak_bridge import _PEAK_CHOICES, _PEAK_NUMBERS
        choices.update(_PEAK_CHOICES)
        numbers.update(_PEAK_NUMBERS)
    values = {}
    for key, value in raw.items():
        if key in choices:
            if value not in choices[key]:
                raise ValueError(f"Unsupported MCD setting {key}.")
        elif key in numbers:
            low, high, _, decimals = numbers[key]
            if type(value) not in (int, float) or not low <= value <= high or (not decimals and int(value) != value):
                raise ValueError(f"Invalid MCD setting {key}.")
            value = float(value) if decimals else int(value)
        elif key in ("pos_angle", "neg_angle", "suggestion_linear_validation_rms", "suggestion_quadratic_validation_rms"):
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError(f"Invalid MCD setting {key}.")
        elif key in ("automaticAngles", "showRaw", "showMean", "showMagnitude", "showUnsigned",
                     "showIntegral", "showIncreasing", "showDecreasing", "featureOverlay", "includeFeature",
                     "centerZero", "fixX", "fixY", "fixColors", "spectrumVisible", "recommendedOnly",
                     "showTable", "showPeakMaps", "showDerivative", "showPeakTracks"):
            if type(value) is not bool:
                raise ValueError(f"Invalid MCD flag {key}.")
        elif key not in ("selectedK", "selectedKp") or not peak or type(value) not in (int, type(None)):
            continue
        values[key] = value
    return values


def _request(root, payload, peak):
    descriptor = payload["source_descriptor"]
    source = _input(root, descriptor.get("path") or descriptor.get("source_relative_path"))
    if descriptor.get("filename") != Path(source).name:
        raise ValueError("MCD source identity mismatch.")
    for name in (descriptor.get("source_relative_path"), payload.get("source_relative_path"), payload.get("source_path")):
        if name and _input(root, name) != source:
            raise ValueError("Conflicting MCD source paths.")
    saved = payload["processing" if peak else "settings"]
    raw = saved if peak else {**saved, **payload.get("plot_state", {}), **saved["processing"]}
    values = _values(raw, peak)
    settings = {f.name: values[f.name] for f in fields(McdSettings) if f.name in values}
    for key in ("background_ranges_ev", "manual_protected_ranges_ev", "suggestion_protected_ranges_ev"):
        ranges = raw.get(key, ())
        text = ranges if isinstance(ranges, str) else ";".join(f"{a} {b}" for a, b in ranges)
        settings[key] = parse_energy_ranges(text)
    for key in ("dark_pos_file", "dark_neg_file"):
        if raw.get(key):
            settings[key] = _input(root, raw[key])
    if values.get("automaticAngles"):
        settings.update(pos_angle=None, neg_angle=None)
    request = McdRequest(str(root), source, McdSettings(**settings), values.get("detectionMode", "raw"))
    signatures = saved.get("input_signatures") if peak else payload["provenance"]["input_signatures"]
    if not peak and not signatures:
        raise ValueError("Missing original MCD measurement signatures.")
    products = load_mcd(request)
    if signatures is not None:
        expected = sorted((_input(root, row[0]), row[4]) for row in signatures)
        if expected != sorted((row[0], row[4]) for row in products.signatures):
            raise ValueError("An MCD measurement or dark reference changed after export.")
    if raw.get("map") in products.result.maps:
        values["map"] = raw["map"]
    return products, values


def _peak_analysis(products, values, payload):
    from core.mcd_peak_save import analysis_identity
    from .mcd_peak_workflow import analyze_catalog, track_for

    selection = payload["selection"]
    selected = tuple(selection["feature"]) if selection.get("feature") else None
    method = values["trackerMethod"]
    methods = analyze_catalog(products.result, values)
    if selected and not track_for(methods, "Raw spectrum" if method == "Local mixed fit" else method, selected):
        raise ValueError("The saved MCD peak is unavailable in the current measurement.")
    if method == "Local mixed fit":
        track = track_for(methods, "Raw spectrum", selected)
        seed = track.locator_energy_ev or track.reference_energy_ev if track else None
        locations = payload["analysis_identity"]["feature"]["locations"]
        if seed is None or locations != [dict(branch=selected[2], energy_ev=round(float(seed), 6))]:
            raise ValueError("The saved local fit requires a different MCD peak locator.")
    else:
        # Older native CSVs lack file hashes. Reproduce the exact peak IDs,
        # channels, branches and saved locator energies before accepting them.
        identity = analysis_identity(dict(history_settings=values, method_results=methods,
            selected=selected, selected_k=selection.get("selected_k"), selected_kp=selection.get("selected_kp"),
            tracker_method=method, spectrum_source=values["peakSource"]))
        if identity != payload["analysis_identity"]:
            raise ValueError("The saved MCD peak locations no longer match the measurement.")
    values.update(peakPanel="result", selectedK=selection.get("selected_k"), selectedKp=selection.get("selected_kp"))
    return methods, selected


def prepare(root: Path, path: Path, metadata: Path | None, workflow: str):
    """Load on the report worker and return an activation for the native Qt page."""
    if workflow not in ("mcd", "mcd_peak_shift"):
        raise ValueError("Unknown MCD report workflow.")
    peak = workflow == "mcd_peak_shift"
    try:
        root = Path(root).resolve()
        path = root / path
        payload = _read(path, root / metadata if metadata else None, peak)
        products, values = _request(root, payload, peak)
        if peak:
            methods, selected = _peak_analysis(products, values, payload)
        elif path.name.startswith("MCD_vs_B"):
            window = re.match(r"MCD_vs_B_w(\d+)_", path.name)
            row = payload["windows"][int(window[1]) - 1 if window else 0]
            values.update(panel="trace", **_values(dict(center=row["center_ev"], width=row["width_mev"],
                                                       windowMetric=row["metric"]), False))
        elif path.name.startswith(("feature_", "splitting_")):
            metric = "energy" if path.name.startswith("feature_energy") else (
                "shift" if path.name.startswith("feature_shift") else "splitting")
            values.update(panel="feature", featureMetric=metric)
        else:
            values["panel"] = "spectra" if path.name.startswith("spectra_") else "map"
    except (OSError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RuntimeError) as error:
        raise ValueError("The original MCD measurement or its saved settings are incomplete.") from error

    def activate(child):
        if child._closed or child._exporting:
            raise ValueError("Wait for the current MCD export to finish.")
        child._source = child._source_draft = products.request.source
        child._sheet = ""
        child._output = ""
        child._manual_candidates, child._manual_links, child._review_regions = [], [], []
        child._feature_payload = child._window = child._suggestion = child._review_result = None
        child._traces = {}
        child._selected = ""
        child._center_manual = "center" in values
        child._values.update(values)
        if peak:
            child._methods, child._locators = {}, {}
            child._preferred_peak = child._manual_peak = None
            child._peak_selected = selected
            child._branch = selected[2] if selected else ""
            child._peak_cache[child._key(products)] = methods
            while len(child._peak_cache) > 4:
                child._peak_cache.pop(next(iter(child._peak_cache)))
        child.adoptProducts(products)
        # adoptProducts computes fresh automatic bounds. Reapply the precise
        # saved display ranges without changing the user's Fix checkboxes.
        child._values.update({k: values[k] for k in ("xmin", "xmax", "ymin", "ymax", "vmin", "vmax") if k in values})
        if not peak and payload.get("feature_analysis"):
            feature = payload["feature_analysis"][0].get("selected_feature") or {}
            if any(row["id"] == feature.get("id") for row in child._candidates()):
                child._selected = feature["id"]
                child._analyze_feature()
        child._queue_plot()
        child._publish()

    return activate
