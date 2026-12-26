"""Find the SHG peak of one angle sweep and the wavelengths to integrate.

The peak is looked for near half the excitation wavelength, in two spectra made
from all angles: their average, and the typical spectrum of the bright angles.
Neither follows a spike in a single spectrum. All angles share one window. Its
width follows from the width of the peak at half its height, never from its
faint edges. The peak itself must change with the angle if another signal does.
Without a reliable peak the usual window is kept and ``found`` is false: no
angle from such a window may be shown as certain.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

import numpy as np

SEARCH_NM = 6.        # the peak is accepted this far from where it is expected
MIN_HALF_NM, USUAL_HALF_NM, MAX_HALF_NM = 2., 3., 5.  # half the width of the window
MAX_FWHM_NM = 6.      # a broader signal is no SHG
MIN_SNR = 6.
MIN_OWN_SNR = 3.      # of that change. The lobes of the whole window are judged as well
MIN_CHANGE = .05      # of its mean height that a peak must change with the angle to be SHG for certain
_LINE_WIDTHS = 1.25    # how far the fit of the peak's own height reaches, in FWHM
_BANDS_NM = 8., 14.   # background beside the search range, as distances from the expected position


@dataclass(frozen=True)
class Window:
    found: bool
    peak_nm: float | None
    expected_nm: float
    gate: tuple            # (first, last wavelength) that are integrated
    left: tuple            # background segments
    right: tuple
    message: str
    fwhm_nm: float | None = None
    snr: float | None = None
    sides: str = "both"    # background segments that are used: both, left or right
    # The bright spectrum it was read from: (wavelength, without background, noise, height).
    shape: tuple = field(default=(), repr=False, compare=False)

    def apply(self, settings):
        """The same settings with this window."""
        return replace(settings, peak_center_nm=(self.gate[0] + self.gate[1]) / 2,
                       gate_min_nm=self.gate[0], gate_max_nm=self.gate[1], left_min_nm=self.left[0],
                       left_max_nm=self.left[1], right_min_nm=self.right[0], right_max_nm=self.right[1],
                       background_sides=self.sides)

    def to_dict(self):
        return {key: value for key, value in asdict(replace(self, shape=())).items() if key != "shape"}


class _NoPeak(ValueError):
    pass


def _segment(shapes, edge, sign, gap, width):
    """The nearest quiet stretch beside the window, clear of other peaks and laser light. None if there is none."""
    for shift in np.arange(0., 8.1, .5):
        near = edge + sign * (gap + shift)
        for length in dict.fromkeys((width, min(width, 2.5))):  # A shorter one can end before another signal.
            far, quiet = near + sign * length, True
            for wavelength, flat, noise, height in shapes:
                far = min(far, float(wavelength[-1])) if sign > 0 else max(far, float(wavelength[0]))
                inside = (wavelength >= min(near, far)) & (wavelength <= max(near, far))
                if sign * (far - near) < min(1.5, width) or inside.sum() < 4:
                    return None  # The spectrum ends here.
                part = _smooth(flat)[inside]
                quiet = quiet and float(np.ptp(part)) < max(.1 * height, 6 * noise)
            if quiet:
                return tuple(round(float(x), 3) for x in sorted((near, far)))
    return None


def _window(center, half, settings, shapes=(), **values):
    """The window and its background segments, with the usual gap and width where nothing is in the way."""
    low, high = round(center - half, 3), round(center + half, 3)
    gap, width = settings.gate_min_nm - settings.left_max_nm, settings.left_max_nm - settings.left_min_nm
    usual = (round(low - gap - width, 3), round(low - gap, 3)), (round(high + gap, 3), round(high + gap + width, 3))
    left, right, sides = *usual, "both"
    if shapes:
        found = _segment(shapes, low, -1, gap, width), _segment(shapes, high, 1, gap, width)
        if not any(found):
            raise _NoPeak("there is no background free of other signals beside the peak")
        sides = "both" if all(found) else "left" if found[0] else "right"
        left, right = found[0] or usual[0], found[1] or usual[1]
        text = values["message"]
        if sides != "both":
            text += f" Only the background on the {sides} is used: the other side ends or holds another signal."
        elif (left, right) != usual:
            text += " The background segments were moved or shortened, away from other signals and the end of the spectrum."
        values["message"] = text
    return Window(gate=(low, high), left=left, right=right, sides=sides, shape=shapes[0] if len(shapes) == 1 else (), **values)


def _smooth(values):
    padded = np.pad(values, 1, mode="edge")
    return (padded[:-2] + padded[1:-1] + padded[2:]) / 3


def _above(values, peak, level):
    """First and last index of the run around ``peak`` that stays above ``level``."""
    low = high = peak
    while low > 0 and values[low - 1] > level:
        low -= 1
    while high < len(values) - 1 and values[high + 1] > level:
        high += 1
    return low, high


def _crossing(wavelength, values, index, step, level):
    """Where the line from the last point above ``level`` to the next one crosses it."""
    other = index + step
    if not 0 <= other < len(values) or values[index] <= values[other]:
        return float(wavelength[index])
    part = min(1., max(0., (values[index] - level) / (values[index] - values[other])))
    return float(wavelength[index] + part * (wavelength[other] - wavelength[index]))


def _flat(spectrum, wavelength, expected, level):
    """One spectrum without its local linear background, and its noise. ``level`` is the quantile read as background."""
    distance = wavelength - expected
    sides = []
    for sign in (-1, 1):
        near, far = _BANDS_NM
        room = float(np.max(sign * distance))
        if room < near + 2:  # A short spectrum: its last 3 nm.
            near = max(4., room - 3)
        sides.append((sign * distance >= near) & (sign * distance <= far) & np.isfinite(spectrum))
    sides = [side for side in sides if side.sum() >= 4]
    if not sides:
        raise _NoPeak("the spectrum ends too close to the expected position")
    levels = [(np.median(distance[side]), np.quantile(spectrum[side], level)) for side in sides]
    slope = (levels[1][1] - levels[0][1]) / (levels[1][0] - levels[0][0]) if len(levels) == 2 else 0.
    flat = spectrum - (levels[0][1] + slope * (distance - levels[0][0]))
    # Differences of neighbours do not see other peaks or a curved background.
    steps = np.diff(flat[np.abs(distance) <= _BANDS_NM[1]])
    noise = 1.4826 * np.median(np.abs(steps - np.median(steps))) / np.sqrt(2)
    return flat, float(max(noise, 1e-9 * max(1., np.nanmax(np.abs(spectrum)))))


def _half_width(fwhm):
    """4 to 6 nm for the usual peaks. Only a clearly broader one gets more, up to 10 nm."""
    return min(MAX_HALF_NM, max(MIN_HALF_NM, min(1.25 * fwhm, USUAL_HALF_NM), .8 * fwhm))


def _turning(spectra, wavelength, angles, expected):
    """Where the signal that changes with the angle, in four or eight lobes, is strongest. None if none is certain."""
    near = np.flatnonzero(np.abs(wavelength - expected) <= _BANDS_NM[0])
    if len(near) < 5 or len(spectra) < 12 or np.ptp(angles) < 90.:
        return None
    best = None
    for lobes in (4, 8):
        phase = np.deg2rad(lobes * angles)
        design = np.column_stack((np.ones(len(angles)), (angles - angles.mean()) / np.ptp(angles), np.cos(phase), np.sin(phase)))
        found, *_ = np.linalg.lstsq(design, spectra[:, near], rcond=None)
        error = np.sqrt(((spectra[:, near] - design @ found) ** 2).sum(axis=0) / (len(angles) - 4) * 2 / len(angles))
        # One phase for all wavelengths: the direction in which most of the change lies.
        direction = np.linalg.svd(found[2:] / np.maximum(error, 1e-12), full_matrices=False)[0][:, 0]
        change = _smooth(direction @ found[2:])
        change = change if change[np.argmax(np.abs(change))] > 0 else -change
        certain = change / np.maximum(_smooth(error), 1e-12)
        if certain.max() >= MIN_SNR and (best is None or certain.max() > best[0]):
            top = int(np.argmax(np.where(certain >= MIN_SNR, change, -np.inf)))
            best = float(certain.max()), float(wavelength[near[top]])
    return None if best is None else best[1]


def line_heights(spectra, wavelength, window):
    """The height of a line of the peak's position and width on a curved background, at every angle. None if it does not fit in."""
    distance = (wavelength - window.peak_nm) / window.fwhm_nm
    near = np.abs(distance) <= _LINE_WIDTHS
    if near.sum() < 8:
        return None
    x = distance[near]
    shapes = np.column_stack((np.exp(-4 * np.log(2) * x ** 2), *(x ** n for n in range(4))))
    return spectra[:, near] @ np.linalg.pinv(shapes)[0]


def _own_change(spectra, wavelength, angles, window):
    """How much the peak itself changes with the angle, in four or eight lobes, relative to its mean height.

    Its height is fitted apart from the background. So a background that turns as
    well does not count, not even one that turns against the peak and hides its
    change in the sum. Neither does a steady peak beside which only the background
    changes. The peak minus the background segments must change alike, because that
    is what gives the angle. None if no change is certain.
    """
    height = line_heights(spectra, wavelength, window)
    if height is None:
        return None

    def level(segment):
        inside = (wavelength >= segment[0]) & (wavelength <= segment[1])
        return spectra[:, inside].mean(axis=1), np.mean(segment)
    peak, center = level(window.gate)
    (left, a), (right, b) = level(window.left), level(window.right)
    part = {"left": 0., "right": 1.}.get(window.sides, (center - a) / (b - a))
    net = peak - (left if part == 0 else right if part == 1 else (1 - part) * left + part * right)
    best = None
    for lobes in (4, 8):
        phase = np.deg2rad(lobes * angles)
        design = np.column_stack((np.ones(len(angles)), (angles - angles.mean()) / np.ptp(angles), np.cos(phase), np.sin(phase)))
        found, *_ = np.linalg.lstsq(design, np.column_stack((height, net)), rcond=None)
        error = max(np.sqrt(((height - design @ found[:, 0]) ** 2).sum() / (len(angles) - 4) * 2 / len(angles)), 1e-12)
        own, whole = found[2:, 0], found[2:, 1]
        change = float(np.hypot(*own))
        alike = own @ whole >= .5 * change * np.hypot(*whole)
        if alike and change >= MIN_OWN_SNR * error and (best is None or change / error > best[0]):
            best = change / error, change / max(float(height.mean()), 1e-12)
    return best[1] if best is not None and best[1] >= MIN_CHANGE else None


def _peak(spectrum, wavelength, expected):
    """(position, FWHM, SNR, shape) of the peak in one combined spectrum."""
    try:
        return _peak_above(spectrum, wavelength, expected, .5)
    except _NoPeak as exc:
        try:  # A strong neighbour beside the peak can fill half of the background range.
            return _peak_above(spectrum, wavelength, expected, .2)
        except _NoPeak:
            raise exc from None


def _peak_above(spectrum, wavelength, expected, level):
    flat, noise = _flat(spectrum, wavelength, expected, level)
    smooth = _smooth(flat)
    inside = np.flatnonzero(np.abs(wavelength - expected) <= SEARCH_NM)
    if len(inside) < 5:
        raise _NoPeak("too few wavelengths near the expected position")
    top = int(inside[np.argmax(smooth[inside])])
    height = float(smooth[top])
    if height < MIN_SNR * noise:
        raise _NoPeak(f"signal to noise {max(0., height / noise):.1f} is too low")
    if top - inside[0] < 2 or inside[-1] - top < 2:
        raise _NoPeak(f"the strongest signal lies at the edge of the searched range, {wavelength[top]:.2f} nm")
    near = np.abs(wavelength - expected) <= _BANDS_NM[0]  # Others further away only move the background segments.
    low, high = _above(smooth, top, height / 2)
    others = smooth.copy()
    others[low:high + 1] = -np.inf
    others[~near] = -np.inf
    # The flank of a line further away is no peak of its own.
    others[1:-1][(smooth[1:-1] < smooth[:-2]) | (smooth[1:-1] < smooth[2:])] = -np.inf
    if np.max(others) > .7 * height:
        raise _NoPeak(f"another peak at {wavelength[int(np.argmax(others))]:.2f} nm is as strong")
    raw_low, raw_high = _above(flat, low + int(np.argmax(flat[low:high + 1])), float(np.max(flat[low:high + 1])) / 2)
    if raw_high == raw_low:
        raise _NoPeak("the strongest signal is one pixel wide")
    fwhm = _crossing(wavelength, smooth, high, 1, height / 2) - _crossing(wavelength, smooth, low, -1, height / 2)
    core = slice(low, high + 1)
    position = float(np.average(wavelength[core], weights=np.maximum(smooth[core] - height / 2, 0.) + 1e-12))
    if fwhm > MAX_FWHM_NM:
        raise _NoPeak(f"the signal is {fwhm:.1f} nm wide, too broad for SHG")
    return position, fwhm, height / noise, (wavelength, flat, noise, height)


def find_window(data, expected_nm, settings) -> Window:
    """The window of one sweep. ``settings`` give the usual window, its gap and the spike removal."""
    from core.shg import _remove_cosmic_ray_spikes
    order = np.argsort(np.asarray(data.wavelength_nm, float))
    wavelength = np.asarray(data.wavelength_nm, float)[order]
    try:
        cleaned, _ = _remove_cosmic_ray_spikes(np.asarray(data.spectra, float)[:, order], wavelength,
                                               np.asarray(data.measured_angle_deg, float),
                                               replace(settings, remove_cosmic_rays=True))
        complete = np.isfinite(cleaned).all(axis=1)
        cleaned, angles = cleaned[complete], np.asarray(data.measured_angle_deg, float)[complete]
        if len(cleaned) < 3:
            raise _NoPeak("fewer than three complete spectra")
        # What is left of a spike sits in the largest values of one wavelength.
        ranked = np.sort(cleaned, axis=0)
        average = ranked[:max(1, len(ranked) - max(1, round(.02 * len(ranked))))].mean(axis=0)
        inside = np.abs(wavelength - expected_nm) <= SEARCH_NM
        beside = (np.abs(wavelength - expected_nm) >= 4.) & (np.abs(wavelength - expected_nm) <= _BANDS_NM[1])
        if inside.sum() < 5 or not beside.any():
            raise _NoPeak("the spectrum ends too close to the expected position")
        # Rank by a high quantile over neighbours, not the maximum, so that one pixel cannot select a spectrum.
        signal = np.quantile(cleaned[:, inside], .9, axis=1) - np.median(cleaned[:, beside], axis=1)
        bright = cleaned[np.argsort(signal)[-max(3, len(cleaned) // 4):]]
        position, fwhm, snr, shape = _peak(np.median(bright, axis=0), wavelength, expected_nm)
        try:
            other = _peak(average, wavelength, expected_nm)[0]
        except _NoPeak:
            other = None  # Weak in the average. The bright angles decide.
        if other is not None and abs(other - position) > max(1., fwhm / 2):
            raise _NoPeak(f"the average peaks at {other:.2f} nm, the bright angles at {position:.2f} nm")
        half = float(np.ceil(10 * _half_width(fwhm)) / 10)
        room = min(position - wavelength[0], wavelength[-1] - position)
        if room < MIN_HALF_NM:
            raise _NoPeak("the peak lies at the end of the spectrum")
        position, half = round(position, 2), min(half, float(np.floor(100 * (room - .01)) / 100))
        window = _window(position, half, settings, (shape,), found=True, peak_nm=position, expected_nm=float(expected_nm), fwhm_nm=round(fwhm, 2),
                       snr=round(snr, 1), message=f"Peak found at {position:g} nm, window {position - half:g}–{position + half:g} nm.")
        known = np.isfinite(angles)
        turning = _turning(cleaned[known], wavelength, angles[known], expected_nm)
        if turning is None or abs(turning - position) <= max(1., fwhm / 2):
            return window
        # A background that changes more than the peak is no reason against the peak, if that changes as well.
        change = _own_change(cleaned[known], wavelength, angles[known], window)
        if change is None:
            raise _NoPeak(f"the strongest signal at {position:.2f} nm is not the one that changes with the angle, at {turning:.2f} nm")
        return replace(window, message=f"{window.message} The signal at {turning:.2f} nm changes with the angle as well.")
    except _NoPeak as exc:
        half = (settings.gate_max_nm - settings.gate_min_nm) / 2
        return _window(float(expected_nm), half, settings, found=False, peak_nm=None, expected_nm=float(expected_nm),
                       message=f"No reliable peak, the default window is used: {exc}.")


def shared_window(windows, settings) -> Window:
    """One window for a reference and a sample: it covers both of theirs."""
    if len(windows) == 1:
        return windows[0]
    low, high = min(w.gate[0] for w in windows), max(w.gate[1] for w in windows)
    found = all(w.found for w in windows)
    text = " ".join(f"{name}: {w.message}" for name, w in zip(("Reference", "Sample"), windows))
    values = dict(peak_nm=None, expected_nm=windows[0].expected_nm)
    message = f"Both sweeps use {low:g}–{high:g} nm, the range of both windows."
    shapes = tuple(w.shape for w in windows) if found else ()
    try:
        shared = _window((low + high) / 2, (high - low) / 2, settings, shapes, found=found, message=message, **values)
    except _NoPeak as exc:
        shared = _window((low + high) / 2, (high - low) / 2, settings, found=False, message=f"{message} But {exc}.", **values)
    return replace(shared, message=f"{shared.message} {text}")
