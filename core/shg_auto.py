"""The two steps of SHG angle sweeps: process one sweep, then compare two of them.

Shared by the SHG page, the automatic output and the read-only check. Every step
says what it chose. With an automatic window or multiplier no angle is given
unless the peak and the lobes are certain. Settings chosen by a person are
followed, and a poor fit is named.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from core.shg_angle import GOOD_R2, Multiplier, choose_multiplier
from core.shg_settings import ShgFitSettings, ShgSettings
from core.shg_window import Window, find_window, line_heights, shared_window

_SAME_WINDOW_NM = .01


@dataclass(frozen=True)
class Analysis:
    """One processed sweep with everything that was decided for it."""
    result: object                      # ShgProcessResult. Its angles hold the multiplier already.
    window: Window | None = None        # None: the window was set by a person
    multiplier: Multiplier | None = None  # None: set by a person
    fit: object = None                  # None if there is no angle
    problem: str = ""                   # why there is none
    warning: str = ""                   # why the angle of a setting made by a person is not to be trusted
    status: str = ""                    # ok, no_peak, multiplier_unclear, poor_fit, failed or off
    r_squared: float | None = None      # also of a fit that gives no angle

    @property
    def scale(self):
        return float(self.result.settings.angle_scale)

    @property
    def lobes(self):
        """Lobes in one turn of the motor, or None if that is not certain."""
        if self.multiplier is not None and self.multiplier.value is None:
            return None
        lobes = 4 * abs(self.scale)
        return int(lobes) if lobes.is_integer() else None

    @property
    def intensity(self):
        """Largest and smallest integrated area of the included points."""
        area = np.asarray(self.result.integrated_area, float)[np.asarray(self.result.included, bool)]
        area = area[np.isfinite(area)]
        return (float(area.max()), float(area.min())) if area.size else (float("nan"),) * 2

    @property
    def motor_angle_deg(self):
        """The motor angle of the first maximum, or None."""
        settings = self.result.settings
        if self.fit is None or not settings.angle_scale:
            return None
        return ((self.fit.x_center_deg - settings.angle_offset_deg) / settings.angle_scale) % (90. / abs(settings.angle_scale))

    def to_dict(self):
        settings, (high, low) = self.result.settings, self.intensity
        return dict(
            peak_nm=self.window.peak_nm if self.window is not None else None,
            window_nm=[settings.gate_min_nm, settings.gate_max_nm],
            background_nm=[[settings.left_min_nm, settings.left_max_nm], [settings.right_min_nm, settings.right_max_nm]],
            background_sides=settings.background_sides,
            window_method="manual" if self.window is None else "automatic" if self.window.found else "default, no peak found",
            window=self.window.to_dict() if self.window is not None else None,
            angle_multiplier=settings.angle_scale, multiplier_method="manual" if self.multiplier is None else "automatic",
            multiplier_r_squared=list(self.multiplier.r_squared) if self.multiplier is not None else None,
            multiplier_message=self.multiplier.message if self.multiplier is not None else "", lobes=self.lobes,
            fit_status=self.status, r_squared=self.r_squared,
            maximum_motor_angle_deg=self.motor_angle_deg, largest_area=high, smallest_area=low,
            spikes_replaced=int(self.result.cosmic_pixels_removed.sum()), problem=self.problem, warning=self.warning)


@dataclass(frozen=True)
class Comparison:
    """The twist of a sample against a reference, or why there is none."""
    reference: Analysis
    sample: Analysis
    twist: object = None      # ShgTwistFitResult
    problem: str = ""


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


def _window_uncertainty(found, fit, fit_settings):
    """How far the angle moves at most with other reasonable windows and background segments.

    The background beside a weak peak can change with the angle as well. Then no
    choice is the right one, and the statistical error alone promises too much.
    """
    from core.shg import process_shg_sweep
    from core.shg_fit import fit_shg_angular_result, wrap_phase_difference_deg
    s = found.result.settings
    data = replace(found.result.data, spectra=found.result.cleaned_spectra)  # Spikes are gone already.
    s = replace(s, remove_cosmic_rays=False)
    half, center = (s.gate_max_nm - s.gate_min_nm) / 2, (s.gate_max_nm + s.gate_min_nm) / 2
    gap = s.gate_min_nm - s.left_max_nm, s.right_min_nm - s.gate_max_nm
    width = s.left_max_nm - s.left_min_nm, s.right_max_nm - s.right_min_nm

    def variant(change, near=1., part=1., away=0.):
        low, high = center - half - change, center + half + change
        left, right = low - near * gap[0] - away, high + near * gap[1] + away
        return replace(s, gate_min_nm=low, gate_max_nm=high, left_max_nm=left, left_min_nm=left - part * width[0],
                       right_min_nm=right, right_max_nm=right + part * width[1])
    moved = []
    for settings in (variant(-min(1., half / 3)), variant(1.), variant(0., near=0.), variant(0., part=.5), variant(0., away=2.)):
        try:
            other = fit_shg_angular_result(process_shg_sweep(data, settings), fit_settings)
        except ValueError:
            continue  # The spectrum ends there.
        moved.append(abs(wrap_phase_difference_deg(other.x_center_deg - fit.x_center_deg)))
    # The segments beside the peak do not say how the background runs below it. The peak's own height does without them.
    order = np.argsort(np.asarray(data.wavelength_nm, float))
    heights = line_heights(np.asarray(data.spectra, float)[:, order], np.asarray(data.wavelength_nm, float)[order], found.window)
    if heights is not None:
        try:
            other = fit_shg_angular_result(replace(found.result, integrated_area=heights),
                                           replace(fit_settings, use_uncertainty_weights=False))
            moved.append(abs(wrap_phase_difference_deg(other.x_center_deg - fit.x_center_deg)))
        except ValueError:
            pass
    return float(max(moved)) if moved else None


def fit_analysis(found: Analysis, fit_settings=None) -> Analysis:
    """The same processed sweep with its angular fit. Changed fit settings need nothing else again."""
    from core.shg_fit import fit_shg_angular_result
    fit_settings = fit_settings or ShgFitSettings()
    found = replace(found, fit=None, problem="", warning="", status="", r_squared=None)
    if not fit_settings.enabled:
        return replace(found, status="off", problem="Angular fitting is disabled. Integrated data can still be exported.")
    reasons = [found.window.message] if found.window is not None and not found.window.found else []
    if found.multiplier is not None and found.multiplier.value is None:
        reasons.append(found.multiplier.message)
    if reasons:
        no_peak = found.window is not None and not found.window.found
        return replace(found, status="no_peak" if no_peak else "multiplier_unclear", problem=" ".join(reasons))
    try:
        fit = fit_shg_angular_result(found.result, fit_settings)
    except ValueError as exc:
        return replace(found, status="failed", problem=str(exc))
    if found.window is not None and (moved := _window_uncertainty(found, fit, fit_settings)) is not None:
        fit = replace(fit, window_uncertainty_deg=moved, x_center_uncertainty_deg=float(np.hypot(fit.x_center_uncertainty_deg, moved)))
    found = replace(found, status="ok", r_squared=float(fit.r_squared))
    if fit.r_squared >= GOOD_R2:
        return replace(found, fit=fit)
    found = replace(found, status="poor_fit")
    poor = f"R² {fit.r_squared:.2f} is low, the angle is not reliable."
    if found.multiplier is not None:  # The unweighted fit was good, the one over the chosen range is not.
        return replace(found, problem=poor)
    return replace(found, fit=fit, warning=poor)


def process_sweep(data, settings, *, expected_nm=None, name="", fit_settings=None, background=None, center_source="manual",
                  window=None) -> Analysis:
    """Process one sweep. ``settings`` say what is automatic, ``expected_nm`` where the peak should be.

    ``window`` is one that was found before, such as the shared window of a comparison.
    """
    from core.shg import process_shg_sweep
    if settings.automatic_window:
        if window is None:
            settings = replace(standard_settings(expected_nm, settings), protect_peak=settings.protect_peak)
            window = find_window(data, expected_nm, settings)
        settings, center_source = window.apply(settings), "peak" if window.found else "expected"
    else:
        window = None
    if settings.automatic_multiplier:
        settings = replace(settings, angle_scale=1.)
    result, multiplier = process_shg_sweep(data, settings, background=background, center_source=center_source), None
    if settings.automatic_multiplier:
        multiplier = choose_multiplier(result, name)
        result = with_multiplier(result, multiplier.value or 1)
    return fit_analysis(Analysis(result, window, multiplier), fit_settings)


def analyze(data, expected_nm, name="", *, base=None) -> Analysis:
    """Process one sweep without any setting from a person."""
    settings = replace(standard_settings(expected_nm, base), automatic_window=True, automatic_multiplier=True)
    return process_sweep(data, settings, expected_nm=expected_nm, name=name)


def process_pair(pair, settings, *, expected_nm, names=("", ""), fit_settings=None, backgrounds=(None, None),
                 center_sources=("manual", "manual")):
    """Process a reference and a sample over one shared window: both find their peak, both use the range that covers them."""
    def one(i, window=None):
        return process_sweep(pair[i], settings, expected_nm=expected_nm[i], name=names[i], fit_settings=fit_settings,
                             background=backgrounds[i], center_source=center_sources[i], window=window)
    found = one(0), one(1)
    if not settings.automatic_window or abs(expected_nm[0] - expected_nm[1]) > .02 * expected_nm[0]:
        return found
    windows = tuple(x.window for x in found)
    if not all(w.found for w in windows):
        return found  # One of them has no angle anyway.
    if all(w.gate == windows[0].gate and w.left == windows[0].left and w.right == windows[0].right
           and w.sides == windows[0].sides for w in windows):
        return found
    shared = shared_window(windows, standard_settings(expected_nm[0], settings))
    return tuple(one(i, replace(shared, peak_nm=w.peak_nm, fwhm_nm=w.fwhm_nm, snr=w.snr)) for i, w in enumerate(windows))


def compare(reference: Analysis, sample: Analysis, fit_settings=None) -> Comparison:
    """The twist of two processed sweeps. Refused if any of them is uncertain or they were not processed alike."""
    from core.shg_fit import fit_shg_twist_comparison
    fit_settings = fit_settings or ShgFitSettings()
    if not fit_settings.enabled:
        return Comparison(reference, sample, None, "Angular fitting is disabled. Integrated data can still be exported.")
    problems = [f"{role}: {found.problem}" for role, found in (("Reference", reference), ("Sample", sample)) if found.fit is None]
    a, b = reference.result.settings, sample.result.settings
    if a.angle_scale != b.angle_scale and not any(x.multiplier is not None and x.multiplier.value is None for x in (reference, sample)):
        problems.append(f"No twist angle: the half-wave plate multiplier is ×{a.angle_scale:g} for the reference and "
                        f"×{b.angle_scale:g} for the sample. They were measured in different ways.")
    edges = "gate_min_nm", "gate_max_nm"
    if any(abs(getattr(a, x) - getattr(b, x)) > _SAME_WINDOW_NM for x in edges):
        problems.append(f"No twist angle: the reference was integrated over {a.gate_min_nm:g}–{a.gate_max_nm:g} nm and the "
                        f"sample over {b.gate_min_nm:g}–{b.gate_max_nm:g} nm.")
    if problems:
        return Comparison(reference, sample, None, " ".join(problems))
    try:
        return Comparison(reference, sample, fit_shg_twist_comparison(
            reference.result, sample.result, fit_settings, fits=(reference.fit, sample.fit)))
    except ValueError as exc:
        return Comparison(reference, sample, None, str(exc))
