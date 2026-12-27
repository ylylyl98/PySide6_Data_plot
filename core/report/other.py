"""Collect plots and local editing metadata from the other analysis workspaces."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re

from PIL import Image

from . import acquisition, data_files, gate_maps, measured_light
from .catalog import _date, _inside, _shared_conditions, _source_key, _source_name


_WORKFLOWS = {
    "cmp": ("Compare", "Compare"),
    "power": ("Power Dependence", "Power"),
    "mcd": ("MCD", "MCD"),
    "mcd_peak_shift": ("MCD Peak Shift", "MCD Peak Shift"),
    "shg": ("SHG", "SHG"),
    "megasweep": ("Megasweep", "Megasweep"),
}
_FOLDERS = {folder.casefold(): key for key, (folder, _) in _WORKFLOWS.items()}
_FOLDERS["power"] = "power"
_SCANS = {"power": "Power", "mcd": "Magnetic field", "mcd_peak_shift": "Magnetic field",
          "shg": "Angle"}


def _images(directory, batch, workflow):
    if batch is None:
        if directory.resolve() != directory or not directory.is_dir():
            return
        for folder, dirs, files in os.walk(directory):
            parent = Path(folder)
            if parent == directory:
                dirs[:] = [d for d in dirs if d.casefold() in _FOLDERS
                           and (not workflow or _FOLDERS[d.casefold()] == workflow)]
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and (parent / d).resolve() == parent / d)
            for name in sorted(files):
                if parent != directory and name.lower().endswith(".png") and not name.startswith("."):
                    yield parent / name
    else:
        yield from (path for path in batch if path.suffix.lower() == ".png")


def _metadata(png, workflow, cache):
    if workflow == "mcd":
        # One revision's settings enumerate its map, traces and spectra.
        # Never trust a filename from the manifest as a path to open.
        if png.parent not in cache:
            outputs = {}
            for path in png.parent.glob("result_MCD_settings_*.json"):
                if not _inside(path, png.parent):
                    continue
                try:
                    value = json.loads(path.read_bytes())
                    if value.get("workflow") == "MCD":
                        for name in value.get("outputs", []):
                            if isinstance(name, str):
                                outputs[name] = (path, value)
                except (OSError, ValueError, TypeError, AttributeError, RecursionError):
                    continue
            cache[png.parent] = outputs
        if png.name in cache[png.parent]:
            return cache[png.parent][png.name]
    if workflow == "shg":
        path = png.parent / "analysis_settings.json"
    elif workflow == "power" and png.stem.startswith("Power_peak_analysis"):
        path = png.with_suffix(".json")
    else:
        path = png.with_suffix(".json" if workflow == "megasweep" else ".metadata.json")
    if not _inside(path, png.parent):
        return None, {}
    payload = json.loads(path.read_bytes())
    if "outputs" in payload and png.name not in payload["outputs"]:
        return None, {}
    if workflow == "power" and payload.get("schema") == "power-analysis-export/2":
        # Trends and their heatmaps share one exported package. The trend
        # settings alone do not identify the measurement or channel.
        rows = []
        for sidecar in sorted(png.parent.glob("*.metadata.json")):
            if not _inside(sidecar, png.parent):
                continue
            panel = json.loads(sidecar.read_bytes())
            if panel.get("operation") == "Power Dependent":
                rows.extend(panel.get("sources", []))
        payload["sources"] = rows
    return path, payload


def _sources(payload):
    # For SHG twist comparisons only the sample identifies the measured device.
    allowed = {"measurement", "sample", "source", "source_kk", "source_kkp", "kk", "kkp"}
    sources = [s for s in payload.get("sources") or payload.get("inputs") or []
               if isinstance(s, dict) and str(s.get("role", "")).casefold() in allowed]
    if sources:
        return sources
    if isinstance(payload.get("source_descriptor"), dict):
        return [payload["source_descriptor"]]
    for key in ("source_file", "sample_csv", "source_csv", "source_path"):
        if isinstance(payload.get(key), str) and payload[key]:
            return [{"name": payload[key]}]
    return []


def _product(png, workflow, payload):
    if workflow == "cmp":
        panel = str(payload.get("operation", "")).removeprefix("Compare/")
        if panel in {"KK", "KKp", "KpK", "KpKp", "VP"}:
            return panel
    if workflow == "power":
        if payload.get("schema") == "power-analysis-export/2":
            return "Peak trends"
        panel = payload.get("processing", {}).get("panel")
        return panel if panel in ("KK", "KKp") else (
            "VP" if payload.get("operation") == "Power Dependent VP" else "Power dependence")
    if workflow == "shg":
        return {"shg_angular": "Angular", "shg_polar": "Polar"}.get(png.stem, "SHG")
    if workflow == "megasweep" and payload.get("format") == gate_maps.SERIES:
        return "Slices"
    if workflow == "megasweep" and payload.get("kind") in ("map", "slice", "curve"):
        return payload["kind"].title()
    if workflow == "mcd":
        revision = str(payload.get("export_id", ""))
        return png.stem.removesuffix("_" + revision).replace("_", " ")
    return _WORKFLOWS[workflow][1]


def workflow_figures(root, batch, workflow):
    directory = root / "Processed Data"
    cache = {}
    for path in _images(directory, batch, workflow):
        try:
            png = root / path
            if ".." in path.parts or re.search(r"[:\\/\x00]", path.name):
                continue
            parts = png.relative_to(directory).parts if png.is_relative_to(directory) else ()
            kind = _FOLDERS.get(parts[0].casefold()) if parts else None
            local = kind is None
            if local:
                if (workflow not in _WORKFLOWS or not path.is_absolute()
                        or (parts and parts[0].casefold() in ("pl", "drr"))
                        or any(part.startswith(".") for part in parts)
                        or not _inside(png, png.parent)):
                    continue
                # A user-selected destination grants access to this image only.
                kind, meta, payload = workflow, None, {}
            elif kind == "megasweep" and (series := gate_maps.series(png.parent)):
                # A series is one figure. Its middle cut is shown, and its table of contents names all of them.
                meta, payload = png.with_name("settings.json"), series
                if (workflow not in ("", None, kind) or not _inside(png, directory) or not _inside(meta, directory)
                        or series.get("status") != "complete" or series.get("cover") != png.name):
                    continue
            else:
                if ((workflow and kind != workflow) or not _inside(png, directory)
                        or any(part.startswith(".") for part in parts)):
                    continue
                if kind == "megasweep" and gate_maps.lone_cut(png):
                    continue
                meta, payload = _metadata(png, kind, cache)
            if kind == "mcd_peak_shift" and png.with_suffix(".csv").is_file():
                # A Peak Shift PNG and its numerical export form one figure.
                continue
            if payload.get("display_save_pending") or payload.get("pl_display_save_pending"):
                continue
            data = png.read_bytes()
            with Image.open(BytesIO(data), formats=["PNG"]) as image:
                image.verify()
            digest = sha256(data).hexdigest()
            sources = _sources(payload)
            first = sources[0] if sources else {}
            day, basis = _date(first, payload, {}, png)
            product = _product(png, kind, payload)
            # A generic product such as shg_polar.png does not contain a
            # measurement spot. Only parse fallback names with a device token.
            fallback = png.parent.name if kind in ("mcd", "megasweep") else png.name
            if not sources and re.search(r"(?i)(?<![a-z0-9])YZD?\d+(?![a-z0-9])", fallback):
                sources = [{"filename": fallback}]
            fields = _shared_conditions(sources, kind,
                                        {"y_axis_label": _SCANS.get(kind, "")}, {})
            if kind == "megasweep":
                names = [_source_name(s) for s in sources]
                fields.update(_acquisition={**gate_maps.center_wavelength(names), **acquisition.shared(names)},
                              _gate_map=gate_maps.fields(png, payload, root))
            if kind == "shg" and meta:
                names = [_source_name(s) for s in sources]
                fields.update(_acquisition=acquisition.shared(names), _light=measured_light.shg_conditions(payload, names),
                              _shg=measured_light.shg_results(payload))
                if png.stem in ("shg_angular", "shg_polar"):  # Two views of one analysis.
                    fields["_view_group"] = sha256(json.dumps(
                        [kind, meta.relative_to(root).as_posix(), payload.get("created_utc")]).encode()).hexdigest()[:24]
            if meta and (data_file := data_files.describe(root, png, meta, kind, payload)):
                fields["data_file"] = data_file
            source_keys = [_source_key(s) for s in sources]
            identity = [kind, product, digest, source_keys or [png.parent.name, png.name]]
            batch = kind == "megasweep" and product == "Slices"
            if batch:  # Another export of the same cuts can have the same picture.
                identity.append(png.parent.name)
            series = sha256(json.dumps([kind, product, source_keys], sort_keys=True).encode()).hexdigest()
            identifier = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
            yield dict(id=identifier, workflow=_WORKFLOWS[kind][1], product=product, title=png.parent.name if batch else png.stem,
                       kind=kind, series=series if source_keys else "",
                       source=_source_name(first), date=day, date_source=basis,
                       editable=bool(meta and kind != "mcd_peak_shift"),
                       png=png.name if local else png.relative_to(root).as_posix(), png_sha256=digest,
                       metadata=meta.relative_to(root).as_posix() if meta else "", dat="", dat_sha256="",
                       **({"local_png": str(png)} if local else {}), **fields)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError,
                Image.DecompressionBombError):
            continue
