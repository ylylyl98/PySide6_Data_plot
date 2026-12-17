"""Processing of spectral slices on their measured energy coordinates."""
from __future__ import annotations

from functools import lru_cache

import numpy as np


def _derivative_weights(energy, window):
    degree = min(3, window - 1)
    for channel in range(energy.size):
        start = min(max(0, channel - window // 2), energy.size - window)
        offsets = energy[start:start + window] - energy[channel]
        scale = np.max(np.abs(offsets))
        design = np.vander(offsets / scale, N=degree + 1, increasing=True)
        yield start, 2 * np.linalg.pinv(design)[2] / scale**2


@lru_cache(maxsize=4)
def _cached_derivative_weights(sorted_energy_bytes, window):
    # The fit depends only on the measured grid and window, never on intensity.
    energy = np.frombuffer(sorted_energy_bytes, dtype=float)
    return tuple(_derivative_weights(energy, window))


def process_spectral_slice(cut, mode='spectrum', window=9, *, is_rc=False):
    """Return a new result; never mutate acquired spectra or their coordinates.

    The second derivative uses a local cubic least-squares polynomial (quadratic
    for a three-point window). Actual energy offsets handle unequal spacing.
    At either edge the nearest full window is used, without extrapolating data.
    A missing channel propagates NaN through the affected fitting windows.
    """
    result = dict(cut)
    result['processing'] = mode
    result['signal_label'] = 'RC (ΔI/I₀)' if is_rc else 'PL Intensity (a.u.)'
    if mode == 'spectrum':
        return result
    if mode != 'second_derivative':
        raise ValueError(f'Unknown spectral processing: {mode}')
    energy = np.asarray(cut['energy'], dtype=float)
    spectra = np.asarray(cut['spectra'], dtype=float)
    if energy.ndim != 1 or spectra.ndim != 2 or spectra.shape[1] != energy.size:
        raise ValueError('Spectra must contain one column per energy channel.')
    if not isinstance(window, (int, np.integer)) or window < 3 or window % 2 != 1 or window > energy.size:
        raise ValueError('Derivative window must be odd, at least 3, and no larger than the channel count.')
    if not np.all(np.isfinite(energy)) or len(np.unique(energy)) != energy.size:
        raise ValueError('The energy axis must contain finite, distinct values for differentiation.')
    order = np.argsort(energy)
    energy_sorted, values = energy[order], spectra[:, order]
    derivative = np.empty_like(values)
    # Stream unusually large fits instead of retaining quadratic-sized weights.
    if energy.size * window <= 1_000_000:
        fits = _cached_derivative_weights(energy_sorted.tobytes(), int(window))
    else:
        fits = _derivative_weights(energy_sorted, window)
    for channel, (start, weights) in enumerate(fits):
        derivative[:, channel] = values[:, start:start + window] @ weights
    result['spectra'] = np.empty_like(derivative)
    result['spectra'][:, order] = derivative
    result['derivative_window'] = int(window)
    result['signal_label'] = 'd²RC/dE² (eV⁻²)' if is_rc else 'd²PL/dE² (a.u./eV²)'
    return result
