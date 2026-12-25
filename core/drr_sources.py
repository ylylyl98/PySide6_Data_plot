from __future__ import annotations

from array import array
from contextlib import contextmanager
from dataclasses import dataclass, field, fields, replace
from contextvars import ContextVar
from collections import OrderedDict
from threading import RLock
from functools import lru_cache, wraps
from itertools import chain, islice
from datetime import datetime
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import sys
import tempfile
from typing import Iterable, Sequence

import numpy as np

from core.drr_inventory import SUPPORTED_DRR_SUFFIXES, drr_source_paths, is_background_name, measurement_group_key
from core.load_cancellation import check_load_cancelled, check_load_checkpoint
from core.source_catalog_cache import _exact_grid_key
from core.resolved_paths import resolve_path
from core.spectral_header import parse_spectral_column_name
from core.drr_background_regions import DrrBackgroundRegion, normalize_regions


_WAVELENGTH_CENTER_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?P<value>\d+(?:[pP.]\d+)?)\s*(?:nmc|nm[_\-\s]?center)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_CENTER_WAVELENGTH_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:center|cent)[_\-\s]?(?P<value>\d+(?:[pP.]\d+)?)\s*nm(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_NORMALIZE_ASCII_DIGITS = str.maketrans("0123456789", "0000000000")


@dataclass(frozen=True)
class DrrSource:
    source: str
    filename: str
    group_key: str
    session_date: str
    modified_time: float
    is_background: bool
    processed: bool = False
    classification: str = "measurement"
    classification_reason: str = ""
    gate_varies: bool | None = None
    frame_count: int | None = None
    size_bytes: int = 0
    wavelength_center_nm: float | None = None
    wavelength_center_source: str = ""
    metadata_role: str = ""
    linked_backgrounds: tuple[str, ...] = ()
    saved_baseline_modes: tuple[str, ...] = ()
    gate_grid: tuple[tuple[float, ...], ...] = ()
    spectral_grid: tuple[float, ...] = ()
    gate_direction: str = ""
    gate_ranges: tuple[tuple[float, float], ...] = ()
    gate_labels: tuple[str, ...] = ()
    grid_complete: bool = False


@dataclass(frozen=True)
class DrrSourceGroup:
    key: str
    title: str
    session_date: str
    files: tuple[DrrSource, ...]
    modified_time: float
    is_background: bool
    processed: bool
    classification: str = "measurement"
    wavelength_centers_nm: tuple[float, ...] = ()
    processed_count: int = 0
    frame_count_range: tuple[int, int] | None = None
    linked_backgrounds: tuple[str, ...] = ()
    saved_baseline_modes: tuple[str, ...] = ()
    gate_direction: str = ""
    gate_ranges: tuple[tuple[float, float], ...] = ()
    gate_labels: tuple[str, ...] = ()
    grid_complete: bool = False


_JSON_SCALARS = frozenset({str, bool, int, float, type(None)})
_JSON_NUMBERS = frozenset({int, float})
_FLOAT_ONLY = frozenset({float})


# Parsed inspection caches, keyed by file and valid for one on-disk signature.
# A picker refresh otherwise decodes and validates every entry again.
_PARSED_SOURCE_CACHES: OrderedDict = OrderedDict()
_PARSED_SOURCE_CACHES_LOCK = RLock()


def _source_cache_signature(path: Path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _remember_parsed_source_cache(path: Path, signature, entries: dict) -> None:
    if signature is None:
        return
    with _PARSED_SOURCE_CACHES_LOCK:
        _PARSED_SOURCE_CACHES[str(path)] = (signature, dict(entries))
        _PARSED_SOURCE_CACHES.move_to_end(str(path))
        while len(_PARSED_SOURCE_CACHES) > 4:
            _PARSED_SOURCE_CACHES.popitem(last=False)


class DrrSourceCache:
    """Incremental cache for the per-file work used by catalog discovery.

    File classification still runs on every discovery because the relative
    size/frame thresholds can change when files are added or removed.  The
    expensive file reads (gate profile and spectral-axis inspection) are
    reused while a file's size and modification timestamp are unchanged.
    """

    SCHEMA_VERSION = 2

    @staticmethod
    def default_path() -> Path:
        """Return the per-user cache path used by the application."""
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME")
        root = Path(base) if base else Path.home() / ".cache"
        return root / "PySide6_Data_Plot" / "drr-inspection-cache.json"

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        load_on_init: bool = True,
    ) -> None:
        self.path = Path(path) if path is not None else self.default_path()
        self._entries: dict[str, tuple[int, int, dict[str, object]]] = {}
        self._dirty = False
        if load_on_init:
            self.load()

    @staticmethod
    def _restore_metadata(value: object) -> object:
        if isinstance(value, list):
            # Rows of plain numbers or labels need no per-item recursion.
            if _JSON_SCALARS.issuperset(map(type, value)):
                return tuple(value)
            return tuple(DrrSourceCache._restore_metadata(item) for item in value)
        if isinstance(value, dict):
            return {
                str(key): DrrSourceCache._restore_metadata(item)
                for key, item in value.items()
            }
        return value

    @staticmethod
    def _valid_metadata(metadata: object) -> bool:
        required = {
            "gate_varies", "frame_count", "gate_grid", "spectral_grid",
            "gate_direction", "gate_ranges", "gate_labels", "grid_complete",
            "wavelength_center_nm", "wavelength_center_source",
        }
        if not isinstance(metadata, dict) or not required.issubset(metadata):
            return False
        number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool)
        sequence = lambda value: isinstance(value, (list, tuple))
        # Exact int/float rows are the usual case; other rows take the full check.
        numeric = lambda row: _JSON_NUMBERS.issuperset(map(type, row)) or not any(not number(value) for value in row)
        if metadata["gate_varies"] is not None and not isinstance(metadata["gate_varies"], bool):
            return False
        if metadata["frame_count"] is not None and (
            not isinstance(metadata["frame_count"], int)
            or isinstance(metadata["frame_count"], bool)
        ):
            return False
        if not sequence(metadata["gate_grid"]) or any(
            not sequence(row) or not numeric(row)
            for row in metadata["gate_grid"]
        ):
            return False
        if not isinstance(metadata["gate_direction"], str):
            return False
        if not sequence(metadata["gate_ranges"]) or any(
            not sequence(row) or len(row) != 2 or not numeric(row)
            for row in metadata["gate_ranges"]
        ):
            return False
        if not sequence(metadata["gate_labels"]) or any(
            not isinstance(value, str) for value in metadata["gate_labels"]
        ):
            return False
        if not isinstance(metadata["grid_complete"], bool):
            return False
        center = metadata["wavelength_center_nm"]
        if center is not None and not number(center):
            return False
        return isinstance(metadata["wavelength_center_source"], str)

    @staticmethod
    def _valid_spectral_grid(grid: object) -> bool:
        return isinstance(grid, (list, tuple)) and _JSON_NUMBERS.issuperset(map(type, grid))

    @staticmethod
    def _poolable_spectral_axis(axis: object) -> bool:
        # Preserve exact numeric tokens on round-trip, including signed zero.
        return (isinstance(axis, tuple) and bool(axis) and _FLOAT_ONLY.issuperset(map(type, axis))
                and min(axis) > 0)

    def load(self) -> None:
        """Load valid persisted entries; malformed data is treated as empty."""
        memory_entries = dict(self._entries)
        loaded_entries: dict[str, tuple[int, int, dict[str, object]]] = {}
        upgrade = False
        signature = _source_cache_signature(self.path)
        if signature is not None:
            with _PARSED_SOURCE_CACHES_LOCK:
                parsed = _PARSED_SOURCE_CACHES.get(str(self.path))
            if parsed is not None and parsed[0] == signature:
                # Entries are replaced, never edited in place, so the validated
                # metadata can be shared with this instance.
                loaded_entries = dict(parsed[1])
                loaded_entries.update(memory_entries)
                self._entries = loaded_entries
                return
        parsed_entries = None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("schema_version") not in (1, self.SCHEMA_VERSION):
                self._entries = memory_entries
                return
            raw_entries = payload.get("entries")
            if not isinstance(raw_entries, dict):
                self._entries = memory_entries
                return
            grids = ()
            legacy_axes = set()
            gate_grids: dict[bytes, tuple] = {}
            if payload["schema_version"] == self.SCHEMA_VERSION:
                raw_grids = payload.get("spectral_grids", ())
                if isinstance(raw_grids, list):
                    grids = tuple(tuple(grid) if self._valid_spectral_grid(grid) else None for grid in raw_grids)
            for identity, raw in raw_entries.items():
                if not isinstance(identity, str) or not isinstance(raw, dict):
                    continue
                modified_ns = raw.get("modified_ns")
                size_bytes = raw.get("size_bytes")
                metadata = raw.get("metadata")
                if (
                    not isinstance(modified_ns, int)
                    or not isinstance(size_bytes, int)
                    or not isinstance(metadata, dict)
                ):
                    continue
                spectral_grid = metadata.get("spectral_grid")
                if type(spectral_grid) is int:
                    if not 0 <= spectral_grid < len(grids) or grids[spectral_grid] is None:
                        continue
                    axis = grids[spectral_grid]
                elif self._valid_spectral_grid(spectral_grid):
                    axis = tuple(spectral_grid)
                else:
                    continue
                restored = {key: self._restore_metadata(value) for key, value in metadata.items()
                            if key != "spectral_grid"}
                restored["spectral_grid"] = axis
                if self._valid_metadata(restored):
                    # Repeats of an acquisition share their gate trace; one
                    # tuple for all lets later steps recognize it at a glance.
                    gate_key = _exact_grid_key(restored["gate_grid"]) if restored["gate_grid"] else None
                    if gate_key is not None:
                        restored["gate_grid"] = gate_grids.setdefault(gate_key, restored["gate_grid"])
                    loaded_entries[identity] = (modified_ns, size_bytes, restored)
                    if payload["schema_version"] == 1 and not upgrade:
                        if self._poolable_spectral_axis(axis):
                            upgrade = axis in legacy_axes
                            legacy_axes.add(axis)
            parsed_entries = loaded_entries
        except (OSError, ValueError, TypeError):
            loaded_entries = {}
        if parsed_entries is not None and not upgrade and signature == _source_cache_signature(self.path):
            _remember_parsed_source_cache(self.path, signature, parsed_entries)
        # A worker receives an in-memory clone from the last completed scan.
        # Keep those entries if disk persistence is absent or stale, then let
        # discovery's mtime/size check decide whether each one is reusable.
        loaded_entries.update(memory_entries)
        self._entries = loaded_entries
        self._dirty |= upgrade

    def save(self, *, only_dirty: bool = False) -> None:
        """Persist inspection metadata without affecting source data files."""
        if only_dirty and not self._dirty and self.path.is_file():
            return
        grids: list[tuple[float, ...]] = []
        grid_ids: dict[tuple[float, ...], int] = {}
        first_use: dict[tuple[float, ...], str] = {}
        entries = {}
        poolable: dict[int, bool] = {}
        for identity, (modified_ns, size_bytes, metadata) in self._entries.items():
            axis = metadata.get("spectral_grid")
            # Files of one acquisition share an axis object; validate it once.
            # The entries keep every axis alive, so ids cannot repeat here.
            usable = poolable.get(id(axis))
            if usable is None:
                usable = poolable[id(axis)] = self._poolable_spectral_axis(axis)
            if usable:
                grid_id = grid_ids.get(axis)
                if grid_id is None and axis in first_use:
                    grid_id = len(grids)
                    grids.append(axis)
                    grid_ids[axis] = grid_id
                    original = entries[first_use.pop(axis)]
                    original["metadata"] = {**original["metadata"], "spectral_grid": grid_id}
                if grid_id is not None:
                    metadata = {**metadata, "spectral_grid": grid_id}
                else:
                    first_use[axis] = identity
            entries[identity] = {"modified_ns": modified_ns, "size_bytes": size_bytes, "metadata": metadata}
        if grids:
            payload = {"schema_version": self.SCHEMA_VERSION, "spectral_grids": grids, "entries": entries}
        else:
            payload = {"schema_version": 1, "entries": entries}
        temporary: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=f".{self.path.name}.", suffix=".tmp", delete=False,
            ) as handle:
                temporary = Path(handle.name)
                try:
                    serialized = json.dumps(payload, separators=(",", ":"))
                except MemoryError:
                    json.dump(payload, handle, separators=(",", ":"))
                else:
                    handle.write(serialized)
            temporary.replace(self.path)
            self._dirty = False
            # The next scan in this process continues from these entries.
            _remember_parsed_source_cache(self.path, _source_cache_signature(self.path), self._entries)
        except (OSError, TypeError, ValueError):
            return
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def get(self, identity: str, *, modified_ns: int, size_bytes: int) -> dict[str, object] | None:
        entry = self._entries.get(identity)
        if entry is None or entry[:2] != (modified_ns, size_bytes):
            return None
        return dict(entry[2])

    def put(
        self,
        identity: str,
        *,
        modified_ns: int,
        size_bytes: int,
        metadata: dict[str, object],
    ) -> None:
        self._entries[identity] = (modified_ns, size_bytes, dict(metadata))
        self._dirty = True

    def retain(self, identities: set[str]) -> None:
        for identity in tuple(self._entries):
            if identity not in identities:
                self._entries.pop(identity, None)
                self._dirty = True

    def clear(self) -> None:
        self._dirty |= bool(self._entries)
        self._entries.clear()

    def clone(self) -> "DrrSourceCache":
        """Return an independent snapshot suitable for a background scan."""
        clone = DrrSourceCache.__new__(DrrSourceCache)
        clone.path = self.path
        clone._dirty = self._dirty
        clone._entries = {}
        clone._entries = {
            identity: (modified_ns, size_bytes, dict(metadata))
            for identity, (modified_ns, size_bytes, metadata) in self._entries.items()
        }
        return clone


@dataclass(frozen=True)
class DrrSavedRecipe:
    measurement_files: tuple[str, ...]
    baseline_files: tuple[str, ...]
    baseline_selection: str
    baseline_which: str
    metadata_path: str
    saved_time: float
    member_assignments: tuple["DrrMeasurementAssignment", ...] = ()
    assignment_metadata_present: bool = False
    assignment_metadata_valid: bool = True


@dataclass(frozen=True)
class DrrMeasurementAssignment:
    """Validated numerical background choice for one measurement file."""

    measurement_file: str
    baseline_mode: str = "Self (last frame)"
    baseline_files: tuple[str, ...] = ()
    baseline_which: str = "last"
    source_recipe: str = ""
    selection_reason: str = ""
    regions: tuple[DrrBackgroundRegion, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.measurement_file, str) or not self.measurement_file.strip():
            raise ValueError("DRR assignment measurement must be a non-empty string.")
        if not isinstance(self.baseline_files, (list, tuple)):
            raise ValueError("DRR assignment baseline_files must be a list of strings.")
        if any(not isinstance(item, str) or not item.strip() for item in self.baseline_files):
            raise ValueError("DRR assignment baseline_files must contain non-empty strings.")
        if not isinstance(self.source_recipe, str) or not isinstance(self.selection_reason, str):
            raise ValueError("DRR assignment metadata fields must be strings.")
        if not isinstance(self.baseline_mode, str) or not self.baseline_mode.strip():
            raise ValueError("DRR assignment baseline mode must be a non-empty string.")
        if not isinstance(self.baseline_which, str) or not self.baseline_which.strip():
            raise ValueError("DRR assignment frame method must be a non-empty string.")
        mode = self.baseline_mode
        if mode not in {"Self (first frame)", "Self (last frame)", "External"}:
            raise ValueError(f"Unsupported DRR baseline mode: {mode!r}")
        which = self.baseline_which.casefold()
        if which not in {"first", "last", "all"}:
            raise ValueError(f"Unsupported DRR baseline frame method: {which!r}")
        files = tuple(self.baseline_files)
        if mode == "External" and not files:
            raise ValueError("External DRR assignment requires baseline files.")
        if mode != "External" and files:
            raise ValueError("Self DRR assignment cannot contain baseline files.")
        regions = normalize_regions(self.regions)
        if regions and mode != "External":
            raise ValueError("Background regions require External DRR mode.")
        object.__setattr__(self, "baseline_mode", mode)
        object.__setattr__(self, "baseline_files", files)
        object.__setattr__(self, "baseline_which", which)
        object.__setattr__(self, "regions", regions)

    @property
    def measurement(self) -> str:
        return self.measurement_file

    @property
    def background_files(self) -> tuple[str, ...]:
        return self.baseline_source_files

    @property
    def baseline_source_files(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.baseline_files,
            *(name for region in self.regions for name in region.baseline_files))))

    @property
    def frame_method(self) -> str:
        return self.baseline_which

    def to_dict(self) -> dict[str, object]:
        result = {
            "measurement": self.measurement_file,
            "baseline_mode": self.baseline_mode,
            "baseline_files": list(self.baseline_files),
            "baseline_which": self.baseline_which,
            "source_recipe": self.source_recipe,
            "selection_reason": self.selection_reason,
        }
        if self.regions:
            result.update(schema_version=2, regions=[item.to_dict() for item in self.regions])
        return result

    @classmethod
    def from_mapping(cls, value: object) -> "DrrMeasurementAssignment":
        if not isinstance(value, dict):
            raise ValueError("DRR assignment must be an object.")
        version = value.get("schema_version", 1)
        if type(version) is not int or version not in (1, 2):
            raise ValueError("Unsupported DRR background assignment schema version.")
        if value.get("regions") and version != 2:
            raise ValueError("Background regions require DRR assignment schema version 2.")
        measurement = value.get("measurement", value.get("measurement_file"))
        if not isinstance(measurement, str) or not measurement.strip():
            raise ValueError("DRR assignment is missing measurement.")
        raw_files = value.get("baseline_files", value.get("background_files", ()))
        if isinstance(raw_files, str):
            raise ValueError("DRR assignment baseline_files must be a list of strings.")
        if not isinstance(raw_files, (list, tuple)):
            raise ValueError("DRR assignment baseline_files must be a list of strings.")
        if any(not isinstance(item, str) or not item.strip() for item in raw_files):
            raise ValueError("DRR assignment baseline_files must contain non-empty strings.")
        raw_mode = value.get("baseline_mode", value.get("mode", "External" if raw_files else "Self (last frame)"))
        raw_which = value.get("baseline_which", value.get("frame_method", "last"))
        if not isinstance(raw_mode, str) or not isinstance(raw_which, str):
            raise ValueError("DRR assignment mode and frame method must be strings.")
        raw_recipe = value.get("source_recipe", value.get("recipe", ""))
        raw_reason = value.get("selection_reason", value.get("reason", ""))
        if raw_recipe is not None and not isinstance(raw_recipe, str):
            raise ValueError("DRR assignment source_recipe must be a string.")
        if raw_reason is not None and not isinstance(raw_reason, str):
            raise ValueError("DRR assignment selection_reason must be a string.")
        return cls(
            measurement_file=measurement,
            baseline_mode=raw_mode,
            baseline_files=tuple(raw_files),
            baseline_which=raw_which,
            source_recipe=raw_recipe or "",
            selection_reason=raw_reason or "",
            regions=normalize_regions(value.get("regions", ())),
        )


@dataclass(frozen=True)
class DrrBackgroundResolution:
    assignments: tuple[DrrMeasurementAssignment, ...] = ()
    numerical_path: str = "unresolved"
    reason: str = ""
    unresolved_measurements: tuple[str, ...] = ()
    self_fallback_allowed: bool = False

    @property
    def resolved(self) -> bool:
        return bool(self.assignments) and not self.unresolved_measurements

    def to_dict(self) -> dict[str, object]:
        return {
            "selection_method": "automatic_per_measurement",
            "numerical_path": self.numerical_path,
            "reason": self.reason,
            "unresolved_measurements": list(self.unresolved_measurements),
            "assignments": [item.to_dict() for item in self.assignments],
        }


@dataclass(frozen=True)
class DrrGateProfile:
    varies: bool | None
    frame_count: int | None
    constant_values: tuple[float, ...] = ()
    gate_grid: tuple[tuple[float, ...], ...] = ()
    spectral_grid: tuple[float, ...] = ()
    gate_direction: str = ""
    gate_ranges: tuple[tuple[float, float], ...] = ()
    gate_labels: tuple[str, ...] = ()
    grid_complete: bool = False
    # An optional catalog hint, independent of gate/grid compatibility.
    spectral_center_nm: float | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class DrrBackgroundGateAssessment:
    all_constant: bool
    same_constant_values: bool
    profiles: tuple[DrrGateProfile, ...]


@dataclass(frozen=True)
class DrrBackgroundGuess:
    baseline_files: tuple[str, ...]
    baseline_which: str
    reason: str
    time_gap_seconds: float
    intensity_difference_percent: float | None = None
    shape_correlation: float | None = None
    points_within_tolerance_percent: float | None = None
    confidence: str = "unknown"
    candidate_group_count: int = 0


_METADATA_PATHS: ContextVar[dict[Path, tuple] | None] = ContextVar('drr_metadata_paths', default=None)


def resolve_source_path(root: str | Path, source: str | Path) -> Path:
    path = Path(source)
    absolute = path if path.is_absolute() else Path(root) / path
    paths = _METADATA_PATHS.get()
    if paths is None:
        return resolve_path(absolute)
    if absolute not in paths:
        stamp = _history_file_signature(absolute)
        paths[absolute] = (absolute.resolve(), stamp)
    return paths[absolute][0]


def portable_source_name(root: str | Path, source: str | Path) -> str:
    cwd = Path.cwd()
    return _portable_resolved_source_name(resolve_source_path(cwd, root), resolve_source_path(cwd, source))


def _portable_resolved_source_name(root: Path, path: Path) -> str:
    text, base = str(path), str(root)
    size = len(base)
    # A path spelled below the root is the usual case; cut the name directly.
    if (len(text) > size + 1 and text[size] == os.sep and not base.endswith(os.sep)
            and os.path.normcase(text[:size]) == os.path.normcase(base)):
        name = text[size + 1:]
        return name if os.sep == "/" else name.replace(os.sep, "/")
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def extract_wavelength_center_nm(name: str) -> float | None:
    stem = Path(name).stem
    match = _WAVELENGTH_CENTER_TOKEN.search(stem) or _CENTER_WAVELENGTH_TOKEN.search(stem)
    if match is None:
        return None
    try:
        return float(match.group("value").replace("p", ".").replace("P", "."))
    except ValueError:
        return None


def inspect_csv_wavelength_center(path: str | Path, *, first_line: str | None = None) -> float | None:
    """Estimate the spectrometer center from the first-row spectral axis."""
    first = first_line
    if first is None:
        try:
            with Path(path).open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
                first = next((line for line in handle if line.strip()), "")
        except OSError:
            return None
    if not first:
        return None
    delimiter = max((",", "\t", ";"), key=first.count)
    return _csv_header_wavelength_center(tuple(next(csv.reader([first], delimiter=delimiter), [])))


@lru_cache(maxsize=32)
def _csv_header_wavelength_center(row: tuple[str, ...]) -> float | None:
    header_is_text = any(_as_float(token) is None for token in row)
    spectral_tokens = row if header_is_text else row[4:]
    values = [
        value for token in spectral_tokens
        if (value := parse_spectral_column_name(token)) is not None
    ]
    wavelength_values = [value for value in values if 200.0 <= value <= 2500.0]
    if len(wavelength_values) >= 2:
        return 0.5 * (min(wavelength_values) + max(wavelength_values))
    energy_values = [value for value in values if 0.2 <= value <= 10.0]
    if len(energy_values) >= 2:
        wavelengths = [1240.0 / value for value in energy_values]
        return 0.5 * (min(wavelengths) + max(wavelengths))
    return None


def inspect_csv_spectral_grid(path: str | Path) -> tuple[float, ...]:
    """Read only a CSV header and return its ordered wavelength columns.

    DRR external-baseline eligibility needs the original wavelength array,
    including point count and order.  This deliberately stops after the first
    non-empty line so a picker or loader boundary never scans all frames.
    """
    source = Path(path)
    try:
        with source.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            first = next((line for line in handle if line.strip()), "")
    except OSError as exc:
        raise ValueError(f"Cannot read DRR spectral header: {source.name}") from exc
    if not first:
        raise ValueError(f"Empty DRR file: {source.name}")
    values = spectral_grid_of_header(first)
    if len(values) < 2 or not all(math.isfinite(value) for value in values):
        raise ValueError(f"DRR file {source.name} has no complete spectral grid")
    return values


def spectral_grid_of_header(first: str) -> tuple[float, ...]:
    """The ordered wavelengths of the first line of a CSV."""
    delimiter = max((",", "\t", ";"), key=first.count)
    row = next(csv.reader([first], delimiter=delimiter), [])
    header_is_text = any(_as_float(token) is None for token in row)
    if header_is_text:
        indices = [
            index for index, token in enumerate(row)
            if parse_spectral_column_name(token) is not None
        ]
    else:
        indices = [index for index, token in enumerate(row) if _as_float(token) is not None and float(_as_float(token)) > 50.0]
    return tuple(float(parse_spectral_column_name(row[index])) for index in indices)


def wavelength_centers_match(first: float, second: float, *, tolerance_nm: float = 1.0) -> bool:
    return abs(float(first) - float(second)) <= float(tolerance_nm)


def validate_named_wavelength_centers(
    measurement_files: Sequence[str], baseline_files: Sequence[str]
) -> float | None:
    measurement_centers = [
        center for name in measurement_files
        if (center := extract_wavelength_center_nm(name)) is not None
    ]
    baseline_centers = [
        center for name in baseline_files
        if (center := extract_wavelength_center_nm(name)) is not None
    ]
    expected = measurement_centers[0] if measurement_centers else None
    if expected is not None and any(
        not wavelength_centers_match(expected, center) for center in measurement_centers[1:]
    ):
        raise ValueError("Selected DRR measurement files use different wavelength centers.")
    if baseline_centers and any(
        not wavelength_centers_match(baseline_centers[0], center) for center in baseline_centers[1:]
    ):
        raise ValueError("Selected DRR background files use different wavelength centers.")
    if expected is not None and baseline_centers and not wavelength_centers_match(expected, baseline_centers[0]):
        raise ValueError(
            f"Background wavelength center must match the measurement: "
            f"measurement={expected:g} nm, background={baseline_centers[0]:g} nm."
        )
    return expected


def _metadata_source_name(root: Path, item: dict[str, object], *, require_exists: bool = False) -> str | None:
    """Resolve a metadata source using only the paths recorded in that item.

    Export metadata contains both an absolute path and a portable ``name``.
    A moved experiment can therefore recover the portable path when it exists,
    while an unrelated file with the same basename is never substituted.
    """
    candidates: list[str] = []
    for key in ("source_path", "path", "processing_input_path", "name"):
        value = item.get(key)
        # A basename-only ``name`` is insufficient evidence after a move.
        # Keep it only when it carries a relative directory or is the only
        # recorded path (legacy metadata).
        if key == "name" and isinstance(value, str) and not Path(value).parent.parts:
            if any(candidates):
                continue
        if isinstance(value, str) and value.strip() and value not in candidates:
            candidates.append(value)
    if not candidates:
        return None
    fallback: str | None = None
    for raw in candidates:
        resolved = resolve_source_path(root, raw)
        if fallback is None:
            fallback = portable_source_name(root, resolved)
        try:
            if resolved.is_file():
                return portable_source_name(root, resolved)
        except OSError:
            continue
    return None if require_exists else fallback


class _MetadataSourceResolver:
    """Reuse source decisions only while parsing one metadata sidecar.

    Common backgrounds occur in every member assignment. Resolving each path
    and scanning its descriptors again adds no evidence within that sidecar's
    existing dependency snapshot. First lookups still use the normal path and
    existence checks; the enclosing parser verifies all those dependencies.
    No resolver or memoized path is retained in the history caches.
    """

    def __init__(self, root: Path, descriptors: Sequence[dict[str, object]]):
        self.root = root
        self.descriptors = descriptors
        self._names = {}
        self._identities = {}
        self._assignments = {}

    def identity(self, source: str) -> str:
        if source not in self._identities:
            self._identities[source] = str(resolve_source_path(self.root, source)).casefold()
        return self._identities[source]

    def source_name(self, descriptor: dict[str, object]) -> str | None:
        key = id(descriptor)
        if key not in self._names:
            self._names[key] = _metadata_source_name(self.root, descriptor)
        return self._names[key]

    def assignment_source(self, raw_source: str, *, role: str) -> str | None:
        """Match recorded aliases in descriptor order, including moved roots."""
        if not isinstance(raw_source, str) or not raw_source.strip():
            return None
        key = role, raw_source
        if key in self._assignments:
            return self._assignments[key]
        raw = raw_source.replace("\\", "/").casefold()
        raw_identity = self.identity(raw_source)
        for descriptor in self.descriptors:
            if str(descriptor.get("role") or "").casefold() != role:
                continue
            aliases = [
                value for field in ("source_path", "path", "processing_input_path", "name")
                if isinstance((value := descriptor.get(field)), str) and value.strip()
            ]
            if any(alias.replace("\\", "/").casefold() == raw
                   or self.identity(alias) == raw_identity for alias in aliases):
                result = self.source_name(descriptor)
                break
        else:
            result = _metadata_source_name(self.root, {"source_path": raw_source})
        self._assignments[key] = result
        return result


_DRR_HISTORY_CACHE: OrderedDict = OrderedDict()
_DRR_HISTORY_LOCK = RLock()
_HISTORY_STORE: ContextVar[Path | None] = ContextVar('drr_history_store', default=None)
_HISTORY_RECORD_TYPES = {cls.__name__: cls for cls in (DrrSavedRecipe, DrrMeasurementAssignment, DrrBackgroundRegion)}
_HISTORY_PLAIN = (str, bool, int, float)


_HISTORY_SAVE_LATER: ContextVar = ContextVar('drr_history_save_later', default=None)


@contextmanager
def drr_history_store(directory: str | Path | None, *, defer_write=None):
    """Keep parsed saved-result history in ``directory`` between app sessions.

    A stored result is used under exactly the conditions that keep the
    in-memory one: every metadata file and every source it names must still
    have the recorded file signature. ``defer_write`` receives the jobs that
    save it, for a caller that shows its result first.
    """
    directory = Path(directory) if directory is not None else None
    token = _HISTORY_STORE.set(directory)
    later = _HISTORY_SAVE_LATER.set(defer_write)
    known = _load_grid_digests(directory)
    try:
        yield
    finally:
        _HISTORY_STORE.reset(token)
        _HISTORY_SAVE_LATER.reset(later)
        if defer_write is None:
            _store_grid_digests(directory, known)
        else:
            defer_write(lambda: _store_grid_digests(directory, known))


def _history_encode(value):
    if value is None or type(value) in _HISTORY_PLAIN:
        return value
    if type(value) is tuple:
        return {"t": [_history_encode(item) for item in value]}
    if _HISTORY_RECORD_TYPES.get(type(value).__name__) is type(value):
        return {"c": type(value).__name__,
                "f": {item.name: _history_encode(getattr(value, item.name)) for item in fields(value)}}
    raise TypeError(f"Unsupported history value: {type(value).__name__}")


def _history_decode(value):
    if value is None or type(value) in _HISTORY_PLAIN:
        return value
    if type(value) is dict:
        if set(value) == {"t"} and type(value["t"]) is list:
            return tuple(_history_decode(item) for item in value["t"])
        # Fixed record types only: a cache file cannot name other objects.
        if set(value) == {"c", "f"} and value["c"] in _HISTORY_RECORD_TYPES and type(value["f"]) is dict:
            return _HISTORY_RECORD_TYPES[value["c"]](
                **{str(name): _history_decode(item) for name, item in value["f"].items()})
    raise ValueError("Invalid history value")


def _history_store_file(root: Path) -> Path | None:
    directory = _HISTORY_STORE.get()
    if directory is None:
        return None
    identity = f"drr-history-v2\0{os.path.normcase(str(root))}"
    return directory / (hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".json")


def _history_stamp(stamp, *, optional: bool = False):
    if stamp is None and optional:
        return None
    if type(stamp) is not list or len(stamp) != 4 or any(type(item) is not int for item in stamp):
        raise ValueError("Invalid history stamp")
    return tuple(stamp)


_HISTORY_JSON = dict(ensure_ascii=False, separators=(",", ":"))
# Text of each stored sidecar entry, and the entries last written per store,
# so one saved result rewrites the store without encoding the others again.
_HISTORY_ENTRY_TEXT: dict = {}
_HISTORY_WRITTEN: dict = {}
_HISTORY_SEEDED: set = set()


def _history_entry_text(path: Path, entry) -> str | None:
    """Serialize one sidecar's parse, or None if it would not read back equal."""
    stamp, dependencies, roles, records, accepted = entry
    try:
        encoded = [_history_encode(item) for item in records]
        if tuple(_history_decode(item) for item in encoded) != records:
            return None
        return json.dumps({
            "p": str(path), "s": list(stamp), "o": accepted,
            "d": [[str(source), str(value[0]), None if value[1] is None else list(value[1])]
                  for source, value in dependencies.items()],
            "r": {identity: sorted(values) for identity, values in roles.items()},
            "c": encoded}, **_HISTORY_JSON)
    except (TypeError, ValueError, RecursionError):
        return None


def _stored_history_entry(item):
    if type(item) is not dict or type(item["p"]) is not str or item["o"] not in (0, 1, 2) or type(item["o"]) is not int:
        raise ValueError("Invalid history entry")
    dependencies = {}
    for source, resolved, stamp in item["d"]:
        if type(source) is not str or type(resolved) is not str:
            raise ValueError("Invalid history dependency")
        dependencies[Path(source)] = (Path(resolved), _history_stamp(stamp, optional=True))
    roles = {}
    for identity, values in item["r"].items():
        if type(values) is not list or any(type(value) is not str for value in values):
            raise ValueError("Invalid history roles")
        roles[identity] = set(values)
    records = tuple(_history_decode(value) for value in item["c"])
    if any(type(record) is not DrrSavedRecipe for record in records):
        raise ValueError("Invalid history record")
    return Path(item["p"]), (_history_stamp(item["s"]), dependencies, roles, records, item["o"])


def _seed_stored_history(root: Path) -> None:
    """After a restart, offer each sidecar's last parse to the usual checks.

    A stored parse is used under exactly the conditions that keep the
    in-memory one: its sidecar and every source it names must still have the
    recorded file signatures. Other sidecars are simply parsed again.
    """
    target = _history_store_file(root)
    if target is None:
        return
    with _DRR_HISTORY_LOCK:
        if (target, root) in _HISTORY_SEEDED:
            return
        _HISTORY_SEEDED.add((target, root))
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
        if (type(record) is not dict or record.get("schema") != 2
                or record.get("root") != os.path.normcase(str(root)) or type(record.get("files")) is not list):
            return
    except (OSError, ValueError, TypeError, RecursionError):
        return
    for item in record["files"]:
        try:
            path, entry = _stored_history_entry(item)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue
        with _DRR_HISTORY_LOCK:
            # Never replace what this process has already parsed itself.
            _DRR_METADATA_FILES.setdefault((root, path), entry)
    with _DRR_HISTORY_LOCK:
        while len(_DRR_METADATA_FILES) > _METADATA_FILE_LIMIT:
            _DRR_METADATA_FILES.popitem(last=False)


def _store_history(root: Path, files: Sequence[Path]) -> None:
    target = _history_store_file(root)
    if target is None:
        return
    later = _HISTORY_SAVE_LATER.get()
    if later is not None:
        later(lambda: _write_history(root, files, target))
    else:
        _write_history(root, files, target)


def _write_history(root: Path, files: Sequence[Path], target: Path) -> None:
    parts = []
    with _DRR_HISTORY_LOCK:
        if len(_HISTORY_ENTRY_TEXT) > 4 * _METADATA_FILE_LIMIT:
            _HISTORY_ENTRY_TEXT.clear()
        for path in files:
            key = (root, path)
            entry = _DRR_METADATA_FILES.get(key)
            if entry is None:
                continue
            known = _HISTORY_ENTRY_TEXT.get(key)
            if known is None or known[0] is not entry:
                known = _HISTORY_ENTRY_TEXT[key] = (entry, _history_entry_text(path, entry))
            if known[1] is not None:
                parts.append(known[1])
        if _HISTORY_WRITTEN.get(target) == parts:
            return
    temporary = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write('{"schema":2,"root":' + json.dumps(os.path.normcase(str(root)), ensure_ascii=False)
                         + ',"files":[' + ",".join(parts) + "]}")
        os.replace(temporary, target)
        with _DRR_HISTORY_LOCK:
            _HISTORY_WRITTEN[target] = parts
            while len(_HISTORY_WRITTEN) > 16:
                _HISTORY_WRITTEN.pop(next(iter(_HISTORY_WRITTEN)))
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _history_file_signature(path: Path) -> tuple | None:
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_mode
    except OSError:
        return None


_HISTORY_STAT_WORKERS = 8
_HISTORY_STAT_POOL = None


def _history_stat_pool():
    global _HISTORY_STAT_POOL
    with _DRR_HISTORY_LOCK:
        if _HISTORY_STAT_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _HISTORY_STAT_POOL = ThreadPoolExecutor(_HISTORY_STAT_WORKERS, thread_name_prefix="dptk-history-stat")
        return _HISTORY_STAT_POOL


class _HistoryRead:
    """File signatures as one history read first observed them.

    Stored parses name the same sources again and again; each is checked
    against a single observation instead of one filesystem query per mention.
    Whatever a read parses itself is verified against the live filesystem.
    """

    def __init__(self):
        self._stamps: dict[Path, tuple | None] = {}
        self.uncertain = False

    def observe(self, paths: Iterable[Path]) -> None:
        """Query many files at once; the system answers several in parallel."""
        missing = [path for path in dict.fromkeys(paths) if path not in self._stamps]
        if len(missing) < 256:
            return
        chunks = [missing[index::_HISTORY_STAT_WORKERS] for index in range(_HISTORY_STAT_WORKERS)]
        stamps = _history_stat_pool().map(lambda chunk: [_history_file_signature(path) for path in chunk], chunks)
        for chunk, values in zip(chunks, stamps):
            self._stamps.update(zip(chunk, values))

    def signature(self, path: Path) -> tuple | None:
        try:
            return self._stamps[path]
        except KeyError:
            stamp = self._stamps[path] = _history_file_signature(path)
            return stamp


def _read_drr_metadata(
    root: Path, *, require_drr_operation: bool = False
) -> tuple[dict[str, set[str]], list[DrrSavedRecipe]]:
    """Saved history, without automatic results that are not their group's default."""
    from core.drr_auto_ledger import alternates
    roles, records = _read_all_drr_metadata(root, require_drr_operation=require_drr_operation)
    hidden = alternates(root)
    if hidden:
        records = [r for r in records if Path(r.metadata_path).name not in hidden]
    return roles, records


def _read_all_drr_metadata(
    root: Path, *, require_drr_operation: bool = False
) -> tuple[dict[str, set[str]], list[DrrSavedRecipe]]:
    """Reuse parsed history while metadata and source-path dependencies agree.

    Stat checks detect external edits, moves and deletions as well as app saves.
    Path memoization is scoped to one read (and one thread/context), so it does
    not retain stale filesystem identities across requests.
    """
    root = Path(root).resolve()
    metadata_root = root / 'Processed Data' / 'DRR'
    read = _HistoryRead()
    try:
        files = []
        for path in metadata_root.rglob('*.metadata.json'):
            check_load_cancelled()
            files.append(path)
        files = tuple(sorted(files))
        read.observe(files)
        signature = tuple((path, read.signature(path)) for path in files)
    except OSError:
        return {}, []
    key = (root, require_drr_operation)
    with _DRR_HISTORY_LOCK:
        cached = _DRR_HISTORY_CACHE.get(key)
    if cached is not None:
        previous, dependencies, roles, records = cached
        if previous == signature:
            read.observe(path for path, _stamp in dependencies)
            if all(read.signature(path) == stamp for path, stamp in dependencies):
                return {name: set(values) for name, values in roles.items()}, list(records)
    _seed_stored_history(root)
    with _DRR_HISTORY_LOCK:
        known = [_DRR_METADATA_FILES.get((root, path)) for path in files]
    read.observe(path for entry in known if entry is not None for path in entry[1])
    paths: dict[Path, tuple] = {}
    token = _METADATA_PATHS.set(paths)
    try:
        roles, records = _parse_drr_metadata(root, files, require_drr_operation=require_drr_operation, read=read)
    finally:
        _METADATA_PATHS.reset(token)
    # Reused parses agree with this read's observation, and each new parse was
    # verified after reading. A change since then gives the next read another
    # signature, so the result is remembered for exactly these signatures.
    if not read.uncertain:
        dependencies = tuple((path, value[1]) for path, value in paths.items())
        with _DRR_HISTORY_LOCK:
            _DRR_HISTORY_CACHE[key] = (signature, dependencies, roles, tuple(records))
            _DRR_HISTORY_CACHE.move_to_end(key)
            while len(_DRR_HISTORY_CACHE) > 8:
                _DRR_HISTORY_CACHE.popitem(last=False)
        _store_history(root, files)
    return {name: set(values) for name, values in roles.items()}, list(records)


# (root, sidecar) -> (signature, dependencies, roles, records, accepted)
_DRR_METADATA_FILES = OrderedDict()
_METADATA_FILE_LIMIT = 16384
# How a sidecar's operation admits it: not at all, as legacy, or as DR/R.
_REJECTED, _LEGACY, _DRR = 0, 1, 2


class _HistoryPathScope(dict):
    """Record one file's dependencies while reusing this scan's path lookups."""
    def __init__(self, shared):
        super().__init__()
        self.shared = shared

    def __contains__(self, path):
        if not super().__contains__(path) and path in self.shared:
            super().__setitem__(path, self.shared[path])
        return super().__contains__(path)

    def __setitem__(self, path, value):
        self.shared.setdefault(path, value)
        super().__setitem__(path, value)


@lru_cache(maxsize=2048)
def _history_payload(path: Path, signature: tuple):
    # Read-only payload: strict and legacy views share JSON decoding.
    return json.loads(path.read_text(encoding='utf-8'))


def _parse_metadata_file(root: Path, path: Path, stamp, shared_paths, read: _HistoryRead):
    """Parse one sidecar; remember the parse only if nothing moved meanwhile."""
    try:
        payload = _history_payload(path, stamp)
    except (OSError, ValueError, TypeError):
        return None
    operation = payload.get('operation', payload.get('workflow')) if isinstance(payload, dict) else False
    accepted = _DRR if operation == 'DR/R' else _LEGACY if operation is None else _REJECTED
    dependencies, file_roles, file_records = {}, {}, []
    if accepted:
        dependencies = _HistoryPathScope(shared_paths)
        token = _METADATA_PATHS.set(dependencies)
        try:
            file_roles, file_records = _parse_drr_metadata_uncached(root, [path], require_drr_operation=False)
        finally:
            _METADATA_PATHS.reset(token)
    entry = (stamp, dict(dependencies), file_roles, tuple(file_records), accepted)
    if (_history_file_signature(path) == stamp and all(
            _history_file_signature(p) == value[1] for p, value in dependencies.items())):
        with _DRR_HISTORY_LOCK:
            _DRR_METADATA_FILES[(root, path)] = entry
            _DRR_METADATA_FILES.move_to_end((root, path))
            while len(_DRR_METADATA_FILES) > _METADATA_FILE_LIMIT:
                _DRR_METADATA_FILES.popitem(last=False)
    else:
        read.uncertain = True
    return entry


def _parse_drr_metadata(root: Path, metadata_files: Sequence[Path], *,
                        require_drr_operation: bool = False, read: _HistoryRead | None = None):
    roles, records = {}, []
    read = read if read is not None else _HistoryRead()
    parent_paths = _METADATA_PATHS.get()
    shared_paths = parent_paths if parent_paths is not None else {}
    required = _DRR if require_drr_operation else _LEGACY
    for path in metadata_files:
        check_load_checkpoint()
        stamp = read.signature(path)
        with _DRR_HISTORY_LOCK:
            entry = _DRR_METADATA_FILES.get((root, path))
        if not (entry is not None and entry[0] == stamp and all(
                read.signature(p) == value[1] for p, value in entry[1].items())):
            entry = _parse_metadata_file(root, path, stamp, shared_paths, read)
        if entry is None or entry[4] < required:
            continue
        _, dependencies, file_roles, file_records, _ = entry
        if parent_paths is not None:
            # Keep the earliest observation if another record observed the same
            # source before a concurrent move; the caller must reject the scan.
            for p, value in dependencies.items():
                parent_paths.setdefault(p, value)
        for source, values in file_roles.items():
            roles.setdefault(source, set()).update(values)
        records.extend(file_records)
    return roles, records


def _parse_drr_metadata_uncached(
    root: Path, metadata_files: Sequence[Path], *, require_drr_operation: bool = False
) -> tuple[dict[str, set[str]], list[DrrSavedRecipe]]:
    """Read valid DR/R source roles and associations without trusting filenames."""
    roles: dict[str, set[str]] = {}
    records: list[DrrSavedRecipe] = []
    for metadata_path in metadata_files:
        try:
            payload = _history_payload(metadata_path, _history_file_signature(metadata_path))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        operation = payload.get("operation", payload.get("workflow"))
        if (
            operation != "DR/R"
            if require_drr_operation
            else operation not in (None, "DR/R")
        ):
            continue
        inputs = payload.get("sources", payload.get("inputs", []))
        if not isinstance(inputs, list):
            continue
        measurements: list[str] = []
        baselines: list[str] = []
        descriptors: list[dict[str, object]] = [item for item in inputs if isinstance(item, dict)]
        resolver = _MetadataSourceResolver(root, descriptors)
        for item in inputs:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").casefold()
            if role not in {"measurement", "background"}:
                continue
            source = resolver.source_name(item)
            if source is None:
                continue
            identity = resolver.identity(source)
            roles.setdefault(identity, set()).add(role)
            if role == "measurement":
                measurements.append(source)
            else:
                baselines.append(source)
        if not measurements:
            continue
        processing = payload.get("processing", {})
        if not isinstance(processing, dict):
            processing = {}
        assignment_present = False
        raw_assignments: object = None
        for container in (processing, payload):
            for key in ("drr_background_assignments", "background_assignments"):
                if key in container:
                    raw_assignments = container[key]
                    assignment_present = True
                    break
            if assignment_present:
                break
        if (
            not assignment_present
            and isinstance(processing.get("drr_background_selection"), dict)
            and "assignments" in processing["drr_background_selection"]
        ):
            raw_assignments = processing["drr_background_selection"]["assignments"]
            assignment_present = True
        assignment_valid = True
        member_assignments: list[DrrMeasurementAssignment] = []
        if assignment_present:
            if isinstance(raw_assignments, dict):
                entries = []
                for key, item in raw_assignments.items():
                    if not isinstance(key, str) or not isinstance(item, dict):
                        assignment_valid = False
                        break
                    declared = item.get("measurement", item.get("measurement_file"))
                    if declared is not None and declared != key:
                        assignment_valid = False
                        break
                    entry = dict(item)
                    entry.setdefault("measurement", key)
                    entries.append(entry)
            else:
                entries = raw_assignments
            if not isinstance(entries, (list, tuple)):
                assignment_valid = False
            else:
                for item in entries:
                    try:
                        if isinstance(item, dict):
                            has_mode = "baseline_mode" in item or "mode" in item
                            raw_files = item.get("baseline_files", item.get("background_files", ()))
                            # An assignment entry with no external members and
                            # no explicit mode is ambiguous; do not reinterpret
                            # it as a legacy Self-last recipe.
                            if not has_mode and not isinstance(raw_files, (list, tuple)):
                                raise ValueError("assignment mode is missing")
                            if not has_mode and not raw_files:
                                raise ValueError("assignment mode is missing")
                        parsed = DrrMeasurementAssignment.from_mapping(item)
                        measurement_source = resolver.assignment_source(
                            parsed.measurement_file, role="measurement"
                        )
                        baseline_sources = tuple(
                            resolver.assignment_source(source, role="background")
                            or source
                            for source in parsed.baseline_files
                        )
                        regions = tuple(DrrBackgroundRegion(
                            region.xmin_ev, region.xmax_ev,
                            tuple(resolver.assignment_source(source, role="background")
                                  or source for source in region.baseline_files),
                            region.baseline_which) for region in parsed.regions)
                        if measurement_source is None or any(not str(source).strip() for source in baseline_sources):
                            raise ValueError("assignment source is empty")
                        member_assignments.append(
                            DrrMeasurementAssignment(
                                measurement_file=measurement_source,
                                baseline_mode=parsed.baseline_mode,
                                baseline_files=baseline_sources,
                                baseline_which=parsed.baseline_which,
                                source_recipe=parsed.source_recipe or portable_source_name(root, metadata_path),
                                selection_reason=parsed.selection_reason,
                                regions=regions,
                            )
                        )
                    except (TypeError, ValueError):
                        assignment_valid = False
                        break
                if assignment_valid:
                    measurement_ids = [
                        resolver.identity(source)
                        for source in measurements
                    ]
                    assignment_ids = [
                        resolver.identity(item.measurement_file)
                        for item in member_assignments
                    ]
                    # The mapping is a complete keyed relation.  A partial,
                    # duplicate, or extra entry must never fall back to the
                    # legacy flat background union.
                    if (
                        len(assignment_ids) != len(set(assignment_ids))
                        or len(measurement_ids) != len(set(measurement_ids))
                        or set(assignment_ids) != set(measurement_ids)
                    ):
                        assignment_valid = False
        try:
            saved_time = float(metadata_path.stat().st_mtime)
        except OSError:
            saved_time = 0.0
        records.append(
            DrrSavedRecipe(
                measurement_files=tuple(measurements),
                baseline_files=tuple(baselines),
                baseline_selection=str(
                    processing.get("baseline_selection")
                    or ("External" if baselines else "Self (last frame)")
                ),
                baseline_which=str(processing.get("baseline_which") or "last"),
                metadata_path=str(metadata_path),
                saved_time=saved_time,
                member_assignments=tuple(member_assignments),
                assignment_metadata_present=assignment_present,
                assignment_metadata_valid=assignment_valid,
            )
        )
    return roles, records


def assess_background_gate_files(
    root: str | Path,
    sources: Sequence[str],
    *,
    tolerance: float = 1e-6,
) -> DrrBackgroundGateAssessment:
    profiles: list[DrrGateProfile] = []
    for source in sources:
        path = resolve_source_path(root, source)
        if path.suffix.lower() != ".csv":
            return DrrBackgroundGateAssessment(False, False, tuple(profiles))
        profiles.append(_background_gate_profile(path))
    all_constant = bool(profiles) and all(
        profile.varies is False and bool(profile.constant_values)
        for profile in profiles
    )
    if not all_constant:
        return DrrBackgroundGateAssessment(False, False, tuple(profiles))
    reference = profiles[0].constant_values
    same = all(
        len(profile.constant_values) == len(reference)
        and all(
            abs(float(value) - float(expected))
            <= tolerance * max(1.0, abs(float(value)), abs(float(expected)))
            for value, expected in zip(profile.constant_values, reference)
        )
        for profile in profiles[1:]
    )
    return DrrBackgroundGateAssessment(True, same, tuple(profiles))


def find_saved_drr_recipe(
    root: str | Path,
    measurement_files: Sequence[str],
) -> DrrSavedRecipe | None:
    """Return the newest exact saved recipe for a DRR measurement selection."""
    experiment_root = Path(root).resolve()
    metadata_root = experiment_root / "Processed Data" / "DRR"
    if not measurement_files or not metadata_root.is_dir():
        return None

    wanted = {
        str(resolve_source_path(experiment_root, source)).casefold()
        for source in measurement_files
    }
    _roles, records = _read_drr_metadata(experiment_root, require_drr_operation=True)
    matches: list[DrrSavedRecipe] = []
    for record in records:
        found = {
            str(resolve_source_path(experiment_root, source)).casefold()
            for source in record.measurement_files
        }
        if found != wanted:
            continue
        if record.assignment_metadata_present:
            if not record.assignment_metadata_valid or not record.member_assignments:
                continue
            signatures = {_drr_assignment_signature(item) for item in record.member_assignments}
            # A heterogeneous member mapping cannot be represented by this
            # legacy exact-recipe return type without flattening assignments
            # into a misleading common union.
            if len(signatures) != 1:
                continue
        matches.append(DrrSavedRecipe(
            measurement_files=record.measurement_files,
            baseline_files=record.baseline_files,
            baseline_selection=record.baseline_selection,
            baseline_which=record.baseline_which,
            metadata_path=record.metadata_path,
            saved_time=record.saved_time,
            member_assignments=record.member_assignments,
            assignment_metadata_present=record.assignment_metadata_present,
            assignment_metadata_valid=record.assignment_metadata_valid,
        ))
    return max(matches, key=lambda recipe: recipe.saved_time, default=None)


def _drr_assignment_signature(assignment: DrrMeasurementAssignment) -> tuple[object, ...]:
    return (
        assignment.baseline_mode,
        assignment.baseline_which,
        tuple(assignment.baseline_files),
        tuple(assignment.regions),
    )


_SPECTRAL_SAMPLES: ContextVar[OrderedDict | None] = ContextVar('drr_spectral_samples', default=None)
_SPECTRAL_SAMPLE_BUDGET = 32 * 1024 * 1024
_RESOLUTION_READS: ContextVar[OrderedDict | None] = ContextVar('drr_resolution_reads', default=None)
_RESOLUTION_READ_BUDGET = 8 * 1024 * 1024


def _remember_resolution_read(cache, key, value, size):
    if cache is None or size > _RESOLUTION_READ_BUDGET:
        return
    while cache and (len(cache) >= 64 or size + sum(entry[1] for entry in cache.values())
                     > _RESOLUTION_READ_BUDGET):
        cache.popitem(last=False)
    cache[key] = (value, size)


def _background_gate_profile(path):
    check_load_cancelled()
    source = Path(path).resolve()
    signature = _history_file_signature(source)
    key = ('gate', source, signature)
    cache = _RESOLUTION_READS.get()
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key][0]
    profile = inspect_csv_gate_profile(source, max_rows=None)
    check_load_cancelled()
    if cache is not None and signature is not None and signature == _history_file_signature(source):
        def tuple_bytes(value):
            return sys.getsizeof(value) + (sum(tuple_bytes(item) for item in value)
                                          if isinstance(value, tuple) else 0)
        size = sys.getsizeof(profile) + sum(tuple_bytes(value) for value in vars(profile).values())
        _remember_resolution_read(cache, key, profile, size)
    return profile


def _reuse_spectral_samples(function):
    """Share bounded reads within one resolution, never across load requests."""
    @wraps(function)
    def resolve(*args, **kwargs):
        token = _SPECTRAL_SAMPLES.set(OrderedDict())
        read_token = _RESOLUTION_READS.set(OrderedDict())
        try:
            return function(*args, **kwargs)
        finally:
            _RESOLUTION_READS.reset(read_token)
            _SPECTRAL_SAMPLES.reset(token)
    return resolve


@_reuse_spectral_samples
def resolve_drr_background_assignments(
    root: str | Path,
    catalog: Sequence[DrrSource],
    measurement_files: Sequence[str],
    *,
    explicit_baseline_files: Sequence[str] | None = None,
    explicit_baseline_mode: str | None = None,
    explicit_baseline_which: str = "last",
    explicit_regions: Sequence[DrrBackgroundRegion] = (),
    allow_guess: bool = True,
    saved_recipes: Sequence[DrrSavedRecipe] | None = None,
) -> DrrBackgroundResolution:
    """Resolve a concrete baseline for every selected measurement.

    Explicit UI choices are authoritative.  Otherwise the newest valid saved
    member association wins; equal-time conflicting records and incomplete
    records remain unresolved.  The fallback deliberately accepts only one
    high-confidence, exact-grid candidate per measurement.

    External recommendation workers can disable guessing and share one
    saved-recipes snapshot across independent per-measurement resolutions.
    """
    experiment_root = Path(root).resolve()
    selected = tuple(dict.fromkeys(str(item) for item in measurement_files if str(item).strip()))
    if not selected:
        return DrrBackgroundResolution(reason="No DRR measurements selected.")

    mode = str(explicit_baseline_mode or "").strip()
    explicit = explicit_baseline_files is not None or bool(mode) or bool(explicit_regions)
    if explicit:
        if not mode:
            mode = "External" if explicit_baseline_files else "Self (last frame)"
        if mode == "External" and not explicit_baseline_files:
            return DrrBackgroundResolution(
                reason="External DRR mode requires baseline files.",
                unresolved_measurements=selected,
            )
        try:
            assignment = DrrMeasurementAssignment(
                measurement_file=selected[0],
                baseline_mode=mode,
                baseline_files=tuple(explicit_baseline_files or ()),
                baseline_which=explicit_baseline_which,
                selection_reason="explicit user baseline selection",
                regions=tuple(explicit_regions),
            )
        except ValueError as exc:
            return DrrBackgroundResolution(reason=str(exc), unresolved_measurements=selected)
        assignments = tuple(
            DrrMeasurementAssignment(
                measurement_file=name,
                baseline_mode=assignment.baseline_mode,
                baseline_files=assignment.baseline_files,
                baseline_which=assignment.baseline_which,
                selection_reason=assignment.selection_reason,
                regions=assignment.regions,
            )
            for name in selected
        )
        missing = tuple(
            source for source in assignment.baseline_source_files
            if not resolve_source_path(experiment_root, source).is_file()
        )
        if missing:
            return DrrBackgroundResolution(
                reason=f"Explicit DRR baseline is unavailable: {', '.join(missing)}",
                unresolved_measurements=selected,
            )
        return DrrBackgroundResolution(
            assignments=assignments,
            numerical_path="common",
            reason="explicit user baseline selection",
        )

    if saved_recipes is None:
        _roles, records = _read_drr_metadata(experiment_root, require_drr_operation=True)
    else:
        records = saved_recipes
    records_by_measurement: dict[str, list[DrrSavedRecipe]] = {}
    for record in records:
        for source in record.measurement_files:
            identity = str(resolve_source_path(experiment_root, source)).casefold()
            records_by_measurement.setdefault(identity, []).append(record)

    assignments: list[DrrMeasurementAssignment] = []
    unresolved: list[str] = []
    reasons: list[str] = []
    for measurement in selected:
        check_load_cancelled()
        identity = str(resolve_source_path(experiment_root, measurement)).casefold()
        history = records_by_measurement.get(identity, [])
        assignment: DrrMeasurementAssignment | None = None
        if history:
            newest_time = max(record.saved_time for record in history)
            newest = [record for record in history if record.saved_time == newest_time]
            candidates: list[DrrMeasurementAssignment] = []
            if any(
                record.assignment_metadata_present and not record.assignment_metadata_valid
                for record in newest
            ):
                unresolved.append(measurement)
                reasons.append(f"malformed saved assignment for {measurement}")
                continue
            for record in newest:
                if not record.assignment_metadata_valid:
                    continue
                member = next(
                    (
                        item for item in record.member_assignments
                        if str(resolve_source_path(experiment_root, item.measurement_file)).casefold() == identity
                    ),
                    None,
                )
                if record.assignment_metadata_present and member is None:
                    continue
                if member is None:
                    mode_text = record.baseline_selection
                    if record.baseline_files or mode_text == "External":
                        mode_text = "External"
                    elif "first" in mode_text.casefold():
                        mode_text = "Self (first frame)"
                    else:
                        mode_text = "Self (last frame)"
                    try:
                        member = DrrMeasurementAssignment(
                            measurement_file=measurement,
                            baseline_mode=mode_text,
                            baseline_files=record.baseline_files,
                            baseline_which=record.baseline_which,
                            source_recipe=portable_source_name(experiment_root, record.metadata_path),
                            selection_reason="newest saved DRR recipe",
                        )
                    except ValueError:
                        continue
                else:
                    member = DrrMeasurementAssignment(
                        measurement_file=measurement,
                        baseline_mode=member.baseline_mode,
                        baseline_files=member.baseline_files,
                        baseline_which=member.baseline_which,
                        source_recipe=member.source_recipe,
                        selection_reason=member.selection_reason or "newest saved DRR member assignment",
                        regions=member.regions,
                    )
                candidates.append(member)
            if candidates:
                signatures = {_drr_assignment_signature(item) for item in candidates}
                if len(signatures) == 1:
                    assignment = candidates[0]
                    reasons.append("saved member assignment")
                else:
                    unresolved.append(measurement)
                    reasons.append(f"conflicting saved assignments for {measurement}")
            else:
                unresolved.append(measurement)
                reasons.append(f"invalid or incomplete saved assignment for {measurement}")
        elif not allow_guess:
            unresolved.append(measurement)
            reasons.append(f"no saved background for {measurement}")
        else:
            guess = guess_drr_background(experiment_root, catalog, [measurement])
            sufficient_data = False
            if guess is not None:
                try:
                    sample_energy, sample_spectra = _measurement_spectral_sample(
                        experiment_root, [measurement]
                    )
                    finite_counts = np.count_nonzero(np.isfinite(sample_spectra), axis=1)
                    sufficient_data = (
                        sample_energy.size >= 8
                        and finite_counts.size > 0
                        and float(np.nanmedian(finite_counts)) >= max(8, int(np.ceil(0.5 * sample_energy.size)))
                    )
                    if sufficient_data:
                        background_energy, background = _background_group_spectrum(
                            experiment_root, guess.baseline_files, guess.baseline_which
                        )
                        if not _same_spectral_grid(sample_energy, background_energy):
                            sufficient_data = False
                        else:
                            joint_finite = np.isfinite(background) & np.any(
                                np.isfinite(sample_spectra), axis=0
                            )
                            sufficient_data = (
                                int(np.count_nonzero(joint_finite))
                                >= max(8, int(np.ceil(0.5 * sample_energy.size)))
                            )
                except (OSError, ValueError):
                    sufficient_data = False
            if (
                guess is not None
                and sufficient_data
                and guess.confidence == "high"
                and guess.candidate_group_count == 1
                and guess.points_within_tolerance_percent is not None
                and guess.points_within_tolerance_percent >= 50.0
            ):
                try:
                    assignment = DrrMeasurementAssignment(
                        measurement_file=measurement,
                        baseline_mode="External",
                        baseline_files=guess.baseline_files,
                        baseline_which=guess.baseline_which,
                        selection_reason=guess.reason,
                    )
                    reasons.append("high-confidence exact-grid candidate")
                except ValueError:
                    assignment = None
            if assignment is None:
                unresolved.append(measurement)
                reasons.append(f"no unambiguous high-confidence baseline for {measurement}")

        if assignment is not None:
            missing = [
                source for source in assignment.baseline_source_files
                if not resolve_source_path(experiment_root, source).is_file()
            ]
            if missing:
                unresolved.append(measurement)
                reasons.append(f"recorded baseline missing for {measurement}")
            else:
                assignments.append(assignment)

    if unresolved:
        return DrrBackgroundResolution(
            reason="; ".join(dict.fromkeys(reasons)),
            unresolved_measurements=tuple(dict.fromkeys(unresolved)),
            # Only a selection with no saved history and no accepted external
            # assignments can use the UI's default Self recipe as a fallback.
            self_fallback_allowed=not assignments and not any(
                records_by_measurement.get(str(resolve_source_path(experiment_root, name)).casefold())
                for name in selected
            ),
        )
    signatures = {_drr_assignment_signature(item) for item in assignments}
    return DrrBackgroundResolution(
        assignments=tuple(assignments),
        numerical_path="common" if len(signatures) == 1 else "heterogeneous",
        reason="; ".join(dict.fromkeys(reasons)),
    )


def guess_drr_background(
    root: str | Path,
    catalog: Sequence[DrrSource],
    measurement_files: Sequence[str],
) -> DrrBackgroundGuess | None:
    """Choose the unmodified background group that best overlaps the raw data.

    Automatic selection is deliberately conservative: measurement and
    background spectra must use the same sampled photon-energy grid.  No
    rescaling, offset correction, fitting, or interpolation is performed.
    Time proximity is used only after the raw-intensity comparison.
    """
    selected = set(measurement_files)
    measurements = [source for source in catalog if source.source in selected]
    if not measurements or {source.source for source in measurements} != selected:
        return None
    centers = [
        float(source.wavelength_center_nm)
        for source in measurements
        if source.wavelength_center_nm is not None
    ]
    if len(centers) != len(measurements) or any(
        not wavelength_centers_match(centers[0], center)
        for center in centers[1:]
    ):
        return None
    measurement_time = min(source.modified_time for source in measurements)
    measurement_sessions = {source.session_date for source in measurements}
    measurement_folders = {str(Path(source.source).parent).casefold() for source in measurements}
    try:
        measurement_energy, measurement_spectra = _measurement_spectral_sample(
            root, measurement_files
        )
    except (OSError, ValueError):
        return None

    compatible = []
    for source in catalog:
        if not source.is_background or Path(source.source).suffix.lower() != ".csv":
            continue
        if not _conditions_compatible(measurements, source):
            continue
        if source.wavelength_center_nm is None or not wavelength_centers_match(
            centers[0], source.wavelength_center_nm
        ):
            continue
        compatible.append(source)

    scored: list[tuple[tuple[float, float, int, int, float], DrrSourceGroup, tuple[str, ...], str, str, tuple[float, float, float]]] = []
    for group in group_drr_sources(compatible):
        files = [source.source for source in group.files]
        gate = assess_background_gate_files(root, files)
        if gate.all_constant and gate.same_constant_values:
            chosen = tuple(files)
            which = "all"
            gate_reason = "constant matching gates; averaging all frames and files"
        elif gate.all_constant:
            # Multiple constant gate values in one candidate group are
            # competing acquisitions.  Selecting the newest one would hide
            # ambiguity and can pair a measurement with the wrong point.
            continue
        else:
            chosen = tuple(files)
            which = "last"
            gate_reason = "gate varies; using the last frame from each file"
        try:
            background_energy, background = _background_group_spectrum(
                root, chosen, which
            )
        except (OSError, ValueError):
            continue
        if not _same_spectral_grid(measurement_energy, background_energy):
            continue
        metrics = _raw_spectrum_overlap_metrics(measurement_spectra, background)
        if metrics is None:
            continue
        difference_percent, correlation, within_percent = metrics
        time_gap = abs(measurement_time - group.modified_time)
        same_session_penalty = 0 if group.session_date in measurement_sessions else 1
        same_folder_penalty = 0 if any(
            str(Path(source.source).parent).casefold() in measurement_folders
            for source in group.files
        ) else 1
        # Intensity overlap is primary. Session/folder and time only break close calls.
        rank = (
            difference_percent,
            -correlation,
            same_session_penalty,
            same_folder_penalty,
            time_gap,
        )
        scored.append((rank, group, chosen, which, gate_reason, metrics))

    if not scored:
        return None
    scored.sort(key=lambda item: item[0])
    _rank, best_group, chosen, which, gate_reason, metrics = scored[0]
    difference_percent, correlation, within_percent = metrics
    gap = abs(measurement_time - best_group.modified_time)
    confidence = (
        "high" if difference_percent <= 5.0 and correlation >= 0.98
        else "medium" if difference_percent <= 15.0 and correlation >= 0.90
        else "low"
    )
    return DrrBackgroundGuess(
        baseline_files=chosen,
        baseline_which=which,
        reason=(
            f"best raw-spectrum overlap among {len(scored)} exact-grid background "
            f"group{'s' if len(scored) != 1 else ''} at {centers[0]:g} nm; "
            f"median intensity difference {difference_percent:.2f}%, "
            f"shape correlation {correlation:.4f}; {gate_reason}"
        ),
        time_gap_seconds=gap,
        intensity_difference_percent=difference_percent,
        shape_correlation=correlation,
        points_within_tolerance_percent=within_percent,
        confidence=confidence,
        candidate_group_count=len(scored),
    )


def _same_spectral_grid(first: np.ndarray, second: np.ndarray) -> bool:
    first = np.asarray(first, dtype=float).ravel()
    second = np.asarray(second, dtype=float).ravel()
    return (
        first.shape == second.shape
        and first.size >= 2
        and np.all(np.isfinite(first))
        and np.all(np.isfinite(second))
        and np.allclose(first, second, rtol=1e-7, atol=1e-10)
    )


def _read_csv_spectral_sample(
    path: str | Path, *, max_frames: int | None
) -> tuple[np.ndarray, np.ndarray]:
    check_load_cancelled()
    cache = _SPECTRAL_SAMPLES.get()
    source = Path(path).resolve()
    signature = _history_file_signature(source)
    key = (source, signature, max_frames)
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key]
    result = _read_csv_spectral_sample_uncached(source, max_frames=max_frames)
    check_load_cancelled()
    if cache is not None and signature == _history_file_signature(source):
        size = sum(array.nbytes for array in result)
        if size <= _SPECTRAL_SAMPLE_BUDGET:
            while cache and (len(cache) >= 64 or size + sum(
                    array.nbytes for pair in cache.values() for array in pair) > _SPECTRAL_SAMPLE_BUDGET):
                cache.popitem(last=False)
            cache[key] = result
    return result


def _read_csv_spectral_sample_uncached(
    path: str | Path, *, max_frames: int | None
) -> tuple[np.ndarray, np.ndarray]:
    """Read an original spectral grid and a deterministic sample of raw frames."""
    source = Path(path)
    with source.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        first_line = next((line for line in handle if line.strip()), "")
        if not first_line:
            raise ValueError(f"Empty DRR file: {source.name}")
        delimiter = max((",", "\t", ";"), key=first_line.count)
        first_row = next(csv.reader([first_line], delimiter=delimiter), [])
        header_is_text = any(_as_float(token) is None for token in first_row)
        if header_is_text:
            spectral_indices = [
                index for index, token in enumerate(first_row)
                if parse_spectral_column_name(token) is not None
            ]
            spectral_axis = np.asarray(
                [float(parse_spectral_column_name(first_row[index])) for index in spectral_indices],
                float,
            )
            rows = csv.reader(handle, delimiter=delimiter)
        else:
            numeric_header = np.asarray(
                [np.nan if _as_float(token) is None else float(_as_float(token)) for token in first_row],
                float,
            )
            starts = np.flatnonzero(np.isfinite(numeric_header) & (numeric_header > 50.0))
            start = int(starts[0]) if starts.size else 4
            spectral_indices = list(range(start, len(first_row)))
            spectral_axis = numeric_header[start:]
            rows = csv.reader(handle, delimiter=delimiter)
        if spectral_axis.size < 2:
            raise ValueError(f"No usable spectral grid in {source.name}")

        sampled: list[np.ndarray] = []
        seen = 0
        rng = random.Random(0)
        for row in rows:
            check_load_cancelled()
            values = [
                _as_float(row[index]) if index < len(row) else None
                for index in spectral_indices
            ]
            frame = np.asarray(
                [np.nan if value is None else float(value) for value in values], float
            )
            if frame.size != spectral_axis.size or np.count_nonzero(np.isfinite(frame)) < 2:
                continue
            seen += 1
            if max_frames is None or len(sampled) < max_frames:
                sampled.append(frame)
            else:
                replacement = rng.randrange(seen)
                if replacement < max_frames:
                    sampled[replacement] = frame
        if not sampled:
            raise ValueError(f"No usable spectra in {source.name}")

    energy = 1240.0 / spectral_axis if float(np.nanmedian(spectral_axis)) > 20.0 else spectral_axis.copy()
    order = np.argsort(energy)
    return np.asarray(energy[order], float), np.asarray(sampled, float)[:, order]


def _measurement_spectral_sample(
    root: str | Path, sources: Sequence[str]
) -> tuple[np.ndarray, np.ndarray]:
    energy0: np.ndarray | None = None
    samples: list[np.ndarray] = []
    per_file_limit = max(8, 64 // max(1, len(sources)))
    for source in sources:
        energy, spectra = _read_csv_spectral_sample(
            resolve_source_path(root, source), max_frames=per_file_limit
        )
        if energy0 is None:
            energy0 = energy
        elif not _same_spectral_grid(energy0, energy):
            raise ValueError("Selected measurements do not use one exact spectral grid.")
        samples.append(spectra)
    if energy0 is None or not samples:
        raise ValueError("No measurement spectra available.")
    return energy0, np.concatenate(samples, axis=0)


def _background_file_spectrum(path, which):
    """Retain the compact reduction even when its raw matrix exceeds the sample budget."""
    check_load_cancelled()
    source = Path(path).resolve()
    signature = _history_file_signature(source)
    key = ('spectrum', source, signature, which)
    cache = _RESOLUTION_READS.get()
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key][0]
    energy, spectra = _read_csv_spectral_sample(source, max_frames=None)
    vector = (spectra[0] if which == 'first' else spectra[-1] if which == 'last'
              else np.nanmean(spectra, axis=0))
    # A first/last-row view would keep the entire large matrix alive.
    result = energy.copy(), np.asarray(vector, float).copy()
    check_load_cancelled()
    if cache is not None and signature is not None and signature == _history_file_signature(source):
        _remember_resolution_read(cache, key, result, sum(array.nbytes for array in result))
    return result


def _background_group_spectrum(
    root: str | Path, sources: Sequence[str], which: str
) -> tuple[np.ndarray, np.ndarray]:
    energy0: np.ndarray | None = None
    per_file: list[np.ndarray] = []
    for source in sources:
        energy, spectrum = _background_file_spectrum(resolve_source_path(root, source), which)
        if energy0 is None:
            energy0 = energy
        elif not _same_spectral_grid(energy0, energy):
            raise ValueError("Background group does not use one exact spectral grid.")
        per_file.append(spectrum)
    if energy0 is None or not per_file:
        raise ValueError("No background spectra available.")
    return energy0, np.nanmean(np.stack(per_file, axis=0), axis=0)


def _raw_spectrum_overlap_metrics(
    measurement_spectra: np.ndarray, background: np.ndarray
) -> tuple[float, float, float] | None:
    differences: list[float] = []
    correlations: list[float] = []
    within: list[float] = []
    background = np.asarray(background, float).ravel()
    for spectrum in np.asarray(measurement_spectra, float):
        valid = np.isfinite(spectrum) & np.isfinite(background)
        if np.count_nonzero(valid) < 3:
            continue
        measured = np.asarray(spectrum[valid], float)
        baseline = background[valid]
        intensity_scale = float(np.nanmedian(np.abs(measured)))
        if not np.isfinite(intensity_scale) or intensity_scale <= 1e-12:
            continue
        residual = np.abs(measured - baseline)
        differences.append(100.0 * float(np.nanmedian(residual)) / intensity_scale)
        tolerance = np.maximum(0.05 * np.abs(measured), 0.005 * intensity_scale)
        within.append(100.0 * float(np.mean(residual <= tolerance)))
        if np.nanstd(measured) <= 1e-12 or np.nanstd(baseline) <= 1e-12:
            correlations.append(1.0 if np.allclose(measured, baseline) else 0.0)
        else:
            correlation = float(np.corrcoef(measured, baseline)[0, 1])
            correlations.append(correlation if np.isfinite(correlation) else -1.0)
    if not differences:
        return None
    return (
        float(np.nanmedian(differences)),
        float(np.nanmedian(correlations)),
        float(np.nanmedian(within)),
    )


def _known_acquisition_conditions(name: str) -> dict[str, str]:
    """Extract only unambiguous condition tokens used for auto matching."""
    stem = Path(name).stem
    conditions: dict[str, str] = {}
    temp = re.search(r"(?<![A-Za-z0-9])(?P<value>\d+(?:[pP.]\d+)?)K(?:_|-|$|[A-Za-z])", stem, re.IGNORECASE)
    if temp:
        conditions["temperature"] = temp.group("value").replace("p", ".").replace("P", ".")
    # Instrument exports use point tokens such as p3n1, p3n2, p5n21 and pe;
    # retaining the complete token prevents p3n1/p3n2 from collapsing into
    # the same apparent point.
    point = re.search(
        r"(?<![A-Za-z0-9])(?P<value>(?:pt|point|spot|position|p)[A-Za-z0-9]+)(?![A-Za-z0-9])",
        stem,
        re.IGNORECASE,
    )
    if point:
        conditions["point"] = point.group("value").casefold()
    exposure = re.search(
        r"(?<![A-Za-z0-9])(?P<value>\d+(?:[pP.]\d+)?)\s*(?P<unit>ms|us|μs|µs|s)"
        r"\s*(?P<accum>x\s*\d+)?(?![A-Za-z0-9])",
        stem,
        re.IGNORECASE,
    )
    if exposure:
        value = exposure.group("value").replace("p", ".").replace("P", ".")
        unit = exposure.group("unit").casefold().replace("μ", "u").replace("µ", "u")
        accum = exposure.group("accum")
        suffix = f"x{re.sub(r'\s+', '', accum[1:])}" if accum else ""
        conditions["exposure"] = f"{value}{unit}{suffix}"
    return conditions


def _conditions_compatible(measurements: Sequence[DrrSource], candidate: DrrSource) -> bool:
    known: dict[str, set[str]] = {}
    for source in measurements:
        for key, value in _known_acquisition_conditions(source.filename).items():
            known.setdefault(key, set()).add(value)
    if any(len(values) > 1 for values in known.values()):
        return False
    candidate_conditions = _known_acquisition_conditions(candidate.filename)
    return all(
        candidate_conditions.get(key) in values
        for key, values in known.items()
    )


def _as_float(value: str) -> float | None:
    try:
        result = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def inspect_csv_gate_profile(
    path: str | Path,
    *,
    max_rows: int | None = 32,
) -> DrrGateProfile:
    """Return gate variation, frame count, gate grid, and spectral axis.

    Callers that need a cheap preview can retain the default row limit.  The
    catalog passes ``max_rows=None`` so frame counts and acquisition grids are
    complete; the result is cached by file size and modification timestamp.
    """
    source = Path(path)
    try:
        with source.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            lines = (line for line in handle if line.strip())
            if max_rows is not None:
                lines = islice(lines, max(1, max_rows + 1))
            first = next(lines, None)
            if first is None:
                return DrrGateProfile(None, 0)
            delimiter = max((",", "\t", ";"), key=first.count)
            # csv.reader consumes continuation lines from the same iterator.
            header = next(csv.reader(chain((first,), lines), delimiter=delimiter))
            profile = _inspect_csv_gate_rows(tuple(header), lines, delimiter)
            if max_rows is None and extract_wavelength_center_nm(source.name) is None:
                # The catalog needs the first physical line, including for
                # numeric headers whose center uses a different column range.
                center = inspect_csv_wavelength_center(source, first_line=first)
                profile = replace(profile, spectral_center_nm=center)
            return profile
    except OSError:
        return DrrGateProfile(None, None)


@lru_cache(maxsize=32)
def _csv_gate_header(header: tuple[str, ...]):
    header_values = [_as_float(value) for value in header]
    header_is_text = any(value is None for value in header_values)
    if header_is_text:
        normalized = [re.sub(r"[^a-z0-9]+", "", str(value).casefold()) for value in header]
        gate_indices = [
            index
            for index, name in enumerate(normalized)
            if name.startswith(("vbg", "vtg", "vbias"))
            or name in {"gate", "gatev", "field", "efield", "doping"}
        ]
        named_values = [parse_spectral_column_name(value) for value in header]
        spectral_indices = [
            index for index, value in enumerate(named_values) if value is not None
        ]
        spectral_grid = tuple(named_values[index] for index in spectral_indices)
        gate_labels = tuple(str(header[index]).strip() for index in gate_indices)
    else:
        gate_indices = [index for index in (0, 1) if index < len(header)]
        spectral_indices = [
            index for index, value in enumerate(header_values)
            if value is not None and value > 50.0
        ]
        spectral_grid = tuple(header_values[index] for index in spectral_indices)
        gate_labels = tuple(f"gate {index + 1}" for index in range(len(gate_indices)))
    return tuple(gate_indices), tuple(spectral_indices), spectral_grid, gate_labels


@lru_cache(maxsize=32)
def _plain_spectral_tail(delimiter: str, size: int) -> re.Pattern:
    # The supported mantissa and exponent bounds guarantee finiteness.
    # Quoted fields, longer exponents and other float syntax use the CSV path.
    number = r"[+-]?[0-9]{1,32}+(?:\.[0-9]{0,32}+)?(?:[eE][+-]?[0-9]{1,2}+)?"
    return re.compile(rf"(?:{number}{re.escape(delimiter)}){{{size - 1}}}+{number}")


def _csv_gate_spectral_rows(lines, delimiter, gate_indices, spectral_indices, header_size):
    def inspect(row):
        gates = tuple(row[index] if index < len(row) else "" for index in gate_indices)
        if not spectral_indices:
            return gates, True
        if spectral_indices[-1] >= len(row):
            return gates, False
        try:
            values = row[spectral_slice] if spectral_slice is not None else (row[i] for i in spectral_indices)
            return gates, all(map(math.isfinite, map(float, values)))
        except (TypeError, ValueError):
            return gates, False

    spectral_slice = None
    if spectral_indices and spectral_indices[-1] - spectral_indices[0] + 1 == len(spectral_indices):
        spectral_slice = slice(spectral_indices[0], spectral_indices[-1] + 1)
    if spectral_slice is None or spectral_slice.stop != header_size or any(
        index >= spectral_slice.start for index in gate_indices
    ):
        for row in csv.reader(lines, delimiter=delimiter):
            check_load_cancelled()
            yield inspect(row)
        return

    # A fully populated, unquoted spectral tail can be checked in one pass
    # without allocating CSV fields or converting values we would discard.
    start = spectral_slice.start
    matches = _plain_spectral_tail(delimiter, len(spectral_indices)).fullmatch
    field_limit = csv.field_size_limit()
    validated_shape = None
    for line in lines:
        check_load_cancelled()
        if len(line) <= field_limit and '"' not in line:
            unquoted = line.rstrip("\r\n")
            parts = unquoted.split(delimiter, start)
            if len(parts) == start + 1:
                # Rows written at the same precision often have identical digit
                # positions. Different digits in that shape are still finite.
                shape = parts[-1].translate(_NORMALIZE_ASCII_DIGITS)
                if shape == validated_shape or matches(shape):
                    validated_shape = shape
                    yield tuple(parts[index] for index in gate_indices), True
                    continue
            row = unquoted.split(delimiter)
        else:
            row = next(csv.reader(chain((line,), lines), delimiter=delimiter))
        yield inspect(row)


def _inspect_csv_gate_rows(header, lines, delimiter) -> DrrGateProfile:
    """Retain gate columns and validate all spectrum cells."""
    gate_indices, spectral_indices, spectral_grid, gate_labels = _csv_gate_header(header)
    data_rows, complete_spectra = [], []
    for gates, complete in _csv_gate_spectral_rows(lines, delimiter, gate_indices, spectral_indices, len(header)):
        data_rows.append(gates)
        complete_spectra.append(complete)
    if not data_rows:
        return DrrGateProfile(None, 0)
    gate_indices = list(range(len(gate_indices)))

    # Some instrument exports include declared gate channels that are not
    # wired for a particular sweep (for example Vbias_set/Vbias_meas).  Empty
    # channels must not make an otherwise complete ordered gate grid appear
    # malformed.  Keep partially populated channels so missing values still
    # block automatic compatibility below.
    populated_gate_indices = [
        index
        for index in gate_indices
        if any(index < len(row) and str(row[index]).strip() for row in data_rows)
    ]
    if len(populated_gate_indices) != len(gate_indices):
        gate_labels = tuple(gate_labels[index] for index in populated_gate_indices)
        gate_indices = populated_gate_indices

    if not gate_indices:
        return DrrGateProfile(None, len(data_rows))
    varied = False
    found_gate_values = False
    constant_values: list[float] = []
    gate_grid: list[tuple[float, ...]] = []
    grid_complete = True
    for row, spectrum_complete in zip(data_rows, complete_spectra):
        values = tuple(
            float(_as_float(row[index]))
            for index in gate_indices
            if index < len(row) and _as_float(row[index]) is not None
        )
        if len(values) != len(gate_indices):
            grid_complete = False
            continue
        if not spectrum_complete:
            grid_complete = False
            continue
        if values:
            gate_grid.append(values)
    for index in gate_indices:
        values = [value for row in data_rows if index < len(row) for value in [_as_float(row[index])] if value is not None]
        if not values:
            continue
        found_gate_values = True
        constant_values.append(statistics.fmean(values))
        if max(values) - min(values) > 1e-9 * max(1.0, abs(min(values)), abs(max(values))):
            varied = True
    direction = ""
    if gate_grid and len(gate_grid[0]) >= 1 and len(gate_grid) > 1:
        directions: list[str] = []
        for column in range(len(gate_grid[0])):
            values = [row[column] for row in gate_grid]
            if all(second > first for first, second in zip(values, values[1:])):
                directions.append("increasing")
            elif all(second < first for first, second in zip(values, values[1:])):
                directions.append("decreasing")
            elif all(second == first for first, second in zip(values, values[1:])):
                directions.append("constant")
            else:
                directions.append("mixed")
        direction = ", ".join(
            f"{gate_labels[index] if index < len(gate_labels) else f'gate {index + 1}'} {value}"
            for index, value in enumerate(directions)
        )
    return DrrGateProfile(
        varied if found_gate_values else None,
        len(data_rows),
        tuple(constant_values) if found_gate_values and not varied else (),
        tuple(gate_grid),
        spectral_grid,
        direction,
        tuple(
            (min(row[index] for row in gate_grid), max(row[index] for row in gate_grid))
            for index in range(len(gate_indices))
        ) if gate_grid else (),
        gate_labels,
        grid_complete and bool(spectral_grid),
    )


def inspect_csv_gate(
    path: str | Path,
    *,
    max_rows: int | None = 32,
    include_profile: bool = False,
) -> tuple[bool | None, int | None] | DrrGateProfile:
    profile = inspect_csv_gate_profile(path, max_rows=max_rows)
    return profile if include_profile else (profile.varies, profile.frame_count)


def _processed_measurement_paths(root: Path) -> set[str]:
    roles, _records = _read_drr_metadata(root)
    return {
        identity for identity, values in roles.items() if "measurement" in values
    }


_COMPOSITE_FIELD = "composite_background"
_COMPOSITE_REASON = "saved composite background"


def _inspection_metadata(path: Path, profile: DrrGateProfile) -> dict[str, object]:
    named_center = extract_wavelength_center_nm(path.name)
    spectral_center = profile.spectral_center_nm
    return {
        "gate_varies": profile.varies, "frame_count": profile.frame_count,
        "gate_grid": profile.gate_grid, "spectral_grid": profile.spectral_grid,
        "gate_direction": profile.gate_direction, "gate_ranges": profile.gate_ranges,
        "gate_labels": profile.gate_labels, "grid_complete": profile.grid_complete,
        "wavelength_center_nm": named_center if named_center is not None else spectral_center,
        "wavelength_center_source": ("filename" if named_center is not None
                                     else "spectral axis" if spectral_center is not None else ""),
    }


def _cache_inspection(cache, path, signature, metadata, *, identity=None):
    if cache is None:
        return
    try:
        stat = path.stat()
    except OSError:
        return
    # Do not certify a profile read across an acquisition append/replacement.
    if (stat.st_mtime_ns, stat.st_size) == signature:
        cache.put(identity or str(resolve_path(path)).casefold(), modified_ns=signature[0],
                  size_bytes=signature[1], metadata=metadata)


def discover_drr_sources(
    root: str | Path,
    *,
    cache: DrrSourceCache | None = None,
    include_history: bool = True,
    include_all: bool = False,
    parallel_inspection: bool = False,
    source_paths: Sequence[Path] | None = None,
) -> list[DrrSource]:
    """Discover DRR files, reusing unchanged per-file inspections when possible."""
    experiment_root = Path(root).resolve()
    if not experiment_root.is_dir():
        if cache is not None:
            cache.clear()
        return []
    candidates = (drr_source_paths(experiment_root, include_all=include_all)
                  if source_paths is None else list(source_paths))

    profiles = {}
    signatures = {}
    if parallel_inspection:
        for path in candidates:
            check_load_checkpoint()
            if path.suffix.lower() != '.csv':
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            identity = str(resolve_path(path)).casefold()
            if cache is None or cache.get(identity, modified_ns=stat.st_mtime_ns,
                                          size_bytes=stat.st_size) is None:
                signatures[path] = stat.st_mtime_ns, stat.st_size
        # Spawn/import costs outweigh any benefit for small refreshes.
        if len(signatures) >= 32 and sum(s[1] for s in signatures.values()) >= 32 * 1024**2:
            from core.drr_inspection_pool import inspect_csv_profiles
            def completed(path, profile):
                if cache is not None:
                    _cache_inspection(cache, path, signatures[path], _inspection_metadata(path, profile))
            profiles = inspect_csv_profiles(signatures, on_profile=completed)

    inspected: list[dict] = []
    seen: set[str] = set()
    for path in candidates:
        check_load_checkpoint()
        if path.suffix.lower() not in SUPPORTED_DRR_SUFFIXES:
            continue
        resolved = resolve_path(path)
        identity = str(resolved).casefold()
        if identity in seen:
            continue
        seen.add(identity)
        try:
            stat = path.stat()
            modified = float(stat.st_mtime)
            size_bytes = int(stat.st_size)
            modified_ns = int(getattr(stat, "st_mtime_ns", round(modified * 1e9)))
        except OSError:
            modified = 0.0
            size_bytes = 0
            modified_ns = 0
        cached = (
            cache.get(identity, modified_ns=modified_ns, size_bytes=size_bytes)
            if cache is not None
            else None
        )
        fresh = cached is None
        if fresh:
            profile = profiles.pop(path, None) if signatures.get(path) == (modified_ns, size_bytes) else None
            profile = profile if profile is not None else (
                inspect_csv_gate(path, max_rows=None, include_profile=True)
                if path.suffix.lower() == ".csv"
                else DrrGateProfile(None, None)
            )
            cached = _inspection_metadata(path, profile)
        if type(cached.get(_COMPOSITE_FIELD)) is not bool:
            # The marker is a header property of this exact file version, so it
            # is kept with the inspection instead of reopening every CSV after
            # each restart.
            from core.drr_composite_background import is_composite_background
            cached = {**cached, _COMPOSITE_FIELD: path.suffix.lower() == ".csv" and is_composite_background(path)}
            fresh = True
        if fresh:
            _cache_inspection(cache, path, (modified_ns, size_bytes), cached, identity=identity)
        inspected.append(
            {
                "path": path,
                "identity": identity,
                "source_name": _portable_resolved_source_name(experiment_root, resolved),
                "modified": modified,
                "size_bytes": size_bytes,
                **cached,
            }
        )

    if cache is not None and source_paths is None:
        cache.retain(seen)

    return _assemble_drr_sources(experiment_root, inspected, include_history=include_history)


def preview_drr_sources(root: str | Path, *, include_all: bool = False,
                        cache: DrrSourceCache | None = None) -> list[DrrSource]:
    """List identities, retaining validated summaries for unchanged files."""
    experiment_root = Path(root).resolve()
    inspected = []
    stats = {}
    for path in drr_source_paths(experiment_root, include_all=include_all, stats=stats):
        check_load_cancelled()
        if path.suffix.lower() not in SUPPORTED_DRR_SUFFIXES:
            continue
        try:
            stat = stats.get(path) or path.stat()
        except OSError:
            continue
        resolved = resolve_path(path)
        identity = str(resolved).casefold()
        source_name = _portable_resolved_source_name(experiment_root, resolved)
        center = extract_wavelength_center_nm(path.name)
        cached = (cache.get(identity, modified_ns=stat.st_mtime_ns,
                            size_bytes=stat.st_size) if cache is not None else None)
        inspected.append(dict(path=path, identity=identity, source_name=source_name,
                              modified=stat.st_mtime, size_bytes=stat.st_size,
                              **(cached if cached is not None else dict(gate_varies=None, frame_count=None,
                              wavelength_center_nm=center,
                              wavelength_center_source='filename' if center is not None else ''))))
    return _assemble_drr_sources(experiment_root, inspected, include_history=False)


def refresh_drr_source_history(root: str | Path, sources: Sequence[DrrSource]) -> list[DrrSource]:
    """Reapply current saved roles and links without reading measurement contents.

    Recompute classification from raw inspection fields, including when a previous
    history overlay is supplied, so deleting or correcting metadata cannot stick.
    """
    experiment_root = Path(root).resolve()
    inspected = []
    for source in sources:
        path = resolve_source_path(experiment_root, source.source)
        inspected.append({
            "path": path, "identity": str(path).casefold(),
            "source_name": _portable_resolved_source_name(experiment_root, path),
            "modified": source.modified_time, "size_bytes": source.size_bytes,
            # Only a marked header yields this reason, whatever history says.
            _COMPOSITE_FIELD: source.classification_reason == _COMPOSITE_REASON,
            **{name: getattr(source, name) for name in (
                "gate_varies", "frame_count", "gate_grid", "spectral_grid",
                "gate_direction", "gate_ranges", "gate_labels", "grid_complete",
                "wavelength_center_nm", "wavelength_center_source")},
        })
    return _assemble_drr_sources(experiment_root, inspected, include_history=True)


def _assemble_drr_sources(experiment_root: Path, inspected: list[dict], *, include_history: bool) -> list[DrrSource]:
    from core.drr_composite_background import is_composite_background
    metadata_roles, metadata_records = _read_drr_metadata(experiment_root) if include_history else ({}, [])
    processed_paths = {
        identity for identity, values in metadata_roles.items() if "measurement" in values
    }
    identities: dict[object, str] = {}

    def source_identity(name) -> str:
        # Records name the same few sources many times within this assembly.
        found = identities.get(name)
        if found is None:
            found = identities[name] = str(resolve_source_path(experiment_root, name)).casefold()
        return found

    metadata_links: dict[str, list[DrrSavedRecipe]] = {}
    for record in metadata_records:
        for measurement in record.measurement_files:
            metadata_links.setdefault(source_identity(measurement), []).append(record)
    csv_sizes = [item["size_bytes"] for item in inspected if item["path"].suffix.lower() == ".csv" and item["size_bytes"] > 0]
    frame_counts = [item["frame_count"] for item in inspected if item["frame_count"] is not None and item["frame_count"] > 0]
    median_size = float(statistics.median(csv_sizes)) if csv_sizes else 0.0
    median_frames = float(statistics.median(frame_counts)) if frame_counts else 0.0

    sources: list[DrrSource] = []
    for item in inspected:
        path = item["path"]
        source_roles = tuple(sorted(metadata_roles.get(item["identity"], ())))
        metadata_role = (
            "measurement" if "measurement" in source_roles
            else "background" if "background" in source_roles
            else ""
        )
        named_background = is_background_name(path.name)
        small_size = median_size > 0 and item["size_bytes"] <= 0.35 * median_size
        small_frames = (
            item["frame_count"] is not None
            and item["frame_count"] <= max(3, int(0.25 * median_frames))
        )
        composite = item.get(_COMPOSITE_FIELD)
        if type(composite) is not bool:
            composite = path.suffix.lower() == ".csv" and is_composite_background(path)
        if composite:
            classification = "background"
            reason = _COMPOSITE_REASON
            metadata_role = "background"
        elif metadata_role == "measurement":
            classification = "measurement"
            reason = "saved metadata role: measurement"
        elif metadata_role == "background":
            classification = "background"
            reason = "saved metadata role: background"
        elif named_background:
            classification = "background"
            reason = "background keyword in filename"
        elif item["gate_varies"] is False and (small_size or small_frames):
            classification = "likely_background"
            reasons = ["gate does not vary"]
            if small_size:
                reasons.append("file is unusually small")
            if small_frames:
                reasons.append("few frames")
            reason = "; ".join(reasons)
        elif item["gate_varies"] is False:
            classification = "review"
            reason = "gate does not vary, but file size/frame count is not unusually small"
        else:
            classification = "measurement"
            reason = "gate varies" if item["gate_varies"] is True else "no background indicators found"
        is_background = classification in {"background", "likely_background"}
        links = metadata_links.get(item["identity"], [])
        linked_values: list[str] = []
        for record in links:
            if record.assignment_metadata_present:
                if not record.assignment_metadata_valid:
                    continue
                member = next(
                    (
                        assignment for assignment in record.member_assignments
                        if source_identity(assignment.measurement_file) == item["identity"]
                    ),
                    None,
                )
                if member is None:
                    continue
                linked_values.extend(member.baseline_source_files)
            else:
                # Legacy metadata has one common recipe, so its union remains
                # the only available provenance representation.
                linked_values.extend(record.baseline_files)
        linked_backgrounds = tuple(dict.fromkeys(linked_values))
        saved_modes = tuple(dict.fromkeys(record.baseline_selection for record in links))
        sources.append(
            DrrSource(
                source=item["source_name"],
                filename=path.name,
                group_key=measurement_group_key(path.name),
                session_date=datetime.fromtimestamp(item["modified"]).strftime("%Y-%m-%d") if item["modified"] else "Unknown date",
                modified_time=item["modified"],
                is_background=is_background,
                processed=item["identity"] in processed_paths,
                classification=classification,
                classification_reason=reason,
                gate_varies=item["gate_varies"],
                frame_count=item["frame_count"],
                size_bytes=item["size_bytes"],
                wavelength_center_nm=item["wavelength_center_nm"],
                wavelength_center_source=item["wavelength_center_source"],
                metadata_role=metadata_role,
                linked_backgrounds=linked_backgrounds,
                saved_baseline_modes=saved_modes,
                gate_grid=item.get("gate_grid", ()),
                spectral_grid=item.get("spectral_grid", ()),
                gate_direction=item.get("gate_direction", ""),
                gate_ranges=item.get("gate_ranges", ()),
                gate_labels=item.get("gate_labels", ()),
                grid_complete=bool(item.get("grid_complete", False)),
            )
        )
    return sorted(sources, key=lambda item: (-item.modified_time, item.filename.casefold()))


def _same_drr_acquisition_grid(first: DrrSource, second: DrrSource) -> bool:
    """Use the same full-grid check for picker groups and automatic repeats."""
    if any(not item.grid_complete or not item.gate_grid or len(item.spectral_grid) < 2
           for item in (first, second)):
        return False
    if tuple(label.strip().casefold() for label in first.gate_labels) != tuple(
        label.strip().casefold() for label in second.gate_labels
    ):
        return False
    return (_grids_close(first.gate_grid, second.gate_grid)
            and _grids_close(first.spectral_grid, second.spectral_grid))


_GRID_NUMBERS = frozenset({float, int})
_GRID_OBJECTS_LOCK = RLock()
# Results for the very grid objects compared or named before. Catalog
# snapshots share one tuple between the repeats of an acquisition and keep it
# from one check to the next, so most grids are answered without their numbers.
_GRIDS_CLOSE: dict = {}
_GRID_OBJECT_DIGESTS: dict = {}


def _immutable_grid(grid) -> bool:
    return type(grid) is tuple and all(
        type(row) in _GRID_NUMBERS
        or (type(row) is tuple and _GRID_NUMBERS.issuperset(map(type, row)))
        for row in grid)


def _grids_close(left, right) -> bool:
    key = (id(left), id(right))
    known = _GRIDS_CLOSE.get(key)
    # The entry keeps both grids alive, so their ids cannot name other objects.
    if known is not None and known[0] is left and known[1] is right:
        return known[2]
    left_array, right_array = np.asarray(left, float), np.asarray(right, float)
    close = left_array.shape == right_array.shape and bool(np.allclose(
        left_array, right_array, rtol=1e-9, atol=1e-10))
    if _immutable_grid(left) and _immutable_grid(right):
        with _GRID_OBJECTS_LOCK:
            if len(_GRIDS_CLOSE) >= 16384:
                _GRIDS_CLOSE.clear()
            _GRIDS_CLOSE[key] = (left, right, close)
    return close


_GRID_DIGESTS: OrderedDict = OrderedDict()
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
_GRID_DIGESTS_LOCK = RLock()


def _drr_grid_digest(source: DrrSource) -> str:
    labels = tuple(label.strip().casefold() for label in source.gate_labels)
    identity = (labels, source.gate_grid, source.spectral_grid, source.frame_count)
    objects = (id(source.gate_grid), id(source.spectral_grid), labels, type(source.frame_count), source.frame_count)
    known = _GRID_OBJECT_DIGESTS.get(objects)
    if known is not None and known[0] is source.gate_grid and known[1] is source.spectral_grid:
        return known[2]
    # Formatting a detector axis dominates grouping, and the same grids recur
    # in every file of an acquisition. Equal numbers can print differently
    # (0.0 and -0.0, 1 and 1.0), so reuse a digest only for identical bits.
    key = None
    try:
        if (type(source.gate_grid) is tuple and type(source.spectral_grid) is tuple
                and _FLOAT_ONLY.issuperset(map(type, source.spectral_grid))
                and all(type(row) is tuple and _FLOAT_ONLY.issuperset(map(type, row))
                        for row in source.gate_grid)
                and (source.frame_count is None or type(source.frame_count) is int)):
            # A short name for those exact bits, also kept between sessions.
            # Every part is preceded by its length, so parts cannot run together.
            name = hashlib.sha256(repr((labels, source.frame_count, len(source.gate_grid))).encode("utf-8"))
            for row in (*source.gate_grid, source.spectral_grid):
                name.update(len(row).to_bytes(8, "little"))
                name.update(array("d", row).tobytes())
            key = name.hexdigest()
    except (TypeError, ValueError, OverflowError):
        key = None
    digest = None
    if key is not None:
        with _GRID_DIGESTS_LOCK:
            digest = _GRID_DIGESTS.get(key)
            if digest is not None:
                _GRID_DIGESTS.move_to_end(key)
    if digest is None:
        digest = hashlib.sha256(repr(identity).encode("utf-8")).hexdigest()
        if key is not None:
            with _GRID_DIGESTS_LOCK:
                _GRID_DIGESTS[key] = digest
                while len(_GRID_DIGESTS) > 8192:
                    _GRID_DIGESTS.popitem(last=False)
    if key is not None:
        # Only tuples of exact floats were named above; they cannot change.
        with _GRID_OBJECTS_LOCK:
            if len(_GRID_OBJECT_DIGESTS) >= 16384:
                _GRID_OBJECT_DIGESTS.clear()
            _GRID_OBJECT_DIGESTS[objects] = (source.gate_grid, source.spectral_grid, digest)
    return digest


_GRID_DIGEST_FILE = "drr-grid-digests-v1.json"
_GRID_DIGEST_SOURCES: set[Path] = set()


def _load_grid_digests(directory: Path | None) -> int:
    """Read stored digests once per directory; return the count now known."""
    if directory is None:
        return 0
    with _GRID_DIGESTS_LOCK:
        if directory in _GRID_DIGEST_SOURCES:
            return len(_GRID_DIGESTS)
        _GRID_DIGEST_SOURCES.add(directory)
    try:
        stored = json.loads((directory / _GRID_DIGEST_FILE).read_text(encoding="utf-8"))
        valid = {key: value for key, value in stored.items()
                 if type(key) is str and type(value) is str and len(key) == len(value) == 64
                 and _HEX_DIGEST.fullmatch(key) and _HEX_DIGEST.fullmatch(value)} if type(stored) is dict else {}
    except (OSError, ValueError, TypeError, RecursionError):
        valid = {}
    with _GRID_DIGESTS_LOCK:
        for key, value in valid.items():
            _GRID_DIGESTS.setdefault(key, value)
        while len(_GRID_DIGESTS) > 8192:
            _GRID_DIGESTS.popitem(last=False)
        return len(_GRID_DIGESTS)


def _store_grid_digests(directory: Path | None, known: int) -> None:
    if directory is None:
        return
    with _GRID_DIGESTS_LOCK:
        if len(_GRID_DIGESTS) <= known:
            return
        snapshot = dict(_GRID_DIGESTS)
    temporary = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(snapshot, handle, separators=(",", ":"))
        os.replace(temporary, directory / _GRID_DIGEST_FILE)
    except (OSError, TypeError, ValueError):
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


# Repeats finished farther apart than this are listed as separate batches. In
# one sample, groups about 1 h apart gave the same D2E map, while a pair more
# than 6 h apart had moved by 0.2 V in gate. Others stayed equal for a day, so
# core.drr_batches compares distant batches by their maps.
SAME_BATCH_SECONDS = 6 * 3600


def split_by_time(items: Sequence, time) -> list[list]:
    """Split items where consecutive finish times leave a long gap."""
    batches: list[list] = []
    for item in sorted(items, key=time):
        if batches and time(item) - time(batches[-1][-1]) <= SAME_BATCH_SECONDS:
            batches[-1].append(item)
        else:
            batches.append([item])
    return batches


def group_drr_sources(sources: Sequence[DrrSource]) -> list[DrrSourceGroup]:
    grouped: dict[str, list[DrrSource]] = {}
    grid_buckets: dict[tuple[object, ...], list[str]] = {}
    # Pick representatives deterministically, independent of discovery order.
    for source in sorted(sources, key=lambda item: (item.filename.casefold(), item.source.casefold())):
        role = "background" if source.is_background else "measurement"
        if source.grid_complete and source.gate_grid and len(source.spectral_grid) >= 2:
            # Calendar midnight does not split measurement repeats. Background
            # sessions retain their dates for time-based baseline matching.
            session = source.session_date if source.is_background else ""
            bucket = (source.group_key, source.is_background, session,
                      tuple(label.strip().casefold() for label in source.gate_labels),
                      len(source.gate_grid), len(source.spectral_grid))
            candidates = grid_buckets.setdefault(bucket, [])
            group_id = next((key for key in candidates
                             if _same_drr_acquisition_grid(grouped[key][0], source)), None)
            if group_id is None:
                group_id = f"{session}|{source.group_key}|{role}|grid-{_drr_grid_digest(source)}"
                candidates.append(group_id)
            grouped.setdefault(group_id, []).append(source)
            continue

        # Retain date/range grouping for legacy unknown grids, without mixing
        # them into verified complete groups. Partial grids also retain their
        # sampled points so different in-progress sweeps cannot collapse.
        direction_key = source.gate_direction.strip().casefold() if source.gate_direction.strip() else "unknown"
        labels = tuple(label.strip().casefold() for label in source.gate_labels)
        ranges = tuple(
            (round(float(low), 9), round(float(high), 9))
            for low, high in source.gate_ranges
        )
        gate_identity: tuple[object, ...] = (
            ("known", tuple(zip(labels, ranges)))
            if labels and len(labels) == len(ranges)
            else ("unknown",)
        )
        group_id = (f"{source.session_date}|{source.group_key}|{role}"
                    f"|gate-{direction_key}|range-{gate_identity!r}")
        if source.gate_grid or source.spectral_grid:
            group_id += f"|partial-{_drr_grid_digest(source)}"
        grouped.setdefault(group_id, []).append(source)
    batches: dict[str, list[DrrSource]] = {}
    for group_id, files in grouped.items():
        # Equal names and grids do not make one measurement. Backgrounds are
        # matched by time elsewhere. Unknown times cannot separate anything.
        if files[0].is_background or not all(item.modified_time for item in files):
            batches[group_id] = files
            continue
        for index, batch in enumerate(split_by_time(files, lambda item: item.modified_time)):
            first = min(item.source.casefold() for item in batch)
            batches[f"{group_id}|batch-{first}" if index else group_id] = batch
    result: list[DrrSourceGroup] = []
    for group_id, files in batches.items():
        ordered = tuple(sorted(files, key=lambda item: (item.filename.casefold(), item.modified_time)))
        newest = max(ordered, key=lambda item: (item.modified_time, item.source.casefold()))
        frame_counts = [item.frame_count for item in ordered if item.frame_count is not None]
        linked_backgrounds = tuple(dict.fromkeys(
            path for item in ordered for path in item.linked_backgrounds
        ))
        saved_modes = tuple(dict.fromkeys(
            mode for item in ordered for mode in item.saved_baseline_modes
        ))
        directions = {item.gate_direction for item in ordered if item.gate_direction}
        labels = next((item.gate_labels for item in ordered if item.gate_labels), ())
        ranges = next((item.gate_ranges for item in ordered if item.gate_ranges), ())
        complete = bool(ordered) and all(item.grid_complete for item in ordered)
        result.append(
            DrrSourceGroup(
                key=group_id,
                title=ordered[0].group_key,
                session_date=newest.session_date,
                files=ordered,
                modified_time=newest.modified_time,
                is_background=ordered[0].is_background,
                processed=all(item.processed for item in ordered),
                classification=(
                    "background"
                    if any(item.classification == "background" for item in ordered)
                    else "likely_background"
                    if any(item.classification == "likely_background" for item in ordered)
                    else "review"
                    if any(item.classification == "review" for item in ordered)
                    else "measurement"
                ),
                wavelength_centers_nm=tuple(sorted({
                    float(item.wavelength_center_nm)
                    for item in ordered
                    if item.wavelength_center_nm is not None
                })),
                processed_count=sum(1 for item in ordered if item.processed),
                frame_count_range=(min(frame_counts), max(frame_counts)) if frame_counts else None,
                linked_backgrounds=linked_backgrounds,
                saved_baseline_modes=saved_modes,
                gate_direction=next(iter(directions)) if len(directions) == 1 else "mixed" if directions else "",
                gate_ranges=ranges,
                gate_labels=labels,
                grid_complete=complete,
            )
        )
    return sorted(result, key=lambda item: (-item.modified_time, item.title.casefold(), item.key.casefold()))


def compatible_drr_repeats(
    catalog: Sequence[DrrSource], reference_file: str
) -> tuple[str, ...]:
    """Return files compatible with a selected reference's full acquisition grid.

    Compatibility requires a known, ordered gate grid, an identical spectral
    axis, and the existing filename-derived condition group.  Unknown grids
    produce no automatic additions, leaving manual selection available.
    """
    reference = next((item for item in catalog if item.source == reference_file), None)
    if reference is None or reference.is_background:
        return ()
    if not reference.grid_complete or not reference.gate_grid or len(reference.spectral_grid) < 2:
        return ()
    compatible: list[DrrSource] = []
    for source in catalog:
        if source.is_background or source.group_key != reference.group_key:
            continue
        if not _same_drr_acquisition_grid(source, reference):
            continue
        compatible.append(source)
    return tuple(item.source for item in sorted(compatible, key=lambda item: (item.filename.casefold(), item.modified_time)))

def newest_measurement_group(
    groups: Iterable[DrrSourceGroup], *, prefer_unprocessed: bool = True
) -> DrrSourceGroup | None:
    measurements = [group for group in groups if not group.is_background]
    if prefer_unprocessed:
        unprocessed = [group for group in measurements if not group.processed]
        if unprocessed:
            measurements = unprocessed
    return max(measurements, key=lambda item: item.modified_time, default=None)
