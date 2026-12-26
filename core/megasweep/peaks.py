"""Likely peaks of a reflection scan, how they move over the gates, and the energy range that holds one.

Nothing here knows about the page. All settings are in :class:`PeakConfig`.

A feature is found in the smoothed second derivative (the Gaussian D2E of the DR/R page) together with its
Hilbert transform. The magnitude of the two has one maximum at the center of a resonance, whether it shows as a
peak, a dip or one after the other. A steady interference ripple has a constant magnitude, and a sloping
background none. The extrema of one spectrum come from the detector of the peak analysis, and the limits on
shift, strength and width between neighbours are those of its seeded tracking, applied here on both gate axes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True)
class PeakConfig:
    grid_mev: float = 0.5
    smooth_mev: float = 1.8  # Gaussian sigma, of the spectrum and of its second derivative.
    min_channels: float = 1.5  # The same sigma is never less than this many channels.
    detect_snr: float = 5.0  # A weaker feature is never used.
    certain_snr: float = 6.0  # Where tracking starts, and what a dark mark needs.
    lone_snr: float = 8.0  # What marks a feature that only one spectrum shows.
    pair_snr: float = 6.0  # High minus low point against the noise of the spectrum, for the range.
    min_relative: float = 0.02  # Prominence against the strongest feature of the same spectrum.
    min_contrast: float = 0.35  # Prominence against its own height. A ripple or a shoulder has less.
    max_per_spectrum: int = 16
    min_distance_mev: float = 1.0
    max_shift_mev: float = 3.0  # Between neighbouring points of a fine grid.
    travel_mev: float = 90.0  # Over a whole gate axis. A coarse grid allows this divided by its points.
    max_step_mev: float = 9.0
    strength_ratio: float = 5.0
    width_ratio: float = 2.5
    neighbours: int = 2  # Tracked points beside a point that keep it.
    max_gap: int = 2  # Points without the feature that a track may cross.
    max_hops: int = 10  # How often it may do so.
    min_points: int = 12
    certain_fraction: float = 0.03  # Of all points, for a dark mark.
    max_tracks: int = 24
    min_change: float = 0.08  # Relative change of strength with the gates that a dark mark needs, or a shift.
    trim_percent: float = 3.0  # Extreme positions left out of the range at each end.
    reach: float = 2.5  # Search for the high and low point, in half widths of the feature.
    radius_mev: float = 14.0  # The same search never goes further.
    margin_mev: float = 2.0
    dark_background: float = 0.03  # Of its bright part. Less makes the contrast doubtful.
    background_share: float = 0.5  # A feature of the background itself, against the one of the contrast.
    spike: float = 10.0  # Single channels this many noise widths off are replaced.


@dataclass
class Finder:
    """What finds features in spectra on one energy axis."""
    order: np.ndarray  # Usable channels by rising energy.
    energy: np.ndarray
    grid: np.ndarray
    smoothing: np.ndarray
    response: np.ndarray  # Complex second derivative on the grid.
    gain: np.ndarray  # Noise of the response for unit noise of each spectrum.
    profile: np.ndarray  # Relative noise of the channels.
    inside: tuple
    config: PeakConfig


@dataclass
class PeakScan:
    finder: Finder
    smooth: np.ndarray  # Spectra and response magnitude on the grid, one row for each frame.
    magnitude: np.ndarray
    energies: np.ndarray  # (track, frame), NaN where the feature is not found.
    snr: np.ndarray
    noise: np.ndarray  # Of each spectrum.
    certain: np.ndarray  # One flag for each track.
    change: list = field(default_factory=list)  # Features of the change spectrum.


@dataclass(frozen=True)
class Range:
    low: float
    high: float
    lowest: float  # Center of the feature over the scan.
    highest: float
    points: int
    mixed: bool  # No fixed range holds this feature alone.
    mixed_fraction: float  # Points where the center of another feature is in the range.


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError('Megasweep operation cancelled')


def change_spectrum(intensity):
    """How much the counts at each energy change over the scan. It needs no background."""
    counts = np.asarray(intensity, float)
    with np.errstate(all='ignore'):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            mean, spread = np.nanmean(counts, axis=0), np.nanstd(counts, axis=0)
        return np.where(np.abs(mean) > 1e-12, spread / np.abs(mean), np.nan)


def make_finder(energy, sample, config=PeakConfig()):
    """Prepare for one energy axis. ``sample`` are some of its spectra. None if it has too few channels."""
    from scipy.signal import hilbert
    from core.drr_d2e import GAUSSIAN_RADIUS_SIGMAS, _build_operator
    energy, sample = np.asarray(energy, float), np.atleast_2d(np.asarray(sample, float))
    usable = np.flatnonzero(np.isfinite(energy) & (np.isfinite(sample).mean(axis=0) > .5))
    order = usable[np.argsort(energy[usable], kind='stable')]
    order = order[np.r_[True, np.diff(energy[order]) > 0]] if order.size else order
    x = energy[order]
    if x.size < 32:
        return None
    sigma = max(config.smooth_mev / 1000, config.min_channels * float(np.median(np.diff(x))))
    radius = GAUSSIAN_RADIUS_SIGMAS * sigma
    if x[-1] - x[0] < 14 * sigma:
        return None
    padded = np.r_[x[0] - np.arange(x.size - 1, 0, -1) * (x[1] - x[0]), x,
                   x[-1] + np.arange(1, x.size) * (x[-1] - x[-2])]
    keep = (padded >= x[0] - 1.1 * radius) & (padded <= x[-1] + 1.1 * radius)
    padded = padded[keep]
    derivative = _build_operator(padded, radius, None)[0].toarray()
    # Continue the spectrum beyond its ends by its own odd reflection, which keeps a slope a slope.
    fold = np.zeros((padded.size, x.size))
    first = int(np.argmin(np.abs(padded - x[0])))
    for row in range(padded.size):
        place = row - first
        if place < 0:
            fold[row, 0] += 2; fold[row, -place] -= 1
        elif place >= x.size:
            fold[row, -1] += 2; fold[row, 2 * (x.size - 1) - place] -= 1
        else:
            fold[row, place] = 1
    derivative = (derivative @ fold)[first:first + x.size]
    grid = np.linspace(x[0], x[-1], int(np.ceil((x[-1] - x[0]) / min(config.grid_mev / 1000, sigma / 3))) + 1)
    right = np.clip(np.searchsorted(x, grid), 1, x.size - 1)
    part = (grid - x[right - 1]) / (x[right] - x[right - 1])
    second = (1 - part)[:, None] * derivative[right - 1] + part[:, None] * derivative[right]
    pad = grid.size
    response = hilbert(np.pad(second, ((pad, pad), (0, 0))), axis=0)[pad:-pad]
    cells = np.gradient(x)
    weights = np.exp(-.5 * ((grid[:, None] - x) / sigma)**2) * cells
    weights /= weights.sum(axis=1, keepdims=True)
    # Noise differs over the detector, mostly with the light on it.
    third = np.abs(np.diff(sample[np.isfinite(sample[:, order]).sum(axis=1) > 8][:, order], n=3, axis=1))
    with np.errstate(all='ignore'):
        scale = np.nanmedian(third, axis=1, keepdims=True)
        relative = np.where(scale > 0, third / scale, np.nan)
    relative = relative[np.isfinite(relative).any(axis=1)]
    profile = np.ones(x.size)
    if len(relative):
        from scipy.ndimage import median_filter, uniform_filter1d
        middle = np.nanmedian(relative, axis=0) if len(relative) > 20 else np.ones(x.size - 3)
        width = max(9, x.size // 16)
        middle = uniform_filter1d(median_filter(np.nan_to_num(middle, nan=1.), width, mode='nearest'), width, mode='nearest')
        profile = np.interp(np.arange(x.size), np.arange(middle.size) + 1.5, np.maximum(middle, .1))
    gain = np.sqrt((np.abs(response)**2 / 2) @ profile**2)
    edge = 1.5 * sigma
    return Finder(order, x, grid, weights.T.astype(np.float32), response.T.astype(np.complex64), gain, profile,
                  (float(x[0] + edge), float(x[-1] - edge)), config)


def _transform(finder, spectra):
    """Smoothed spectra, response magnitude and its noise on the grid. Rows without a spectrum are NaN."""
    rows = np.asarray(spectra, float)[:, finder.order]
    missing = ~np.isfinite(rows)
    empty = missing.mean(axis=1) > .2
    rows = rows.copy()
    channels = np.arange(rows.shape[1])
    for i in np.flatnonzero(missing.any(axis=1) & ~empty):
        rows[i, missing[i]] = np.interp(channels[missing[i]], channels[~missing[i]], rows[i, ~missing[i]])
    rows[empty] = 0
    third = np.abs(np.diff(rows, n=3, axis=1)) / finder.profile[1:-2]
    noise = np.median(third, axis=1) / (.67448975 * np.sqrt(20))
    # A cosmic ray is one or two channels wide and would look like a strong narrow feature.
    bend = np.abs(rows[:, 2:-2] - .5 * (rows[:, :-4] + rows[:, 4:]))
    limit = finder.config.spike * noise[:, None] * finder.profile[2:-2]
    neighbours = np.maximum(np.abs(rows[:, 4:] - rows[:, :-4]), limit)
    spikes = np.argwhere((bend > limit) & (bend > 4 * neighbours) & (noise[:, None] > 0))
    if len(spikes):
        original = rows.copy()
        for i, j in spikes:
            near = original[i, max(0, j - 3):j + 8]
            rows[i, j + 2] = np.median(near)
    centered = (rows - rows.mean(axis=1, keepdims=True)).astype(np.float32)
    magnitude = np.abs(centered @ finder.response)
    smooth = rows.astype(np.float32) @ finder.smoothing
    magnitude[empty] = np.nan
    smooth[empty] = np.nan
    # Without noise, rounding is what remains.
    floor = 1e-6 * np.abs(centered).max(axis=1)
    return smooth, magnitude, np.maximum(noise, floor)


def _features(finder, magnitude, noise):
    """The features of one spectrum: energy, signal to noise, height and width."""
    from core.drr_peak_analysis import PeakAnalysisSettings, _detect
    c, grid = finder.config, finder.grid
    noise = noise * finder.gain
    if not np.isfinite(magnitude).all():
        return []
    settings = PeakAnalysisSettings(grid[0], grid[-1], 0, 0, source='raw', polarity='peaks', prominence=c.min_relative,
                                    min_distance_mev=c.min_distance_mev, max_peaks=2 * c.max_per_spectrum)
    found = []
    for p in _detect(grid, magnitude, settings):
        i = int(np.searchsorted(grid, p['energy']))
        i = i if grid[i] == p['energy'] else i - 1
        height = float(magnitude[i])
        snr = min(height, p['prominence']) / float(noise[i])
        if snr < c.detect_snr or p['prominence'] < c.min_contrast * height:
            continue
        before, after = float(magnitude[i - 1]), float(magnitude[i + 1])
        bend = before - 2 * height + after
        energy = grid[i] + (.5 * (before - after) / bend if bend < 0 else 0) * (grid[1] - grid[0])
        if finder.inside[0] <= energy <= finder.inside[1]:
            found.append((float(energy), snr, height, p['width_mev']))
    return sorted(found, key=lambda f: -f[1])[:c.max_per_spectrum]


def frame_features(finder, spectrum):
    """The features of one spectrum by energy, with its smoothed curve and response for :func:`single_range`."""
    if finder is None:
        return [], None, None
    smooth, magnitude, noise = _transform(finder, np.asarray(spectrum, float)[None])
    return sorted(_features(finder, magnitude[0], noise[0])), smooth[0], magnitude[0]


def change_features(energy, intensity, config=PeakConfig()):
    """Energies where the counts change most with the gates."""
    change = change_spectrum(intensity)
    finder = make_finder(energy, change, config)
    return [f for f in frame_features(finder, change)[0] if f[1] >= config.certain_snr] if finder else []


def grid_places(x, y):
    """Row and column of each frame, and the frame at each place (-1 for a missing point).

    Points that form no grid, or were measured repeatedly, are neighbours in the order of acquisition.
    """
    x, y = np.asarray(x, float), np.asarray(y, float)
    valid = np.isfinite(x) & np.isfinite(y)
    count = x.size
    a, b = np.unique(x[valid]), np.unique(y[valid])
    if valid.any() and a.size * b.size <= 10 * valid.sum():
        rows, columns = np.searchsorted(a, x[valid]), np.searchsorted(b, y[valid])
        frames = np.full((a.size, b.size), -1)
        frames[rows, columns] = np.flatnonzero(valid)
        if (frames >= 0).sum() == valid.sum():
            return frames
    return np.arange(count)[None, :]


def _near(tracked, reach):
    """Mean of the tracked values around each place, and how many there are."""
    from scipy.ndimage import uniform_filter
    known, size = np.isfinite(tracked), 2 * reach + 1
    count = np.round(uniform_filter(known.astype(float), size, mode='constant') * size**2)
    total = uniform_filter(np.where(known, tracked, 0.), size, mode='constant') * size**2
    with np.errstate(all='ignore'):
        return np.where(count > 0, total / count, np.nan), count


def _grow(features, seed, steps, config):
    """Follow one feature from its clearest point to neighbours on both axes. Gives its choice at each place.

    ``features`` are energy, signal to noise, and the logarithms of height and width.
    """
    shape = features.shape[1:3]
    limits = np.array([steps, np.log(config.strength_ratio), np.log(config.width_ratio)])
    chosen = np.full(shape, -1)
    known = features[[0, 2, 3]]
    tracked = np.full((3, *shape), np.nan)
    total, count = np.zeros((3, shape[0] + 2, shape[1] + 2)), np.zeros((shape[0] + 2, shape[1] + 2))
    around = [(i, j) for i in (0, 1, 2) for j in (0, 1, 2) if (i, j) != (1, 1)]
    exists = np.isfinite(features[0]).any(axis=2)

    def take(rows, columns, k):
        """Add these places. Gives the free places beside them."""
        chosen[rows, columns] = k
        values = known[:, rows, columns, k]
        tracked[:, rows, columns] = values
        beside = np.zeros_like(count, bool)
        for i, j in around:
            for part, value in zip(total, values):
                np.add.at(part, (rows + i, columns + j), value)
            np.add.at(count, (rows + i, columns + j), 1)
            beside[rows + i, columns + j] = True
        return np.nonzero(beside[1:-1, 1:-1] & (chosen < 0) & exists)

    def choose(rows, columns, expected, shift):
        """The nearest feature that fits the surroundings, where there is one."""
        off = np.abs(known[:, rows, columns] - expected[:, :, None])
        with np.errstate(invalid='ignore'):
            good = (off[0] <= limits[0] * shift) & (off[1] <= limits[1]) & (off[2] <= limits[2])
        off = np.where(good, off[0], np.inf)
        k = off.argmin(axis=1)
        fits = np.isfinite(off[np.arange(k.size), k])
        return rows[fits], columns[fits], k[fits]

    front = take(*(np.array([v]) for v in seed))
    for _ in range(config.max_hops):
        while front[0].size:
            rows, columns = front
            expected = total[:, rows + 1, columns + 1] / count[rows + 1, columns + 1]
            added = choose(rows, columns, expected, 1)
            if not added[0].size:
                break
            front = take(*added)
        for reach in range(2, config.max_gap + 2):
            near = [_near(values, reach) for values in tracked]
            rows, columns = np.nonzero((near[0][1] > 0) & (chosen < 0) & exists)
            added = choose(rows, columns, np.array([mean[rows, columns] for mean, _ in near]), 1 + .5 * (reach - 1))
            if added[0].size:
                break
        else:
            break
        front = take(*added)
    # A single point beside its surroundings, or without any, is no part of a continuous motion.
    for _ in range(2):
        mean, near = _near(tracked[0], 1)
        with np.errstate(all='ignore'):
            others = np.where(near > 1, (mean * near - tracked[0]) / (near - 1), np.nan)
            wrong = (chosen >= 0) & ~((near >= 1 + min(config.neighbours, max(shape) - 1)) & (np.abs(tracked[0] - others) <= steps))
        chosen[wrong] = -1
        tracked[0][wrong] = np.nan
    return chosen


def track_peaks(energy, spectra, x, y, *, intensity=None, background=None, config=PeakConfig(), cancelled=None):
    """Find the features of every spectrum and follow each one over the grid of both gates.

    ``spectra`` is an array of (frame, channel), or a function that gives those of a slice of frames.
    ``intensity`` are the raw counts, for the change spectrum, and ``background`` is the reference spectrum.
    None if the axis has too few channels.
    """
    count = len(np.asarray(x))
    part = spectra if callable(spectra) else lambda frames: np.asarray(spectra)[frames]
    if not count:
        return None
    finder = make_finder(energy, part(np.unique(np.linspace(0, count - 1, min(count, 300)).astype(int))), config)
    if finder is None:
        return None
    _check(cancelled)
    smooth = np.empty((count, finder.grid.size), np.float32)
    magnitude = np.empty_like(smooth)
    noise = np.empty(count)
    table = np.full((4, count, config.max_per_spectrum), np.nan)
    for start in range(0, count, 256):
        _check(cancelled)
        frames = slice(start, min(start + 256, count))
        smooth[frames], magnitude[frames], noise[frames] = _transform(finder, part(frames))
        for frame, one, level in zip(range(frames.start, frames.stop), magnitude[frames], noise[frames]):
            found = _features(finder, one, level)
            if found:
                table[:, frame, :len(found)] = np.array(found).T
    places = grid_places(x, y)
    features = np.where(places[None, :, :, None] >= 0, table[:, places], np.nan)
    features[2:] = np.log(features[2:])
    steps = np.clip(config.travel_mev / max(1, min((n for n in places.shape if n > 1), default=1)),
                    config.max_shift_mev, config.max_step_mev) / 1000
    needed = min(config.min_points, max(3, .5 * count))
    tracks = []
    seeds = np.where(features[1] >= config.certain_snr, features[1], -np.inf)
    for _ in range(8 * config.max_tracks):
        _check(cancelled)
        seed = np.unravel_index(np.argmax(seeds), seeds.shape)
        if not np.isfinite(seeds[seed]) or len(tracks) >= config.max_tracks:
            break
        chosen = _grow(features, seed, steps, config)
        at = np.nonzero(chosen >= 0)
        k = chosen[at]
        seeds[seed] = -np.inf
        if k.size < needed:
            continue
        track = np.full((3, count), np.nan)
        track[:, places[at]] = features[:3, *at, k]
        tracks.append(track)
        # Each feature belongs to one track.
        features[0][(*at, k)] = np.nan
        seeds[(*at, k)] = -np.inf
    change = change_features(energy, intensity, config) if intensity is not None else []
    tracks = _merged(tracks, steps)
    doubt = _background_doubt(finder, background)
    certain = []
    for values, strength, height in tracks:
        found, height = values[np.isfinite(values)], np.exp(height[np.isfinite(values)])
        low, high = np.percentile(found, (config.trim_percent, 100 - config.trim_percent))
        near = finder.grid[1] - finder.grid[0]
        # What never changes with the gates can as well be a line of the lamp or a filter.
        responds = (high - low > config.smooth_mev / 2000 or np.std(height) > config.min_change * np.mean(height)
                    or any(low - 4 * near <= f[0] <= high + 4 * near for f in change))
        certain.append(found.size >= config.certain_fraction * count and np.nanmedian(strength) >= config.certain_snr
                       and responds and not doubt(float(np.median(found)), float(np.median(height))))
    stack = lambda index: np.array([t[index] for t in tracks]).reshape(len(tracks), count)
    return PeakScan(finder, smooth, magnitude, stack(0), stack(1), noise, np.array(certain, bool), change)


def _merged(tracks, steps):
    """Join the parts of a feature that is lost in between: at the same energy, and never at the same point."""
    kept = []
    for part in sorted(tracks, key=lambda t: -np.isfinite(t[0]).sum()):
        own = np.isfinite(part[0])
        for whole in kept:
            known = np.isfinite(whole[0])
            low, high = np.percentile(whole[0][known], (3, 97))
            if not (own & known).any() and low - steps <= np.median(part[0][own]) <= high + steps:
                for a, b in zip(whole, part):
                    a[own] = b[own]
                break
        else:
            kept.append(part)
    return kept


def _background_doubt(finder, background):
    """Whether the reference explains a feature: it is nearly dark there, or has the feature itself."""
    if background is None:
        return lambda energy, height: False
    c, grid = finder.config, finder.grid
    counts = np.asarray(background, float)[finder.order]
    bright = float(np.nanpercentile(counts, 95))
    level = np.interp(grid, finder.energy, counts)
    magnitude = _transform(finder, np.log(np.maximum(counts, 1e-3 * abs(bright)))[None])[1][0] if bright > 0 else None
    def doubt(energy, height):
        if magnitude is None or not np.isfinite(magnitude).all():
            return True
        near = np.abs(grid - energy) <= c.smooth_mev / 1000
        return bool(level[near].min() < c.dark_background * bright or magnitude[near].max() > c.background_share * height)
    return doubt


def marks(finder, spectrum, scan=None, frame=None):
    """What to mark on one spectrum: ``energy``, ``center``, ``certain`` and its ``track``, or None without one.

    ``energy`` is the high or the low point of the feature, whichever is further from the local background.
    """
    found, smooth, magnitude = frame_features(finder, spectrum)
    config = finder.config if finder else None
    result = []
    for center, snr, _, _ in sorted(found, key=lambda f: -f[1]):
        track = None
        if scan is not None and frame is not None and len(scan.energies):
            off = np.abs(scan.energies[:, frame] - center)
            if np.isfinite(off).any() and np.nanmin(off) < 5e-4:
                track = int(np.nanargmin(off))
        if track is None and snr < config.lone_snr:
            continue
        energy = _prominent_point(finder, smooth, magnitude, center, [f[0] for f in found if f[0] != center])
        if all(abs(energy - m['energy']) > config.smooth_mev / 1000 for m in result):
            result.append(dict(energy=energy, center=center, track=track,
                               certain=bool(track is not None and scan.certain[track] and snr >= config.certain_snr)))
    if scan is not None:
        near = 2 * config.smooth_mev / 1000
        for energy, *_ in scan.change:
            # A moving feature changes the counts on its whole way, so that way needs no second mark.
            passed = len(scan.energies) and any(
                np.nanmin(track) - 2 * near <= energy <= np.nanmax(track) + 2 * near for track in scan.energies)
            if not passed and all(abs(energy - m['energy']) > near for m in result):
                result.append(dict(energy=energy, center=energy, track=None, certain=False))
    return sorted(result, key=lambda m: m['energy'])


def _prominent_point(finder, smooth, magnitude, center, others):
    grid = finder.grid
    left, right, *_ = _borders(grid, magnitude[None], np.array([center]), np.array(others)[:, None], finder.config)
    _, _, _, high, low, window = _extents(grid, smooth[None], magnitude[None], np.array([center]), left, right, finder.config)
    ends = np.flatnonzero(window[0])[[0, -1]]
    off = [abs(np.interp(e, grid, smooth) - np.interp(e, grid[ends], smooth[ends])) for e in (high[0], low[0])]
    return float((high if off[0] >= off[1] else low)[0])


def _place(grid, energy):
    return np.clip(np.round((energy - grid[0]) / (grid[1] - grid[0])).astype(int), 0, grid.size - 1)


def _half_width(grid, magnitude, center, config):
    """How far the response of a feature stays above half its height, on the nearer side."""
    outside = magnitude < .5 * magnitude[np.arange(len(center)), _place(grid, center)][:, None]
    below = np.where(outside & (grid < center[:, None]), grid, -np.inf).max(axis=1)
    above = np.where(outside & (grid > center[:, None]), grid, np.inf).min(axis=1)
    half = np.minimum(center - below, above - center)
    return np.where(np.isfinite(half), half, config.smooth_mev / 1000)


def _extents(grid, smooth, magnitude, center, left, right, config):
    """The energies that hold the high point, the low point and the half width of a feature, then these parts."""
    half = _half_width(grid, magnitude, center, config)
    rows, at = np.arange(len(center)), _place(grid, center)
    reach = min(config.reach * float(np.median(half)), config.radius_mev / 1000)
    window = ((grid >= np.maximum(center - reach, left)[:, None]) & (grid <= np.minimum(center + reach, right)[:, None]))
    window[rows, at] = True
    high = grid[np.where(window, smooth, -np.inf).argmax(axis=1)]
    low = grid[np.where(window, smooth, np.inf).argmin(axis=1)]
    return (np.minimum.reduce([high, low, np.maximum(center - half, left)]),
            np.maximum.reduce([high, low, np.minimum(center + half, right)]), half, high, low, window)


def _borders(grid, magnitude, center, others, config):
    """Where the nearest other feature begins on each side: the lowest response in between, or the end of its own reach."""
    rows = len(center)
    left, right, start, end = np.full(rows, -np.inf), np.full(rows, np.inf), np.full(rows, -np.inf), np.full(rows, np.inf)
    if len(others):
        below = np.where(others < center, others, -np.inf).max(axis=0)
        above = np.where(others > center, others, np.inf).min(axis=0)
        for other, near, far, border, edge, side in ((below, below, center, left, start, 1), (above, center, above, right, end, -1)):
            between = (grid > near[:, None]) & (grid < far[:, None])
            has = np.isfinite(other) & between.any(axis=1)
            border[has] = grid[np.where(between, magnitude, np.inf).argmin(axis=1)][has]
            half = _half_width(grid, magnitude[has], other[has], config)
            edge[has] = other[has] + side * np.minimum(config.reach * half, side * (border[has] - other[has]))
    return left, right, start, end


def _bounded(low, high, core_low, core_high, left, right, config):
    """Add the margin, then stay clear of the neighbours as far as the feature itself allows."""
    low, high = low - config.margin_mev / 1000, high + config.margin_mev / 1000
    fixed_low, fixed_high = min(max(low, left), core_low), max(min(high, right), core_high)
    return fixed_low, fixed_high, bool(fixed_low < left or fixed_high > right)


def _rounded(low, high):
    return float(np.ceil(low * 1e4 - 1e-6) / 1e4), float(np.floor(high * 1e4 + 1e-6) / 1e4)


def recommend_range(scan, track):
    """One energy range for the high and low point of a tracked feature over the whole scan."""
    c, grid = scan.finder.config, scan.finder.grid
    center = scan.energies[track]
    frames = np.flatnonzero(np.isfinite(center))
    others = np.delete(scan.energies, track, axis=0)
    left, right, start, end = _borders(grid, scan.magnitude[frames], center[frames], others[:, frames], c)
    low, high, half, top, bottom, _ = _extents(grid, scan.smooth[frames], scan.magnitude[frames], center[frames], left, right, c)
    rows, place = np.arange(frames.size), lambda energy: np.searchsorted(grid, energy)
    size = scan.smooth[frames][rows, place(top)] - scan.smooth[frames][rows, place(bottom)]
    clear = size >= c.pair_snr * scan.noise[frames]
    if clear.sum() < min(c.min_points, frames.size):
        clear[:] = True
    frames, start, end, low, high, half = (values[clear] for values in (frames, start, end, low, high, half))
    center = center[frames]
    trim = c.trim_percent
    lowest, highest = np.percentile(center, (trim, 100 - trim))
    core = float(np.median(half)) / 2
    def border(values, percent, none):
        known = values[np.isfinite(values)]
        return float(np.percentile(known, percent)) if known.size > trim / 100 * frames.size else none
    fixed_low, fixed_high, mixed = _bounded(
        *(float(np.percentile(values, percent)) for values, percent in ((low, trim), (high, 100 - trim))),
        lowest - core, highest + core, border(start, 100 - trim, -np.inf), border(end, trim, np.inf), c)
    fixed_low, fixed_high = _rounded(max(fixed_low, grid[0]), min(fixed_high, grid[-1]))
    with np.errstate(invalid='ignore'):
        inside = ((others > fixed_low) & (others < fixed_high)).any(axis=0)
    fraction = float(inside.mean())
    return Range(fixed_low, fixed_high, float(lowest), float(highest), int(frames.size),
                 mixed or fraction > trim / 100, fraction)


def single_range(finder, spectrum, energy):
    """The range of a feature that is only known from one spectrum."""
    found, smooth, magnitude = frame_features(finder, spectrum)
    c, grid = finder.config, finder.grid
    center = np.array([float(energy)])
    others = np.array([[f[0]] for f in found if abs(f[0] - energy) > 5e-4])
    left, right, start, end = _borders(grid, magnitude[None], center, others, c)
    low, high, half, *_ = _extents(grid, smooth[None], magnitude[None], center, left, right, c)
    core = float(half[0]) / 2
    low, high, mixed = _bounded(float(low[0]), float(high[0]), energy - core, energy + core, float(start[0]), float(end[0]), c)
    low, high = _rounded(max(low, grid[0]), min(high, grid[-1]))
    return Range(low, high, float(energy), float(energy), 1, mixed, 0.)
