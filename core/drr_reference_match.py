"""One rule for whether a reference was measured under the conditions of a scan.

Automatic DR/R results use a reference only if :func:`compare` finds nothing apart.
The reference lists sort by the same comparison, so both reach the same conclusion.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, fields
from functools import lru_cache
from pathlib import Path
import re

import numpy as np

from core import drr_run_records as run_records
from core.drr_baseline_candidates import (SPECTRAL_GRID_ATOL, SPECTRAL_GRID_RTOL, DrrAcquisitionConditions,
                                          parse_drr_acquisition_conditions)
from core.drr_sources import extract_wavelength_center_nm
from core.load_cancellation import check_load_cancelled

_NAMES = tuple(item.name for item in fields(DrrAcquisitionConditions))
_LOGGED = ("center", "exposure", "accumulation", "setup")  # the order of logged settings
_MODE = re.compile(r"K(PL|REF)(?=_|$)", re.I)
_MAP_CENTER = re.compile(r"~(\d+(?:\.\d+)?)nm_\d+(?:[.p]\d+)?sx\d+~")
_PLAIN_CENTER = re.compile(r"[_~](\d+(?:\.\d+)?)nm(?=[_~])")
_TEMPORARY = re.compile(r"^Still being measured|may be in use|still says it is running", re.I)
_ROLE_WORD = re.compile(r"_[pn][ _-]*back(?:ground)?\d*(?=_)", re.I)
_NO_POSITION = re.compile(r"(p[ _-]*back(ground)?\d*|pixis|pn\w*|pol\w*|power\w*)", re.I)


# Detectors whose CSV holds the mean of its accumulations, so that their number does not matter.
# PIXIS (LightField): the readings of a recorded x25 scan are whole multiples of 1/25.
# Andor InGaAs is not confirmed: equal numbers stay a condition for it.
_AVERAGING = {"pixis"}


def averages(name):
    """Whether the intensities of this file are known to be means over the accumulations."""
    return bool(run_records.detector_words(re.sub(r"[~\-\s]+", "_", Path(name).stem)) & _AVERAGING)


@dataclass(frozen=True)
class Comparison:
    apart: tuple = ()        # (condition, of the reference, of the scan); None is not recorded
    counts: tuple | None = None  # a BN with (scan, reference) accumulation counts, usable with a review

    @property
    def usable(self):
        return not self.apart


@lru_cache(maxsize=4096)
def name_conditions(name):
    """(conditions, center, PL or REF) as written in a filename."""
    mode = _MODE.search(Path(name).stem)
    return parse_drr_acquisition_conditions(name), extract_wavelength_center_nm(name), mode[1].lower() if mode else None


def compare(reference, scan, reference_settings=(), scan_settings=(), *, bn=False) -> Comparison:
    """Compare the filenames and logged settings of one reference and one scan.

    Logged settings are (center_nm, exposure_ms, accumulations, setup), or empty
    for older files without a log. Exposure is never relaxed.
    """
    free = bn or averages(reference) and averages(scan)
    (first, center, mode), (second, target_center, target_mode) = name_conditions(reference), name_conditions(scan)
    apart = {name: (getattr(first, name), getattr(second, name)) for name in _NAMES
             # A BN spot is physically separate. Its filename may reuse the sample's
             # point label, so neither agreement nor disagreement is evidence.
             if not (bn and name == "position" or free and name == "accumulation") and getattr(first, name) != getattr(second, name)}
    if center != target_center:
        apart["center"] = center, target_center
    if mode != target_mode:
        apart["mode"] = mode, target_mode
    a, b = tuple(reference_settings), tuple(scan_settings)
    if bool(a) != bool(b):
        apart["log"] = a or None, b or None
    elif a != b:
        apart.update({name: (x, y) for name, x, y in zip(_LOGGED, a, b)
                      if x != y and not (free and name == "accumulation")})
    counts = None
    if bn and not (averages(reference) and averages(scan)):
        counts = second.accumulation, first.accumulation
        if a and b and a[2] != b[2]:
            counts = b[2], a[2]
        if counts[0] == counts[1]:
            counts = None
        elif (second.exposure is None and not (b and b[1])
              or not all(str(n).isdecimal() and int(n) > 0 for n in counts)):
            apart["accumulation"], counts = counts[::-1], None
        else:
            counts = tuple(map(str, counts))
    return Comparison(tuple((name, *values) for name, values in apart.items()), counts)


def _trim(value, unit):
    return f"{value:.6g}{unit}"


def _text(name, value):
    if name == "exposure":
        seconds = float(value[:-1]) if isinstance(value, str) else value / 1000
        return _trim(seconds, " s") if seconds >= 1 else _trim(seconds * 1000, " ms")
    if name == "accumulation":
        return f"×{value:g}" if isinstance(value, float) else f"×{value}"
    if name == "center":
        return _trim(value, " nm")
    if name in ("temperature", "magnetic_field"):
        return f"{value[:-1]} {value[-1]}"
    if name == "power":
        watts = float(value[:-1])
        return _trim(watts * 1e6, " µW") if abs(watts) < 1e-3 else _trim(watts * 1e3, " mW")
    if name == "rotation":
        return ", ".join(f"{arm} {angle}°" for arm, angle in (part.split("=") for part in value.split(";")))
    return str(value).upper() if name in ("sample", "mode") else str(value)


_ORDER = ("detector", "sample", "position", "center", "exposure", "accumulation", "temperature", "magnetic_field",
          "polarization", "rotation", "power", "mode", "setup", "grid")
_UNRECORDED = dict(magnetic_field="magnetic field", position="spot", center="wavelength", log="acquisition log",
                   mode="PL or REF")


@dataclass(frozen=True)
class File:
    """What is known about one reference or scan."""
    path: str
    kind: str = "CSV"
    time: float | None = None
    settings: tuple = ()
    grid: np.ndarray | None = None  # wavelengths from the header, shared by equal files
    problem: str = ""           # why it cannot be used at all, whatever the scan


@dataclass(frozen=True)
class Fit:
    key: tuple       # sort order in the list
    usable: bool     # under the same rule as the automatic results
    note: str        # what differs, in a few words
    unknown: str     # what the reference does not record, although the scan does


def _detector(name):
    words = run_records.detector_words(re.sub(r"[~\-\s]+", "_", Path(name).stem))
    return "PIXIS" if "pixis" in words else " ".join(w for w, key in (("Andor", "andor"), ("InGaAs", "ingaas")) if key in words)


def _map_center(name):
    match = _MAP_CENTER.search(name)
    return float(match[1]) if match else None


def _spot(name, value):
    """The recorded point, also behind a role word that reads like one, as in ``_Pback_p6_``."""
    if value and _NO_POSITION.fullmatch(value):
        value = name_conditions(_ROLE_WORD.sub("", name))[0].position
    return None if value and _NO_POSITION.fullmatch(value) else value


def _same_grid(a, b):
    return a is b or len(a) == len(b) and np.allclose(a, b, rtol=SPECTRAL_GRID_RTOL, atol=SPECTRAL_GRID_ATOL)


def _against(reference, scan, *, complete):
    """({condition: text}, {condition not recorded}, usable) for one scan."""
    name, target = Path(reference.path).name, Path(scan.path).name
    found = compare(name, target, reference.settings, scan.settings, bn=reference.kind == "BN")
    usable, different, unknown = found.usable, {}, set()
    apart = {key: values for key, *values in found.apart}
    if not complete:  # A 2-D map writes its detector center in another way, and records less in its name.
        center = _map_center(target)
        if center is not None:
            other = name_conditions(name)[1]
            if other is None and center in map(float, _PLAIN_CENTER.findall(name)):
                other = center  # Another plain wavelength can be that of a laser.
            apart.pop("center", None)
            if other != center:
                apart["center"] = other, center
        apart = {key: values for key, values in apart.items() if values[1] is not None}
        usable = not apart
    for key, (there, here) in apart.items():
        if key == "position":
            there, here = (_spot(file, value) for file, value in ((name, there), (target, here)))
            if there == here:
                continue
        if there is None or here is None:
            if here is not None:
                unknown.add(_UNRECORDED.get(key, key))
        elif key == "rotation" and (both := _angles(there, here)) is not None:
            different[key] = both
        else:
            different[key] = f"{_text(key, there)} ≠ {_text(key, here)}"
    if found.counts:
        different["accumulation"] = f"×{found.counts[1]} ≠ ×{found.counts[0]}"
    known = reference.grid is not None and scan.grid is not None
    words = _detector(name), _detector(target)
    if not _same_grid(reference.grid, scan.grid) if known else all(words) and words[0] != words[1]:
        usable = False
        if all(words) and words[0] != words[1]:
            # Another detector has its own center, exposure and axis. One word says it all.
            different = {key: text for key, text in different.items() if key not in ("center", "exposure", "accumulation", "setup")}
            different["detector"] = f"{words[0]} ≠ {words[1]}"
        elif "center" not in different:
            ranges = [_range(grid) for grid in (reference.grid, scan.grid)]
            if ranges[0] == ranges[1]:
                ranges = [f"{len(grid)} channels" for grid in (reference.grid, scan.grid)]
            different["grid"] = " ≠ ".join(ranges) if ranges[0] != ranges[1] else "other wavelength channels"
    return different, unknown, usable


def _range(grid):
    return f"{min(grid[0], grid[-1]):.0f}–{max(grid[0], grid[-1]):.0f} nm"


def _angles(there, here):
    """Only the polarizer arms that differ."""
    a, b = (dict(part.split("=") for part in value.split(";")) for value in (there, here))
    arms = [arm for arm in a if arm in b and a[arm] != b[arm]]
    if not arms:
        return None
    return ", ".join(f"{arm.replace('rot', 'Rot', 1).replace('in', 'In').replace('out', 'Out')} {a[arm]}° ≠ {b[arm]}°" for arm in arms)


_KINDS = {"BN": 0, "N": 1, "P": 2}


def fit(reference: File, scans, *, complete=True) -> Fit:
    """Place one reference for all ``scans``: what fits first, then by time.

    ``complete`` is the rule of the automatic results, for which a condition that
    only one of both files records does not fit. It still sorts before a known difference.
    """
    different, unknown, partly, usable, gaps = {}, set(), 0, not reference.problem, []
    if complete and reference.kind == "Background":  # The automatic results need to know the type.
        unknown.add("BN, P or N")
        usable = False
    if any(reference.path == scan.path for scan in scans):  # The scan itself is no reference.
        return Fit((2, 0, (0, 0), 0., 9, reference.path.casefold()), False, "", "")
    for scan in scans:
        differs, missing, fits = _against(reference, scan, complete=complete)
        usable &= fits
        partly += bool(differs or missing)
        for key, text in differs.items():
            different.setdefault(key, {}).setdefault(text)
        unknown |= missing
        if reference.time is not None and scan.time is not None:
            gaps.append(abs(reference.time - scan.time))
    notes = [text for key in _ORDER for text in different.get(key, ())]
    if reference.problem:
        notes.insert(0, reference.problem)
    # An unnamed CSV is usually a measurement. It never comes before a reference.
    key = (int(reference.kind == "CSV"), 2 if reference.problem or notes and not usable else 1 if notes or not usable else 0,
           (partly, len(notes) + len(unknown)),
           max(gaps, default=float("inf")), _KINDS.get(reference.kind, 9), reference.path.casefold())
    return Fit(key, usable, " · ".join(notes), ", ".join(sorted(unknown)))


@lru_cache(maxsize=64)
def _header_grid(line):
    """Spectral axis of one header line. Files of one series share the line and therefore the array."""
    from core.drr_sources import spectral_grid_of_header
    try:
        grid = np.asarray(spectral_grid_of_header(line), dtype=float)
    except (ValueError, csv.Error):
        return None
    grid.setflags(write=False)
    return grid if grid.size >= 2 and np.isfinite(grid).all() else None


@lru_cache(maxsize=8192)
def _grid(path, _size, _mtime):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as stream:
        return _header_grid(next((line for line in stream if line.strip()), ""))


def _stamp(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def described(files, review=None):
    """:class:`File` for ``(path, kind)`` from the names, logs, headers and times of the files."""
    items, reasons = {}, {}
    if review is not None:
        (_, items, _), reasons = review.snapshot, {review.snapshot[0] / name: text for name, text in review.skipped}
    result = []
    for value, kind in files:
        check_load_cancelled()
        path = Path(value)
        entry = items.get(path)
        reason = "" if kind in ("CSV", "Background") else reasons.get(path, "")
        try:
            size, mtime = _stamp(path)
            grid = _grid(path, size, mtime)
            time, settings, problem = mtime / 1e9, (), reason
            if entry is not None:
                time, settings = entry.midpoint, entry.settings
                if kind != "CSV" and entry.total != 1:
                    problem = f"One of {entry.total} repeats"
            elif (head := run_records.read_head(path, size, mtime)) is not None and head.started is not None:
                time = (head.started + max(time, head.started)) / 2
        except OSError:
            result.append(File(str(path), kind, problem="Cannot be read"))
            continue
        result.append(File(str(path), kind, time, settings, grid, problem.rstrip(".")))
    return result


def rank(folder, references, scans, *, complete=True, waiting=None):
    """Yield {path: :class:`Fit`}, first from names, logs and headers, then with the gates of what fits.

    ``references`` holds (path, kind) pairs. Reads whole files only for the last step.
    ``waiting`` is an Event that is set if a file or its record is still being written.
    """
    from core.drr_quick_review import reference_gate_problem, review_catalog
    try:
        review = review_catalog(folder)
    except (OSError, ValueError):  # The logs are being written or contradict each other.
        review = None
    if waiting is not None:
        names = {Path(path) for path in (*scans, *(path for path, _ in references))}
        if review is None or any(review.snapshot[0] / name in names and _TEMPORARY.search(text) for name, text in review.skipped):
            waiting.set()
    targets = described([(path, "CSV") for path in scans], review)
    known = described(references, review)
    fits = {item.path: fit(item, targets, complete=complete) for item in known}
    yield dict(fits)
    if review is None:
        return
    changed = False
    for item in sorted(known, key=lambda item: fits[item.path].key):  # The first rows of the list first.
        entry = review.snapshot[1].get(Path(item.path))
        if entry is None or not fits[item.path].usable or item.kind not in _KINDS:
            continue
        problem = reference_gate_problem(Path(item.path), entry)
        if problem:
            changed = True
            fits[item.path] = fit(File(**{**vars(item), "problem": problem}), targets, complete=complete)
    if changed:
        yield fits


def reference_kind(name):
    """BN, P or N as the automatic results read the filename, Background for another reference, or CSV."""
    from core.drr_quick_review import _kind
    kind = _kind(Path(name))
    return "Background" if kind == "unknown" else kind.upper() or "CSV"


def names_apart(assignments, *, complete=True) -> str:
    """What the names of used references contradict, for ((scans, references), ...)."""
    return _apart(assignments, lambda path, kind: File(str(path), kind), complete)


def headers_apart(folder, assignments, *, complete=True) -> str:
    """As :func:`names_apart`, also with the wavelengths in the headers. Reads the files."""
    @lru_cache(maxsize=None)
    def read(path, kind):
        check_load_cancelled()
        full = Path(folder, path)
        try:
            return File(str(full), kind, grid=_grid(full, *_stamp(full)))
        except OSError:
            return File(str(full), kind)
    return _apart(assignments, read, complete)


def _apart(assignments, file, complete):
    notes = {}
    for scans, references in assignments:
        targets = [file(path, "CSV") for path in scans]
        for path in references:
            note = fit(file(path, reference_kind(Path(path).name)), targets, complete=complete).note
            notes.update(dict.fromkeys(filter(None, note.split(" · "))))
    return " · ".join(notes)
