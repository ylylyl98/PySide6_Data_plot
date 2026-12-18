from __future__ import annotations
from core.load_cancellation import check_load_cancelled

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
import csv
from itertools import chain
import re
from pathlib import Path
from typing import Dict, List, Sequence

import numpy as np
import pandas as pd

from core.file_ops import _nat_key, archive_selected, list_root_csvs
from core.pl_sources import list_pl_source_files, classify_pl_source, discover_pl_processing_status
from core.mcd_catalog import list_mcd_csv_files
from core.drr_sources import (
    DrrMeasurementAssignment,
    inspect_csv_spectral_grid,
    resolve_source_path,
)
from core.loader import (
    DataCube,
    XLSX_Y_LABEL_OPTIONS,
    build_external_baseline,
    is_xlsx_map_file,
    load_drr_avg,
    load_drr_resolved_avg,
    load_dat,
    load_pl,
    load_xlsx_map,
    resolve_xlsx_y_label,
)
from core.spectral_header import parse_spectral_column_name
from core.processing import (
    PowerSeriesFile,
    PowerSweepPoint,
    group_power_series_files,
    power_group_title,
)
from core.shg import ShgSweepData, inspect_shg_csv, load_shg_sweep_csv
from core.source_identity import match_source_identity


DEFAULT_ARCHIVE = "Initial data after processing"
DEFAULT_PROCESSED = "Processed Data"


@dataclass(frozen=True)
class CompareSelection:
    kk: str | None = None
    kkp: str | None = None
    kpk: str | None = None
    kpkp: str | None = None
    visible_order: tuple[str, ...] = ()

    def as_pairs(self) -> Dict[str, str]:
        raw: Dict[str, str] = {}
        if self.kk:
            raw["KK"] = self.kk
        if self.kkp:
            raw["KKp"] = self.kkp
        if self.kpk:
            raw["KpK"] = self.kpk
        if self.kpkp:
            raw["KpKp"] = self.kpkp
        order = self.visible_order if self.visible_order else ("KK", "KKp", "KpK", "KpKp")
        pairs: Dict[str, str] = {}
        for key in order:
            if key in raw:
                pairs[key] = raw[key]
        return pairs

    @classmethod
    def from_mapping(
        cls,
        mapping: Dict[str, str],
        *,
        visible_order: Sequence[str] | None = None,
    ) -> "CompareSelection":
        return cls(
            kk=mapping.get("KK"),
            kkp=mapping.get("KKp"),
            kpk=mapping.get("KpK"),
            kpkp=mapping.get("KpKp"),
            visible_order=tuple(visible_order or ()),
        )


@dataclass(frozen=True)
class PowerSeriesResult:
    cube: DataCube
    group_key: str
    records: tuple[PowerSeriesFile | PowerSweepPoint, ...]
    groups: Dict[str, tuple[PowerSeriesFile | PowerSweepPoint, ...]]
    sources: Dict[str, "PowerSeriesSource"] | None = None


@dataclass(frozen=True)
class PowerSeriesSource:
    key: str
    title: str
    source_format: str
    file_name: str | None = None
    records: tuple[PowerSeriesFile, ...] = ()
    # Catalog-only values used for instant pairing feedback.  Spectra remain
    # loaded by the background validation/load worker.
    power_values: tuple[float, ...] = ()


POWER_SWEEP_KEY_PREFIX = "csv::"


def power_sweep_source_key(file_name: str) -> str:
    return f"{POWER_SWEEP_KEY_PREFIX}{Path(file_name).as_posix()}"


def is_power_sweep_source_key(key: str) -> bool:
    return str(key).startswith(POWER_SWEEP_KEY_PREFIX)


def power_sweep_file_from_key(key: str) -> str:
    if not is_power_sweep_source_key(key):
        raise ValueError(f"Not a power-sweep CSV source key: {key}")
    return Path(str(key)[len(POWER_SWEEP_KEY_PREFIX):]).as_posix()


def list_csv_files(folder: str) -> List[str]:
    return list_root_csvs(folder)


def list_map_input_files(folder: str) -> List[str]:
    """Return root-level CSV, XLSX, and exported DAT filenames, naturally sorted."""
    p = Path(folder)
    if not p.exists() or not p.is_dir():
        return []
    try:
        names = ({f.name for f in p.glob("*.csv")} |
                 {f.name for f in p.glob("*.xlsx")} |
                 {f.name for f in p.glob("*.dat")})
    except OSError:
        return []
    return sorted(names, key=_nat_key)


def list_shg_csv_files(folder: str, files: Sequence[str]) -> List[str]:
    return [file_name for file_name in files if inspect_shg_csv(folder, file_name)]


def load_shg_sweep(folder: str, file_name: str) -> ShgSweepData:
    return load_shg_sweep_csv(folder, file_name)


def move_selected_to_archive(folder: str, file_names: Sequence[str], archive_name: str = DEFAULT_ARCHIVE) -> int:
    return archive_selected(folder, list(file_names), archive_name)


def load_pl_cube(folder: str, file_name: str, *, log_scale: bool = False, y_axis: str = "auto") -> DataCube:
    if Path(file_name).suffix.lower() == ".dat":
        return load_dat(resolve_source_path(folder, file_name))
    return load_pl(folder, file_name, log_scale=log_scale, y_axis=y_axis)


def load_drr_map_cube(folder: str, file_name: str, *, y_axis: str = "auto") -> DataCube:
    """Display a precomputed dR/R XLSX map directly, without ratio processing."""
    return load_pl(folder, file_name, log_scale=False, y_axis=y_axis)


def load_drr_self_cube(
    folder: str,
    files: Sequence[str],
    *,
    use_first_frame: bool,
    y_axis: str = "auto",
    derivative: int | None = None,
) -> DataCube:
    bg_mode = "self_first" if use_first_frame else "self_last"
    return load_drr_avg(
        folder,
        files,
        bg_mode=bg_mode,
        y_axis=y_axis,
        derivative=derivative,
    )


def _validate_drr_external_spectral_grids(
    folder: str,
    measurement_files: Sequence[str],
    baseline_files: Sequence[str],
) -> None:
    """Reject external DRR interpolation at the public loading boundary.

    The DRR picker uses the same cached header values.  The loader repeats the
    cheap header-only check so saved/manual recipes cannot bypass eligibility.
    Filename centers are intentionally not consulted: the original ordered
    wavelength array is the authoritative acquisition identity.
    """
    all_files = [str(item) for item in (*measurement_files, *baseline_files)]
    if not all_files:
        raise ValueError("External DRR selection is empty.")
    try:
        reference = inspect_csv_spectral_grid(resolve_source_path(folder, all_files[0]))
        for name in all_files[1:]:
            check_load_cancelled()
            current = inspect_csv_spectral_grid(resolve_source_path(folder, name))
            first = np.asarray(reference, dtype=float)
            second = np.asarray(current, dtype=float)
            if (
                first.shape != second.shape
                or not np.allclose(first, second, rtol=1e-9, atol=1e-10)
            ):
                raise ValueError(
                    "External DRR files must use one exact spectral grid "
                    "(same point count, order, and wavelength values)."
                )
    except ValueError:
        raise
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("External DRR files must have a complete spectral grid.") from exc


def load_drr_external_cube(
    folder: str,
    files: Sequence[str],
    baseline_files: Sequence[str],
    *,
    baseline_which: str,
    y_axis: str = "auto",
    derivative: int | None = None,
) -> DataCube:
    from core.drr_bn_store import validate_bn_background_usage
    validate_bn_background_usage(folder, files, baseline_files, y_axis=y_axis)
    _validate_drr_external_spectral_grids(folder, files, baseline_files)
    from core.loader import has_composite_background
    if has_composite_background(folder, baseline_files):
        assignments = tuple(DrrMeasurementAssignment(str(name), "External", tuple(baseline_files), baseline_which)
                            for name in files)
        return load_drr_resolved_avg(folder, files, assignments=assignments, y_axis=y_axis, derivative=derivative)
    baseline = build_external_baseline(folder, baseline_files, which=baseline_which)
    return load_drr_avg(
        folder,
        files,
        bg_mode="external",
        y_axis=y_axis,
        external_vector=np.asarray(baseline["I0"], float),
        external_energy=np.asarray(baseline["energy"], float),
        derivative=derivative,
    )


def load_drr_resolved_cube(
    folder: str,
    files: Sequence[str],
    assignments: Sequence[DrrMeasurementAssignment],
    *,
    y_axis: str = "auto",
    derivative: int | None = None,
) -> DataCube:
    """Load DRR using validated per-measurement background assignments."""
    selected = tuple(str(item) for item in files)
    from core.drr_bn_store import validate_bn_assignment_usage
    validate_bn_assignment_usage(folder, selected, assignments, y_axis=y_axis)
    by_measurement = {item.measurement_file: item for item in assignments}
    if (
        len(assignments) != len(selected)
        or len(by_measurement) != len(selected)
        or set(by_measurement) != set(selected)
    ):
        raise ValueError("DRR assignments must contain exactly one entry per measurement file.")
    if any(item.regions for item in assignments):
        _validate_drr_external_spectral_grids(folder, selected, tuple(dict.fromkeys(
            source for item in assignments for source in item.baseline_source_files)))
    else:
        for measurement in selected:
            assignment = by_measurement[measurement]
            if assignment.baseline_mode == "External":
                _validate_drr_external_spectral_grids(
                    folder, [measurement], assignment.baseline_source_files
                )
    return load_drr_resolved_avg(
        folder,
        files,
        assignments=assignments,
        y_axis=y_axis,
        derivative=derivative,
    )


def load_compare_cubes(
    folder: str,
    selection: CompareSelection,
    *,
    log_scale: bool = False,
    y_axis: str = "auto",
) -> Dict[str, DataCube]:
    from core.processing_run import resolve_shared_y_axis_request

    pairs = selection.as_pairs()
    effective_y_axis = resolve_shared_y_axis_request(list(pairs.values()), y_axis)
    return {
        name: load_pl(folder, fn, log_scale=log_scale, y_axis=effective_y_axis)
        for name, fn in pairs.items()
    }


def get_power_series_groups(files: Sequence[str]) -> Dict[str, tuple[PowerSeriesFile, ...]]:
    return {key: tuple(records) for key, records in group_power_series_files(files).items()}


@lru_cache(maxsize=1 << 16)
def _power_column_key(text: str) -> str:
    # Match processing_run._norm_column_text without initializing SciPy and
    # pyplot for a header scan. Keep the original candidate and column order.
    text = re.sub(r"\(.*?\)", "", text.strip().lower())
    return text.translate(_POWER_COLUMN_TRANSLATION)


_POWER_COLUMN_TRANSLATION = str.maketrans("", "", " _/\\-")


def _find_table_column(columns: Sequence[str], candidates: Sequence[str]) -> str | None:
    first = {}
    for column in columns:
        first.setdefault(_power_column_key(column), column)
    for candidate in candidates:
        key = _power_column_key(candidate)
        if key in first:
            return first[key]
    return None


def _power_table_columns(columns: Sequence[str]) -> tuple[str | None, str | None, list[str]]:
    power_col, stage_col, spectrum_cols = _classified_table_columns(tuple(str(column) for column in columns))
    return power_col, stage_col, list(spectrum_cols)


@lru_cache(maxsize=256)
def _classified_table_columns(columns: tuple[str, ...]) -> tuple[str | None, str | None, tuple[str, ...]]:
    # A folder holds many files with one detector header; classify it once.
    cols = list(columns)
    power_col = _find_table_column(
        cols,
        ["power_uw", "power (uw)", "poweruw", "laser_power_uw", "laserpoweruw", "power"],
    )
    stage_col = _find_table_column(cols, ["stage_pos", "stage position", "stagepos", "stage"])
    spectrum_cols = [
        column for column in cols if parse_spectral_column_name(column.strip()) is not None
    ]
    return power_col, stage_col, tuple(spectrum_cols)


def inspect_power_sweep_csv(folder: str, file_name: str) -> bool:
    """Return True when a CSV header describes a single-file power sweep."""
    path = Path(folder) / file_name
    if not path.is_file():
        return False
    try:
        stat = path.stat()
        power_col = _power_table_header(str(path.absolute()), stat.st_mtime_ns, stat.st_size).power_column
        # Keep malformed candidates visible in the UI so selecting one produces
        # the loader's actionable missing-spectrum error.
        return power_col is not None
    except Exception:
        return False


@dataclass(frozen=True)
class _PowerTableHeader:
    separator: str
    power_column: str | None
    spectra_count: int
    has_provenance: bool


@lru_cache(maxsize=2048)
def _power_table_header(path: str, modified: int, size: int) -> _PowerTableHeader:
    # A header-only pandas frame still constructs thousands of empty Series
    # for wide spectrometer CSVs. Read one CSV record instead.
    sep = ','
    try:
        with open(path, encoding='utf-8-sig', newline='') as stream:
            first = next((line for line in stream if line.strip()), '')
            commas, tabs, semicolons = first.count(','), first.count('\t'), first.count(';')
            if tabs > max(commas, semicolons):
                sep = '\t'
            elif semicolons > max(commas, tabs):
                sep = ';'
            columns = next(csv.reader(chain((first,), stream), delimiter=sep, strict=True), [])
    except csv.Error:
        columns = []
    # Preserve pandas' handling of uncommon headers, including duplicate names.
    if not columns or not all(columns) or len(set(columns)) != len(columns) or any('\0' in value for value in columns):
        columns = pd.read_csv(path, sep=sep, nrows=0).columns
    power_col, _, spectra = _power_table_columns(columns)
    return _PowerTableHeader(sep, power_col, len(spectra), 'source_provenance' in columns)


def _read_power_column(path: Path) -> pd.Series:
    stat = path.stat()
    name = str(path.absolute())
    header = _power_table_header(name, stat.st_mtime_ns, stat.st_size)
    power_col = header.power_column
    if power_col is None:
        raise ValueError('missing power column')
    return pd.read_csv(path, sep=header.separator, usecols=[power_col])[power_col]


def get_power_series_sources(folder: str, files: Sequence[str], *,
                             cached_tables: Dict[str, PowerSeriesSource] | None = None,
                             table_power_values: Dict[str, tuple[float, ...]] | None = None) -> Dict[str, PowerSeriesSource]:
    """Discover table-backed power sweeps first, followed by legacy filename groups."""
    sources: Dict[str, PowerSeriesSource] = {}
    table_files: set[str] = set()
    for file_name in files:
        check_load_cancelled()
        # The catalog worker supplies only records with a matching source
        # signature. Keep legacy grouping live; only table inspection is reused.
        cached = (cached_tables or {}).get(str(file_name))
        if cached is not None:
            table_files.add(str(file_name))
            sources[cached.key] = cached
            continue
        if inspect_power_sweep_csv(folder, file_name):
            table_files.add(str(file_name))
            key = power_sweep_source_key(file_name)
            power_values: tuple[float, ...] = ()
            if table_power_values is not None:
                table_power_values[key] = ()
            try:
                measured = _read_power_column(Path(folder) / file_name)
                power_values = tuple(float(v) for v in pd.to_numeric(measured, errors="coerce") if np.isfinite(v))
                if table_power_values is not None:
                    # Group summaries historically use a strict column conversion.
                    table_power_values[key] = tuple(float(v) for v in measured.to_numpy(float) if np.isfinite(v))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            sources[key] = PowerSeriesSource(
                key=key,
                title=power_group_title(key),
                source_format="table",
                file_name=str(file_name),
                power_values=power_values,
            )
    legacy_files = [file_name for file_name in files if str(file_name) not in table_files]
    for key, records in get_power_series_groups(legacy_files).items():
        sources[key] = PowerSeriesSource(
            key=key,
            title=power_group_title(key),
            source_format="legacy",
            records=tuple(records),
        )
    return sources


def refresh_power_series_sources(
    folder: str,
    files: Sequence[str],
    catalog: Sequence[PowerSeriesSource] = (),
    signatures: Sequence[tuple[str, int | None, int | None]] = (),
) -> Dict[str, PowerSeriesSource]:
    """Validate a UI catalog in the load worker and refresh changed tables.

    Signatures use the folder-catalog ordering (name, size, mtime_ns). The
    returned snapshot can be shared by every role in this load request.
    """
    previous = {name: (size, modified) for name, size, modified in signatures}
    unchanged = set()
    for name in files:
        try:
            stat = (Path(folder) / name).stat()
        except OSError:
            continue
        if previous.get(str(name)) == (stat.st_size, stat.st_mtime_ns):
            unchanged.add(str(name))
    cached_tables = {
        source.file_name: source for source in catalog
        if source.source_format == "table" and source.file_name in unchanged
    }
    return get_power_series_sources(folder, files, cached_tables=cached_tables)


def _power_sweep_signature(folder: str, file_name: str) -> tuple[int, int]:
    path = Path(folder) / file_name
    if not path.is_file():
        raise FileNotFoundError(f"Power CSV not found: {path}")
    stat = path.stat()
    return int(stat.st_mtime_ns), int(stat.st_size)


@lru_cache(maxsize=128)
def _load_power_sweep_csv_cached(
    folder: str,
    file_name: str,
    signature: tuple[int, int],
) -> tuple[DataCube, tuple[PowerSweepPoint, ...]]:
    path = Path(folder) / file_name
    sep = _power_table_header(str(path.absolute()), *signature).separator
    frame = pd.read_csv(path, sep=sep)
    frame.columns = [str(column).strip() for column in frame.columns]
    power_col, stage_col, spectrum_cols = _power_table_columns(frame.columns)
    if power_col is None:
        raise ValueError(
            f"Power sweep CSV {file_name!r} is missing a Power_uW column."
        )
    if len(spectrum_cols) < 2:
        raise ValueError(
            f"Power sweep CSV {file_name!r} needs at least two numeric wavelength/energy columns."
        )

    # Pandas may suffix duplicate headers (for example 752.58 and 752.58.1).
    # Keep the duplicate column containing the most finite measurements.
    spectral_groups: dict[float, list[str]] = {}
    for column in spectrum_cols:
        value = parse_spectral_column_name(column)
        if value is not None:
            spectral_groups.setdefault(round(float(value), 9), []).append(column)
    chosen_columns: list[str] = []
    spectral_values: list[float] = []
    for value, candidates in spectral_groups.items():
        chosen = max(
            candidates,
            key=lambda column: int(
                np.isfinite(pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)).sum()
            ),
        )
        chosen_columns.append(chosen)
        spectral_values.append(float(value))

    spectrum_axis = np.asarray(spectral_values, dtype=float)
    z = frame[chosen_columns].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    finite_columns = np.any(np.isfinite(z), axis=0)
    spectrum_axis = spectrum_axis[finite_columns]
    z = z[:, finite_columns]
    if spectrum_axis.size < 2:
        raise ValueError(
            f"Power sweep CSV {file_name!r} has fewer than two spectral columns containing numeric data."
        )

    power = pd.to_numeric(frame[power_col], errors="coerce").to_numpy(dtype=float)
    invalid_power = np.flatnonzero(~np.isfinite(power))
    if invalid_power.size:
        rows = ", ".join(str(int(index) + 2) for index in invalid_power[:8])
        suffix = "..." if invalid_power.size > 8 else ""
        raise ValueError(f"Power sweep CSV {file_name!r} has invalid Power_uW values on row(s) {rows}{suffix}.")
    invalid_spectra = np.flatnonzero(~np.any(np.isfinite(z), axis=1))
    if invalid_spectra.size:
        rows = ", ".join(str(int(index) + 2) for index in invalid_spectra[:8])
        suffix = "..." if invalid_spectra.size > 8 else ""
        raise ValueError(f"Power sweep CSV {file_name!r} has no numeric spectrum on row(s) {rows}{suffix}.")
    unique_power, counts = np.unique(power, return_counts=True)
    duplicates = unique_power[counts > 1]
    if duplicates.size:
        values = ", ".join(f"{value:.6g}" for value in duplicates[:8])
        suffix = "..." if duplicates.size > 8 else ""
        raise ValueError(
            f"Power sweep CSV {file_name!r} contains duplicate Power_uW values ({values}{suffix}); "
            "use unique power values so spectra are not silently averaged."
        )

    stage_values = (
        pd.to_numeric(frame[stage_col], errors="coerce").to_numpy(dtype=float)
        if stage_col is not None
        else np.full(power.shape, np.nan, dtype=float)
    )
    energy = 1240.0 / spectrum_axis if float(np.nanmedian(spectrum_axis)) > 20.0 else spectrum_axis.copy()
    energy_order = np.argsort(energy)
    energy = energy[energy_order]
    z = z[:, energy_order]
    power_order = np.argsort(power, kind="stable")
    power = power[power_order]
    z = z[power_order, :]
    stage_values = stage_values[power_order]

    records = tuple(
        PowerSweepPoint(
            file_name=str(file_name),
            power_uW=float(power[index]),
            stage=(float(stage_values[index]) if np.isfinite(stage_values[index]) else None),
            row_index=int(power_order[index]) + 2,
            stage_column=stage_col,
            source_provenance=(str(frame.iloc[int(power_order[index])]["source_provenance"])
                               if "source_provenance" in frame.columns else ""),
        )
        for index in range(power.size)
    )
    cube = DataCube(
        energy=np.asarray(energy, dtype=float),
        gate=np.asarray(power, dtype=float),
        Z=np.asarray(z, dtype=float),
        gate_label="Power (uW)",
        title=power_group_title(power_sweep_source_key(file_name)),
        cbar_label="PL (a.u.)",
    )
    return cube, records


def load_power_sweep_csv(folder: str, file_name: str) -> tuple[DataCube, tuple[PowerSweepPoint, ...]]:
    signature = _power_sweep_signature(folder, file_name)
    cube, records = _load_power_sweep_csv_cached(folder, str(Path(file_name)), signature)
    copied_cube = DataCube(
        energy=np.asarray(cube.energy, dtype=float).copy(),
        gate=np.asarray(cube.gate, dtype=float).copy(),
        Z=np.asarray(cube.Z, dtype=float).copy(),
        gate_label=cube.gate_label,
        title=cube.title,
        cbar_label=cube.cbar_label,
    )
    # Provenance written while a measurement subfolder was selected is relative
    # to that measurement folder. Rebase it when loading from its parent root.
    from dataclasses import replace
    parts = Path(file_name).parts
    processed = next((i for i, part in enumerate(parts) if part.casefold() == 'processed data'), None)
    origin = Path(*parts[:processed]) if processed is not None else Path(file_name).parent
    def rebase(value):
        if not value or origin == Path('.'):
            return value
        try:
            obj = json.loads(value)
            for source in obj.get('sources', []):
                if isinstance(source, dict):
                    if source.get('file') and not Path(source['file']).is_absolute():
                        source['file'] = (origin / source['file']).as_posix()
                    source['prior_provenance'] = rebase(source.get('prior_provenance', ''))
            return json.dumps(obj)
        except (ValueError, TypeError, AttributeError):
            return value
    return copied_cube, tuple(replace(r, source_provenance=rebase(r.source_provenance)) for r in records)


def _spectrum_from_cube(cube: DataCube) -> np.ndarray:
    z = np.asarray(cube.Z, float)
    if z.ndim != 2:
        raise ValueError(f"Power-dependent input must be a 2D PL matrix, got shape {z.shape}.")
    if z.shape[1] != np.asarray(cube.energy).size and z.shape[0] == np.asarray(cube.energy).size:
        z = z.T
    if z.shape[1] != np.asarray(cube.energy).size:
        raise ValueError(f"Power-dependent input Z shape {z.shape} does not match energy axis.")
    if z.shape[0] == 1:
        return z[0, :].astype(float, copy=True)
    return np.nanmean(z, axis=0).astype(float, copy=True)


def load_power_series_cube(
    folder: str,
    files: Sequence[str],
    *,
    group_key: str | None = None,
    y_axis: str = "auto",
    sources: Dict[str, PowerSeriesSource] | None = None,
) -> PowerSeriesResult:
    # Internal multi-role callers supply one freshly validated catalog.
    sources = get_power_series_sources(folder, files) if sources is None else dict(sources)
    if not sources:
        raise ValueError(
            "No power-dependent data found. Use a CSV with a Power_uW column or filenames containing power such as 37.96uW."
        )

    selected_key = group_key if group_key in sources else ""
    if not selected_key:
        table_keys = [key for key, source in sources.items() if source.source_format == "table"]
        if table_keys:
            selected_key = sorted(table_keys)[0]
        else:
            selected_key = sorted(
                sources,
                key=lambda key: (-len(sources[key].records), key),
            )[0]
    selected_source = sources[selected_key]
    if selected_source.source_format == "table":
        assert selected_source.file_name is not None
        cube, records = load_power_sweep_csv(folder, selected_source.file_name)
        groups: Dict[str, tuple[PowerSeriesFile | PowerSweepPoint, ...]] = {
            key: tuple(source.records) for key, source in sources.items()
        }
        groups[selected_key] = records
        return PowerSeriesResult(
            cube=cube,
            group_key=selected_key,
            records=records,
            groups=groups,
            sources=sources,
        )

    groups = {key: tuple(source.records) for key, source in sources.items()}
    records = groups[selected_key]
    if not records:
        raise ValueError("Selected power-dependent group is empty.")

    from core.processing_run import resolve_shared_y_axis_request

    effective_y_axis = resolve_shared_y_axis_request(
        [record.file_name for record in records],
        y_axis,
    )

    ref_energy: np.ndarray | None = None
    spectra: list[np.ndarray] = []
    powers: list[float] = []
    for record in records:
        cube = load_pl(folder, record.file_name, log_scale=False, y_axis=effective_y_axis)
        energy = np.asarray(cube.energy, float).ravel()
        spectrum = _spectrum_from_cube(cube)
        if ref_energy is None:
            ref_energy = energy.copy()
        elif energy.shape != ref_energy.shape or not np.allclose(energy, ref_energy, rtol=1e-7, atol=1e-10):
            finite = np.isfinite(energy) & np.isfinite(spectrum)
            if np.count_nonzero(finite) < 2:
                raise ValueError(f"Cannot interpolate spectrum from {record.file_name}: insufficient finite points.")
            spectrum = np.interp(ref_energy, energy[finite], spectrum[finite], left=np.nan, right=np.nan)
        spectra.append(np.asarray(spectrum, float))
        powers.append(float(record.power_uW))

    if ref_energy is None:
        raise ValueError("No spectra loaded for selected power group.")

    z = np.vstack(spectra)
    cube = DataCube(
        energy=ref_energy,
        gate=np.asarray(powers, float),
        Z=z,
        gate_label="Power (uW)",
        title=power_group_title(selected_key),
        cbar_label="PL (a.u.)",
    )
    return PowerSeriesResult(
        cube=cube,
        group_key=selected_key,
        records=records,
        groups=groups,
        sources=sources,
    )


