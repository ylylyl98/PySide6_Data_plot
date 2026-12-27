"""Read completed experimental exports without opening the original measurements."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re

from PIL import Image

from core.pptx_figure_edit import figure_params
from core.pptx_figure_index import FigureIndex
from core.provenance import sha256_file
from . import acquisition, data_files, fixed_gate, measured_light
from .average_key import average_fields


@lru_cache(maxsize=4096)
def _validate_png(path, digest):
    """Remember successful decodes by content. Never cache pixels or trust timestamps."""
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("PNG changed while checking the export.")
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        image.load()


class _ReportIndex(FigureIndex):
    """Reports identify exact PNG files. Only slide matching needs an RGBA fingerprint."""

    def png_digest(self, path):
        if path in self._cache:
            return self._cache[path]
        digest = sha256_file(path)
        if not digest:
            raise ValueError("Unreadable PNG")
        _validate_png(path, digest)
        self._cache[path] = digest
        return digest

    _hash = png_digest


def _measurements(payload):
    sources = payload.get("sources") or payload.get("inputs") or []
    return [item for item in sources if isinstance(item, dict)
            and str(item.get("role", "")).casefold() == "measurement"]


def _source_name(source):
    # Descriptors may have been written on another OS. Never open these paths.
    raw = (source.get("filename") or source.get("name") or source.get("source_path")
           or source.get("path") or "")
    return str(raw).replace("\\", "/").rsplit("/", 1)[-1]


def _source_key(source):
    name = _source_name(source)
    relative = str(source.get("relative_path") or source.get("name") or name).replace("\\", "/")
    if relative.startswith("/") or ":" in relative or ".." in relative.split("/"):
        relative = name
    return relative.casefold(), source.get("sha256") or source.get("modified_utc") or ""


def _iso_date(value):
    try:
        return datetime.fromisoformat(str(value)).date().isoformat()
    except ValueError:
        return ""


def _date(source, payload, figure, png):
    for info in (source, payload):
        for key in ("capture_started_utc", "started_utc", "acquired_utc", "acquisition_date",
                    "measurement_date", "captured_at_utc"):
            if day := _iso_date(info.get(key)):
                return day, "acquisition"
    for match in re.finditer(r"(?<!\d)(20\d\d)[_-]?(\d\d)[_-]?(\d\d)(?!\d)", _source_name(source)):
        if day := _iso_date("-".join(match.groups())):
            return day, "filename"
    if day := _iso_date(source.get("modified_utc")):
        return day, "modified_utc"
    for info in (figure, payload):
        if day := _iso_date(info.get("created_utc")):
            return day, "created_utc"
    return datetime.fromtimestamp(png.stat().st_mtime, timezone.utc).date().isoformat(), "png_mtime"


def _scan(source, processing, plot):
    for key in (processing.get("y_axis_label"), plot.get("ylabel"), processing.get("y_axis")):
        label = str(key or "").strip().replace("−", "-")
        label = re.sub(r"\s*\(V\)$", "", label)
        if label.casefold() not in {"", "auto", "auto / default", "gate", "y", "gate voltage"}:
            return label
    if re.search(r"(?i)TG|BG", source):
        from core.processing_run import filename_auto_gate_axis_spec
        axis = filename_auto_gate_axis_spec(source)
        if axis:
            return axis.label.removesuffix(" (V)")
    return ""


def _conditions(source, workflow):
    from core.drr_baseline_candidates import parse_drr_acquisition_conditions
    from core.processing import parse_compare_rotation_angles

    name = source.replace("−", "-").replace("–", "-")
    # The acquisition parser also accepts arbitrary p-prefixed spot IDs.
    # Remove reserved tokens so PIXIS or PL cannot become the measurement spot.
    name = re.sub(r"(?i)(?<![a-z0-9])(?:pixis|pl|power|pol(?:arization)?)(?![a-z0-9])", "_", name)
    # Neither can the light and the time of a measurement in one word, such as pl633nm2uW1s. A spot behind a temperature,
    # as in 6Kp2, is a word of its own.
    name = re.sub(r"(?i)(?<![a-z0-9])p[a-z]*\d(?:[a-z0-9]|\.(?=\d))*?(?:nm|[mun\u00b5\u03bc]?w|[mun\u00b5\u03bc]?s|k|deg)(?:x?\d(?:[a-z0-9]|\.(?=\d))*)?(?![a-z0-9])", "_", name)
    name = re.sub(r"(?i)(?<![a-z0-9.])(\d+(?:[.p]\d+)?K)(?=p(?:\d+|[a-km-z])(?![a-z0-9]))", r"\1_", name)
    conditions = parse_drr_acquisition_conditions(name)
    sample = conditions.sample or ""
    # Generic stems such as sample_4K.csv and sample_PL_KK.csv introduce
    # conditions or channels, not a second device in the linked experiment.
    if re.search(r"(?i)(?<![a-z0-9])(?:sample|specimen|device)[_\-:=\s]+"
                 r"(?:\d+(?:[.p]\d+)?(?:K(?:PL|REF)?|m?T|uW|mW|nm|deg)|KKp?|KpKp?|VP|MCD|SHG|DRR|TG|BG)"
                 r"(?![a-z0-9])", name):
        sample = ""
    if not sample and (device := re.search(r"(?i)(?<![a-z0-9])YZD?\d+(?=(?:MEGASWEEP)?(?![a-z0-9]))", name)):
        sample = device.group()
    angles = []
    # PL files can encode Rot2 = 20.5° as Rot220p5deg. DRR files also
    # use plain Rot90deg, for which stripping a leading digit is unsafe.
    parsed = parse_compare_rotation_angles(name)
    if workflow in ("pl", "cmp", "power") or re.search(r"(?i)Rot(?:In|Out)", name):
        for label, value in (("In", parsed.rot1), ("Out", parsed.rot2)):
            if value is not None:
                angles.append(f"{label} {value:g}°")
    if not angles and not parsed.input_ambiguous and not parsed.output_ambiguous and conditions.rotation:
        for item in conditions.rotation.split(";"):
            arm, value = item.split("=")
            label = {"rotin": "In ", "rotout": "Out "}.get(arm.replace("rotation", "rot"), "")
            angles.append(f"{label}{value}°")
    return dict(device=sample.upper(), position=conditions.position or "",
                temperature=(conditions.temperature or "").replace("K", " K"),
                field=(conditions.magnetic_field or "").replace("T", " T"),
                angle=" / ".join(angles))


def _product(record, processing):
    if record.workflow == "pl":
        product = "Log" if record.role.startswith("log") else "Linear"
    elif processing.get("derivative_axes") == "XY":
        product = "d²(DR/R)/dXdY"
    elif processing.get("derivative_order") == 1:
        product = "d(DR/R)/dE"
    elif record.role.startswith("second"):
        product = "d²(DR/R)/dE²"
    else:
        product = "DR/R"
    scale = float(record.plot.get("png_width_scale", 1))
    return f"{product} · {scale:g}×" if scale > 1 else product


def _view_group(record, payload, figure, conditions):
    """Identify views of one measurement, where only the product or image width differs.

    A different background, range or repeat set is another measurement. Sources
    without a content hash or timestamp cannot prove a match, so those plots stay apart.
    """
    sources = [s for s in payload.get("sources") or payload.get("inputs") or [] if isinstance(s, dict)]
    keys = sorted((str(s.get("role", "")).casefold(), *_source_key(s)) for s in sources)
    if conditions["mixed_device"] or not _measurements(payload) or not all(key[-1] for key in keys):
        return ""
    processing = payload.get("processing") or {}
    background = (processing.get("background_mode") or processing.get("baseline_selection"),
                  processing.get("background_kind"), figure.get("png_background", payload.get("png_background")))
    identity = [record.workflow, keys, background, conditions, record.plot.get("xlim"), record.plot.get("ylim")]
    return sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]


def _shared_conditions(sources, workflow, processing, plot):
    """Averaged measurements must agree before a condition can label the map."""
    values = []
    for item in sources or [{}]:
        name = _source_name(item)
        values.append(dict(scan=_scan(name, processing, plot), **_conditions(name, workflow)))
    shared = {key: value if all(row[key] == value for row in values) else ""
              for key, value in values[0].items()}
    shared["mixed_device"] = len({row["device"] for row in values if row["device"]}) > 1
    return shared


def _entry(root, record, payload, dat_digest, png_digest):
    png, dat = record.png_path, record.dat_path
    sources = _measurements(payload)
    first = sources[0] if sources else {}
    source = _source_name(first)
    processing = payload.get("processing") or {}
    figure = (payload.get("figures") or {}).get(png.name, {})
    day, basis = _date(first, payload, figure, png)
    title = figure.get("display_title") or record.plot.get("title") or ""
    product = _product(record, processing)
    conditions = _shared_conditions(sources, record.workflow, processing, record.plot)
    # Numbered PL re-exports and machine-specific paths/timestamps do not
    # identify a view. Use each figure's plot, never the last plot on the DAT.
    identity = [record.workflow, [_source_key(item) for item in sources], dat_digest,
                product, record.plot, title, figure.get("plot_fingerprint")]
    identifier = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    try:
        params = figure_params(record)
        editable = True
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        editable = False
    entry = dict(id=identifier, png=png.relative_to(root).as_posix(),
                dat=dat.relative_to(root).as_posix(),
                metadata=record.metadata_path.relative_to(root).as_posix(),
                png_sha256=png_digest, dat_sha256=dat_digest,
                workflow=record.workflow.upper(), product=product, title=str(title),
                source=source, _acquisition=acquisition.shared([_source_name(item) for item in sources]),
                _gate_sources=fixed_gate.places(root, sources), date=day, date_source=basis, editable=editable,
                view_group=_view_group(record, payload, figure, conditions),
                **conditions, **average_fields(root, record, payload, sources, conditions, product))
    if record.workflow == "pl":
        entry["_light"] = measured_light.excitation([_source_name(item) for item in sources],
                                                    (payload.get("measured_with") or {}).get("excitation_nm"))
        entry["_dat_verified"] = data_files.pl_dat_agrees(payload, dat, dat_digest)
    if record.workflow == "drr":
        from core.drr_export_title import background_label

        background = background_label(processing) or figure.get("png_background", payload.get("png_background"))
        if background in ("BN", "N", "P", "P+N", "First", "Last", "Fitted"):
            entry["drr_background"] = background
    if editable and record.workflow == "drr":
        if entry["view_group"]:
            # A shared DAT can have several PNGs with different colors or titles.
            # Keep other plot settings, including the axes, focus and width, exact.
            style = {"title", "vmin", "vmax", "cmap", "center_zero", "clip_outliers",
                     "split_scale", "log_scale"}
            geometry = {k: v for k, v in record.plot.items() if k not in style}
            view = (entry["dat"], dat_digest, product, entry["view_group"], geometry)
            entry["drr_view_key"] = sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()[:32]
        # Local only. Reuse the per-PNG settings we just validated, including
        # old views on a shared DAT whose top-level plot has since changed.
        entry["_drr_preview"] = (params, figure.get("display_title", payload.get("display_title")))
    return entry


def _inside(path, directory):
    try:
        return (path.is_relative_to(directory) and ".." not in path.parts
                and path.resolve() == path and path.is_file())
    except (ValueError, OSError, RuntimeError):
        return False


def _sidecars(directory, selected):
    if selected is None:
        for folder, dirs, files in os.walk(directory):
            parent = Path(folder)
            dirs[:] = [name for name in dirs if not name.startswith(".")
                       and (parent / name).resolve() == parent / name]
            yield from (parent / name for name in files if name.endswith(".metadata.json"))
        return
    # All current exports publish the sidecar next to their shared DAT.
    # PNG-only callers may have a log, wide or numbered view with another stem.
    data = {path.with_suffix(".metadata.json") for path in selected if path.suffix.lower() == ".dat"}
    yield from data
    parents = {p.parent for p in selected if p.suffix.lower() == ".png"} - {p.parent for p in data}
    for parent in parents:
        yield from parent.glob("*.metadata.json")


def _maps(root, paths, every=False):
    directory = root / "Processed Data"
    if directory.resolve() != directory or not directory.is_dir():
        return []
    selected = None
    if paths is not None:
        batch = {root / p for p in paths}
        selected = {p for p in batch if _inside(p, directory)}
        if any(p.suffix.lower() == ".png" for p in batch) and not any(
                p.suffix.lower() == ".png" for p in selected):
            return []
    wanted = {p for p in selected or () if p.suffix.lower() == ".png"}
    from core.drr_auto_ledger import alternates, averages, group_id, results, unfinished
    from . import backgrounds
    from .average_key import _relative
    from .average_series import label
    # Publish one background per group unless the report's viewers can filter them.
    hidden = alternates(root, strict=True, every=every)
    series, saving = averages(root, every=every), unfinished(root)
    saved, runs = (results(root), backgrounds.batch_index(root)) if every else ({}, {})
    index = _ReportIndex(root)
    entries = {}
    errors = (OSError, ValueError, TypeError, AttributeError, OverflowError,
              RecursionError, Image.DecompressionBombError)
    for meta in sorted(_sidecars(directory, selected)):
        try:
            if meta.name in hidden or not _inside(meta, directory):
                continue
            payload = index._metadata(meta)
            if str(payload.get("operation", payload.get("workflow", ""))).lower() not in ("dr/r", "drr", "pl"):
                continue
            if saving:
                files = [_relative(root, item) for item in _measurements(payload)]
                key = group_id(files) if files and all(files) else None
                if key in saving and meta.name not in saving[key]:
                    continue
            dat = meta.with_suffix("").with_suffix(".dat")
            if not _inside(dat, directory) or not dat.stat().st_size:
                continue
            outputs = payload.get("outputs", [])
            if not isinstance(outputs, list) or dat.name not in outputs:
                continue
            dat_digest = None
            for name in outputs:
                if (not isinstance(name, str) or not name.lower().endswith(".png")
                        or re.search(r"[/\\:\x00]", name)):
                    continue
                png = meta.parent / name
                if (wanted and png not in wanted) or not _inside(png, directory):
                    continue
                try:
                    # Reuse the editor's validation of pending flags, roles,
                    # per-image plots, explicit data links and legacy PL banks.
                    for record in index.find_png(png, metadata_path=meta):
                        if record.dat_path != dat:
                            continue
                        dat_digest = dat_digest or sha256_file(dat)
                        if dat_digest:
                            entry = _entry(root, record, payload, dat_digest, index.png_digest(png))
                            if meta.name in series:
                                label(entry, series[meta.name], len(_measurements(payload)))
                            if every and record.workflow == "drr":
                                backgrounds.describe(root, entry, payload, _measurements(payload), saved.get(meta.name),
                                                     runs, lambda name: _conditions(name, "drr")["angle"])
                            # Prefer the original unnumbered PL export during a
                            # history scan, even if _01 sorts before _linear.
                            previous = entries.get(entry["id"])
                            if not previous or len(entry["png"]) < len(previous["png"]):
                                entries[entry["id"]] = entry
                except errors:
                    continue
        except errors:
            continue
    return backgrounds.current_renderings(entries.values()) if every else list(entries.values())


def collect(root: Path, paths: Iterable[Path] | None = None, workflow: str = "", *,
            every_background: bool = False) -> list[dict]:
    """Read one successful export batch or the experiment's Processed Data history.

    Outside that tree only explicitly supplied absolute read-only PNGs are
    eligible, and only for a named workflow. Discard local_png after ingest.
    """
    from .other import workflow_figures

    root = Path(root).resolve()
    batch = None if paths is None else tuple(Path(path) for path in paths)
    workflow = (workflow or "").casefold()
    entries = {}
    if workflow in ("", "pl", "drr"):
        for item in _maps(root, batch, every_background):
            if not workflow or item["workflow"].lower() == workflow:
                entries[item["id"]] = item
    if workflow not in ("pl", "drr"):
        for item in workflow_figures(root, batch, workflow):
            entries.setdefault(item["id"], item)
    if workflow in ("", "mcd_peak_shift"):
        from .peak_plot import collect_peak_plots
        for item in collect_peak_plots(root, batch):
            entries.setdefault(item["id"], item)
    return list(entries.values())
