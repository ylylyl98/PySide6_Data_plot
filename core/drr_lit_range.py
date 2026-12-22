"""Energy range where the raw spectrum is illuminated evenly enough to plot.

At both sides of a frame the raw intensity falls steeply, often to a flat dark
level. ΔR/R there reflects the optics, not the sample, and D2E turns the slope
into strong vertical bands. Only display limits use this; exported data is full.
"""
from __future__ import annotations

import numpy as np

_OUTER = .25     # A side edge must lie in this fraction of the frame.
_FALL = .75      # The outermost level relative to the end of the slope.
_LIT = .25      # Below this fraction of the median, the edge is still dark.
_FLAT = .12      # The slope has ended below this fraction of its steepest value.


def _knee(level):
    """Index where the first steep rise from index 0 has ended, or 0 without one.

    The steepest slope is tracked from the side inwards. A sharp resonance
    farther in can be steeper than the edge, but is never reached.
    """
    outer = max(8, int(len(level) * _OUTER))
    slope = np.gradient(level)
    peak = np.maximum.accumulate(slope)
    lit = level >= _LIT * np.median(level)
    ended = lit & (slope <= _FLAT * peak)
    # Three pixels in a row, so one noisy sample cannot end the slope early.
    runs = np.flatnonzero(ended[:outer] & ended[1:outer + 1] & ended[2:outer + 2])
    if not len(runs) or level[:3].mean() >= _FALL * level[runs[0]]:
        return 0
    return int(runs[0])


def lit_range(energy, spectrum):
    """Return (low, high) in energy, or None when neither side falls off."""
    from scipy.ndimage import gaussian_filter1d, median_filter
    energy, spectrum = np.asarray(energy, float), np.asarray(spectrum, float)
    if energy.ndim != 1 or energy.shape != spectrum.shape or len(energy) < 80 or not (
            np.isfinite(energy).all() and np.isfinite(spectrum).all()):
        return None
    order = np.argsort(energy)
    energy, level = energy[order], median_filter(spectrum[order], 5, mode="nearest")
    level = gaussian_filter1d(level, 2., mode="nearest")
    first, last = _knee(level), len(level) - 1 - _knee(level[::-1])
    if (first, last) == (0, len(level) - 1) or last - first < len(level) // 2:
        return None
    return float(energy[first]), float(energy[last])


def lit_range_of(folder, files, background=""):
    """Prefer the reference: it has no sample resonances near an edge."""
    from core.drr_sources import _read_csv_spectral_sample, resolve_source_path
    try:
        energy, spectra = _read_csv_spectral_sample(
            resolve_source_path(folder, background or files[0]), max_frames=32)
        return lit_range(energy, np.nanmedian(spectra, axis=0))
    except (OSError, ValueError, IndexError):
        return None
