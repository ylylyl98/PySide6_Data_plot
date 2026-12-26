"""What a CSV measured, from its experiment record first and its columns and name after that.

The record says "PL" or "Ref" for gate sweeps. It has no word for SHG: that is a
motion sweep whose only changing setting is one rotation, with the spectrometer
at half the excitation wavelength. Power sweeps are motion sweeps as well, and
neither the filename nor ``motion_key`` tells them apart.
Everything here only reads. What is not certain is reported, never guessed.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, fields
from functools import lru_cache
import json
from pathlib import Path
import re

import numpy as np

from core import drr_run_records as run_records
from core.drr_run_plan import Unreadable

PL, REF, SHG, POWER, BACKGROUND, UNKNOWN = "PL", "Ref", "SHG", "power sweep", "background", "unknown"
LOOKS_REFLECTED = "The record says PL, but this looks like reflection"
WAITS_FOR_RUN = "The laser wavelength is not recorded. It waits for the end of its run, in case a background follows."
HALF_TOLERANCE = .02   # of the excitation wavelength against twice the spectrometer center
MIN_TURN_DEG = 45.
_FIELDS = ("motion_axes", "experiment_type", "measurement_mode", "laser_nm", "pm_wl_nm", "center_nm")
_PLACES = ((), ("settings", "requested"), ("settings",), ("settings", "requested", "executed_plan"), ("plan",))
_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:|/)")
# "900nm" and "660nm5uW" name light, "450nmc" the spectrometer center. Some files put the power
# between number and unit: "900_7mWnm".
_LIGHT = re.compile(r"(?<![\d.])(\d{3,4}(?:[.p]\d+)?)(?:[_ ]\d+(?:\.\d+)?[mu]W)?\s*nm(?![a-z])", re.I)


@dataclass(frozen=True)
class Record:
    run: run_records.Run
    values: tuple = ()     # ((field, value, place), ...) of the fields that were found
    listed: tuple = ()     # (path as written, key inside this folder or "", file name) of every CSV

    def get(self, name):
        return next((value for field, value, _ in self.values if field == name), None)

    def place(self, name):
        return next((place for field, _, place in self.values if field == name), "")

    def number(self, name):
        value = run_records._number(self.get(name))
        return value if value and np.isfinite(value) and value > 0 else None

    @property
    def sweeps(self):
        """The motors that this experiment moved, or None if the record does not say."""
        axes = self.get("motion_axes")
        return None if not isinstance(axes, tuple) else tuple(axis for axis, mode in axes if mode == "sweep")

    def lists(self, path):
        key = run_records.file_key(path)
        # A record copied from another PC can hold full paths of that PC.
        return any(k == key or not k and n == run_records.file_key(path.name) for _, k, n in self.listed)


def _follow(value, data, depth=0):
    """The value, or what its reference inside this record leads to."""
    while isinstance(value, dict) and isinstance(value.get("$ref"), str) and value["$ref"].startswith("#/"):
        if (depth := depth + 1) > 50:
            raise Unreadable("a reference leads in a circle")
        found = data
        for part in value["$ref"][2:].split("/"):
            found, part = _follow(found, data, depth), part.replace("~1", "/").replace("~0", "~")
            found = found[int(part)] if isinstance(found, list) else found[part]
        value = found
    return value


def _values(data):
    found = []
    for name in _FIELDS:
        for place in _PLACES:
            try:
                value = data
                for part in place:
                    value = _follow(value, data)[part]
                value = _follow(_follow(value, data)[name], data)
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if name == "motion_axes" and isinstance(value, dict):
                axes = tuple((str(axis), str(_follow(item, data).get("mode"))) for axis, item in value.items()
                             if isinstance(_follow(item, data), dict))
                found.append((name, axes, "/".join((*place, name))))
                break
            if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
                found.append((name, value.strip() if isinstance(value, str) else value, "/".join((*place, name))))
                break
    return tuple(found)


@lru_cache(maxsize=4096)
def read_record(path, size, mtime):
    """The Record of one experiment, or None. Raises like :func:`core.drr_run_records.read_run`."""
    run = run_records.read_run(path, size, mtime)
    if run is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    listed = []
    for item in data["files"] if isinstance(data.get("files"), list) else ():
        name = item.get("path") if isinstance(item, dict) else None
        if isinstance(name, str) and name.lower().endswith(".csv"):
            name = name.replace("\\", "/")
            key = "" if _ABSOLUTE.match(name) else run_records.file_key(path.parent / name)
            listed.append((name, key, run_records.file_key(name.rsplit("/", 1)[-1])))
    return Record(run, _values(data), tuple(listed))


def record_of(path, records, run=""):
    """The experiment record of one CSV: of the run its log names, else the latest one that lists it."""
    named = [r for r in records if run and r.run.id == run] or [r for r in records if r.lists(path)]
    if not named:
        head = None
        try:
            info = path.stat()
            head = run_records.read_head(path, info.st_size, info.st_mtime_ns)
        except OSError:
            pass
        if head is None or head.started is None:
            return None
        owner, _ = run_records.run_of(path, head, [r.run for r in records])
        named = [r for r in records if r.run is owner]
    return max(named, key=lambda r: r.run.started or 0., default=None)


def light_in_name(name) -> tuple:
    """Wavelengths of light in a filename, without the spectrometer center."""
    values = (float(x.replace("p", ".").replace("P", ".")) for x in _LIGHT.findall(Path(name).stem))
    return tuple(dict.fromkeys(x for x in values if 200 <= x <= 2500))


@dataclass(frozen=True)
class Motion:
    """What changed during a motion sweep, from its control columns."""
    rows: int
    axis: str = ""             # the one rotation that changed: rot1, rot2 or the name of its column
    angles: tuple = ()         # its readbacks, in file order
    requested: tuple = ()
    changing: tuple = ()       # every other setting that changed
    turning: tuple = ()        # every rotation that changed by MIN_TURN_DEG or more
    small: tuple = ()          # ((name, degrees), ...) of rotations that changed less


def _numbers(frame, name):
    import pandas as pd
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(float) if name in frame else None


def _span(values):
    values = values[np.isfinite(values)] if values is not None else ()
    return float(np.ptp(values)) if len(values) else 0.


@lru_cache(maxsize=256)
def read_motion(path, _size, _mtime) -> Motion:
    from core.shg import _guess_separator, _numeric_header
    separator = _guess_separator(path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream, delimiter=separator), [])
    keep = [i for i, name in enumerate(header) if _numeric_header(name) is None]
    if len(header) - len(keep) < 3:
        raise ValueError("It has no wavelength columns.")
    if not keep:
        raise ValueError("It has no columns of settings.")
    import pandas as pd  # Not needed to look at a folder without new files.
    frame = pd.read_csv(path, sep=separator, usecols=keep, encoding="utf-8-sig")
    frame.columns = [str(name).strip().casefold() for name in frame.columns]
    turning, small = {}, []
    for name in frame.columns:
        axis = name.removesuffix("_actual")
        if name not in ("rot1_actual", "rot2_actual", "shg_angle", "measured_value", "measured position"):
            continue
        requested = _numbers(frame, f"{axis}_requested")
        values = _numbers(frame, name)
        # Motors at rest still scatter. Judge the requested angles when both exist.
        turned = _span(requested if requested is not None and np.isfinite(requested).any() else values)
        if turned >= MIN_TURN_DEG:
            turning[axis] = values, requested if requested is not None else values
        elif turned > .5:
            small.append((axis, turned))
    changing = []
    stage = _numbers(frame, "stage_pos")
    for name in frame.columns:
        values = _numbers(frame, name)
        span = _span(values)
        if name == "stage_pos" or name.endswith("_set") or name in (
                "vbg", "vtg", "vbias", "condition_vtg", "condition_vbg", "condition_vbias", "doping_v", "efield_v"):
            changed = span > 1e-6
        elif name.endswith("_meas") and name.startswith("v"):
            changed = name[:-5] + "_set" not in frame and span > .05
        elif name == "power_uw":
            # A meter scatters. Without the position of the stage only a clear change counts.
            low = np.nanmin(np.abs(values)) if np.isfinite(values).any() else 0.
            changed = stage is None and np.isfinite(values).any() and np.nanmax(np.abs(values)) > 2 * low
        else:
            continue
        if changed:
            changing.append(name)
    axis = next(iter(turning)) if len(turning) == 1 else ""
    angles, requested = turning.get(axis, ((), ()))
    return Motion(len(frame), axis, tuple(map(float, angles)), tuple(map(float, requested)), tuple(changing), tuple(turning), tuple(small))


@dataclass(frozen=True)
class Kind:
    kind: str
    basis: str                      # what says so
    problem: str = ""               # why nobody but a person can decide what to plot
    excitation_nm: float | None = None
    excitation_from: str = ""       # "filename" or "power meter" or "record"
    notes: tuple = ()
    motion: Motion | None = None


def _same_conditions(path, other):
    """Whether a background was measured under every condition of a scan, its name and wavelengths included."""
    from core.drr_reference_match import name_conditions
    (a, center, _), (b, other_center, _) = name_conditions(path.name), name_conditions(other.name)
    return (center == other_center and run_records.detector_words(path.stem) == run_records.detector_words(other.stem)
            and all(getattr(a, f.name) == getattr(b, f.name) for f in fields(a)) and _wavelengths(path) == _wavelengths(other))


def _wavelengths(path):
    from core.shg import _guess_separator, _numeric_header
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            return tuple(x for x in map(_numeric_header, stream.readline().split(_guess_separator(path))) if x is not None)
    except OSError:
        return None


def _backgrounds(path, neighbours):
    from core.drr_quick_review import _kind
    return [p for p in neighbours if p.parent == path.parent and _kind(p) in ("bn", "p", "n")
            and _same_conditions(path, p)]


def _motion_kind(path, record, basis):
    from core.drr_sources import extract_wavelength_center_nm
    info = path.stat()
    try:
        motion = read_motion(path, info.st_size, info.st_mtime_ns)
    except (ValueError, csv.Error) as exc:
        return Kind(UNKNOWN, basis, f"Its columns cannot be read: {exc}")
    found = lambda kind, problem="", **more: Kind(kind, basis, problem, motion=motion, **more)
    sweeps = record.sweeps if record is not None else None
    if "stage_pos" in motion.changing or "power_uw" in motion.changing or sweeps == ("stage",):
        return found(POWER)
    if not motion.turning and motion.small:
        return found(UNKNOWN, "Too short for an angular fit: " + " and ".join(f"{name} turned only {span:g}°" for name, span in motion.small)
                              + f" in {motion.rows} points, not a full turn.")
    if sweeps is not None and (len(sweeps) != 1 or motion.axis != sweeps[0]):
        return found(UNKNOWN, f"The record says {' and '.join(sweeps) or 'nothing'} was swept, the columns show "
                              f"{' and '.join(motion.turning) or 'no turning axis'}.")
    if not motion.turning:
        return found(UNKNOWN, "No rotation turns by 45° or more.")
    if not motion.axis:
        return found(UNKNOWN, "More than one rotation turns.")
    if motion.changing:
        return found(UNKNOWN, "Other settings change with the angle: " + ", ".join(motion.changing) + ".")
    basis += f", {'motion_axes and columns' if sweeps else 'columns'}: only {motion.axis} turns"
    center = extract_wavelength_center_nm(path.name) or (record.number("center_nm") if record else None)
    meter = record.number("pm_wl_nm") if record else None
    light = [(x, "filename") for x in light_in_name(path.name)]
    light += [(record.number("laser_nm"), "record")] if record and record.number("laser_nm") else []
    light += [(meter, "power meter")] if meter else []
    if center is None and motion.axis == "shg_angle":
        # Files of the older program name the angle, not the center. Their spectra must hold half the excitation.
        waves = _wavelengths(path) or (0.,)
        center = next((x / 2 for x, _ in light if min(waves) + 3 < x / 2 < max(waves) - 3), None)
    if center is None:
        return found(UNKNOWN, "It may be SHG, but the center wavelength is not recorded.")
    fits = [(x, where) for x, where in light if abs(x - 2 * center) <= HALF_TOLERANCE * 2 * center]
    if not fits:
        names = ", ".join(f"{x:g} nm ({where})" for x, where in light) or "none recorded"
        return found(UNKNOWN, f"It may be SHG, but no excitation wavelength is twice the center {center:g} nm: {names}.")
    value, where = fits[0]
    notes = ()
    if meter and abs(meter - value) > HALF_TOLERANCE * value:
        notes = (f"The power meter was set to {meter:g} nm, not to {value:g} nm. Its power may be wrong.",)
    return Kind(SHG, basis + f", center {center:g} nm is half of {value:g} nm", excitation_nm=value,
                excitation_from=where, notes=notes, motion=motion)


def classify(path, record=None, neighbours=()) -> Kind:
    """The kind of one CSV. ``neighbours`` are the CSVs whose names can show a background."""
    from core.drr_quick_review import _kind
    from core.pl_sources import classify_pl_source
    named = {"PL": PL, "REF": REF}.get(classify_pl_source(path.name), "")
    mode = str(record.get("measurement_mode") or "").casefold() if record is not None else ""
    recorded = {"pl": PL, "ref": REF, "reflection": REF}.get(mode, "")
    sweep = str(record.get("experiment_type") or "") if record is not None else ""
    motion = not recorded and (sweep == "motion_sweep" or record is None and not named and (
        path.parent.name.casefold() in ("motion_sweep", "power_sweep") or "shg" in path.stem.casefold()))
    # In a motion sweep "ref" names the reference sample of a twist angle.
    if _kind(path) and not (motion and "background" not in path.stem.casefold()):
        return Kind(BACKGROUND, "filename")
    if motion:
        return _motion_kind(path, record, "record: motion_sweep" if sweep else "columns only, no record")
    if not recorded:
        if mode:
            return Kind(UNKNOWN, "record", f"The record holds an unknown measurement mode: {record.get('measurement_mode')}.")
        return Kind(named or UNKNOWN, "filename only" if named else "neither the record nor the filename tells",
                    "" if named else "The type of this measurement is unknown.")
    basis = f"record: measurement_mode {record.get('measurement_mode')}"
    if named and named != recorded:
        return Kind(UNKNOWN, basis, f"The record says {recorded}, but the filename says {named.upper()}.")
    if recorded == REF:
        return Kind(REF, basis)
    laser, where = record.number("laser_nm"), "record"
    if laser is None and (light := light_in_name(path.name)):
        laser, where = light[0], "filename"
    if laser is None and (found := _backgrounds(path, neighbours)):
        return Kind(PL, basis, f"{LOOKS_REFLECTED}: no laser wavelength, and {found[0].name} was measured under the same conditions.")
    if sweep and sweep != "dual_gate_sweep":
        return Kind(PL, basis, f"A sweep of the type {sweep} is not one gate map.", laser, where if laser else "")
    return Kind(PL, basis, "", laser, where if laser else "", () if laser else ("The laser wavelength is not recorded.",))


def unattended_pl(path, kind, record) -> str:
    """Why this PL measurement needs a person, or "". The filename must say PL as well: DR/R takes the others."""
    from core.pl_sources import classify_pl_source
    if kind.kind != PL or kind.problem:
        return kind.problem or "It is not PL."
    if record is None:
        return "No experiment record says that this is PL."
    if classify_pl_source(path.name) != "PL":
        return "The record says PL, but the filename does not."
    if not kind.excitation_nm and record.run.running:
        # Its background may still follow. Then it is reflection, see classify().
        return WAITS_FOR_RUN
    return ""
