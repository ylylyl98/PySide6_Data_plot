"""What the records around one SHG file say: its light, where the peak should be, and what is missing.

Only for display and for the automatic window. Nothing here refuses a file that
a person chose. An unusual one gets a note.
"""
from __future__ import annotations

from dataclasses import dataclass
import csv
import os
from pathlib import Path

import numpy as np

from core.drr_run_records import RUN_SUFFIX
from core.load_cancellation import check_load_cancelled


@dataclass(frozen=True)
class SourceNote:
    kind: str = ""
    excitation_nm: float | None = None
    excitation_from: str = ""
    power_meter_nm: float | None = None
    planned: int | None = None   # points
    missing: int = 0
    full_turn: bool = False
    notes: tuple = ()            # what a person should know, one sentence each
    image_note: str = ""         # a short remark for the images

    def to_dict(self):
        return dict(excitation_nm=self.excitation_nm, excitation_from=self.excitation_from, power_meter_nm=self.power_meter_nm,
                    planned_points=self.planned, missing_points=self.missing, full_turn=self.full_turn, notes=list(self.notes))


def records_near(path, largest=None):
    """The experiment records in the folder of one file. Unreadable ones, and those above ``largest`` bytes, are left out."""
    from core.measurement_kind import read_record
    found = []
    try:
        with os.scandir(Path(path).parent) as entries:
            files = [(Path(e.path), e.stat()) for e in entries if e.name.lower().endswith(RUN_SUFFIX)]
    except OSError:
        return []
    for file, info in files:
        check_load_cancelled()
        if largest is not None and info.st_size > largest:
            continue
        try:
            record = read_record(file, info.st_size, info.st_mtime_ns)
        except (OSError, ValueError, TypeError):
            continue
        if record is not None:
            found.append(record)
    return found


def describe_source(path, angles, *, records=None) -> SourceNote:
    """Read the records of one file. ``angles`` are the motor angles that were loaded from it."""
    from core import measurement_kind as kinds
    from core.shg_angle import turn
    from core.shg_completion import completion
    path = Path(path)
    shape = turn(angles)
    try:
        record = kinds.record_of(path, records_near(path) if records is None else records)
        kind = kinds.classify(path, record)
        state = completion(path, record, kind.motion) if kind.motion is not None and kind.motion.axis else None
    except (OSError, ValueError, csv.Error, IndexError, KeyError):
        return SourceNote(full_turn=shape.full, notes=() if shape.full else (_span(shape),))
    notes = []
    if kind.kind in (kinds.POWER, kinds.PL, kinds.REF, kinds.BACKGROUND):
        notes.append(f"This file is a {kind.kind if kind.kind != kinds.REF else 'reflection'} measurement"
                     f"{'' if kind.kind in (kinds.POWER, kinds.BACKGROUND) else ' of a gate sweep'}, not an SHG angle sweep.")
    elif kind.motion is not None and kind.problem:
        notes.append(kind.problem)
    notes.extend(kind.notes)
    image = []
    if state is not None and state.missing:
        notes.append(f"{state.missing} of {state.missing + kind.motion.rows} planned points are missing.")
    if state is not None and state.ready and state.note:
        image.append(state.note)
    elif state is not None and not state.ready and not state.full and not state.missing:
        notes.append(state.text)
    if not shape.full and np.isfinite(shape.span):
        notes.append(_span(shape))
    return SourceNote(kind.kind, kind.excitation_nm, kind.excitation_from, record.number("pm_wl_nm") if record is not None else None,
                      state.planned if state is not None else None,
                      state.missing if state is not None else 0, shape.full, tuple(dict.fromkeys(notes)), ", ".join(image))


def _span(shape):
    return f"The motor turned only {shape.span:g}°, not a full turn. Four and eight lobes are harder to tell apart."


def expected_peak(note, data, settings):
    """(wavelength where the peak should be, what says so): half the excitation, else the center of the spectrometer."""
    from core.measurement_kind import light_in_name
    from core.shg import resolve_shg_center
    low, high = float(np.nanmin(data.wavelength_nm)), float(np.nanmax(data.wavelength_nm))
    if note.excitation_nm and low < note.excitation_nm / 2 < high:
        return note.excitation_nm / 2, f"half of {note.excitation_nm:g} nm"
    for light in light_in_name(data.source_file) if not note.excitation_nm else ():
        if low + 3 < light / 2 < high - 3:
            return light / 2, f"half of {light:g} nm in the filename"
    resolved, (source,) = resolve_shg_center(settings, [data])
    return resolved.peak_center_nm, {"csv": "the center in the CSV", "filename": "the center in the filename"}.get(
        source, "the middle of the spectrum")
