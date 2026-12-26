from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path
import re
from typing import Sequence

import numpy as np
import pandas as pd

from core.shg_settings import ShgSettings


_NUMERIC_HEADER_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)(?:\.\d+)?\s*(?:nm)?\s*$", re.IGNORECASE)
_MEASURED_ANGLE_COLUMNS = (
    "measured_value",
    "measured value",
    "measured position",
    "measured_position",
    "measuredposition",
    "measured angle",
    "measured_angle",
    "shg_angle",
)
_ACQUISITION_CENTER_COLUMNS = (
    "center_nm",
    "center_wavelength_nm",
    "wavelength_center_nm",
    "spectrometer_center_nm",
)


def _norm_column(value: object) -> str:
    text = str(value).strip().lower()
    return re.sub(r"[^a-z0-9]+", "", text)


def _find_column(columns: Sequence[str], candidates: Sequence[str]) -> str | None:
    normalized = {column: _norm_column(column) for column in columns}
    for candidate in candidates:
        wanted = _norm_column(candidate)
        for column, value in normalized.items():
            if value == wanted:
                return column
    return None


def _rotation_readbacks(columns: Sequence[str]) -> dict[str, str]:
    return {axis: column for axis in ("rot1", "rot2")
            if (column := _find_column(columns, [f"{axis}_actual"])) is not None}


def _motion_sweep_axis(frame: pd.DataFrame, columns: Sequence[str], readbacks: dict[str, str],
                       sweep_col: str | None) -> str:
    if len(readbacks) == 1:
        return next(iter(readbacks))
    if sweep_col is not None:
        axes = set(frame[sweep_col].dropna().astype(str).str.strip().str.lower())
        if len(axes) == 1 and axes <= readbacks.keys():
            return axes.pop()
    varying = []
    for axis in readbacks:
        requested = _find_column(columns, [f"{axis}_requested"])
        if requested and pd.to_numeric(frame[requested], errors="coerce").nunique() > 1:
            varying.append(axis)
    if len(varying) == 1:
        return varying[0]
    raise ValueError("SHG CSV contains both Rot1 and Rot2 readbacks. Select a single-axis "
                     "sweep or identify its rotation in the sweep_axis column.")


def _numeric_header(value: object) -> float | None:
    match = _NUMERIC_HEADER_RE.match(str(value))
    if match is None:
        return None
    try:
        wavelength = float(match.group(1))
    except ValueError:
        return None
    return wavelength if 200.0 <= wavelength <= 2000.0 else None


def _guess_separator(path: Path) -> str:
    with path.open("r", encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            if not line.strip():
                continue
            counts = {",": line.count(","), "\t": line.count("\t"), ";": line.count(";")}
            return max(counts, key=counts.get)
    return ","


@dataclass(frozen=True)
class ShgSweepData:
    source_file: str
    wavelength_nm: np.ndarray
    spectra: np.ndarray
    sweep_axis: tuple[str, ...]
    target_angle_deg: np.ndarray
    measured_angle_deg: np.ndarray
    move_error_deg: np.ndarray
    move_ok: np.ndarray
    acquisition_ok: np.ndarray
    source_rows: np.ndarray
    detected_columns: dict[str, str]
    angle_unit: tuple[str, ...] = ()
    acquisition_centers_nm: tuple[float, ...] = ()


@dataclass(frozen=True)
class ShgSidebandCoverage:
    range_nm: tuple[float, float]
    points: int


@dataclass(frozen=True)
class ShgSidebandUsage:
    """Candidate measured samples before row-specific masking and sigma clipping."""

    left: ShgSidebandCoverage
    right: ShgSidebandCoverage
    clipped: bool

    def describe(self) -> str:
        left, right = self.left, self.right
        note = " (limited to the recorded range)" if self.clipped else ""
        if not (left.points and right.points):
            used, name = (left, "left") if left.points else (right, "right")
            return (f"Only the {name} background sideband is used, as a constant: "
                    f"{used.range_nm[0]:g}–{used.range_nm[1]:g} nm ({used.points} points).")
        return (
            f"Measured background sideband candidates{note}: "
            f"left {left.range_nm[0]:g}–{left.range_nm[1]:g} nm ({left.points} points), "
            f"right {right.range_nm[0]:g}–{right.range_nm[1]:g} nm ({right.points} points)."
        )


@dataclass(frozen=True)
class ShgProcessResult:
    data: ShgSweepData
    settings: ShgSettings
    measured_angle_deg: np.ndarray
    cleaned_spectra: np.ndarray
    cosmic_ray_mask: np.ndarray
    cosmic_pixels_removed: np.ndarray
    baseline: np.ndarray
    corrected: np.ndarray
    integrated_area: np.ndarray
    area_uncertainty: np.ndarray
    peak_height: np.ndarray
    peak_wavelength_nm: np.ndarray
    baseline_slope: np.ndarray
    baseline_at_center: np.ndarray
    baseline_rms: np.ndarray
    gate_points: np.ndarray
    included: np.ndarray
    quality_flags: tuple[str, ...]
    background_file: str | None = None
    sideband_usage: ShgSidebandUsage | None = None
    center_source: str = "manual"

    def sideband_metadata(self) -> dict[str, object] | None:
        return asdict(self.sideband_usage) if self.sideband_usage is not None else None

    def center_metadata(self) -> dict[str, object]:
        return {"value_nm": self.settings.peak_center_nm, "source": self.center_source}

    def center_description(self) -> str:
        labels = {
            "csv": "acquisition CSV",
            "filename": "filename",
            "wavelength_midpoint": "estimated from the measured wavelength midpoint",
            "manual": "manual",
            "peak": "middle of the window around the peak that was found",
            "expected": "where the peak is expected, none was found",
        }
        return f"Peak center {self.settings.peak_center_nm:g} nm ({labels[self.center_source]})."


def inspect_shg_csv(folder: str, file_name: str) -> bool:
    path = Path(folder) / Path(file_name).name
    if not path.is_file():
        return False
    try:
        frame = pd.read_csv(path, sep=_guess_separator(path), nrows=0)
    except Exception:
        return False
    columns = [str(column).strip() for column in frame.columns]
    measured = _find_column(columns, _MEASURED_ANGLE_COLUMNS)
    wavelengths = [_numeric_header(column) for column in columns]
    return (measured is not None or bool(_rotation_readbacks(columns))) and sum(value is not None for value in wavelengths) >= 3


def _signature(folder: str, file_name: str) -> tuple[int, int]:
    path = Path(folder) / Path(file_name).name
    if not path.is_file():
        raise FileNotFoundError(f"SHG CSV not found in folder root: {path}")
    stat = path.stat()
    return int(stat.st_mtime_ns), int(stat.st_size)


def _infer_move_error(
    frame: pd.DataFrame,
    columns: list[str],
    target_col: str | None,
    measured_col: str,
) -> str | None:
    explicit = _find_column(columns, ["move_error", "position_error", "angle_error", "error_value"])
    if explicit is not None:
        return explicit
    if target_col is None:
        return None
    target = pd.to_numeric(frame[target_col], errors="coerce").to_numpy(dtype=float)
    measured = pd.to_numeric(frame[measured_col], errors="coerce").to_numpy(dtype=float)
    expected = np.abs(target - measured)
    measured_index = columns.index(measured_col)
    for column in columns[measured_index + 1 : measured_index + 4]:
        if _numeric_header(column) is not None:
            continue
        values = pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)
        finite = np.isfinite(values) & np.isfinite(expected)
        if np.count_nonzero(finite) and np.allclose(values[finite], expected[finite], rtol=2e-3, atol=2e-4):
            return column
    return None


@lru_cache(maxsize=64)
def _load_shg_sweep_cached(
    folder: str,
    file_name: str,
    signature: tuple[int, int],
) -> ShgSweepData:
    del signature
    path = Path(folder) / Path(file_name).name
    frame = pd.read_csv(path, sep=_guess_separator(path))
    frame.columns = [str(column).strip() for column in frame.columns]
    columns = list(frame.columns)

    measured_col = _find_column(columns, _MEASURED_ANGLE_COLUMNS)
    target_col = _find_column(columns, ["target_value", "target value", "target_val", "target angle"])
    sweep_col = _find_column(columns, ["sweep_axis", "sweep axis", "sweep_ax"])
    motor = ""
    if measured_col is None:
        readbacks = _rotation_readbacks(columns)
        if not readbacks:
            raise ValueError(f"SHG CSV {file_name!r} is missing a measured angle column "
                             "(rot1_actual, rot2_actual, measured_value, measured position, or measured angle).")
        motor = _motion_sweep_axis(frame, columns, readbacks, sweep_col)
        measured_col = readbacks[motor]
        target_col = _find_column(columns, [f"{motor}_requested"])
    move_ok_col = _find_column(columns, ["move_ok", "move ok"])
    acquisition_ok_col = _find_column(columns, ["acquisition_ok", "acquisition ok", "acquisition"])
    move_error_col = (_find_column(columns, [f"{motor}_error", "move_error", "position_error", "angle_error"])
                      if motor else _infer_move_error(frame, columns, target_col, measured_col))
    unit_col = _find_column(columns, ["value_unit", "value unit", "angle_unit", "position_unit", "unit"])
    center_col = _find_column(columns, _ACQUISITION_CENTER_COLUMNS)
    centers = ()
    if center_col is not None:
        values = pd.to_numeric(frame[center_col], errors="coerce").to_numpy(dtype=float)
        centers = tuple(float(value) for value in np.unique(values[np.isfinite(values) & (values > 0)]))
    if unit_col is None:
        measured_index = columns.index(measured_col)
        for column in columns[measured_index + 1 : measured_index + 5]:
            values = {str(value).strip().lower() for value in frame[column].dropna().tolist()}
            if values and values <= {"deg", "degree", "degrees", "°"}:
                unit_col = column
                break

    groups: dict[float, list[str]] = {}
    for column in columns:
        wavelength = _numeric_header(column)
        if wavelength is not None:
            groups.setdefault(round(float(wavelength), 9), []).append(column)
    if len(groups) < 3:
        raise ValueError(f"SHG CSV {file_name!r} needs at least three numeric wavelength columns.")

    wavelength_values: list[float] = []
    spectrum_columns: list[str] = []
    for wavelength, candidates in groups.items():
        chosen = max(
            candidates,
            key=lambda column: int(
                np.isfinite(pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)).sum()
            ),
        )
        wavelength_values.append(float(wavelength))
        spectrum_columns.append(chosen)
    wavelength = np.asarray(wavelength_values, dtype=float)
    spectra = frame[spectrum_columns].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    finite_columns = np.any(np.isfinite(spectra), axis=0)
    wavelength = wavelength[finite_columns]
    spectra = spectra[:, finite_columns]
    if wavelength.size < 3:
        raise ValueError(f"SHG CSV {file_name!r} has fewer than three wavelength columns with numeric data.")
    order = np.argsort(wavelength)
    wavelength = wavelength[order]
    spectra = spectra[:, order]

    measured = pd.to_numeric(frame[measured_col], errors="coerce").to_numpy(dtype=float)
    target = (
        pd.to_numeric(frame[target_col], errors="coerce").to_numpy(dtype=float)
        if target_col is not None
        else measured.copy()
    )
    move_error = (
        pd.to_numeric(frame[move_error_col], errors="coerce").to_numpy(dtype=float)
        if move_error_col is not None
        else np.abs(target - measured)
    )

    def _ok_values(column: str | None) -> np.ndarray:
        if column is None:
            return np.ones(frame.shape[0], dtype=bool)
        values = pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)
        return np.isfinite(values) & (values != 0)

    sweep_axis = (
        tuple(str(value).strip() for value in frame[sweep_col].fillna(""))
        if sweep_col is not None and not motor
        else (motor,) * len(frame)
    )
    detected = {
        "measured_angle": measured_col,
        "target_angle": target_col or "",
        "move_error": move_error_col or "derived_abs_target_minus_measured",
        "sweep_axis": sweep_col or "",
        "move_ok": move_ok_col or "",
        "acquisition_ok": acquisition_ok_col or "",
        "angle_unit": unit_col or "",
    }
    if center_col is not None:
        detected["acquisition_center"] = center_col
    return ShgSweepData(
        source_file=Path(file_name).name,
        wavelength_nm=wavelength,
        spectra=spectra,
        sweep_axis=sweep_axis,
        target_angle_deg=target,
        measured_angle_deg=measured,
        move_error_deg=move_error,
        move_ok=_ok_values(move_ok_col),
        acquisition_ok=_ok_values(acquisition_ok_col),
        source_rows=np.arange(frame.shape[0], dtype=int) + 2,
        detected_columns=detected,
        angle_unit=(
            tuple(str(value).strip() for value in frame[unit_col].fillna(""))
            if unit_col is not None
            else ("deg" if motor else "",) * len(frame)
        ),
        acquisition_centers_nm=centers,
    )


def load_shg_sweep_csv(folder: str, file_name: str) -> ShgSweepData:
    data = _load_shg_sweep_cached(folder, Path(file_name).name, _signature(folder, file_name))
    return ShgSweepData(
        source_file=data.source_file,
        wavelength_nm=np.asarray(data.wavelength_nm, float).copy(),
        spectra=np.asarray(data.spectra, float).copy(),
        sweep_axis=tuple(data.sweep_axis),
        target_angle_deg=np.asarray(data.target_angle_deg, float).copy(),
        measured_angle_deg=np.asarray(data.measured_angle_deg, float).copy(),
        move_error_deg=np.asarray(data.move_error_deg, float).copy(),
        move_ok=np.asarray(data.move_ok, bool).copy(),
        acquisition_ok=np.asarray(data.acquisition_ok, bool).copy(),
        source_rows=np.asarray(data.source_rows, int).copy(),
        detected_columns=dict(data.detected_columns),
        angle_unit=tuple(data.angle_unit),
        acquisition_centers_nm=data.acquisition_centers_nm,
    )


def resolve_shg_center(
    settings: ShgSettings, measurements: Sequence[ShgSweepData], *, automatic: bool = True
) -> tuple[ShgSettings, tuple[str, ...]]:
    """Resolve a shared integration center and translate every window by the same amount."""
    if not automatic:
        return settings, ("manual",) * len(measurements)

    from core.drr_sources import extract_wavelength_center_nm

    centers: list[float] = []
    sources: list[str] = []
    for measurement in measurements:
        values = measurement.acquisition_centers_nm
        name = Path(measurement.source_file).name
        if values:
            if not np.allclose(values, values[0], rtol=0, atol=1e-6):
                raise ValueError(
                    f"SHG CSV {name!r} records multiple acquisition centers "
                    f"({min(values):g}–{max(values):g} nm). Turn off automatic peak center "
                    "and enter one center, or use a file recorded at one center."
                )
            centers.append(values[0])
            sources.append("csv")
        elif (center := extract_wavelength_center_nm(name)) is not None:
            centers.append(center)
            sources.append("filename")
        else:
            low, high = np.nanmin(measurement.wavelength_nm), np.nanmax(measurement.wavelength_nm)
            centers.append(float((low + high) / 2))
            sources.append("wavelength_midpoint")

    if not centers:
        raise ValueError("Select an SHG measurement before resolving the peak center.")
    if not np.allclose(centers, centers[0], rtol=0, atol=1e-6):
        details = ", ".join(
            f"{Path(measurement.source_file).name}: {center:g} nm"
            for measurement, center in zip(measurements, centers)
        )
        raise ValueError(
            f"SHG comparison files have different automatic peak centers ({details}). "
            "Turn off automatic peak center and enter a common center for both files."
        )
    center = centers[0]
    shift = center - settings.peak_center_nm
    return replace(
        settings, peak_center_nm=center,
        gate_min_nm=settings.gate_min_nm + shift, gate_max_nm=settings.gate_max_nm + shift,
        left_min_nm=settings.left_min_nm + shift, left_max_nm=settings.left_max_nm + shift,
        right_min_nm=settings.right_min_nm + shift, right_max_nm=settings.right_max_nm + shift,
    ), tuple(sources)


def _has_sideband_points(keep: np.ndarray, left: np.ndarray | None) -> bool:
    if left is None:  # Only one side is used.
        return np.count_nonzero(keep) >= 4
    return np.count_nonzero(keep) >= 4 and bool(np.any(keep & left) and np.any(keep & ~left))


def _robust_fit(
    design: np.ndarray, values: np.ndarray, sigma_clip: float, left: np.ndarray | None
) -> tuple[np.ndarray, np.ndarray]:
    finite = np.all(np.isfinite(design), axis=1) & np.isfinite(values)
    if not _has_sideband_points(finite, left):
        raise ValueError("insufficient finite sideband points")
    keep = finite.copy()
    coefficients = np.zeros(design.shape[1], dtype=float)
    for _ in range(5):
        coefficients, *_ = np.linalg.lstsq(design[keep], values[keep], rcond=None)
        residual = values - design @ coefficients
        centered = residual[keep] - np.nanmedian(residual[keep])
        sigma = 1.4826 * float(np.nanmedian(np.abs(centered)))
        if not np.isfinite(sigma) or sigma <= 0:
            sigma = float(np.nanstd(residual[keep]))
        if not np.isfinite(sigma) or sigma <= 0:
            break
        new_keep = finite & (np.abs(residual - np.nanmedian(residual[keep])) <= max(1.0, sigma_clip) * sigma)
        if not _has_sideband_points(new_keep, left) or np.array_equal(new_keep, keep):
            break
        keep = new_keep
    coefficients, *_ = np.linalg.lstsq(design[keep], values[keep], rcond=None)
    return coefficients, keep


def _row_noise_from_differences(spectra: np.ndarray) -> np.ndarray:
    noise = np.full(spectra.shape[0], np.nan, dtype=float)
    for row_index, row in enumerate(spectra):
        differences = np.diff(np.asarray(row, float))
        differences = differences[np.isfinite(differences)]
        if differences.size:
            centered = differences - np.nanmedian(differences)
            noise[row_index] = 1.4826 * float(np.nanmedian(np.abs(centered))) / np.sqrt(2.0)
        if not np.isfinite(noise[row_index]) or noise[row_index] <= 0:
            noise[row_index] = float(np.nanstd(differences)) / np.sqrt(2.0) if differences.size else 1.0
        if not np.isfinite(noise[row_index]) or noise[row_index] <= 0:
            noise[row_index] = 1.0
    return noise


def _neighbor_angle_reference(spectra: np.ndarray, angle: np.ndarray) -> np.ndarray | None:
    if spectra.shape[0] < 3:
        return None
    reference = np.full_like(spectra, np.nan, dtype=float)
    finite_angles = np.isfinite(angle)
    for row_index in range(spectra.shape[0]):
        if finite_angles[row_index]:
            distance = np.abs(angle - angle[row_index])
            distance[~finite_angles] = np.inf
            distance[row_index] = np.inf
            neighbors = np.argsort(distance, kind="stable")[: min(4, spectra.shape[0] - 1)]
            neighbors = neighbors[np.isfinite(distance[neighbors])]
        else:
            neighbors = np.asarray(
                [index for index in range(max(0, row_index - 2), min(spectra.shape[0], row_index + 3)) if index != row_index],
                dtype=int,
            )
        if neighbors.size:
            reference[row_index] = np.nanmedian(spectra[neighbors], axis=0)
    return reference


def _narrow_candidate_runs(candidates: np.ndarray, max_width: int) -> np.ndarray:
    accepted = np.zeros_like(candidates, dtype=bool)
    for row_index, row in enumerate(candidates):
        indices = np.flatnonzero(row)
        if not indices.size:
            continue
        breaks = np.flatnonzero(np.diff(indices) > 1) + 1
        for run in np.split(indices, breaks):
            if 0 < run.size <= max_width:
                accepted[row_index, run] = True
    return accepted


def _protect_peak(raw, cleaned, mask, wavelength, settings) -> None:
    """Judge candidates inside the integration window against the shape of the peak.

    A narrow peak that changes with the angle looks like a spike to its neighbours.
    Only what exceeds the common line shape, scaled to this spectrum, is one. It is
    replaced by that shape: a straight line would cut the top off the peak.
    """
    inside = (wavelength >= settings.gate_min_nm) & (wavelength <= settings.gate_max_nm)
    region = (wavelength >= settings.left_min_nm) & (wavelength <= settings.right_max_nm)
    rows = np.flatnonzero(np.any(mask & inside, axis=1))
    if not rows.size or np.count_nonzero(inside) < 5 or raw.shape[0] < 5:
        return
    x = wavelength[region] - settings.peak_center_nm
    signal = np.nanmedian(np.where(inside, raw, np.nan)[:, inside], axis=1) - np.nanmedian(raw[:, region], axis=1)
    bright = np.argsort(np.nan_to_num(signal, nan=-np.inf))[-max(5, raw.shape[0] // 4):]
    levels = raw[bright][:, region]
    shape = np.nanmedian(levels - np.nanmedian(levels, axis=1, keepdims=True), axis=0)
    design = np.column_stack((np.ones(x.size), x, shape))
    for row in rows:
        values = raw[row, region]
        finite = np.isfinite(values) & np.isfinite(shape)
        keep = finite & ~mask[row, region]
        # Without its candidates a spectrum may keep only the flanks of its peak. They fix the height.
        if np.count_nonzero(keep & inside[region]) < 3:
            keep = finite
        for _ in range(8):
            coefficients, *_ = np.linalg.lstsq(design[keep], values[keep], rcond=None)
            residual = values - design @ coefficients
            noise = max(1.4826 * float(np.median(np.abs(residual[keep]))), 1e-12)
            again = finite & (np.abs(residual) <= settings.cosmic_threshold_mad * noise)
            if np.count_nonzero(again) < 5 or np.array_equal(again, keep):
                break
            keep = again
        model = design @ coefficients
        flagged = np.zeros_like(mask[row])
        flagged[region] = finite & (residual > settings.cosmic_threshold_mad * noise)
        mask[row, inside] &= flagged[inside]
        filled = np.zeros(raw.shape[1])
        filled[region] = model
        hit = mask[row] & inside
        cleaned[row, hit] = filled[hit]


def _remove_cosmic_ray_spikes(
    spectra: np.ndarray,
    wavelength: np.ndarray,
    angle: np.ndarray,
    settings: ShgSettings,
) -> tuple[np.ndarray, np.ndarray]:
    raw = np.asarray(spectra, float)
    cleaned = raw.copy()
    mask = np.zeros(raw.shape, dtype=bool)
    if not settings.remove_cosmic_rays or raw.shape[1] < settings.cosmic_window_points:
        return cleaned, mask

    half_window = settings.cosmic_window_points // 2
    padded = np.pad(raw, ((0, 0), (half_window, half_window)), mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(
        padded,
        window_shape=settings.cosmic_window_points,
        axis=1,
    )
    local_median = np.nanmedian(windows, axis=-1)
    spectral_excess = raw - local_median
    row_noise = _row_noise_from_differences(raw)
    candidates = np.isfinite(spectral_excess) & (
        spectral_excess > settings.cosmic_threshold_mad * row_noise[:, None]
    )

    angle_reference = _neighbor_angle_reference(raw, np.asarray(angle, float))
    if angle_reference is not None:
        angle_excess = raw - angle_reference
        centered = angle_excess - np.nanmedian(angle_excess, axis=0, keepdims=True)
        angle_noise = 1.4826 * np.nanmedian(np.abs(centered), axis=0)
        angle_noise = np.where(np.isfinite(angle_noise), angle_noise, 0.0)
        confirmation_limit = settings.cosmic_threshold_mad * np.maximum(
            angle_noise[None, :],
            row_noise[:, None],
        )
        candidates &= np.isfinite(angle_excess) & (angle_excess > confirmation_limit)

    mask = _narrow_candidate_runs(candidates, settings.cosmic_max_width_points)
    if settings.protect_peak:
        _protect_peak(raw, cleaned, mask, wavelength, settings)
    for row_index in range(raw.shape[0]):
        flagged = mask[row_index] & (cleaned[row_index] == raw[row_index])
        if not np.any(flagged):
            continue
        clean = ~flagged & np.isfinite(raw[row_index]) & np.isfinite(wavelength)
        if np.count_nonzero(clean) < 2:
            mask[row_index] = False
            continue
        cleaned[row_index, flagged] = np.interp(
            wavelength[flagged],
            wavelength[clean],
            raw[row_index, clean],
        )
    return cleaned, mask


def _integration_window(x: np.ndarray, y: np.ndarray, lo: float, hi: float) -> tuple[np.ndarray, np.ndarray]:
    finite = np.isfinite(x) & np.isfinite(y)
    xf = x[finite]
    yf = y[finite]
    if xf.size < 2 or lo < xf[0] or hi > xf[-1]:
        return np.asarray([], float), np.asarray([], float)
    inside = (xf > lo) & (xf < hi)
    xout = np.concatenate(([lo], xf[inside], [hi]))
    yout = np.concatenate(([np.interp(lo, xf, yf)], yf[inside], [np.interp(hi, xf, yf)]))
    return xout, yout


def _trapezoid_weights(x: np.ndarray) -> np.ndarray:
    if x.size < 2:
        return np.asarray([], float)
    weights = np.zeros(x.size, dtype=float)
    gaps = np.diff(x)
    weights[:-1] += 0.5 * gaps
    weights[1:] += 0.5 * gaps
    return weights


def _validate_settings(settings: ShgSettings, wavelength: np.ndarray) -> None:
    if settings.background_method not in {"local_linear", "local_quadratic", "external", "none"}:
        raise ValueError(f"Unknown SHG background method: {settings.background_method}")
    low, high = float(np.nanmin(wavelength)), float(np.nanmax(wavelength))
    if not low <= settings.gate_min_nm < settings.gate_max_nm <= high:
        raise ValueError(
            f"SHG peak gate {settings.gate_min_nm:g}–{settings.gate_max_nm:g} nm must fit "
            f"inside the measured wavelength range {low:g}–{high:g} nm. "
            "Check the peak center and ± half-range."
        )
    if settings.background_method != "none" and not (
        settings.left_min_nm < settings.left_max_nm <= settings.gate_min_nm
        < settings.gate_max_nm <= settings.right_min_nm < settings.right_max_nm
    ):
        raise ValueError(
            "SHG regions must be ordered: left sideband <= peak gate <= right sideband, without overlap."
        )
    if settings.background_sides not in {"both", "left", "right"}:
        raise ValueError(f"Unknown SHG background sides: {settings.background_sides}")
    if settings.cosmic_threshold_mad <= 0:
        raise ValueError("SHG cosmic-ray threshold must be positive.")
    if settings.cosmic_window_points < 3 or settings.cosmic_window_points % 2 == 0:
        raise ValueError("SHG cosmic-ray detection window must be an odd number of at least 3 points.")
    if not (1 <= settings.cosmic_max_width_points < settings.cosmic_window_points):
        raise ValueError("SHG maximum cosmic-ray width must be at least 1 and smaller than the detection window.")


def _coverage(wave: np.ndarray, low: float, high: float) -> ShgSidebandCoverage:
    return ShgSidebandCoverage((float(wave[0]), float(wave[-1])) if wave.size else (low, high), int(wave.size))


def process_shg_sweep(
    data: ShgSweepData,
    settings: ShgSettings,
    *,
    background: ShgSweepData | None = None,
    center_source: str = "manual",
) -> ShgProcessResult:
    wavelength = np.asarray(data.wavelength_nm, float).ravel()
    spectra = np.asarray(data.spectra, float)
    if spectra.shape != (len(data.source_rows), wavelength.size):
        raise ValueError("SHG spectra shape does not match acquisition rows and wavelength axis.")
    _validate_settings(settings, wavelength)
    if settings.background_method == "external" and background is None:
        raise ValueError("External SHG background mode requires a background CSV.")

    angle = settings.angle_scale * np.asarray(data.measured_angle_deg, float) + settings.angle_offset_deg
    if settings.angle_wrap_deg is not None:
        if settings.angle_wrap_deg <= 0:
            raise ValueError("SHG angle wrap must be positive.")
        angle = np.mod(angle, settings.angle_wrap_deg)

    cleaned_spectra, cosmic_ray_mask = _remove_cosmic_ray_spikes(
        spectra,
        wavelength,
        angle,
        settings,
    )
    cosmic_pixels_removed = np.count_nonzero(cosmic_ray_mask, axis=1).astype(int)

    gate_mask = (wavelength >= settings.gate_min_nm) & (wavelength <= settings.gate_max_nm)
    if np.count_nonzero(gate_mask) < 2:
        raise ValueError(
            f"SHG peak gate {settings.gate_min_nm:g}–{settings.gate_max_nm:g} nm needs at least two "
            f"measured wavelength points. Check the peak center and ± half-range against the "
            f"measured range {wavelength[0]:g}–{wavelength[-1]:g} nm."
        )

    background_reference: np.ndarray | None = None
    usable_min, usable_max = float(wavelength[0]), float(wavelength[-1])
    if background is not None and settings.background_method == "external":
        background_spectra = np.asarray(background.spectra, float)
        background_angles = np.asarray(background.measured_angle_deg, float)
        cleaned_background, _background_cosmic_mask = _remove_cosmic_ray_spikes(
            background_spectra,
            np.asarray(background.wavelength_nm, float),
            background_angles,
            settings,
        )
        reference = np.nanmean(cleaned_background, axis=0)
        finite = np.isfinite(background.wavelength_nm) & np.isfinite(reference)
        if np.count_nonzero(finite) < 2:
            raise ValueError("External SHG background has insufficient finite spectral data.")
        background_wave = np.asarray(background.wavelength_nm, float)[finite]
        if settings.gate_min_nm < background_wave[0] or settings.gate_max_nm > background_wave[-1]:
            raise ValueError(
                f"SHG peak gate {settings.gate_min_nm:g}–{settings.gate_max_nm:g} nm must fit inside "
                f"the external background wavelength range {background_wave[0]:g}–{background_wave[-1]:g} nm. "
                "Choose a background that covers the peak gate or adjust the peak center and ± half-range."
            )
        usable_min = max(usable_min, background_wave[0])
        usable_max = min(usable_max, background_wave[-1])
        background_reference = np.interp(
            wavelength,
            background_wave,
            reference[finite],
            left=np.nan,
            right=np.nan,
        )

    usable = (wavelength >= usable_min) & (wavelength <= usable_max) & ~gate_mask
    left = usable & (wavelength >= settings.left_min_nm) & (wavelength <= settings.left_max_nm)
    right = usable & (wavelength >= settings.right_min_nm) & (wavelength <= settings.right_max_nm)
    one_sided = settings.background_sides != "both"
    if one_sided:
        unused = right if settings.background_sides == "left" else left
        unused[:] = False
    sideband = left | right
    sideband_usage = None
    if settings.background_method != "none":
        left_wave, right_wave = wavelength[left], wavelength[right]
        if one_sided:
            if np.count_nonzero(sideband) < 4:
                raise ValueError(f"The {settings.background_sides} background segment holds only {np.count_nonzero(sideband)} "
                                 "wavelength points. At least four are needed.")
        elif not _has_sideband_points(sideband, left):
            range_label = "measurement/background overlap" if background_reference is not None else "measured wavelength range"
            raise ValueError(
                f"SHG background fit needs at least four wavelength points across both sidebands, "
                f"with points on each side. Within the {range_label} "
                f"{usable_min:g}–{usable_max:g} nm, the left sideband "
                f"{settings.left_min_nm:g}–{settings.left_max_nm:g} nm has {left_wave.size} points and the right "
                f"sideband {settings.right_min_nm:g}–{settings.right_max_nm:g} nm has {right_wave.size}. "
                "Adjust the sideband gap or width, or use a measurement with a wider wavelength range."
            )
        sideband_usage = ShgSidebandUsage(
            left=_coverage(left_wave, settings.left_min_nm, settings.left_max_nm),
            right=_coverage(right_wave, settings.right_min_nm, settings.right_max_nm),
            clipped=settings.left_min_nm < usable_min or settings.right_max_nm > usable_max,
        )

    count = spectra.shape[0]
    baseline = np.full_like(spectra, np.nan, dtype=float)
    corrected = np.full_like(spectra, np.nan, dtype=float)
    area = np.full(count, np.nan, dtype=float)
    uncertainty = np.full(count, np.nan, dtype=float)
    height = np.full(count, np.nan, dtype=float)
    peak_wavelength = np.full(count, np.nan, dtype=float)
    slope = np.full(count, np.nan, dtype=float)
    baseline_center = np.full(count, np.nan, dtype=float)
    rms = np.full(count, np.nan, dtype=float)
    gate_points = np.zeros(count, dtype=int)
    included = np.zeros(count, dtype=bool)
    quality: list[str] = []
    x_centered = wavelength - settings.peak_center_nm
    design = None
    if settings.background_method != "none":
        # One side alone cannot tell a slope across the peak.
        columns = [np.ones(wavelength.size)] if one_sided else [np.ones(wavelength.size), x_centered]
        if settings.background_method == "local_quadratic" and not one_sided:
            columns.append(x_centered**2)
        if background_reference is not None:
            columns.insert(0, background_reference)
        design = np.column_stack(columns)
    side_indices = np.flatnonzero(sideband)

    for row_index in range(count):
        row = cleaned_spectra[row_index]
        flags: list[str] = []
        numerical_failure = False
        if not np.isfinite(angle[row_index]):
            flags.append("INVALID_ANGLE")
            numerical_failure = True
        if not bool(data.move_ok[row_index]):
            flags.append("MOVE_FAILED")
        if not bool(data.acquisition_ok[row_index]):
            flags.append("ACQUISITION_FAILED")
        if cosmic_pixels_removed[row_index] > 0:
            flags.append("COSMIC_RAY_REMOVED")
        if cosmic_pixels_removed[row_index] > max(5, int(np.ceil(0.01 * wavelength.size))):
            flags.append("COSMIC_RAY_HEAVY")
        try:
            if design is None:
                row_baseline = np.zeros(wavelength.size, dtype=float)
                keep = sideband & np.isfinite(row)
            else:
                try:
                    coefficients, keep_local = _robust_fit(
                        design[sideband], row[sideband], settings.sigma_clip, None if one_sided else left[sideband]
                    )
                except ValueError:
                    flags.append("INSUFFICIENT_SIDEBAND_POINTS")
                    raise
                row_baseline = design @ coefficients
                keep = np.zeros(wavelength.size, dtype=bool)
                keep[side_indices[keep_local]] = True
            baseline[row_index] = row_baseline
            corrected[row_index] = row - row_baseline
            residual = corrected[row_index, keep]
            if _has_sideband_points(keep, None if one_sided else left):
                rms[row_index] = float(np.sqrt(np.nanmean(residual**2)))
            local_coefficients = np.polyfit(
                x_centered[gate_mask], row_baseline[gate_mask], deg=1
            )
            slope[row_index] = float(local_coefficients[0])
            baseline_center[row_index] = float(local_coefficients[1])
            # The reported SHG area is always calculated from the corrected
            # spectrum, never from the measured spectrum or fitted baseline.
            x_gate, y_gate = _integration_window(
                wavelength,
                corrected[row_index],
                settings.gate_min_nm,
                settings.gate_max_nm,
            )
            gate_points[row_index] = int(x_gate.size)
            if x_gate.size < 2:
                raise ValueError("insufficient finite peak-gate data")
            area[row_index] = float(np.trapezoid(y_gate, x_gate))
            weights = _trapezoid_weights(x_gate)
            uncertainty[row_index] = float(rms[row_index] * np.sqrt(np.sum(weights**2)))
            maximum = int(np.nanargmax(y_gate))
            height[row_index] = float(y_gate[maximum])
            peak_wavelength[row_index] = float(x_gate[maximum])
            if area[row_index] < 0:
                flags.append("NEGATIVE_AREA")
            gate_width = settings.gate_max_nm - settings.gate_min_nm
            if abs(peak_wavelength[row_index] - settings.peak_center_nm) > 0.4 * gate_width:
                flags.append("PEAK_OFF_CENTER")
        except Exception:
            flags.append("PROCESSING_FAILED")
            numerical_failure = True

        acquisition_failure = (not bool(data.move_ok[row_index])) or (not bool(data.acquisition_ok[row_index]))
        included[row_index] = not numerical_failure and (settings.include_failed_rows or not acquisition_failure)
        quality.append("OK" if not flags else ";".join(dict.fromkeys(flags)))

    return ShgProcessResult(
        data=data,
        settings=settings,
        measured_angle_deg=angle,
        cleaned_spectra=cleaned_spectra,
        cosmic_ray_mask=cosmic_ray_mask,
        cosmic_pixels_removed=cosmic_pixels_removed,
        baseline=baseline,
        corrected=corrected,
        integrated_area=area,
        area_uncertainty=uncertainty,
        peak_height=height,
        peak_wavelength_nm=peak_wavelength,
        baseline_slope=slope,
        baseline_at_center=baseline_center,
        baseline_rms=rms,
        gate_points=gate_points,
        included=included,
        quality_flags=tuple(quality),
        background_file=(
            background.source_file
            if background is not None and settings.background_method == "external"
            else None
        ),
        sideband_usage=sideband_usage,
        center_source=center_source,
    )
