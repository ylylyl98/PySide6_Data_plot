"""Whether several measurements were made under the same conditions, before they are averaged.

An automatic average needs every condition confirmed. Repeats that one logged run planned
as repeats are confirmed by that run. For all other files the names, the logged settings and
the recorded power must agree, and a condition that is not stated counts as unconfirmed.
A person may still average different conditions. Then the differences are named and recorded.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re

import numpy as np

from core.drr_baseline_candidates import (_BARE_FIELD_RE, _EXPOSURE_RE, _FIELD_RE, _POL_RE, _POWER_RE, _ROT_RE,
                                          parse_drr_acquisition_conditions)
from core.drr_inventory import measurement_group_key
from core.report.measured_light import _POWER as _JOINED_POWER, power_uw

# Measured power scatters although nothing was changed. Compare groups use the same 5 %. It holds two readings
# of a power meter with the usual 3 % calibration uncertainty (3 % x sqrt 2 = 4.2 %), and no deliberate step.
POWER_TOLERANCE = .05
# Every gate map has these. The others are missing only where files of the same sample state them.
ALWAYS = ("position", "temperature", "center", "exposure", "accumulation")
LABELS = dict(sample="sample", position="spot", temperature="temperature", magnetic_field="magnetic field",
              polarization="polarization", rotation="rotation", power="power", measured_power="measured power",
              center="center wavelength", exposure="exposure", accumulation="frames", detector="detector",
              mode="PL or REF", gate="gate sweep", direction="scan direction", setup="measurement setup", label="name")

_TEMPERATURE = re.compile(r"(?<![a-z0-9])\d+(?:[p.]\d+)?K(?=PL|REF|_|~|\s|-|$)", re.I)
_CENTER = re.compile(r"(?<![a-z0-9.])\d+(?:[p.]\d+)?nmc(?![a-z0-9])", re.I)
_DETECTOR = re.compile(r"(?<![a-z0-9])(?:pixis|andor[_\- ]?ingaas|andor|ingaas)(?![a-z0-9])", re.I)
_MODE = re.compile(r"(?<![a-z])(?:PL|REF)(?![a-z])", re.I)
_GATE = re.compile(r"(?<![a-z])(?:TG|BG|Vtg|Vbg|TGonly|BGonly)(?![a-z])", re.I)
_SPOT = re.compile(r"[a-z]{1,2}\d{1,2}[a-z0-9]{0,2}", re.I)
_BOOKKEEPING = re.compile(r"20\d{4}|20\d{6}|\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{2}|\d{6}|scan|sweep", re.I)
_POWER_COLUMNS = ("power_uw", "power (uw)", "power[uw]")


@lru_cache(maxsize=16384)
def named(name) -> dict:
    """What a filename states. ``label`` holds the parts that are not understood."""
    from core.drr_sources import extract_wavelength_center_nm
    stem = measurement_group_key(Path(name).name)
    detector = _DETECTOR.search(stem)
    rest = _DETECTOR.sub("", stem)
    parsed = parse_drr_acquisition_conditions(rest + ".csv")
    found = {key: getattr(parsed, key) for key in ("sample", "temperature", "magnetic_field", "polarization",
                                                 "rotation", "power", "exposure", "accumulation")}
    for pattern in (_FIELD_RE, _POL_RE, _ROT_RE, _POWER_RE, _EXPOSURE_RE, _BARE_FIELD_RE, _CENTER):
        rest = pattern.sub("", rest)
    if found["power"] is None and (power := power_uw(stem + ".csv")) is not None:  # "660nm5uW"
        found["power"], rest = f"{power / 1e6:.12g}W", _JOINED_POWER.sub("", rest)
    # Without the angles and powers, "pol45" cannot be taken for a spot.
    found["position"] = parse_drr_acquisition_conditions(rest + ".csv").position
    rest = _TEMPERATURE.sub("", rest)
    tokens = [t.casefold() for t in re.split(r"[_~\s]+", rest) if t]
    gates, words = [], []
    for token in tokens:
        if _GATE.search(token):
            gates.append(token)
        elif token not in (found["sample"], found["position"]) and not _MODE.fullmatch(token) and not _BOOKKEEPING.fullmatch(token):
            words.append(token)
    if found["position"] is None and (spot := next((t for t in words if _SPOT.fullmatch(t)), None)):
        found["position"] = spot
        words.remove(spot)
    mode = re.search(r"K(PL|REF)(?=_|~|$)|(?<![a-z])(PL|REF)(?![a-z])", stem, re.I)
    found.update(center=extract_wavelength_center_nm(name), detector=re.sub(r"[_\- ]", " ", detector[0]).casefold() if detector else None,
                 mode=next(x for x in mode.groups() if x).upper() if mode else None,
                 gate=" ".join(gates) or None, label=" ".join(words))
    return found


@lru_cache(maxsize=4096)
def _measured_power(path, _size, _mtime):
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream)
            names = [n.strip().casefold() for n in next(rows, ())]
            column = next((names.index(n) for n in _POWER_COLUMNS if n in names), None)
            if column is None:
                return None
            values = np.array([float(row[column]) for row in rows if len(row) > column and row[column].strip()])
    except (OSError, ValueError, csv.Error):
        return None
    values = values[np.isfinite(values)]
    # A power sweep has no single power. Its values belong to the axis.
    if not len(values) or np.median(values) <= 0 or np.ptp(values) > .5 * np.median(values):
        return None
    return float(np.median(values))


def measured_power(path):
    """The power in µW that a gate map recorded for itself, or None."""
    try:
        info = path.stat()
    except OSError:
        return None
    return _measured_power(path, info.st_size, info.st_mtime_ns)


def _seconds(value):
    return None if value is None else float(value) / 1000


def state(path, settings=()) -> dict:
    """Every known condition of one file. ``settings`` are (center nm, exposure ms, frames, setup) from its log."""
    path, found = Path(path), dict(named(Path(path).name))
    found["exposure"] = None if found["exposure"] is None else float(found["exposure"][:-1])
    found["accumulation"] = None if found["accumulation"] is None else float(found["accumulation"])
    found["power"] = None if found["power"] is None else float(found["power"][:-1]) * 1e6
    found["measured_power"], found["setup"] = measured_power(path), None
    if settings:
        center, exposure, frames, setup = settings
        # The log states what was set. A name can round it.
        found.update({k: v for k, v in dict(center=center, exposure=_seconds(exposure), accumulation=frames,
                                            setup=setup).items() if v is not None})
    return found


def _same(key, values):
    if key in ("power", "measured_power"):
        return max(values) - min(values) <= POWER_TOLERANCE * max(values)
    if key in ("center", "exposure", "accumulation"):
        try:
            return bool(np.allclose([float(v) for v in values], float(values[0]), rtol=1e-6, atol=1e-9))
        except (TypeError, ValueError):
            pass
    return len(set(values)) == 1


@dataclass(frozen=True)
class Comparison:
    different: tuple = ()  # ((condition, (value of each file, None if not stated)), ...)
    partly: tuple = ()     # conditions that only some of the files state
    missing: tuple = ()    # conditions that none of the files states


def compare(states) -> Comparison:
    different, partly, missing = [], [], []
    for key in LABELS:
        values = [s.get(key) for s in states]
        known = [v for v in values if v is not None]
        if not known:
            missing.append(key)
        elif not _same(key, known):
            different.append((key, tuple(values)))
        elif len(known) < len(values):
            partly.append(key)
    return Comparison(tuple(different), tuple(partly), tuple(missing))


def stated(names) -> frozenset:
    """The optional conditions that any of these filenames states."""
    return frozenset(key for name in names for key, value in named(name).items() if value and key != "label")


def confirmed(files, used=frozenset()) -> bool:
    """Whether files, as (path, logged settings), were certainly measured alike. ``used`` comes from :func:`stated`."""
    found = compare([state(*item) for item in files])
    return not found.different and not found.partly and not set(found.missing) & {*ALWAYS, *used}


def _text(key, value):
    if value is None:
        return "not stated"
    if key in ("power", "measured_power"):
        return f"{value:.4g} µW"
    if key == "exposure":
        return f"{value:g} s"
    if key == "accumulation":
        return f"×{value:g}"
    if key == "center":
        return f"{value:g} nm"
    if key == "rotation":
        return value.replace("rotin=", "RotIn ").replace("rotout=", "RotOut ").replace("rot=", "Rot ").replace(";", ", ")
    return str(value) or "nothing"


def _listed(key, values):
    return " / ".join(dict.fromkeys(_text(key, v) for v in values))


def warning(found: Comparison) -> str:
    """One sentence for a person who is about to average these files, or nothing."""
    parts = []
    if found.different:
        parts.append("Mixed conditions in this average: "
                     + "; ".join(f"{LABELS[key]} {_listed(key, values)}" for key, values in found.different) + ".")
    if found.partly:
        parts.append("Not confirmed as equal, some files do not state: " + ", ".join(LABELS[k] for k in found.partly) + ".")
    return " ".join(parts)


def record(found: Comparison, files) -> dict:
    """What a saved average keeps about its files."""
    return dict(mixed=bool(found.different), power_tolerance=POWER_TOLERANCE,
                different=[dict(condition=LABELS[key], values={Path(name).name: _text(key, value) for name, value in zip(files, values)})
                           for key, values in found.different],
                unconfirmed=[LABELS[k] for k in (*found.partly, *(k for k in found.missing if k in ALWAYS))])


def _sweeps(paths):
    """Fixed gates and scan directions that the names do not tell, from the tables themselves."""
    from core.drr_sources import inspect_csv_gate_profile
    profiles = []
    for path in paths:
        try:
            profile = inspect_csv_gate_profile(path, max_rows=None)
            grid = np.asarray(profile.gate_grid, float)
        except (OSError, ValueError, csv.Error):
            return {}
        if not profile.grid_complete or grid.ndim != 2 or not len(grid):
            return {}
        profiles.append((profile.gate_labels, grid))
    first = profiles[0][1]
    close = lambda a, b: a.shape == b.shape and bool(np.allclose(a, b, atol=1e-6))
    if all(close(first, grid) for _, grid in profiles):
        return {}
    text = lambda labels, grid: ", ".join(f"{name} {a:g} to {b:g} V" if abs(a - b) > 1e-6 else f"{name} {a:g} V"
                                          for name, a, b in zip(labels, grid[0], grid[-1]))
    key = "direction" if all(close(first, g) or close(first, g[::-1]) for _, g in profiles) else "gate"
    return {key: tuple(text(*p) for p in profiles)}


def check(files, settings=None, *, tables=False) -> Comparison:
    """Compare files that a person selected. ``tables`` also reads the gates of every row."""
    paths = [Path(name) for name in files]
    if settings is None:
        settings = [_head(path) for path in paths]
    states = [state(path, values) for path, values in zip(paths, settings)]
    if tables:
        for key, values in _sweeps(paths).items():
            for item, value in zip(states, values):
                item[key] = value
    return compare(states)


def _head(path):
    from core.drr_run_records import read_head
    try:
        info = path.stat()
        head = read_head(path, info.st_size, info.st_mtime_ns)
    except OSError:
        return ()
    return head.settings if head is not None else ()
