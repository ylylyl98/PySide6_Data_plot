from __future__ import annotations

from core.typography import FONT_FAMILY, save_figure, with_plot_font

import csv
from dataclasses import asdict, is_dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import re
import shutil
import textwrap
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Dict, Iterable
from uuid import uuid4
from time import perf_counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import matplotlib
matplotlib.use("Agg", force=True)
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.colors import LogNorm, Normalize, TwoSlopeNorm
from matplotlib.font_manager import FontProperties
from matplotlib.ticker import FixedFormatter, FixedLocator, FuncFormatter, NullFormatter, NullLocator

from core.loader import DataCube
from core.drr_export_title import TITLE_POLICY_VERSION, background_label, display_title
from core.plotting import COMPARE_PANEL_ORDER, HeatmapParams, plot_heatmap, resolve_split_boundary, plain_log_ticks, visible_mesh_data
from core.png_render_timing import TimedPngCanvas, collect_png_timings, time_png_stage
from core.png_geometry import widened_figsize
from core.processing import background_correct_cube, parse_compare_gate_condition, power_group_title, valley_polarization_cube
from app_version import __version__

if TYPE_CHECKING:
    from core.shg import ShgProcessResult, ShgSettings, ShgSweepData
    from core.shg_fit import ShgAngularFitResult, ShgTwistFitResult


def __getattr__(name):
    """Keep legacy SHG type aliases available without loading SHG for PNGs."""
    if name in {'ShgProcessResult', 'ShgSettings', 'ShgSweepData'}:
        from core import shg
        return getattr(shg, name)
    if name in {'ShgAngularFitResult', 'ShgTwistFitResult'}:
        from core import shg_fit
        return getattr(shg_fit, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def save_as_dat(gate, energy, Z, *, user_folder='./YZ315', subfolder='Processed Data',
                csv_filename=None, basename_override=None, name_suffix='',
                energy_label='Photon energy', energy_unit='eV', gate_precision=6,
                data_precision=10):
    """Defer the numerical processing backend until a DAT export is requested."""
    from core.processing_run import save_as_dat as write_dat
    return write_dat(gate, energy, Z, user_folder=user_folder, subfolder=subfolder,
                    csv_filename=csv_filename, basename_override=basename_override,
                    name_suffix=name_suffix, energy_label=energy_label,
                    energy_unit=energy_unit, gate_precision=gate_precision,
                    data_precision=data_precision)


# Match the Streamlit-style export geometry used by the desktop app.
EXPORT_FIGSIZE = (8.0, 6.2)
EXPORT_DPI = 150
EXPORT_AXES_RECT = (0.16, 0.12, 0.76, 0.72)
# Bump when the PNG canvas/layout changes so cached analyses refresh their
# figure while retaining the already computed DAT product.
HEATMAP_PNG_RENDER_VERSION = 3
DEFAULT_PROCESSED = "Processed Data"
PL_STAGING = ".pl-export-"  # Folders beside the results while an automatic PL export is written.
EXPORT_METADATA_SCHEMA_VERSION = 1


class ExportPathResult(dict[str, Path]):
    """Path mapping with non-breaking status information for the caller."""

    def __init__(self, *args, save_status: str = "created", **kwargs):
        super().__init__(*args, **kwargs)
        self.save_status = save_status


def _metadata_jsonable(value):
    if is_dataclass(value):
        return {key: _metadata_jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _metadata_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_metadata_jsonable(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


@lru_cache(maxsize=128)
def _cached_file_sha256(
    resolved_path: str,
    size_bytes: int,
    modified_ns: int,
    changed_ns: int,
) -> str:
    """Hash one unchanged source once per app session."""
    del size_bytes, modified_ns, changed_ns  # These values intentionally form the cache key.
    digest = hashlib.sha256()
    with Path(resolved_path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_descriptor(folder: str, file_name: str, *, role: str = "source") -> dict:
    raw = str(file_name)
    path = Path(raw)
    if not path.is_absolute():
        path = Path(folder) / path
    descriptor = {
        "role": role,
        "name": raw,
        "filename": path.name,
        "path": str(path),
        "source_path": str(path),
        "processing_input_path": str(path),
        "exists": False,
    }
    try:
        descriptor["exists"] = path.is_file()
    except OSError:
        return descriptor
    if not descriptor["exists"]:
        return descriptor
    try:
        stat = path.stat()
        descriptor.update({
            "size_bytes": stat.st_size,
            "modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        })
        descriptor["sha256"] = _cached_file_sha256(
            str(path.resolve()),
            int(stat.st_size),
            int(stat.st_mtime_ns),
            int(stat.st_ctime_ns),
        )
    except OSError:
        descriptor["sha256"] = None
    return descriptor


def write_export_metadata(
    folder: str,
    output_paths: Iterable[Path],
    *,
    operation: str,
    input_files: Iterable[tuple[str, str]] = (),
    processing: dict | None = None,
    plot: object | None = None,
    outputs: Iterable[Path] | None = None,
    extra: dict | None = None,
    dataset_type: str = "processed_2d",
    output_manifest: Iterable[tuple[str, Path]] | None = None,
    source_descriptors: Iterable[dict] | None = None,
    exclusive: bool = False,
) -> Path:
    """Write the sidecar of these outputs. ``exclusive`` never replaces one that exists."""
    paths = [Path(path) for path in output_paths]
    if not paths:
        raise ValueError("At least one output path is required for metadata.")
    output_list = [Path(path) for path in (outputs or paths)]
    payload = {
        "schema_version": EXPORT_METADATA_SCHEMA_VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "app_version": __version__,
        "operation": operation,
        "workflow": operation,
        "dataset_type": dataset_type,
        "sources": (
            list(source_descriptors)
            if source_descriptors is not None
            else [_source_descriptor(folder, name, role=role) for role, name in input_files if name]
        ),
        "processing": _metadata_jsonable(processing or {}),
        "plot": _metadata_jsonable(plot or {}),
        "outputs": [path.name for path in output_list],
    }
    if output_manifest is not None:
        payload["output_manifest"] = [
            {"role": role, "filename": Path(path).name}
            for role, path in output_manifest
        ]
    payload["inputs"] = list(payload["sources"])
    if extra:
        payload.update(_metadata_jsonable(extra))
    metadata_path = paths[0].with_suffix(".metadata.json")
    temporary_path = metadata_path.with_name(
        f".{metadata_path.name}.{uuid4().hex}.tmp"
    )
    try:
        temporary_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        _promote(temporary_path, metadata_path, exclusive)
    finally:
        temporary_path.unlink(missing_ok=True)
    return metadata_path


def ensure_processed_dir(folder: str, processed_name: str = DEFAULT_PROCESSED) -> Path:
    out = Path(folder) / processed_name
    out.mkdir(parents=True, exist_ok=True)
    return out


def _name_no_csv_ext(file_name: str) -> str:
    name = Path(file_name).name
    return name[:-4] if name.lower().endswith(".csv") else name


def safe_stem(file_name: str, max_len: int = 140) -> str:
    if max_len < 1:
        raise ValueError("An export stem needs at least one character.")
    stem = _name_no_csv_ext(file_name).replace("$", "")
    stem = re.sub(r'[<>:"/\\|?*]+', "_", stem)
    stem = re.sub(r"\s+", " ", stem).strip().replace(" ", "_")
    if len(stem) <= max_len:
        return stem
    if max_len <= 3:
        return stem[:max_len]
    head = 90 if max_len > 92 else max(1, (max_len - 2) * 2 // 3)
    tail = max_len - head - 2
    return stem[:head] + "__" + stem[-tail:]


def compare_scale_short(scale_tag: str) -> str:
    return "Log" if str(scale_tag).strip().lower().startswith("log") else "Lin"


def format_background_tag(background: float) -> str:
    value = float(background)
    if abs(value) < 1e-12:
        return "Bkg0"
    if abs(value - round(value)) < 1e-9:
        text = str(int(round(value)))
    else:
        text = f"{value:.6g}"
    text = text.replace("-", "m").replace("+", "").replace(".", "p")
    return f"Bkg{text}"


def corrected_compare_export_base(channel: str, source_file: str, scale_tag: str) -> str:
    return f"{channel}_{safe_stem(source_file)}_C_{compare_scale_short(scale_tag)}"


def compare_source_title(source_file: str) -> str:
    return safe_stem(source_file, max_len=180)


def _tokenize_export_stem(file_name: str) -> list[str]:
    return [token for token in safe_stem(file_name, max_len=220).split("_") if token]


def _first_matching_token(file_name: str, pattern: str) -> str:
    for token in _tokenize_export_stem(file_name):
        match = re.match(pattern, token, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return ""


def _extract_power_uw(file_name: str) -> str:
    match = re.search(r"(\d+(?:[pP\.]\d+)?)\s*uW", safe_stem(file_name, max_len=220), flags=re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).replace("P", "p")


def _compact_shared_vp_source_stem(kk_source: str, kkp_source: str) -> str:
    kk_tokens = _tokenize_export_stem(kk_source)
    kkp_tokens = set(_tokenize_export_stem(kkp_source))
    out: list[str] = []
    seen: set[str] = set()
    for token in kk_tokens:
        keep = None
        if token in kkp_tokens and not re.match(r"Rot\s*2", token, flags=re.IGNORECASE):
            keep = token
        else:
            nm_match = re.match(r"(\d+(?:p\d+|\.\d+)?nm)", token, flags=re.IGNORECASE)
            if nm_match:
                keep = nm_match.group(1)
        if keep and keep not in seen:
            out.append(keep)
            seen.add(keep)
    if not out:
        out = ["KK-KKp"]
    return safe_stem("_".join(out), max_len=130)


def _compact_vp_title_stem(source_files: Dict[str, str]) -> str:
    kk_source = source_files.get("KK", "KK")
    kkp_source = source_files.get("KKp", "KKp")
    sample = _first_matching_token(kk_source, r"([A-Za-z]+\d+)")
    scan = _first_matching_token(kk_source, r"(pX\d+[A-Za-z0-9]*)")
    temp = _first_matching_token(kk_source, r"(\d+(?:p\d+|\.\d+)?K[A-Za-z]*)")
    wavelength = _first_matching_token(kk_source, r"(\d+(?:p\d+|\.\d+)?nm)")
    kk_power = _extract_power_uw(kk_source)
    kkp_power = _extract_power_uw(kkp_source)
    rot1 = _first_matching_token(kk_source, r"(Rot1[^_]+)")
    gate = parse_compare_gate_condition(kk_source) or parse_compare_gate_condition(kkp_source)

    tokens = [token for token in (sample, scan, temp, wavelength) if token]
    if kk_power or kkp_power:
        tokens.append(f"P{kk_power or '?'}-{kkp_power or '?'}uW")
    if rot1:
        tokens.append(rot1)
    if gate:
        tokens.append(gate)
    return safe_stem("_".join(tokens) if tokens else _compact_shared_vp_source_stem(kk_source, kkp_source), max_len=130)


def vp_compare_title(source_files: Dict[str, str], background: float, scale_tag: str) -> str:
    shared = _compact_vp_title_stem(source_files)
    return f"VP_{shared}_{format_background_tag(background)}_{compare_scale_short(scale_tag)}"


def vp_compare_export_base(source_files: Dict[str, str], background: float, scale_tag: str) -> str:
    shared = _compact_vp_title_stem(source_files)
    return f"VP_{shared}_{format_background_tag(background)}_C_{compare_scale_short(scale_tag)}"


def _unique_path(out_dir: Path, base: str, ext: str = ".png") -> Path:
    p = out_dir / f"{base}{ext}"
    if not p.exists():
        return p
    for idx in range(1, 1000):
        p2 = out_dir / f"{base}_{idx:02d}{ext}"
        if not p2.exists():
            return p2
    return p


def _unique_result_stem(out_dir: Path, base: str, suffixes: Iterable[str]) -> str:
    """Return one collision-safe stem for a group of related output files."""
    suffixes = tuple(str(suffix) for suffix in suffixes)
    for idx in range(1000):
        stem = base if idx == 0 else f"{base}_{idx:02d}"
        # Also a link to a missing file takes its name.
        if not any(os.path.lexists(out_dir / f"{stem}{suffix}") for suffix in suffixes):
            return stem
    raise OSError(f"Could not allocate a collision-safe output stem for {base!r}.")


def create_unique_package_dir(root: str | Path, base: str) -> Path:
    """Create one collision-safe directory for a logical analysis package."""
    package_root = Path(root)
    package_root.mkdir(parents=True, exist_ok=True)
    safe_base = safe_stem(base, max_len=110).rstrip(" ._") or "analysis"
    for idx in range(1000):
        name = safe_base if idx == 0 else f"{safe_base}_{idx:02d}"
        candidate = package_root / name
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError(f"Could not allocate an analysis package for {base!r}.")


def _save_heatmap_png(path: Path, cube: DataCube, params: HeatmapParams, *, drr: bool,
                      png_title: str | None = None, png_metadata: dict[str, str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if params.y_axis_log and np.any(np.asarray(cube.gate) <= 0):
        positive = np.isfinite(cube.gate) & (np.asarray(cube.gate) > 0)
        if not np.any(positive):
            raise ValueError("Log power export needs positive power points.")
        cube = DataCube(cube.energy, np.asarray(cube.gate)[positive], np.asarray(cube.Z)[positive],
                        cube.gate_label, cube.title, cube.cbar_label)
    with time_png_stage('build'):
        fig = _build_streamlit_style_heatmap_fig(cube, params, drr=drr, png_title=png_title)
    try:
        # These exports use fixed axes positions, with no automatic layout.
        # Keep the complete figure canvas so every heatmap has the same pixel
        # dimensions and axes margins regardless of labels or colorbar text.
        save_figure(fig,
            path,
            dpi=fig.dpi,
            facecolor=fig.get_facecolor(),
            edgecolor="none",
            # Pass the full figure bounds explicitly so a user's
            # ``savefig.bbox`` rcParam cannot reintroduce tight cropping.
            bbox_inches=fig.bbox_inches,
            pad_inches=0,
            # Lower zlib effort changes file size, not the decoded pixels.
            pil_kwargs={"compress_level": 1},
            **({"metadata": png_metadata} if png_metadata else {}),
        )
    finally:
        plt.close(fig)
    return path


def _prettify_title(text: str) -> str:
    if not text:
        return ""
    t = str(text)
    t = t.replace("~", " ").replace("_", " ")
    t = re.sub(r"(\d+(?:\.\d+)?)\s*degree\b", r"\1 deg", t, flags=re.IGNORECASE)

    def _ms_to_s(m: re.Match[str]) -> str:
        ms = float(m.group(1))
        s = ms / 1000.0
        s_txt = str(int(round(s))) if abs(s - round(s)) < 1e-9 else f"{s:g}"
        return f"{s_txt}s"

    t = re.sub(r"(\d+(?:\.\d+)?)\s*msx\b", _ms_to_s, t, flags=re.IGNORECASE)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*ms\b", _ms_to_s, t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _wrap_title_to_fig_span(
    fig,
    text: str,
    left_x: float,
    right_x: float,
    *,
    fontsize: int = 16,
    weight: str = "bold",
    max_lines: int = 3,
) -> str:
    if not text:
        return ""
    text = _prettify_title(text)
    try:
        canvas = getattr(fig, "canvas", None)
        get_renderer = getattr(canvas, "get_renderer", None)
        if not callable(get_renderer):
            raise RuntimeError("Figure canvas does not provide a renderer")
        renderer = get_renderer()
        wpx, _ = canvas.get_width_height()
    except Exception:
        renderer = None
        wpx = 800
    max_w_px = max(40, (right_x - left_x) * wpx)
    if renderer is None:
        return "\n".join(textwrap.wrap(text, width=40)[:max_lines])
    fp = FontProperties(family=FONT_FAMILY, size=fontsize, weight=weight)
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = (cur + " " + w).strip() if cur else w
        tw, _, _ = renderer.get_text_width_height_descent(trial, fp, ismath=False)
        if tw <= max_w_px or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return "\n".join(lines)


def _cb_fmt_compact(x: float, _pos: float | None = None) -> str:
    if not np.isfinite(x):
        return ""
    ax = abs(float(x))
    if ax < 1e-12:
        return "0"
    return f"{x:.4g}" if 1e-2 <= ax < 1e4 else f"{x:.0e}".replace("+0", "+").replace("-0", "-")


def _cb_fmt_sci0(x: float, _pos: float | None = None) -> str:
    if not np.isfinite(x):
        return ""
    x = float(x)
    if x == 0.0:
        return "0"
    s = f"{x:.0e}"
    mant, exp = s.split("e")
    return f"{mant}e{int(exp)}"


def _axis_edges_from_centers(values: np.ndarray, *, log_scale: bool = False) -> np.ndarray:
    v = np.asarray(values, float).ravel()
    if v.size == 0:
        raise ValueError("Axis cannot be empty.")
    if log_scale:
        if np.any(~np.isfinite(v)) or np.any(v <= 0):
            raise ValueError("Log axis requires finite positive coordinates.")
        if v.size == 1:
            factor = 10.0 ** 0.05
            return np.asarray([float(v[0]) / factor, float(v[0]) * factor], float)
        mids = np.sqrt(v[:-1] * v[1:])
        first = float(v[0]) / np.sqrt(float(v[1]) / float(v[0]))
        last = float(v[-1]) * np.sqrt(float(v[-1]) / float(v[-2]))
        return np.concatenate(([first], mids, [last]))
    if v.size == 1:
        pad = max(1e-9, abs(float(v[0])) * 1e-6, 0.5)
        return np.asarray([float(v[0]) - pad, float(v[0]) + pad], float)
    mids = 0.5 * (v[:-1] + v[1:])
    first = float(v[0]) - 0.5 * float(v[1] - v[0])
    last = float(v[-1]) + 0.5 * float(v[-1] - v[-2])
    return np.concatenate(([first], mids, [last]))


@with_plot_font
def _build_streamlit_style_heatmap_fig(cube: DataCube, params: HeatmapParams, *, drr: bool,
                                      png_title: str | None = None):
    e = np.asarray(cube.energy, float).ravel()
    g = np.asarray(cube.gate, float).ravel()
    z = np.asarray(cube.Z, float)
    if z.shape != (g.size, e.size):
        raise ValueError('Heatmap values must have shape (y coordinates, x coordinates).')

    triple = params.split_scale is not None and params.split_scale.split_x2 is not None
    wide = params.png_width_scale > 1.0
    fig = plt.figure(figsize=widened_figsize(EXPORT_FIGSIZE, params.png_width_scale),
                     dpi=EXPORT_DPI, facecolor="white")
    TimedPngCanvas(fig)
    ax = fig.add_axes(EXPORT_AXES_RECT)
    axpos = ax.get_position()

    split_render = None
    if params.split_scale is not None:
        split_render = plot_heatmap(ax, cube, params, visible_only=drr)
        ax.set_title("")
        im = split_render.primary
        vmin = float(params.split_scale.left_vmin)
        vmax = float(params.split_scale.left_vmax)
    else:
        if params.clip_outliers:
            z = np.minimum(z, float(params.vmax))
        vmin = float(params.vmin)
        vmax = float(params.vmax)
        if vmax <= vmin:
            vmax = vmin * 1.01 if vmin != 0 else 1.0
        cmap = params.cmap
        if bool(params.log_scale):
            if vmin <= 0:
                pos = z[np.isfinite(z) & (z > 0)]
                vmin = float(np.nanmin(pos)) if pos.size else 1e-12
            vmin = max(vmin, 1e-12)
            vmax = max(vmax, vmin * 1.01)
            norm = LogNorm(vmin=vmin, vmax=vmax, clip=True)
        else:
            if bool(params.center_zero) and (vmin < 0.0 < vmax):
                norm = TwoSlopeNorm(vmin=vmin, vcenter=0.0, vmax=vmax)
            else:
                norm = Normalize(vmin=vmin, vmax=vmax)

        mesh_data = (_axis_edges_from_centers(e),
                     _axis_edges_from_centers(g, log_scale=bool(params.y_axis_log)), z)
        if drr:
            mesh_data = visible_mesh_data(*mesh_data, params.xlim, params.ylim,
                                          y_axis_log=params.y_axis_log)
        im = ax.pcolormesh(
            *mesh_data,
            shading="flat",
            cmap=cmap,
            norm=norm,
        )

    ax.set_xlabel(params.xlabel, fontsize=16)
    ax.set_ylabel(params.ylabel, fontsize=16)
    ax.tick_params(axis="both", labelsize=14)
    ax.xaxis.get_offset_text().set_visible(False)
    ax.yaxis.get_offset_text().set_visible(False)
    ax.set_xlim(params.xlim)
    if params.y_axis_log:
        ax.set_yscale("log")
        plain_log_ticks(ax.yaxis)
    ax.set_ylim(params.ylim)
    if split_render is None:
        from core.plotting import add_right_axis
        add_right_axis(ax, params.right_axis)

    cbar_w = (0.42 if split_render is not None else 0.24) * axpos.width
    cbar_h = 0.018
    cbar_x = axpos.x1 - cbar_w
    cbar_y = axpos.y1 + 0.004
    title_left = axpos.x0
    # Reserve a small fixed gap so long titles cannot run into the colorbar's
    # left tick label while keeping the same canvas and axes rectangle.
    if triple:
        from core.compact_region_export import complete_title
        cbar_w = .34 * axpos.width
        cbar_x = axpos.x1 - cbar_w
        if not drr and not wide:
            complete_title(fig, _prettify_title(params.title), title_left, cbar_x - .03)
    elif drr:
        from core.compact_region_export import complete_title
        # DRR title fitting follows colorbar creation to measure occupied space.
    elif not wide:
        title_right = cbar_x - 0.06
        title_wrapped = _wrap_title_to_fig_span(
            fig, params.title, title_left, title_right,
            fontsize=16, weight="bold", max_lines=3,
        )
        fig.text(title_left, 0.95, title_wrapped, ha="left", va="top", fontsize=16,
                 fontweight="bold", linespacing=1.0)

    is_derivative = bool(drr and ("d(" in str(params.cbar_label) or "d2(" in str(params.cbar_label)))

    def _style_colorbar(cb, lo: float, hi: float, *, title: str) -> None:
        if params.log_scale:
            mid = float((lo * hi) ** 0.5)
            cb.locator = mticker.LogLocator(base=10, subs=(1.0, 2.0, 5.0))
            cb.update_ticks()
        else:
            mid = 0.0 if (bool(params.center_zero) and (lo < 0.0 < hi)) else float(0.5 * (lo + hi))
        ticks = [lo, mid, hi]
        cb.set_ticks(ticks)
        if drr and not is_derivative:
            labels = [f"{float(t):.2f}" if np.isfinite(t) else "" for t in ticks]
            cb.ax.xaxis.set_major_locator(FixedLocator(ticks))
            cb.ax.xaxis.set_major_formatter(FixedFormatter(labels))
        else:
            formatter = FuncFormatter(_cb_fmt_sci0 if is_derivative else _cb_fmt_compact)
            cb.ax.xaxis.set_major_formatter(formatter)
            cb.formatter = formatter
            cb.update_ticks()
        cb.ax.xaxis.get_offset_text().set_visible(False)
        cb.ax.xaxis.set_minor_locator(NullLocator())
        cb.ax.xaxis.set_minor_formatter(NullFormatter())
        cb.ax.xaxis.set_ticks_position("top")
        cb.ax.xaxis.set_label_position("top")
        cb.ax.tick_params(top=True, labeltop=True, bottom=False, labelbottom=False, pad=1, labelsize=11 if split_render is not None else 14)
        cb.ax.set_title(title, fontsize=9 if split_render is not None else 16, fontweight="bold", loc="center", pad=1)

    if drr:
        from core.compact_region_export import compact_colorbars
        from core.plotting import HeatmapRender
        compact_colorbars(fig, split_render or HeatmapRender(im), left=cbar_x, right=axpos.x1,
                          bottom=cbar_y, label=params.cbar_label, drr_header=True)
        if not wide:
            renderer = fig.canvas.get_renderer()
            obstacles = [a.get_tightbbox(renderer) for a in fig.axes[1:]]
            obstacles += [t.get_window_extent(renderer) for t in fig.texts
                          if t.get_gid() == 'drr-colorbar-quantity']
            complete_title(fig, png_title if png_title is not None else display_title(params.title), title_left, axpos.x1,
                           obstacles=obstacles)
            # Keep the title first for existing export consumers.
            fig.texts.insert(0, fig.texts.pop())

    elif triple:
        from core.compact_region_export import compact_colorbars
        compact_colorbars(fig, split_render, left=cbar_x, right=axpos.x1,
                          bottom=cbar_y, label=params.cbar_label)
    elif split_render is None:
        cax = fig.add_axes([cbar_x, cbar_y, cbar_w, cbar_h])
        cb = fig.colorbar(im, cax=cax, orientation="horizontal")
        _style_colorbar(cb, vmin, vmax, title=params.cbar_label)
    else:
        split = params.split_scale
        gap = 0.025 * axpos.width
        each_w = 0.5 * (cbar_w - gap)
        left_cax = fig.add_axes([cbar_x, cbar_y, each_w, cbar_h])
        right_cax = fig.add_axes([cbar_x + each_w + gap, cbar_y, each_w, cbar_h])
        left_cb = fig.colorbar(split_render.primary, cax=left_cax, orientation="horizontal")
        right_cb = fig.colorbar(split_render.secondary, cax=right_cax, orientation="horizontal")
        boundary = float(split_render.split_x)
        _style_colorbar(
            left_cb,
            float(split.left_vmin),
            float(split.left_vmax),
            title=f"{params.cbar_label} | x ≤ {boundary:.6g}",
        )
        _style_colorbar(
            right_cb,
            float(split.right_vmin),
            float(split.right_vmax),
            title=f"{params.cbar_label} | x ≥ {boundary:.6g}",
        )

    if wide:
        from core.compact_region_export import compact_wide_header
        from core.png_geometry import compact_horizontal_margins
        compact_horizontal_margins(fig)
        compact_wide_header(fig, ax, (png_title if png_title is not None else display_title(params.title))
                            if drr else _prettify_title(params.title))
    return fig


def export_pl_pngs_and_dat(
    folder: str,
    file_name: str,
    *,
    cube_linear: DataCube,
    cube_log: DataCube,
    params_linear: HeatmapParams,
    params_log: HeatmapParams,
    include_pair: bool = False,
    include_original_png: bool = False,
    processed_name: str = DEFAULT_PROCESSED,
    metadata_input_files: Iterable[tuple[str, str]] = (),
    metadata_extra: dict | None = None,
    names_in: Path | None = None,
) -> Dict[str, Path]:
    """``names_in`` is the folder whose names must be free, if the files will be moved there."""
    out_dir = ensure_processed_dir(folder, processed_name)
    selected_params = {"linear": params_linear, "log": params_log}
    wide_suffixes = tuple(f"_{name}_{float(params.png_width_scale)}x.png"
                         for name, params in selected_params.items()
                         if include_original_png and params.png_width_scale > 1.0)
    safe = _unique_result_stem(
        names_in or out_dir,
        f"{Path(file_name).stem}_PL",
        ("_linear.dat", "_linear.metadata.json", "_linear.png", "_log.png", "_side_by_side.png", *wide_suffixes),
    )

    png_linear = out_dir / f"{safe}_linear.png"
    png_log = out_dir / f"{safe}_log.png"
    original_params = {name: replace(params, png_width_scale=1.0)
                       if include_original_png and params.png_width_scale > 1 else params
                       for name, params in selected_params.items()}
    _save_heatmap_png(png_linear, cube_linear, original_params["linear"], drr=False)
    _save_heatmap_png(png_log, cube_log, original_params["log"], drr=False)
    wide_paths = {}
    if include_original_png:
        for name, cube in (("linear", cube_linear), ("log", cube_log)):
            params = selected_params[name]
            if params.png_width_scale > 1.0:
                wide_path = out_dir / f"{safe}_{name}_{float(params.png_width_scale)}x.png"
                _save_heatmap_png(wide_path, cube, params, drr=False)
                wide_paths[f"png_{name}_wide"] = wide_path

    dat_path = Path(
        save_as_dat(
            cube_linear.gate,
            cube_linear.energy,
            cube_linear.Z,
            user_folder=folder,
            subfolder=processed_name,
            basename_override=f"{safe}_linear",
            name_suffix="",
            energy_label="Photon energy",
            energy_unit="eV",
        )
    )
    paths = {"png_linear": png_linear, "png_log": png_log, "dat": dat_path, **wide_paths}
    if include_pair:
        # Reuse the exact standalone panels, including their export typography.
        from PIL import Image
        with Image.open(png_linear) as left, Image.open(png_log) as right:
            pair = Image.new('RGB', (left.width + right.width, max(left.height, right.height)), 'white')
            pair.paste(left.convert('RGB'), (0, 0))
            pair.paste(right.convert('RGB'), (left.width, 0))
            paths['png_pair'] = out_dir / f'{safe}_side_by_side.png'
            pair.save(paths['png_pair'], dpi=(EXPORT_DPI, EXPORT_DPI), compress_level=1)
    write_export_metadata(
        folder,
        [dat_path],
        operation="PL",
        input_files=metadata_input_files or (("measurement", file_name),),
        processing={
            "y_axis": cube_linear.gate_label,
            "y_axis_label": cube_linear.gate_label,
            "y_axis_unit": getattr(cube_linear, "gate_unit", ""),
            "y_axis_semantic": getattr(cube_linear, "y_axis_semantic", ""),
        },
        plot=original_params,
        outputs=paths.values(),
        extra={**(metadata_extra or {}), "figures": {
            **{path.name: {"plot": original_params[name], "data_file": dat_path.name}
               for name, path in (("linear", png_linear), ("log", png_log))},
            **{path.name: {"plot": selected_params[key.removeprefix("png_").removesuffix("_wide")],
                          "data_file": dat_path.name} for key, path in wide_paths.items()}}},
        output_manifest=(
            ("data", dat_path),
            ("figure_linear", png_linear),
            ("figure_log", png_log),
            *((key.replace("png_", "figure_", 1), path) for key, path in wide_paths.items()),
            *((('figure_side_by_side', paths['png_pair']),) if include_pair else ()),
        ),
    )
    return paths


def export_pl_beside(folder: str, file_name: str, *, processed_name: str, check=None, metadata_extra=None, **options) -> Dict[str, Path]:
    """Export PL maps under names that are free, also if another program saves at the same moment.

    Everything is written in a hidden folder first. The metadata appears last, so
    a result is never seen half finished. ``check`` may raise until nothing has
    been given its name yet.
    """
    out_dir = ensure_processed_dir(folder, processed_name)
    for _ in range(20):
        hidden = out_dir.with_name(f"{PL_STAGING}{uuid4().hex}")
        made = []
        try:
            paths = export_pl_pngs_and_dat(folder, file_name, processed_name=str(hidden.relative_to(folder)), names_in=out_dir,
                                           metadata_extra=metadata_extra, **options)
            metadata = paths["dat"].with_suffix(".metadata.json")
            if metadata_extra and "pl_display" in metadata_extra:
                payload = json.loads(metadata.read_text(encoding="utf-8"))
                payload["pl_display_output"] = dict(filename=paths["dat"].name, sha256=hashlib.sha256(paths["dat"].read_bytes()).hexdigest())
                metadata.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            if check is not None:
                check()
            for path in (*paths.values(), metadata):
                target = out_dir / path.name
                _promote(path, target, True)
                made.append(target)
            return {key: out_dir / path.name for key, path in paths.items()}
        except BaseException as exc:
            for path in made:  # Created a moment ago by this call.
                path.unlink(missing_ok=True)
            if not isinstance(exc, FileExistsError):
                raise
        finally:
            shutil.rmtree(hidden, ignore_errors=True)
    raise OSError(f"No free name was found for the PL maps of {file_name}.")


def _drr_grid_token(sg_mode_label: str) -> str:
    """Map the desktop grid-mode label to its concise filesystem-safe token."""
    return "OriginLike" if str(sg_mode_label) == "Origin-like" else "Regrid"


_TERMINAL_DRR_DERIVATIVE_RE = re.compile(
    r"_(?:(?:dE|d2E)(?:_W\d+_O\d+)?(?:_(?:Regrid|OriginLike))?"
    r"|dXdY(?:_W\d+_O\d+(?:_OriginLike)?_WY\d+_LocalXY"
    r"|_W\d+_Y\d+_O\d+(?:_(?:Regrid|OriginLike))?)?)$"
)


def _strip_terminal_drr_derivative_suffix(stem: str) -> str:
    """Remove one terminal generated DRR derivative suffix, if present.

    Only suffixes this module itself generates are recognized, so ordinary user
    filename text such as sample_dE_scan is left untouched.
    """
    return _TERMINAL_DRR_DERIVATIVE_RE.sub("", stem)


def build_drr_export_base(
    first_file: str,
    avg_count: int,
    mode_label: str,
    derivative_order: int | None,
    sg_window: int | None,
    sg_polyorder: int | None,
    sg_mode_label: str,
) -> str:
    stem = Path(first_file).stem
    if derivative_order in (1, 2):
        stem = _strip_terminal_drr_derivative_suffix(stem)
    safe = f"{stem}_avg{avg_count}"
    suffix = mode_label.replace("/", "_").replace(" ", "_")
    if derivative_order in (1, 2):
        deriv_tok = "dE" if derivative_order == 1 else "d2E"
        deriv_tag = f"_{deriv_tok}"
    else:
        deriv_tag = ""
    return f"{safe}_{suffix}{deriv_tag}"


def _fingerprint_json(value: object) -> str:
    encoded = json.dumps(
        _metadata_jsonable(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _drr_source_identity(descriptor: dict) -> dict:
    raw_path = (
        descriptor.get("source_path")
        or descriptor.get("path")
        or descriptor.get("name")
        or ""
    )
    try:
        normalized_path = str(Path(str(raw_path)).resolve()).casefold()
    except OSError:
        normalized_path = str(raw_path).casefold()
    identity = {
        "role": str(descriptor.get("role", "source")),
        "path": normalized_path,
        "sha256": descriptor.get("sha256"),
        "size_bytes": descriptor.get("size_bytes"),
    }
    if not identity["sha256"]:
        identity["modified_utc"] = descriptor.get("modified_utc")
    return identity


def _drr_analysis_fingerprint(
    sources: Iterable[dict],
    processing: dict,
    *,
    operation: str = "DR/R",
) -> str:
    return _fingerprint_json(
        {
            "operation": operation,
            "sources": [_drr_source_identity(item) for item in sources],
            "processing": processing,
        }
    )


@lru_cache(maxsize=4096)
def _cached_drr_export_record(path: str, size: int, modified_ns: int, changed_ns: int):
    """Reuse unchanged history records; stat identity detects external edits."""
    payload = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(payload, dict):
        return {}, None
    fingerprint = payload.get('analysis_fingerprint')
    if not fingerprint:
        sources = payload.get('sources', payload.get('inputs', []))
        processing = payload.get('processing', {})
        if (isinstance(sources, list) and all(isinstance(item, dict) for item in sources)
                and isinstance(processing, dict)):
            fingerprint = _drr_analysis_fingerprint(
                sources, processing, operation=payload.get('operation', 'DR/R'))
    return payload, fingerprint


def _drr_export_index(out_dir: Path, *, snapshot: dict | None = None) -> dict:
    """Persist compact fingerprints; only changed metadata needs parsing."""
    index_path = out_dir / '.drr-export-index.json'
    try:
        if snapshot is not None and out_dir in snapshot:
            entries = snapshot[out_dir]
        else:
            with index_path.open(encoding='utf-8') as stream:
                saved = json.load(stream)
            entries = saved.get('entries', {}) if saved.get('version') == 1 else {}
        if not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError, TypeError, AttributeError):
        entries = {}
    current = {}
    changed = []
    # Windows directory enumeration already supplies size and timestamps.
    # Keep the DirEntry objects instead of issuing another stat per history
    # file. Every call still enumerates afresh, including the second product.
    try:
        with os.scandir(out_dir) as scan:
            metadata_entries = sorted(
                (entry for entry in scan if os.path.normcase(entry.name).endswith('.metadata.json')),
                key=lambda entry: os.path.normcase(entry.name),
            )
    except OSError:
        metadata_entries = []
    for entry in metadata_entries:
        try:
            stat = entry.stat()
        except OSError:
            continue
        signature = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
        prior = entries.get(entry.name)
        if (isinstance(prior, dict) and prior.get('signature') == signature
                and isinstance(prior.get('operation'), str)
                and isinstance(prior.get('fingerprint'), str)):
            current[entry.name] = prior
        else:
            changed.append((out_dir / entry.name, signature))

    def inspect(item):
        path, signature = item
        try:
            payload, fingerprint = _cached_drr_export_record(str(path.absolute()), *signature)
            return path.name, dict(signature=signature,
                                   operation=payload.get('operation') or '',
                                   fingerprint=fingerprint or '')
        except (OSError, ValueError, TypeError):
            return path.name, None

    if len(changed) >= 64:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='drr-history') as pool:
            updates = list(pool.map(inspect, changed))
    else:
        updates = map(inspect, changed)
    current.update((name, entry) for name, entry in updates if entry is not None)
    if current != entries:
        temporary = index_path.with_name(f'.drr-index-{uuid4().hex}.tmp')
        try:
            temporary.write_text(json.dumps(dict(version=1, entries=current)), encoding='utf-8')
            temporary.replace(index_path)
        except OSError:
            pass  # An optional cache must never prevent exporting.
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    if snapshot is not None:
        snapshot[out_dir] = current
    return current


def _existing_drr_result(
    out_dir: Path,
    *,
    analysis_fingerprint: str,
    operation: str = "DR/R",
    preferred_stem: str | None = None,
    history_index: dict | None = None,
    restrict_to_preferred_family: bool = False,
) -> tuple[str, dict] | None:
    """Find a prior DRR result, including metadata written before fingerprints existed."""
    def read_record(metadata_path):
        try:
            stat = metadata_path.stat()
            payload, existing_fingerprint = _cached_drr_export_record(
                str(metadata_path.absolute()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        except (OSError, ValueError, TypeError):
            return None
        if payload.get("operation") != operation:
            return None
        if existing_fingerprint != analysis_fingerprint:
            return None
        suffix = ".metadata.json"
        return metadata_path.name[: -len(suffix)], payload

    if preferred_stem is not None:
        preferred = read_record(out_dir / f'{safe_stem(preferred_stem)}.metadata.json')
        if preferred is not None:
            return preferred
    entries = _drr_export_index(out_dir, snapshot=history_index)
    family = (re.compile(r'^' + re.escape(safe_stem(preferred_stem)) + r'(?:_\d{2,})?\.metadata\.json$')
              if restrict_to_preferred_family and preferred_stem is not None else None)
    for name in sorted(entries):
        if family is not None and not family.fullmatch(name):
            continue
        entry = entries[name]
        if entry['operation'] != operation or entry['fingerprint'] != analysis_fingerprint:
            continue
        result = read_record(out_dir / name)
        if result is not None:
            return result
    return None


def _promote(temporary: Path, path: Path, exclusive: bool) -> None:
    """Give a finished file its name. ``exclusive`` raises FileExistsError if that name is taken.

    The system checks and creates in one step, so no other program can write between the two.
    """
    if not exclusive:
        temporary.replace(path)
    elif os.name == "nt":
        os.rename(temporary, path)  # Never replaces on Windows.
    else:
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise
        except OSError:
            # This drive has no hard links.
            with temporary.open("rb") as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)
        temporary.unlink()


def _save_heatmap_png_atomic(
    path: Path,
    cube: DataCube,
    params: HeatmapParams,
    *,
    drr: bool,
    png_title: str | None = None,
    exclusive: bool = False,
) -> None:
    temporary = path.with_name(f".{path.stem}.{uuid4().hex}.tmp{path.suffix}")
    try:
        _save_heatmap_png(temporary, cube, params, drr=drr, **({"png_title": png_title} if png_title is not None else {}))
        # Unit tests may replace the renderer with a no-op. Production renders
        # the temporary file and atomically promotes it here.
        if temporary.exists():
            _promote(temporary, path, exclusive)
    finally:
        temporary.unlink(missing_ok=True)


def _save_drr_dat_atomic(
    path: Path,
    cube: DataCube,
    *,
    folder: str,
    processed_name: str,
    exclusive: bool = False,
) -> None:
    temporary_stem = f".{path.stem}.{uuid4().hex}.tmp"
    temporary = Path(
        save_as_dat(
            cube.gate,
            cube.energy,
            cube.Z,
            user_folder=folder,
            subfolder=processed_name,
            basename_override=temporary_stem,
            name_suffix="",
            energy_label="Photon energy",
            energy_unit="eV",
            # Preserve which side of an exact sample-energy seam each point
            # belongs to when this DAT is reopened for derivative analysis.
            data_precision=17 if cube.drr_background_boundaries else 10,
        )
    )
    try:
        _promote(temporary, path, exclusive)
    finally:
        temporary.unlink(missing_ok=True)


def export_drr_png_and_dat(
    folder: str,
    *,
    cube: DataCube,
    params: HeatmapParams,
    export_base: str,
    processed_name: str = DEFAULT_PROCESSED,
    drr_style: bool = True,
    metadata_input_files: Iterable[tuple[str, str]] = (),
    metadata_processing: dict | None = None,
    metadata_extra: dict | None = None,
    reuse_existing_analysis: bool = False,
    fresh: bool = False,
    announce=None,
    export_progress=None,
    _history_index: dict | None = None,
    include_original_png: bool = False,
    _png_suffix: str = "",
    png_background: str | None = None,
) -> Dict[str, Path]:
    """Export one heatmap and its DAT table.

    ``drr_style`` preserves the historic DRR colorbar number formatting.  A
    non-DRR map (currently MCD) can use the PL heatmap presentation by passing
    ``False`` while still sharing the same data-export path.
    ``include_original_png`` adds a 1.0× view when a wider PNG is selected,
    sharing one DAT and history. At 1.0× it saves only the original image.
    ``fresh`` writes under a new name even if an equal result exists.
    ``announce`` receives the metadata name of a new result right before that
    file appears. Every new file is only created, never put over an existing
    one. If its name was taken meanwhile, the result gets another name.
    ``png_background`` overrides the short reference label for imported maps;
    otherwise the label comes from the applied processing metadata.
    """
    shared = dict(cube=cube, export_base=export_base, processed_name=processed_name, drr_style=drr_style,
                  metadata_input_files=tuple(metadata_input_files), metadata_processing=metadata_processing,
                  metadata_extra=metadata_extra, reuse_existing_analysis=reuse_existing_analysis,
                  fresh=fresh, announce=announce, export_progress=export_progress, png_background=png_background)

    def export(**changes):
        for _ in range(20):
            try:
                return _export_drr_result(folder, **{**shared, "_history_index": _history_index,
                                                     "_png_suffix": _png_suffix, "params": params, **changes})
            except FileExistsError as exc:
                taken = exc  # Another save was faster. Choose the next name.
        raise OSError(f"No free name was found for {export_base}: other files keep appearing there.") from taken

    if include_original_png and params.png_width_scale > 1.0:
        if not drr_style:
            raise ValueError("Paired PNG widths require DRR artifact history.")
        original, suffix = replace(params, png_width_scale=1.0), f"_{float(params.png_width_scale)}x"
        if fresh:
            return export(_png_suffix=suffix, _original=original)
        index = _history_index if _history_index is not None else {}
        original = export(params=original, _png_suffix="", _history_index=index)
        wide = export(_png_suffix=suffix, _history_index=index)
        # The second width shares the first result's DAT and metadata. Adding
        # it to a newly created analysis should still report a new result.
        status = ("created" if original.save_status == "created" else
                  "updated" if "updated" in (original.save_status, wide.save_status) else "reused")
        return ExportPathResult({**original, "png_wide": wide["png"]}, save_status=status)
    return export()


def _export_drr_result(
    folder, *, cube, params, export_base, processed_name, drr_style, metadata_input_files, metadata_processing,
    metadata_extra, reuse_existing_analysis, fresh, announce, export_progress, png_background, _history_index,
    _png_suffix, _original=None,
) -> ExportPathResult:
    """One attempt of :func:`export_drr_png_and_dat`. FileExistsError means a name was taken meanwhile.

    ``_original`` adds the same map in its normal width to a ``fresh`` result.
    """
    out_dir = ensure_processed_dir(folder, processed_name)
    def run_step(label, function, *args, **kwargs):
        if export_progress is not None:
            export_progress(label)
        started = perf_counter()
        result = function(*args, **kwargs)
        if export_progress is not None:
            export_progress(f'{label} completed in {perf_counter() - started:.3f} s')
        return result
    input_files = tuple(metadata_input_files)
    processing = {
        **(metadata_processing or {}),
        "y_axis_label": getattr(cube, "gate_label", ""),
        "y_axis_unit": getattr(cube, "gate_unit", ""),
        "y_axis_semantic": getattr(cube, "y_axis_semantic", ""),
    }
    if cube.drr_background_boundaries:
        processing.update(
            background_boundaries_ev=list(cube.drr_background_boundaries),
            background_join="hard switch",
            derivative_boundary_policy="independent intervals; half effective SG window masked beside each switch",
        )
    sources = run_step('Checking source files', lambda: [
        _source_descriptor(folder, name, role=role)
        for role, name in input_files
        if name
    ])
    operation = "DR/R" if drr_style else "MCD"
    analysis_fingerprint = _drr_analysis_fingerprint(
        sources, processing, operation=operation
    )
    png_background = background_label(processing) if png_background is None else png_background
    png_title = display_title(params.title, background=png_background) if drr_style else None
    if drr_style and ((metadata_extra or {}).get("average_conditions") or {}).get("mixed"):
        png_title += " · mixed conditions"
    def fingerprint(params):
        return _fingerprint_json(
            {
                "render_version": 8 if drr_style else HEATMAP_PNG_RENDER_VERSION,
                **({"title_policy_version": TITLE_POLICY_VERSION, "display_title": png_title} if drr_style else {}),
                **({"wide_header_version": 2} if params.png_width_scale > 1.0 else {}),
                "params": params,
            }
        )
    plot_fingerprint = fingerprint(params)
    prior = (
        run_step('Finding saved result', _existing_drr_result,
            out_dir,
            analysis_fingerprint=analysis_fingerprint,
            operation=operation,
            preferred_stem=export_base,
            history_index=_history_index,
            restrict_to_preferred_family=drr_style,
        )
        if not fresh and (drr_style or reuse_existing_analysis)
        else None
    )
    if prior is None:
        safe = _unique_result_stem(
            out_dir,
            export_base,
            (f"{_png_suffix}.png", *((".png",) if _original else ()), ".dat", ".metadata.json"),
        )
        prior_payload: dict = {}
        save_status = "created"
    else:
        safe, prior_payload = prior
        save_status = "reused"
    png_path = out_dir / f"{safe}{_png_suffix}.png"
    dat_path = out_dir / f"{safe}.dat"
    plot_matches = prior_payload.get("plot_fingerprint") == plot_fingerprint
    if prior and not prior_payload.get("plot_fingerprint"):
        plot_matches = _fingerprint_json(prior_payload.get("plot", {})) == plot_fingerprint
    figures = dict(prior_payload.get("figures", {})) if drr_style else {}
    if drr_style:
        # Import the single-picture record on the first save after upgrading.
        if prior and not figures and png_path.is_file():
            figures[png_path.name] = {
                "plot": prior_payload.get("plot", {}),
                "plot_fingerprint": prior_payload.get("plot_fingerprint"),
                "created_utc": prior_payload.get("created_utc"),
                "data_file": dat_path.name,
            }
        matching_name = next((name for name, record in figures.items()
                              if record.get("plot_fingerprint") == plot_fingerprint
                              and Path(name).name == name), None)
        if matching_name is not None:
            png_path = out_dir / matching_name
            plot_matches = True
        elif prior and (os.path.lexists(png_path) or png_path.name in figures):
            # Changing a view never overwrites a previous PNG, including a
            # legacy image whose render fingerprint is unknown.
            for number in range(1, 10000):
                candidate = out_dir / f"{safe}{_png_suffix}_view_{number:03d}.png"
                if candidate.name not in figures and not os.path.lexists(candidate):
                    png_path = candidate
                    break
            else:
                raise OSError(f"No free PNG view name for {safe!r}.")
    # A new result never takes over a file that appeared since its name was chosen.
    needs_dat = prior is None or not dat_path.is_file()
    needs_png = prior is None or not png_path.is_file() or not plot_matches
    if needs_dat:
        run_step('Writing DAT', _save_drr_dat_atomic,
            dat_path,
            cube,
            folder=folder,
            processed_name=processed_name,
            exclusive=True,
        )
    original_path = out_dir / f"{safe}.png"
    if _original:
        run_step('Rendering PNG', _save_heatmap_png_atomic, original_path, cube, _original, drr=True, exclusive=True,
                 png_title=png_title)
    if needs_png:
        with collect_png_timings(export_progress) as png_times:
            with time_png_stage('total'):
                run_step('Rendering PNG', _save_heatmap_png_atomic, png_path, cube, params, drr=drr_style,
                         exclusive=prior is None or drr_style, **({"png_title": png_title} if drr_style else {}))
        if export_progress is not None:
            details = ', '.join(f'{name}={png_times.get(name, 0.):.3f} s'
                                for name in ('build', 'title', 'draw', 'encode_write', 'total'))
            export_progress(f'PNG stages: {details} (title included in build)')
    if prior and (needs_dat or needs_png):
        save_status = "updated"
    paths = ExportPathResult({"png": png_path, "dat": dat_path} if not _original else
                             {"png": original_path, "dat": dat_path, "png_wide": png_path}, save_status=save_status)
    ui_state_changed = (metadata_extra or {}).get('ui_state') is not None and (
        _metadata_jsonable(metadata_extra['ui_state']) != prior_payload.get('ui_state'))
    if save_status == "reused" and (not drr_style or figures == prior_payload.get("figures")) and not ui_state_changed:
        return paths
    for path, view in ((original_path, _original), (png_path, params)) if drr_style else ():
        if view is None:
            continue
        figures[path.name] = {
            "plot": _metadata_jsonable(view),
            "display_title": png_title,
            "png_background": png_background,
            "title_policy_version": TITLE_POLICY_VERSION,
            "plot_fingerprint": fingerprint(view),
            "created_utc": figures.get(path.name, {}).get("created_utc") or datetime.now(timezone.utc).isoformat(),
            "data_file": dat_path.name,
        }
    figure_paths = [out_dir / name for name in figures] if drr_style else [png_path]
    if announce is not None and prior is None:
        announce(f"{safe}.metadata.json")
    run_step('Writing metadata', write_export_metadata,
        folder,
        [dat_path],
        exclusive=prior is None,
        operation=operation,
        dataset_type="processed_2d" if drr_style else "derived_analysis_2d",
        input_files=input_files,
        processing=processing,
        plot=params,
        outputs=[dat_path, *figure_paths],
        extra={
            **(metadata_extra or {}),
            **({"display_title": png_title, "png_background": png_background,
                "title_policy_version": TITLE_POLICY_VERSION} if drr_style else {}),
            "analysis_fingerprint": analysis_fingerprint,
            "plot_fingerprint": plot_fingerprint,
            **({"figures": figures,
                "created_utc": prior_payload.get("created_utc") or datetime.now(timezone.utc).isoformat(),
                "updated_utc": datetime.now(timezone.utc).isoformat()} if drr_style else {}),
        },
        output_manifest=[("data", dat_path), *(("figure", path) for path in figure_paths)],
        source_descriptors=sources,
    )
    return paths


def _validate_drr_pair_product(cube: DataCube | None, params: HeatmapParams | None, *, label: str) -> None:
    """Validate a paired product before either member of the pair is written."""
    if cube is None:
        raise ValueError(f"DRR {label} product is unavailable for export.")
    if params is None:
        raise ValueError(f"DRR {label} plot parameters are unavailable for export.")
    try:
        energy = np.asarray(cube.energy).ravel()
        gate = np.asarray(cube.gate).ravel()
        values = np.asarray(cube.Z)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError(f"DRR {label} product has invalid data arrays.") from exc
    if energy.size == 0 or gate.size == 0 or values.size == 0:
        raise ValueError(f"DRR {label} product has empty energy, gate, or Z data.")
    if values.ndim != 2 or values.shape not in {(gate.size, energy.size), (energy.size, gate.size)}:
        raise ValueError(
            f"DRR {label} product Z shape {values.shape} does not match "
            f"gate ({gate.size}) and energy ({energy.size})."
        )


def export_drr_pair_pngs_and_dat(
    folder: str,
    *,
    raw_cube: DataCube,
    second_cube: DataCube,
    raw_params: HeatmapParams,
    second_params: HeatmapParams,
    raw_export_base: str,
    second_export_base: str,
    metadata_input_files: Iterable[tuple[str, str]] = (),
    metadata_processing_raw: dict | None = None,
    metadata_processing_second: dict | None = None,
    metadata_extra: dict | None = None,
    processed_name: str = "Processed Data/DRR",
    export_progress=None,
    include_original_png: bool = False,
    png_background: str | None = None,
) -> ExportPathResult:
    """Export the raw DRR map and its energy second derivative as one pair.

    Each product is handed to :func:`export_drr_png_and_dat`, retaining the
    existing source fingerprint and artifact reuse behavior.  The upfront
    validation prevents an invalid second product from leaving a seemingly
    successful partial pair behind. ``include_original_png`` keeps a 1.0×
    image alongside each selected wider PNG, sharing the DATs.
    """
    _validate_drr_pair_product(raw_cube, raw_params, label="raw")
    _validate_drr_pair_product(second_cube, second_params, label="second")
    input_files = tuple(metadata_input_files)
    raw_processing = {
        **(metadata_processing_raw or {}),
        "derivative_order": None,
    }
    second_processing = {
        **(metadata_processing_second or {}),
        "derivative_order": 2,
    }
    history_index = {}
    raw_paths = export_drr_png_and_dat(
        folder,
        cube=raw_cube,
        params=raw_params,
        export_base=raw_export_base,
        processed_name=processed_name,
        metadata_input_files=input_files,
        metadata_processing=raw_processing,
        png_background=png_background,
        metadata_extra=metadata_extra,
        export_progress=(lambda message: export_progress('Raw: ' + message)) if export_progress else None,
        _history_index=history_index,
        include_original_png=include_original_png,
    )
    second_paths = export_drr_png_and_dat(
        folder,
        cube=second_cube,
        params=second_params,
        export_base=second_export_base,
        processed_name=processed_name,
        metadata_input_files=input_files,
        metadata_processing=second_processing,
        png_background=png_background,
        metadata_extra=metadata_extra,
        _history_index=history_index,
        include_original_png=include_original_png,
        export_progress=(lambda message: export_progress('d2E: ' + message)) if export_progress else None,
    )
    statuses = (
        getattr(raw_paths, "save_status", "created"),
        getattr(second_paths, "save_status", "created"),
    )
    if "updated" in statuses:
        save_status = "updated"
    elif "created" in statuses:
        save_status = "created"
    else:
        save_status = "reused"
    return ExportPathResult(
        {
            **{f"raw_{name}": path for name, path in raw_paths.items()},
            **{f"second_{name}": path for name, path in second_paths.items()},
        },
        save_status=save_status,
    )


def power_series_export_base(group_key: str, *, y_axis_log: bool) -> str:
    axis_tag = "YLog" if bool(y_axis_log) else "YLin"
    source_key = str(group_key)
    if source_key.startswith("csv::"):
        source_key = Path(source_key[5:]).stem
    return f"{safe_stem(source_key)}_PowerDep_{axis_tag}"


def _power_source_stem(source_key: str) -> str:
    value = str(source_key)
    if value.startswith("csv::"):
        value = Path(value[5:]).stem
    return safe_stem(value)


def _power_record_header_lines(records: Iterable[object]) -> list[str]:
    record_list = tuple(records)
    source_files = list(
        dict.fromkeys(
            str(getattr(record, "file_name", ""))
            for record in record_list
            if str(getattr(record, "file_name", ""))
        )
    )
    table_records = [record for record in record_list if getattr(record, "row_index", None) is not None]
    lines = [f"power_points={len(record_list)}"]
    if len(source_files) == 1:
        lines.append(f"source_csv={source_files[0]}")
    elif source_files:
        lines.append(f"source_csvs={';'.join(source_files)}")
    if table_records:
        lines.extend(
            [
                "power_column=Power_uW",
                "spectral_axis_source=numeric_header_wavelength_nm_or_energy_eV",
            ]
        )
        stage_columns = list(
            dict.fromkeys(
                str(getattr(record, "stage_column", ""))
                for record in table_records
                if getattr(record, "stage_column", None)
            )
        )
        if stage_columns:
            lines.append(f"stage_column={stage_columns[0]}")
    lines.extend(
        (
            f"source[{idx}]={getattr(record, 'file_name', '')}; "
            f"row={getattr(record, 'row_index', '')}; "
            f"power_uW={getattr(record, 'power_uW', '')}; "
            f"stage={getattr(record, 'stage', '')}; "
            f"provenance={getattr(record, 'source_provenance', '')}"
        )
        for idx, record in enumerate(record_list)
    )
    return lines


def _split_scale_header_lines(params: HeatmapParams) -> list[str]:
    split = params.split_scale
    if split is None:
        return ["split_color_scale=False"]
    return [
        "split_color_scale=True",
        f"split_x_requested={split.split_x}",
        *([f"split_x2_requested={split.split_x2}",
           f"split_middle_vmin={split.middle_vmin}",
           f"split_middle_vmax={split.middle_vmax}"] if split.split_x2 is not None else []),
        f"split_left_vmin={split.left_vmin}",
        f"split_left_vmax={split.left_vmax}",
        f"split_right_vmin={split.right_vmin}",
        f"split_right_vmax={split.right_vmax}",
        f"split_show_boundary={split.show_boundary}",
    ]


def power_vp_export_base(kk_group_key: str, kkp_group_key: str, *, y_axis_log: bool) -> str:
    axis_tag = "YLog" if bool(y_axis_log) else "YLin"
    kk_stem = _power_source_stem(kk_group_key)
    kkp_stem = _power_source_stem(kkp_group_key)
    kk_parts = kk_stem.split("_")
    kkp_parts = kkp_stem.split("_")
    n_common = 0
    for a, b in zip(kk_parts, kkp_parts):
        if a == b:
            n_common += 1
        else:
            break
    if n_common:
        common = "_".join(kk_parts[:n_common])
        return f"VP_{common}_KK_KKp_PowerDep_{axis_tag}"
    return f"VP_{safe_stem(kk_stem, max_len=50)}_{safe_stem(kkp_stem, max_len=50)}_PowerDep_{axis_tag}"


def export_power_series_png_and_dat(
    folder: str,
    *,
    cube: DataCube,
    params: HeatmapParams,
    records: Iterable[object],
    group_key: str,
    y_axis_log: bool,
    background: float = 0.0,
    processed_name: str = DEFAULT_PROCESSED,
    metadata_extra: dict | None = None,
) -> Dict[str, Path]:
    out_dir = ensure_processed_dir(folder, processed_name)
    records = tuple(records)
    base = power_series_export_base(group_key, y_axis_log=y_axis_log)
    png_path = _unique_path(out_dir, base, ".png")
    _save_heatmap_png(png_path, cube, params, drr=False)
    dat_path = save_heatmap_dat_streamlit(
        png_path.with_suffix(".dat"),
        cube.energy,
        cube.gate,
        np.asarray(cube.Z, float),
        header_lines=[
            "mode=Power Dependent",
            f"group_key={group_key}",
            f"title={cube.title}",
            f"power_axis_scale={'log' if y_axis_log else 'linear'}",
            f"background_constant={background}",
            "corrected=True",
            "sorted_by=power_uW",
            *_split_scale_header_lines(params),
            *_power_record_header_lines(records),
        ],
    )
    write_export_metadata(
        folder,
        [dat_path],
        operation="Power Dependent",
        input_files=[("measurement", str(getattr(record, "file_name", ""))) for record in records],
        processing={
            "group_key": group_key,
            "background_constant": background,
            "y_axis_log": y_axis_log,
            "power_values_uW": [getattr(record, "power_uW", None) for record in records],
            "source_provenance": [getattr(record, "source_provenance", "") for record in records],
        },
        plot=params,
        outputs=(png_path, dat_path),
        output_manifest=(("figure", png_path), ("data", dat_path)),
        extra=metadata_extra,
    )
    return {"png": png_path, "dat": dat_path}


SHG_RESULT_FIELDS = (
    "sweep_axis", "target_angle_deg", "measured_angle_deg", "raw_measured_angle_deg",
    "move_error_deg", "move_ok", "acquisition_ok", "cosmic_pixels_removed", "cosmic_ray_flag",
    "background_subtracted_integrated_area_counts_nm", "integration_wavelength_nm",
    "integration_half_range_nm", "integration_min_nm", "integration_max_nm",
    "area_uncertainty_counts_nm", "peak_height_counts", "peak_wavelength_nm",
    "baseline_slope_counts_per_nm", "baseline_at_center_counts", "baseline_rms_counts", "gate_points",
    "fit_intensity_counts_nm", "fit_residual_counts_nm", "fit_included", "source_csv", "source_row",
    "included", "quality_flag",
)


def iter_shg_result_rows(data, result, settings, fit=None):
    """Yield complete, numeric point records shared by CSV and workbook exports."""
    from core.load_cancellation import check_load_cancelled
    angle = np.asarray(result.measured_angle_deg, float)
    order = np.argsort(np.where(np.isfinite(angle), angle, np.inf), kind="stable")
    for index in order:
        check_load_cancelled()
        idx = int(index)
        yield {
            "sweep_axis": data.sweep_axis[idx],
            "target_angle_deg": data.target_angle_deg[idx],
            "measured_angle_deg": result.measured_angle_deg[idx],
            "raw_measured_angle_deg": data.measured_angle_deg[idx],
            "move_error_deg": data.move_error_deg[idx],
            "move_ok": int(bool(data.move_ok[idx])),
            "acquisition_ok": int(bool(data.acquisition_ok[idx])),
            "cosmic_pixels_removed": int(result.cosmic_pixels_removed[idx]),
            "cosmic_ray_flag": int(result.cosmic_pixels_removed[idx] > 0),
            "background_subtracted_integrated_area_counts_nm": result.integrated_area[idx],
            "integration_wavelength_nm": float(settings.peak_center_nm),
            "integration_half_range_nm": float(0.5 * (settings.gate_max_nm - settings.gate_min_nm)),
            "integration_min_nm": float(settings.gate_min_nm),
            "integration_max_nm": float(settings.gate_max_nm),
            "area_uncertainty_counts_nm": result.area_uncertainty[idx],
            "peak_height_counts": result.peak_height[idx],
            "peak_wavelength_nm": result.peak_wavelength_nm[idx],
            "baseline_slope_counts_per_nm": result.baseline_slope[idx],
            "baseline_at_center_counts": result.baseline_at_center[idx],
            "baseline_rms_counts": result.baseline_rms[idx],
            "gate_points": int(result.gate_points[idx]),
            "fit_intensity_counts_nm": fit.fitted_intensity[idx] if fit is not None else None,
            "fit_residual_counts_nm": fit.residual[idx] if fit is not None else None,
            "fit_included": int(bool(fit.fit_mask[idx])) if fit is not None else 0,
            "source_csv": data.source_file,
            "source_row": int(data.source_rows[idx]),
            "included": int(bool(result.included[idx])),
            "quality_flag": result.quality_flags[idx],
        }


def export_shg_results(
    folder: str,
    *,
    data: ShgSweepData,
    result: ShgProcessResult,
    settings: ShgSettings,
    fit: ShgAngularFitResult | None = None,
    processed_name: str = DEFAULT_PROCESSED,
    output_stem: str | None = None,
) -> Dict[str, Path]:
    """Export a spreadsheet-friendly angle curve and reproducible SHG settings."""
    from core.shg_export_paths import shg_curve_stem, validate_shg_output_paths
    out_dir = Path(folder) / processed_name
    if output_stem is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", output_stem):
        raise ValueError("SHG output names must be short filename stems without a directory.")
    base = output_stem or shg_curve_stem(folder, out_dir, data.source_file, settings.peak_center_nm)
    base = _unique_result_stem(out_dir, base, (".csv", "_settings.json"))
    csv_path = out_dir / f"{base}.csv"
    settings_path = csv_path.with_name(f"{csv_path.stem}_settings.json")
    validate_shg_output_paths([csv_path, settings_path])
    out_dir.mkdir(parents=True, exist_ok=True)

    def _csv_value(value):
        if value is None:
            return ""
        if isinstance(value, (float, np.floating)):
            return f"{value:.12g}" if math.isfinite(value) else ""
        return value

    with csv_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SHG_RESULT_FIELDS)
        writer.writeheader()
        for row in iter_shg_result_rows(data, result, settings, fit):
            writer.writerow({key: _csv_value(value) for key, value in row.items()})

    settings_payload = {
        "mode": "SHG Processing",
        "schema_version": EXPORT_METADATA_SCHEMA_VERSION,
        "workflow": "SHG",
        "dataset_type": "derived_analysis_1d",
        "package": out_dir.name,
        "app_version": __version__,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source_csv": data.source_file,
        "background_csv": result.background_file,
        "inputs": [
            _source_descriptor(folder, data.source_file, role="measurement"),
            *([_source_descriptor(folder, result.background_file, role="background")] if result.background_file else []),
        ],
        "detected_columns": data.detected_columns,
        "wavelength_range_nm": [
            float(np.nanmin(data.wavelength_nm)),
            float(np.nanmax(data.wavelength_nm)),
        ],
        "acquisition_rows": int(data.spectra.shape[0]),
        "included_rows": int(np.count_nonzero(result.included)),
        "sideband_candidates": result.sideband_metadata(),
        "peak_center": result.center_metadata(),
        "integration_source": settings.to_dict()["integration_source"],
        "cosmic_pixels_removed": int(np.sum(result.cosmic_pixels_removed)),
        "cosmic_affected_rows": int(np.count_nonzero(result.cosmic_pixels_removed)),
        "settings": settings.to_dict(),
        "angular_fit": fit.to_dict() if fit is not None else None,
        "outputs": [csv_path.name, settings_path.name],
        "output_manifest": [
            {"role": "data", "filename": csv_path.name},
            {"role": "settings", "filename": settings_path.name},
        ],
    }
    with settings_path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(settings_payload, indent=2))
    return {"csv": csv_path, "settings": settings_path}


def export_shg_twist_comparison(
    folder: str,
    *,
    reference_data: ShgSweepData,
    reference_result: ShgProcessResult,
    sample_data: ShgSweepData,
    sample_result: ShgProcessResult,
    settings: ShgSettings,
    twist: ShgTwistFitResult,
    processed_name: str = DEFAULT_PROCESSED,
) -> Dict[str, Path]:
    """Export both SHG curves plus combined fit and twist-angle summaries."""
    from core.shg_export_paths import validate_shg_output_paths
    out_dir = Path(folder) / processed_name
    # All eight files belong to one result. Reserve the same collision suffix
    # for the entire set, including settings-only remnants of an earlier export.
    names = ("reference.csv", "reference_settings.json", "sample.csv", "sample_settings.json",
             "combined.csv", "fit_summary.csv", "twist_summary.csv", "comparison_settings.json")
    for index in range(1000):
        collision = "" if index == 0 else f"_{index:02d}"
        candidates = []
        for name in names:
            path = Path(name)
            stem = path.stem
            if stem.endswith("_settings"):
                stem = stem[:-len("_settings")] + collision + "_settings"
            else:
                stem += collision
            candidates.append(out_dir / (stem + path.suffix))
        if not any(path.exists() for path in candidates):
            break
    else:
        raise FileExistsError("Could not allocate collision-safe SHG comparison filenames.")
    validate_shg_output_paths(candidates)
    reference_paths = export_shg_results(
        folder,
        data=reference_data,
        result=reference_result,
        settings=settings,
        fit=twist.reference_fit,
        processed_name=processed_name,
        output_stem=candidates[0].stem,
    )
    sample_paths = export_shg_results(
        folder,
        data=sample_data,
        result=sample_result,
        settings=settings,
        fit=twist.sample_fit,
        processed_name=processed_name,
        output_stem=candidates[2].stem,
    )
    combined_path, fit_summary_path, twist_summary_path, settings_path = candidates[4:]

    combined_fields = [
        "dataset",
        "source_csv",
        "source_row",
        "measured_angle_deg",
        "background_subtracted_integrated_area_counts_nm",
        "area_uncertainty_counts_nm",
        "fit_intensity_counts_nm",
        "fit_residual_counts_nm",
        "fit_included",
        "processing_included",
        "quality_flag",
    ]
    with combined_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=combined_fields)
        writer.writeheader()
        for label, data, result, fit in (
            ("Reference A", reference_data, reference_result, twist.reference_fit),
            ("Sample B", sample_data, sample_result, twist.sample_fit),
        ):
            order = np.argsort(
                np.where(np.isfinite(result.measured_angle_deg), result.measured_angle_deg, np.inf),
                kind="stable",
            )
            for raw_index in order:
                index = int(raw_index)
                writer.writerow(
                    {
                        "dataset": label,
                        "source_csv": data.source_file,
                        "source_row": int(data.source_rows[index]),
                        "measured_angle_deg": f"{float(result.measured_angle_deg[index]):.12g}",
                        "background_subtracted_integrated_area_counts_nm": f"{float(result.integrated_area[index]):.12g}",
                        "area_uncertainty_counts_nm": f"{float(result.area_uncertainty[index]):.12g}",
                        "fit_intensity_counts_nm": f"{float(fit.fitted_intensity[index]):.12g}",
                        "fit_residual_counts_nm": f"{float(fit.residual[index]):.12g}",
                        "fit_included": int(bool(fit.fit_mask[index])),
                        "processing_included": int(bool(result.included[index])),
                        "quality_flag": result.quality_flags[index],
                    }
                )

    fit_fields = [
        "dataset",
        "source_csv",
        "i0",
        "i0_uncertainty",
        "amplitude",
        "amplitude_uncertainty",
        "x_center_deg",
        "x_center_uncertainty_deg",
        "r_squared",
        "rmse",
        "reduced_chi_squared",
        "point_count",
        "angle_span_deg",
    ]
    with fit_summary_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fit_fields)
        writer.writeheader()
        for label, data, fit in (
            ("Reference A", reference_data, twist.reference_fit),
            ("Sample B", sample_data, twist.sample_fit),
        ):
            writer.writerow(
                {
                    "dataset": label,
                    "source_csv": data.source_file,
                    "i0": f"{fit.i0:.12g}",
                    "i0_uncertainty": f"{fit.i0_uncertainty:.12g}",
                    "amplitude": f"{fit.amplitude:.12g}",
                    "amplitude_uncertainty": f"{fit.amplitude_uncertainty:.12g}",
                    "x_center_deg": f"{fit.x_center_deg:.12g}",
                    "x_center_uncertainty_deg": f"{fit.x_center_uncertainty_deg:.12g}",
                    "r_squared": f"{fit.r_squared:.12g}",
                    "rmse": f"{fit.rmse:.12g}",
                    "reduced_chi_squared": f"{fit.reduced_chi_squared:.12g}",
                    "point_count": fit.point_count,
                    "angle_span_deg": f"{fit.angle_span_deg:.12g}",
                }
            )

    twist_fields = [
        "reference_csv",
        "sample_csv",
        "nearest_delta_x_center_deg",
        "phase_branch",
        "delta_x_center_deg",
        "delta_x_center_uncertainty_deg",
        "signed_twist_angle_deg",
        "absolute_twist_angle_deg",
        "twist_uncertainty_deg",
    ]
    with twist_summary_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=twist_fields)
        writer.writeheader()
        writer.writerow(
            {
                "reference_csv": reference_data.source_file,
                "sample_csv": sample_data.source_file,
                "nearest_delta_x_center_deg": f"{twist.nearest_delta_x_center_deg:.12g}",
                "phase_branch": twist.phase_branch,
                "delta_x_center_deg": f"{twist.delta_x_center_deg:.12g}",
                "delta_x_center_uncertainty_deg": f"{twist.delta_x_center_uncertainty_deg:.12g}",
                "signed_twist_angle_deg": f"{twist.signed_twist_angle_deg:.12g}",
                "absolute_twist_angle_deg": f"{twist.absolute_twist_angle_deg:.12g}",
                "twist_uncertainty_deg": f"{twist.twist_uncertainty_deg:.12g}",
            }
        )

    settings_payload = {
        "mode": "SHG Compare / Twist Angle",
        "schema_version": EXPORT_METADATA_SCHEMA_VERSION,
        "workflow": "SHG",
        "dataset_type": "derived_analysis_1d",
        "package": out_dir.name,
        "app_version": __version__,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "reference_csv": reference_data.source_file,
        "sample_csv": sample_data.source_file,
        "inputs": [
            _source_descriptor(folder, reference_data.source_file, role="reference"),
            _source_descriptor(folder, sample_data.source_file, role="sample"),
            *([_source_descriptor(folder, reference_result.background_file, role="reference_background")] if reference_result.background_file else []),
            *([_source_descriptor(folder, sample_result.background_file, role="sample_background")] if sample_result.background_file else []),
        ],
        "processing_settings": settings.to_dict(),
        "twist_fit": twist.to_dict(),
        "outputs": [
            reference_paths["csv"].name,
            reference_paths["settings"].name,
            sample_paths["csv"].name,
            sample_paths["settings"].name,
            combined_path.name,
            fit_summary_path.name,
            twist_summary_path.name,
            settings_path.name,
        ],
        "output_manifest": [
            {"role": "reference_data", "filename": reference_paths["csv"].name},
            {"role": "reference_settings", "filename": reference_paths["settings"].name},
            {"role": "sample_data", "filename": sample_paths["csv"].name},
            {"role": "sample_settings", "filename": sample_paths["settings"].name},
            {"role": "combined", "filename": combined_path.name},
            {"role": "fit_summary", "filename": fit_summary_path.name},
            {"role": "twist_summary", "filename": twist_summary_path.name},
            {"role": "settings", "filename": settings_path.name},
        ],
    }
    with settings_path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(settings_payload, indent=2))
    return {
        "reference_csv": reference_paths["csv"],
        "reference_settings": reference_paths["settings"],
        "sample_csv": sample_paths["csv"],
        "sample_settings": sample_paths["settings"],
        "combined_csv": combined_path,
        "fit_summary_csv": fit_summary_path,
        "twist_summary_csv": twist_summary_path,
        "comparison_settings": settings_path,
    }


def export_power_vp_pngs_and_dat(
    folder: str,
    *,
    kk_cube: DataCube,
    kkp_cube: DataCube,
    vp_cube: DataCube,
    params: HeatmapParams,
    params_intensity: "HeatmapParams | None" = None,
    kk_group_key: str,
    kkp_group_key: str,
    kk_records: Iterable[object],
    kkp_records: Iterable[object],
    y_axis_log: bool,
    background: float,
    pairing_mode: str = "stage",
    stage_pairs: Iterable[object] = (),
    processed_name: str = DEFAULT_PROCESSED,
    metadata_extra: dict | None = None,
) -> Dict[str, Path]:
    out_dir = ensure_processed_dir(folder, processed_name)
    written: Dict[str, Path] = {}
    kk_records = tuple(kk_records)
    kkp_records = tuple(kkp_records)
    stage_pairs = tuple(stage_pairs)

    kk_base = f"KK_{power_series_export_base(kk_group_key, y_axis_log=y_axis_log)}"
    kkp_base = f"KKp_{power_series_export_base(kkp_group_key, y_axis_log=y_axis_log)}"
    vp_base = power_vp_export_base(kk_group_key, kkp_group_key, y_axis_log=y_axis_log)

    if params_intensity is None:
        _kk_z = np.asarray(kk_cube.Z, float)
        _kkp_z = np.asarray(kkp_cube.Z, float)
        _auto_vmin = float(min(np.nanmin(_kk_z), np.nanmin(_kkp_z)))
        _auto_vmax = float(max(np.nanmax(_kk_z), np.nanmax(_kkp_z)))
        params_intensity = HeatmapParams(
            title="",
            xlabel=params.xlabel,
            ylabel="",
            cbar_label="",
            vmin=_auto_vmin,
            vmax=_auto_vmax,
            xlim=params.xlim,
            ylim=params.ylim,
            cmap=params.cmap,
            log_scale=params.log_scale,
            y_axis_log=params.y_axis_log,
            center_zero=False,
            clip_outliers=params.clip_outliers,
            png_width_scale=params.png_width_scale,
        )

    for label, cube, base, records, group_key in (
        ("KK", kk_cube, kk_base, kk_records, kk_group_key),
        ("KKp", kkp_cube, kkp_base, kkp_records, kkp_group_key),
    ):
        panel_params = HeatmapParams(
            title=power_group_title(group_key),
            xlabel=params_intensity.xlabel,
            ylabel=cube.gate_label,
            cbar_label=cube.cbar_label,
            vmin=params_intensity.vmin,
            vmax=params_intensity.vmax,
            xlim=params_intensity.xlim,
            ylim=params_intensity.ylim,
            cmap=params_intensity.cmap,
            log_scale=params_intensity.log_scale,
            y_axis_log=params_intensity.y_axis_log,
            center_zero=False,
            clip_outliers=params_intensity.clip_outliers,
            png_width_scale=params_intensity.png_width_scale,
        )
        png_path = _unique_path(out_dir, base, ".png")
        _save_heatmap_png(png_path, cube, panel_params, drr=False)
        dat_path = save_heatmap_dat_streamlit(
            png_path.with_suffix(".dat"),
            cube.energy,
            cube.gate,
            np.asarray(cube.Z, float),
            header_lines=[
                "mode=Power Dependent",
                f"panel={label}",
                f"group_key={group_key}",
                f"title={cube.title}",
                f"power_axis_scale={'log' if y_axis_log else 'linear'}",
                f"background_constant={background}",
                "corrected=True",
                f"pairing_mode={pairing_mode}",
                "power_alignment=stage_pair_average_power" if pairing_mode == "stage" else "power_interpolation_overlap",
                *_power_record_header_lines(records),
            ],
        )
        write_export_metadata(
            folder,
            [dat_path],
            operation="Power Dependent",
            dataset_type="processed_2d",
            input_files=[
                ("KK" if label == "KK" else "KKp", str(getattr(record, "file_name", "")))
                for record in records
            ],
            processing={
                "panel": label,
                "group_key": group_key,
                "background_constant": background,
                "y_axis_log": y_axis_log,
                "pairing_mode": pairing_mode,
                "alignment": "stage_pair_average_power" if pairing_mode == "stage" else "power_interpolation_overlap",
                "power_values_uW": [getattr(record, "power_uW", None) for record in records],
            },
            plot=panel_params,
            outputs=(png_path, dat_path),
            output_manifest=(("figure", png_path), ("data", dat_path)),
            extra=metadata_extra,
        )
        written[f"{label}_png"] = png_path
        written[f"{label}_dat"] = dat_path

    vp_params = HeatmapParams(
        title=vp_cube.title,
        xlabel=params.xlabel,
        ylabel=vp_cube.gate_label,
        cbar_label="VP",
        vmin=-1.0,
        vmax=1.0,
        xlim=params.xlim,
        ylim=params.ylim,
        cmap="RdBu_r",
        log_scale=False,
        y_axis_log=params.y_axis_log,
        center_zero=True,
        clip_outliers=False,
        png_width_scale=params.png_width_scale,
    )
    png_path = _unique_path(out_dir, vp_base, ".png")
    _save_heatmap_png(png_path, vp_cube, vp_params, drr=False)
    dat_path = save_heatmap_dat_streamlit(
        png_path.with_suffix(".dat"),
        vp_cube.energy,
        vp_cube.gate,
        np.asarray(vp_cube.Z, float),
        header_lines=[
            "mode=Power Dependent VP",
            f"source_KK_group={kk_group_key}",
            f"source_KKp_group={kkp_group_key}",
            f"title={vp_cube.title}",
            f"power_axis_scale={'log' if y_axis_log else 'linear'}",
            f"background_constant={background}",
            "formula=(KK_corr-KKp_corr)/(KK_corr+KKp_corr)",
            f"pairing_mode={pairing_mode}",
            "power_alignment=stage_pair_average_power" if pairing_mode == "stage" else "power_interpolation_overlap",
            "vmin=-1.0",
            "vmax=1.0",
            *[
                (
                    f"pair[{idx}]=stage={getattr(pair, 'stage', '')}; "
                    f"power_KK={getattr(pair, 'power_kk', '')}; "
                    f"power_KKp={getattr(pair, 'power_kkp', '')}; "
                    f"power_axis_value={getattr(pair, 'power_axis', '')}; "
                    f"KK={getattr(pair, 'kk_file', '')}; "
                    f"KK_row={getattr(pair, 'kk_row', '')}; "
                    f"KKp={getattr(pair, 'kkp_file', '')}; "
                    f"KKp_row={getattr(pair, 'kkp_row', '')}"
                )
                for idx, pair in enumerate(stage_pairs)
            ],
        ],
    )
    written["VP_png"] = png_path
    written["VP_dat"] = dat_path
    write_export_metadata(
        folder,
        [dat_path],
        operation="Power Dependent VP",
        dataset_type="derived_analysis_2d",
        input_files=[
            ("KK", str(getattr(record, "file_name", ""))) for record in kk_records
        ] + [
            ("KKp", str(getattr(record, "file_name", ""))) for record in kkp_records
        ],
        processing={
            "kk_group_key": kk_group_key,
            "kkp_group_key": kkp_group_key,
            "background_constant": background,
            "pairing_mode": pairing_mode,
            "alignment": "stage_pair_average_power" if pairing_mode == "stage" else "power_interpolation_overlap",
            "formula": "(KK_corr-KKp_corr)/(KK_corr+KKp_corr)",
            "power_values_uW": {
                "KK": [getattr(record, "power_uW", None) for record in kk_records],
                "KKp": [getattr(record, "power_uW", None) for record in kkp_records],
            },
            "stage_pairs": list(stage_pairs),
            "source_provenance": {
                "KK": [getattr(record, "source_provenance", "") for record in kk_records],
                "KKp": [getattr(record, "source_provenance", "") for record in kkp_records],
            },
        },
        plot=vp_params,
        outputs=(png_path, dat_path),
        output_manifest=(("figure", png_path), ("data", dat_path)),
        extra=metadata_extra,
    )
    return written


def save_heatmap_dat_streamlit(
    path: Path,
    energy: Iterable[float],
    gate: Iterable[float],
    z: np.ndarray,
    *,
    header_lines: list[str] | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    e = np.asarray(list(energy), float).ravel()
    g = np.asarray(list(gate), float).ravel()
    zm = np.asarray(z, float)
    if zm.shape != (g.size, e.size):
        raise ValueError(f"Z shape {zm.shape} != (len(gate), len(energy)) = {(g.size, e.size)}")

    def fmt(value: float) -> str:
        value = float(value)
        if not math.isfinite(value):
            return "nan"
        return f"{value:.10g}"

    rows: list[list[str]] = [["Photon energy", *[fmt(value) for value in g]]]
    for energy_value, row in zip(e, zm.T):
        rows.append([fmt(energy_value), *[fmt(value) for value in row]])

    output_lines = [f"# {line}" for line in (header_lines or [])]
    output_lines.extend("\t".join(row) for row in rows)
    path.write_text("\n".join(output_lines) + "\n", encoding="utf-8")
    return path


def export_compare_panels(
    folder: str,
    *,
    cubes: Dict[str, DataCube],
    source_files: Dict[str, str],
    params: HeatmapParams,
    scale_tag: str,
    clip_outliers: bool,
    correction_background: float = 0.0,
    export_clipped_data: bool = False,
    export_vp: bool = True,
    vp_vmin: float = -1.0,
    vp_vmax: float = 1.0,
    processed_name: str = DEFAULT_PROCESSED,
    metadata_extra: dict | None = None,
) -> list[Path]:
    out_dir = ensure_processed_dir(folder, processed_name)
    written: list[Path] = []
    ordered_keys = [key for key in COMPARE_PANEL_ORDER if key in cubes]
    for key in ordered_keys:
        title = compare_source_title(source_files.get(key, key))
        cube = background_correct_cube(cubes[key], correction_background, title=title)
        panel_params = HeatmapParams(
            title=cube.title,
            xlabel=params.xlabel,
            ylabel=cube.gate_label,
            cbar_label=cube.cbar_label,
            vmin=params.vmin,
            vmax=params.vmax,
            xlim=params.xlim,
            ylim=params.ylim,
            cmap=params.cmap,
            log_scale=params.log_scale,
            center_zero=False,
            clip_outliers=clip_outliers,
            split_scale=params.split_scale,
            png_width_scale=params.png_width_scale,
        )
        base = corrected_compare_export_base(key, source_files[key], scale_tag)
        png_path = _unique_path(out_dir, base, ".png")
        _save_heatmap_png(png_path, cube, panel_params, drr=False)
        z_out = np.asarray(cube.Z, float)
        data_clipped = False
        if export_clipped_data and params.split_scale is not None:
            split_index, _boundary = resolve_split_boundary(cube.energy, params.split_scale.split_x)
            data_clipped = True
            z_out = z_out.copy()
            z_out[:, :split_index] = np.clip(
                z_out[:, :split_index],
                params.split_scale.left_vmin,
                params.split_scale.left_vmax,
            )
            z_out[:, split_index:] = np.clip(
                z_out[:, split_index:],
                params.split_scale.right_vmin,
                params.split_scale.right_vmax,
            )
        elif export_clipped_data and np.isfinite(params.vmin) and np.isfinite(params.vmax) and params.vmax > params.vmin:
            z_out = np.clip(z_out, params.vmin, params.vmax)
            data_clipped = True
        dat_path = save_heatmap_dat_streamlit(
            png_path.with_suffix(".dat"),
            cube.energy,
            cube.gate,
            z_out,
            header_lines=[
                f"panel={key}",
                f"source_csv={source_files[key]}",
                f"title={cube.title}",
                f"scale={compare_scale_short(scale_tag)}",
                f"corrected=True",
                f"background_constant={correction_background}",
                f"log_scale={params.log_scale}",
                f"clip_outliers={clip_outliers}",
                f"numeric_data_policy={'display_clipped' if data_clipped else 'background_corrected_full'}",
                f"vmin={params.vmin}",
                f"vmax={params.vmax}",
                f"xlim={params.xlim}",
                f"ylim={params.ylim}",
                *_split_scale_header_lines(params),
            ],
        )
        write_export_metadata(
            folder,
            [dat_path],
            operation=f"Compare/{key}",
            dataset_type="processed_2d",
            input_files=[("source", source_files[key])],
            processing={
                "scale": scale_tag,
                "background_constant": correction_background,
                "clip_outliers": clip_outliers,
                "numeric_data_policy": "display_clipped" if data_clipped else "background_corrected_full",
                "compare_source_mapping": dict(source_files),
            },
            plot=panel_params,
        outputs=(png_path, dat_path),
        extra=metadata_extra,
        output_manifest=(("figure", png_path), ("data", dat_path)),
        )
        written.extend([png_path, dat_path])

    if export_vp and "KK" in cubes and "KKp" in cubes:
        vp_vmin = max(-1.0, min(1.0, float(vp_vmin)))
        vp_vmax = max(-1.0, min(1.0, float(vp_vmax)))
        if vp_vmax <= vp_vmin:
            raise ValueError("Compare VP color scale requires vmin < vmax.")
        vp_cube = valley_polarization_cube(
            cubes["KK"],
            cubes["KKp"],
            background=correction_background,
            title=vp_compare_title(source_files, correction_background, scale_tag),
        )
        vp_params = HeatmapParams(
            title=vp_cube.title,
            xlabel=params.xlabel,
            ylabel=vp_cube.gate_label,
            cbar_label="VP",
            vmin=vp_vmin,
            vmax=vp_vmax,
            xlim=params.xlim,
            ylim=params.ylim,
            cmap="RdBu_r",
            log_scale=False,
            center_zero=True,
            clip_outliers=False,
            png_width_scale=params.png_width_scale,
        )
        base = vp_compare_export_base(source_files, correction_background, scale_tag)
        png_path = _unique_path(out_dir, base, ".png")
        _save_heatmap_png(png_path, vp_cube, vp_params, drr=False)
        dat_path = save_heatmap_dat_streamlit(
            png_path.with_suffix(".dat"),
            vp_cube.energy,
            vp_cube.gate,
            np.asarray(vp_cube.Z, float),
            header_lines=[
                "panel=VP",
                f"title={vp_cube.title}",
                f"source_KK={source_files.get('KK', '')}",
                f"source_KKp={source_files.get('KKp', '')}",
                "formula=(KK_corr-KKp_corr)/(KK_corr+KKp_corr)",
                f"background_constant={correction_background}",
                f"vmin={vp_vmin}",
                f"vmax={vp_vmax}",
                f"xlim={params.xlim}",
                f"ylim={params.ylim}",
            ],
        )
        write_export_metadata(
            folder,
            [dat_path],
            operation="Compare/VP",
            dataset_type="derived_analysis_2d",
            input_files=[
                ("source_KK", source_files.get("KK", "")),
                ("source_KKp", source_files.get("KKp", "")),
            ],
            processing={"background_constant": correction_background, "formula": "(KK_corr-KKp_corr)/(KK_corr+KKp_corr)", "compare_source_mapping": dict(source_files)},
            plot=vp_params,
            outputs=(png_path, dat_path),
            extra=metadata_extra,
            output_manifest=(("figure", png_path), ("data", dat_path)),
        )
        written.extend([png_path, dat_path])
    return written
