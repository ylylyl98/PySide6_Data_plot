"""Validate report-linked SHG and Megasweep recipes before opening native editors."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path, PureWindowsPath

from core.provenance import sha256_file


_SHG_IMAGES = {"shg_angular.png": "cartesian", "shg_polar.png": "polar"}
_SHG_ROLES = {"measurement": "single", "reference": "reference", "sample": "sample",
              "background": "background", "reference_background": "backgroundA",
              "sample_background": "backgroundB"}
_BACKGROUND_ROLES = ("custom", "p", "n", "bn")


def _source(root: Path, value: str, *, relative: bool = False) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("The export has no valid original CSV path.")
    windows = PureWindowsPath(value)
    path = Path(value.replace("\\", "/"))
    names = path.parts[1:] if path.is_absolute() else path.parts
    if ((windows.drive or windows.root) and not path.is_absolute()
            or relative and path.is_absolute() or ".." in names or any(":" in name for name in names)):
        raise ValueError("The original CSV path does not match this experiment.")
    path = root / path
    if (path.suffix.casefold() != ".csv" or not path.is_relative_to(root)
            or path.resolve() != path or not path.is_file()):
        raise ValueError("The original CSV must be a local file inside the experiment folder.")
    return path


def _shg(root, path, payload):
    outputs = payload.get("outputs")
    if (path.name not in _SHG_IMAGES or payload.get("workflow") != "SHG"
            or not isinstance(outputs, list) or path.name not in outputs):
        raise ValueError("The SHG settings do not describe this plot.")
    sources = {}
    for item in payload.get("inputs", []):
        role = _SHG_ROLES.get(item.get("role"))
        if role is None or role in sources:
            raise ValueError("The SHG export does not identify each source uniquely.")
        relative = item.get("source_relative_path")
        source = _source(root, relative if relative else item.get("source_path"), relative=bool(relative))
        if digest := item.get("sha256"):
            if digest != sha256_file(source):
                raise ValueError("An SHG source CSV has changed since export.")
        sources[role] = str(source)
    compare = payload.get("mode") == "SHG Compare / Twist Angle"
    expected = {"reference", "sample"} if compare else {"single"}
    options = payload.get("export_options") or {}
    settings = payload.get("processing_settings", payload.get("settings")) or {}
    if settings.get("background_method") == "external":
        expected.update(("backgroundA", "backgroundB") if compare else ("background",))
    if set(sources) != expected or (compare and sources["reference"] == sources["sample"]):
        raise ValueError("The SHG export is missing its original measurement or background sources.")
    display = dict(mode="compare" if compare else "single", angleView=_SHG_IMAGES[path.name],
                   comparisonView="normalized" if options.get("normalized_plots") else "raw",
                   exportCsv=bool(options.get("include_csv")), exportCleaned=bool(options.get("include_cleaned")))
    return lambda child: child.open_report_figure(root, sources, payload, display)


def _megasweep(root, payload):
    if (payload.get("mode") not in ("PL", "Reflection", "Transport")
            or payload.get("kind") not in ("map", "slice", "curve")
            or not isinstance(payload.get("parameters"), dict)):
        raise ValueError("The Megasweep export does not identify a saved map or cut.")

    def backgrounds(values):
        if not isinstance(values, list):
            raise ValueError("The Megasweep background list is invalid.")
        return [str(_source(root, value)) for value in values]

    parameters = dict(payload["parameters"])
    groups = parameters.get("background_groups") or {}
    parameters["background_groups"] = {role: backgrounds(groups.get(role, [])) for role in _BACKGROUND_ROLES}
    recipe = dict(mode=payload["mode"], parameters=parameters,
                  source_path=str(_source(root, payload.get("source_path"))),
                  background_paths=backgrounds(payload.get("background_paths", [])))
    return lambda child: child.open_report_figure(root, recipe)


def prepare(root: Path, path: Path, metadata: Path | None, workflow: str) -> Callable:
    """Read only the recorded sources and provide an action for the Qt main thread."""
    path = Path(path)
    if workflow not in ("shg", "megasweep") or metadata is None:
        raise ValueError("The original scan export settings are unavailable.")
    metadata = Path(metadata)
    from core.megasweep.slice_export import SETTINGS, slice_record
    series = workflow == "megasweep" and metadata.name == SETTINGS
    expected = (path.with_name("analysis_settings.json") if workflow == "shg"
                else path.with_name(SETTINGS) if series else path.with_suffix(".json"))
    try:
        if (path.suffix.casefold() != ".png" or path.resolve() != path or not path.is_file()
                or metadata != expected or metadata.resolve() != metadata or not metadata.is_file()):
            raise ValueError("The figure and its original settings must be in the same local export folder.")
        root = Path(root).resolve()
        payload = slice_record(path) if series else json.loads(metadata.read_bytes())
        if payload is None:
            raise ValueError("The settings of the exported slices do not describe this plot.")
        if workflow == "shg":
            return _shg(root, path, payload)
        return _megasweep(root, payload)
    except (OSError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
        raise ValueError("The scan export or its original CSV files could not be verified.") from exc
