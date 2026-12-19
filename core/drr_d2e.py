"""Map-wide D2E selection and differentiation on the measured eV axis."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from core.drr_d2e_settings import DEFAULT_SIGMA_MEV, GAUSSIAN_RADIUS_SIGMAS, D2eSettings
from core.load_cancellation import check_load_cancelled
from core.processing import apply_sg_derivative_energy, clamp_sg_window


def _weights(relative, degree, radius):
    """Second derivative weights on actual energy offsets divided by radius."""
    design = np.polynomial.polynomial.polyvander(relative, degree)
    # sqrt(Hann²) multiplies both the design and the observations.
    taper = np.cos(.5 * np.pi * relative)**2
    inverse = np.linalg.pinv(design * taper[..., None])
    return 2 * inverse[..., 2, :] * taper / radius**2


@lru_cache(maxsize=128)
def _uniform_weights(window, degree):
    radius = window / 2
    return _weights((np.arange(window) - window//2) / radius, degree, radius)


def _cuts(x, boundaries):
    # Background changes and large acquisition gaps break the fit.
    steps = np.diff(x)
    holes = np.flatnonzero(steps > 4*np.median(steps)) + 1
    cuts = np.union1d(holes, np.searchsorted(x, boundaries))
    return cuts[(cuts > 0) & (cuts < len(x))]


def _gaussian_weights(offsets, cells, sigma):
    """Integrate G'' over the measured channels, correcting discrete moments.

    On a dense axis the kernel is proportional to (u² - 1) G(u). Remove
    the constant and linear parts of u² on each actual grid, then normalize
    to differentiate a quadratic exactly. This also rejects baseline slopes.
    """
    u = offsets / sigma
    q = cells * np.exp(-.5 * u**2)
    q /= q.sum(axis=1, keepdims=True)

    def mean(values):
        return (q * values).sum(axis=1, keepdims=True)

    centered = u - mean(u)
    residual = u**2 - mean(u**2)
    variance = mean(centered**2)
    residual -= centered * mean(centered * residual) / np.maximum(variance, 1e-12)
    norm = mean(residual**2)
    valid = (variance > 1e-6) & (norm > 1e-6)
    return np.divide(2 * q * residual, sigma**2 * norm, out=np.zeros_like(q),
                     where=valid), valid[:, 0]


def _build_operator(x, radius, degree):
    """Share the operator across gates. A missing polynomial degree selects G''."""
    from scipy.sparse import csr_matrix

    cells = np.gradient(x) if degree is None else None
    left = np.searchsorted(x, x-radius, side="right")
    right = np.searchsorted(x, x+radius, side="left")
    size = right - left
    # Never extrapolate past a segment or fit a poorly supported edge.
    usable = ((x - x[0] >= radius - (x[1]-x[0])) &
              (x[-1] - x >= radius - (x[-1]-x[-2])) &
              (size >= (5 if degree is None else degree+1)))
    size[~usable] = 0
    ptr = np.r_[0, np.cumsum(size)]
    cols = np.empty(ptr[-1], dtype=np.int32)
    data = np.empty(ptr[-1], dtype=float)
    # Group equal-length neighborhoods to batch the SVD without resampling.
    for count in np.unique(size[usable]):
        targets = np.flatnonzero(size == count)
        batch = max(1, 16384 // count)
        offsets = np.arange(count)
        for start in range(0, len(targets), batch):
            check_load_cancelled()
            group = targets[start:start+batch]
            indices = left[group, None] + offsets
            positions = ptr[group, None] + offsets
            cols[positions] = indices
            delta = x[indices]-x[group, None]
            if degree is None:
                weights, valid = _gaussian_weights(delta, cells[indices], radius / GAUSSIAN_RADIUS_SIGMAS)
                usable[group] = valid
                data[positions] = weights
            else:
                data[positions] = _weights(delta/radius, degree, radius)
    return csr_matrix((data, cols, ptr), shape=(len(x), len(x))), usable


@lru_cache(maxsize=8)
def _cached_operator(axis_bytes, radius, degree):
    return _build_operator(np.frombuffer(axis_bytes, dtype=float), radius, degree)


def _local_rows(z, x, radius, boundaries, *, window=None, degree=None):
    """Fixed energy bandwidth. Missing samples invalidate only their footprint."""
    if x[0] > x[-1]:
        return _local_rows(z[:, ::-1], x[::-1], radius, boundaries,
                           window=window, degree=degree)[:, ::-1]
    out = np.full(z.shape, np.nan)
    step = (x[-1]-x[0]) / (len(x)-1)
    edges = np.r_[0, _cuts(x, boundaries), len(x)]
    for lo, hi in zip(edges[:-1], edges[1:]):
        check_load_cancelled()
        axis = x[lo:hi]
        if len(axis) < max(5, (degree or 0)+1):
            continue
        if degree is not None and np.allclose(np.diff(axis), step, rtol=1e-9, atol=1e-14):
            if len(axis) < window:
                continue
            half = window // 2
            kernel = _uniform_weights(window, degree) / step**2
            for i in range(0, len(z), 64):
                check_load_cancelled()
                rows = sliding_window_view(z[i:i+64, lo:hi], window, axis=1)
                out[i:i+64, lo+half:hi-half] = np.einsum("ijk,k->ij", rows, kernel)
        else:
            # Cache only small geometry, never measured intensities.
            if len(axis) <= 4096 and radius <= 48 * np.min(np.diff(axis)):
                operator, usable = _cached_operator(axis.tobytes(), radius, degree)
            else:
                operator, usable = _build_operator(axis, radius, degree)
            for i in range(0, len(z), 64):
                check_load_cancelled()
                part = (operator @ z[i:i+64, lo:hi].T).T
                part[:, ~usable] = np.nan
                out[i:i+64, lo:hi] = part
    out[~np.isfinite(out)] = np.nan
    return out


def _complete_spectra(x, region):
    """Batch complete rows. Split only the rows that actually have holes."""
    finite = np.isfinite(region)
    complete = finite.all(axis=1)
    if np.any(complete):
        yield x, region[complete]
    for i in np.flatnonzero(~complete):
        edges = np.flatnonzero(np.diff(np.r_[False, finite[i], False]))
        for start, stop in edges.reshape(-1, 2):
            if stop - start >= 31:
                yield x[start:stop], region[i:i+1, start:stop]


def _feature_scale(cube):
    """Estimate a narrow resolved width in eV and noise relative to prominence."""
    from scipy.signal import find_peaks, savgol_filter

    x = np.asarray(cube.energy)
    if len(x) < 63 or not len(cube.Z):
        return None
    indices = np.linspace(0, len(cube.Z)-1, min(len(cube.Z), 33), dtype=int)
    sample = np.asarray(cube.Z[indices], float)
    if x[0] > x[-1]:
        x, sample = x[::-1], sample[:, ::-1]
    edges = np.r_[0, _cuts(x, cube.drr_background_boundaries), len(x)]
    widths, ratios = [], []
    for lo, hi in zip(edges[:-1], edges[1:]):
        if hi-lo < 31:
            continue
        for axis, rows in _complete_spectra(x[lo:hi], sample[:, lo:hi]):
            check_load_cancelled()
            # Residual against a line through the two neighbors, normalized
            # for the noise gain of this particular triplet of energies.
            t = (axis[1:-1]-axis[:-2]) / (axis[2:]-axis[:-2])
            diff = rows[:, 1:-1] - (1-t)*rows[:, :-2] - t*rows[:, 2:]
            diff /= np.sqrt(1 + (1-t)**2 + t**2)
            diff -= np.median(diff, axis=1, keepdims=True)
            noises = np.median(np.abs(diff), axis=1) / .67449
            # The small pilot only locates features. It never feeds the fit.
            pilots = savgol_filter(rows, 7, 2, axis=1)
            channels = np.arange(len(axis))
            for pilot, noise, amplitude in zip(pilots, noises, np.ptp(rows, axis=1)):
                if amplitude == 0:
                    continue
                for sign in (-1, 1):
                    _, props = find_peaks(sign * pilot, prominence=max(5*noise, .005*amplitude),
                                          width=(3, len(pilot)/3))
                    if props["widths"].size:
                        widths.extend(np.interp(props["right_ips"], channels, axis)
                                      - np.interp(props["left_ips"], channels, axis))
                        ratios.extend(noise / props["prominences"])
    if not widths:
        return None
    return float(np.percentile(widths, 20)), float(np.median(ratios))


def _channel_step_mev(x):
    """Mean sampling interval without counting acquisition gaps as channels."""
    steps = np.abs(np.diff(x))
    return float(1000 * steps[steps <= 4*np.median(steps)].mean())


def _recommend_sigma(width_ev, noise, step_mev, count):
    """Heuristic using the narrow end of the measured peak-width distribution."""
    # Keep the reference sigma between 1/5 and 1/2 of a resolved peak width.
    # Derivative noise scales approximately as sigma^(-5/2) for white noise.
    # Only adjust outside the usual 1–3% noise-to-prominence range.
    width_mev = 1000 * width_ev
    base = np.clip(DEFAULT_SIGMA_MEV, width_mev / 5, width_mev / 2)
    correction = np.clip((noise / np.clip(noise, .01, .03))**.4, .75, 1.5)
    # Keep the kernel sampled and leave room on both sides of the spectrum.
    upper = min(6., (count-1)/16) * step_mev
    sigma = np.clip(base * correction, 1.25 * step_mev, upper)
    return float(f"{sigma:.6g}")


def energy_second(cube, *, mode, window, polyorder, certified_bn=False, sigma_mev=DEFAULT_SIGMA_MEV):
    """Resolve one immutable setting per source, independent of display and ROI."""
    check_load_cancelled()
    x = np.asarray(cube.energy, dtype=float)
    if mode not in ("auto", "gaussian", "sg", "weighted"):
        raise ValueError("Unknown D2E method.")
    if x.ndim != 1 or len(x) < 5:
        raise ValueError("Derivative needs at least 5 energy points.")
    step = abs(x[-1] - x[0]) / (len(x)-1)
    if not certified_bn and mode != "sg":
        if not np.all(np.isfinite(x)) or not (np.all(np.diff(x) > 0) or np.all(np.diff(x) < 0)):
            raise ValueError("D2E needs distinct, ordered energy coordinates.")
    if certified_bn:
        method, reason = "sg", "Using the validated BN settings."
    elif mode == "auto":
        processing = (getattr(cube, "import_metadata", None) or {}).get("processing", {})
        if isinstance(processing, dict) and processing.get("derivative_order") not in (None, 0):
            raise ValueError("This map is already a derivative. Open the original ΔR/R for Auto D2E.")
        scale = _feature_scale(cube)
        if scale is None:
            method, window, polyorder = "sg", 21, 2
            reason = "Auto used standard SG because peak width was uncertain."
        else:
            method, reason = "gaussian", "Auto selected from peak widths and noise."
            sigma_mev = _recommend_sigma(*scale, _channel_step_mev(x), len(x))
    else:
        method, reason = mode, "Manual settings."
    if method != "gaussian" and polyorder < 2:
        raise ValueError("D2E requires polynomial order 2 or higher.")
    if method == "sg":
        result, used = apply_sg_derivative_energy(cube, derivative=2,
                                                 window_length=window, polyorder=polyorder)
        settings = D2eSettings(method, used, polyorder, float(step*(used-1)*1000), reason)
    else:
        z = np.asarray(cube.Z, float)
        if method == "gaussian":
            if not np.isfinite(sigma_mev) or sigma_mev <= 0:
                raise ValueError("Gaussian σ must be a positive number in meV.")
            radius = GAUSSIAN_RADIUS_SIGMAS * sigma_mev / 1000
            values = _local_rows(z, x, radius, cube.drr_background_boundaries)
            settings = D2eSettings(method, None, None, 2*radius*1000, reason,
                                   sigma_mev, sigma_mev / _channel_step_mev(x))
        else:
            used = clamp_sg_window(window, n_energy=len(x), polyorder=polyorder)
            values = _local_rows(z, x, step*used/2, cube.drr_background_boundaries,
                                 window=used, degree=polyorder)
            settings = D2eSettings(method, used, polyorder, float(step*used*1000), reason)
        if not np.any(np.isfinite(values)):
            if method == "gaussian":
                raise ValueError("No complete Gaussian fit. Check σ against the spacing and available energy range.")
            raise ValueError("No complete D2E window. Choose a smaller window or standard SG.")
        label = "d2(DR/R)/dE2"
        result = replace(cube, energy=x.copy(), gate=cube.gate.copy(), Z=values,
            gate_coordinates={k: v.copy() for k, v in cube.gate_coordinates.items()},
            title=f"{cube.title or 'DR/R'} ({label})", cbar_label=label)
    check_load_cancelled()
    return result, settings
