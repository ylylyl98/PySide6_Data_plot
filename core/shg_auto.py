"""Process one SHG angle sweep without any setting from a person.

Shared by the SHG page, the automatic output and the read-only check. Every step
says what it chose. If the peak or the lobes are not certain, no angle is given.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from core.shg_angle import Multiplier, choose_multiplier
from core.shg_settings import ShgFitSettings, ShgSettings
from core.shg_window import Window, find_window


@dataclass(frozen=True)
class Analysis:
    window: Window
    result: object                 # ShgProcessResult, its angles already multiplied
    multiplier: Multiplier
    fit: object = None             # over all angles, None if the angle is not certain
    problem: str = ""              # why there is no angle

    @property
    def lobes(self):
        return 4 * self.multiplier.value if self.multiplier.value else None


def standard_settings(center_nm, base=None):
    """The usual ±2 nm and 4 nm of background around a position, with protected peaks."""
    base = base or ShgSettings()
    shift = center_nm - base.peak_center_nm
    moved = {name: getattr(base, name) + shift for name in (
        "peak_center_nm", "gate_min_nm", "gate_max_nm", "left_min_nm", "left_max_nm", "right_min_nm", "right_max_nm")}
    return replace(base, **moved, protect_peak=True)


def with_multiplier(result, value):
    """The same processed sweep over another meaning of its motor angle."""
    settings = replace(result.settings, angle_scale=float(value))
    angles = settings.angle_scale * np.asarray(result.data.measured_angle_deg, float) + settings.angle_offset_deg
    if settings.angle_wrap_deg:
        angles = np.mod(angles, settings.angle_wrap_deg)
    return replace(result, settings=settings, measured_angle_deg=angles)


def analyze(data, expected_nm, name="", *, base=None) -> Analysis:
    from core.shg import process_shg_sweep
    from core.shg_fit import fit_shg_angular_result
    settings = standard_settings(expected_nm, base)
    window = find_window(data, expected_nm, settings)
    result = process_shg_sweep(data, window.apply(settings), center_source="peak" if window.found else "expected")
    multiplier = choose_multiplier(result, name)
    result = with_multiplier(result, multiplier.value or 1)
    problem = "" if window.found else window.message
    if multiplier.value is None:
        problem = " ".join(filter(None, (problem, multiplier.message)))
    fit = None
    if not problem:
        try:
            fit = fit_shg_angular_result(result, ShgFitSettings())
        except ValueError as exc:
            problem = str(exc)
    return Analysis(window, result, multiplier, fit, problem)
