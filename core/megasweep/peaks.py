"""Peaks of a scan, how each moves with the gates, and the energy range that holds one.

Nothing here knows about the page, and everything it needs is passed in, so this file can be replaced as a whole.
What the others use is :func:`make_finder`, :func:`track_peaks`, :func:`marks`, :func:`recommend_range` and
:class:`Grouping`. All settings are in :class:`PeakConfig`, in energy, so that they fit every grating and detector.

There are two ways to a peak, and their results are put together.

- Strong and wide peaks show in how much the contrast at each energy changes over the scan. Their width there sets
  the smoothing. In every spectrum the peak itself, or the dip, is then found near that energy.
- Weak peaks that move or jump do not show there. Every spectrum on its own has a negative and a positive extremum of
  the second derivative close together at a resonance.

In both, a place counts if the points beside it at the same doping, along the E-field, show it too. The places of
neighbouring dopings are joined where they agree. Where a peak jumps at some doping, the parts are joined if one
begins where the other ends. A peak that is there at the same time is another one.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np


@dataclass(frozen=True)
class DenseConfig:
    """For scans with many points at each doping, see :func:`_dense_scan`. No value belongs to a certain material."""
    points: int = 2000  # A scan is dense with at least so many points,
    groups: int = 10  # more dopings than this,
    group_points: int = 20  # and so many points at a usual doping.
    lobe_smooth: float = 3.0  # Channels. Of the change of the second derivative, which shows narrow peaks that move.
    lobe_around_mev: float = 66.0  # Its usual size is taken over this,
    lobe_height: float = 2.0  # and a narrow peak is this many times larger.
    lobe_distance_mev: float = 9.0
    lobe_beside_mev: float = 6.0
    strong_share: float = 0.06  # A strong peak changes at least this much of what the strongest one does.
    strong_around_mev: float = 21.0  # No narrow peak is searched this close to a strong one,
    strong_flank: float = 0.36  # or within this share of its width, which is also searched above its center.
    strong_below: float = 0.8  # The same below its center, as the valley is on that side.
    strong_reach_mev: float = 30.0  # Both searches go at most this far,
    strong_least_mev: float = 18.0  # and at least this far.
    strong_apart_mev: float = 2.0  # Between the peak and its valley, at least.
    strong_weak_snr: float = 3.0  # Enough for a point that only supports its neighbours.
    sure_change: float = 3.0  # A strong peak whose narrow structure changes so many times more than usual,
    sure_coverage: float = 0.8  # at this share of the points, needs only light in the reference to be certain.
    weak_window_mev: float = 55.0  # What is read on each side of a narrow peak,
    weak_reach_mev: float = 29.0  # where it is searched,
    weak_flanks_mev: tuple = (30.0, 50.0)  # and where the noise is measured.
    weak_apart_mev: float = 2.5  # The usual distance between the two extrema of a pair,
    weak_apart_spread_mev: float = 1.55  # and how far others are from it.
    weak_pair_snr: float = 3.5  # Enough for a point that only supports its neighbours.
    weak_side_snr: float = 1.05
    pair_width: float = 2.5  # Two changes narrower than this many windows of the second derivative,
    pair_share: float = 0.25  # and weaker than this share of the strongest, can be the two places of one narrow peak that jumps.
    moving_width: float = 3.0  # A change wider than this many windows can be a narrow peak that moves:
    moving_reach: float = 0.8  # within this share of the width on each side,
    moving_close: float = 0.65  # more than this share of the points has a narrow pair,
    moving_travel: float = 0.35  # and its places cover more than this share of the width.
    steady_side: float = 0.3  # Between two strong changes, the shared side scatters less than this against the other one.
    full_band: float = 0.7  # A peak at few points needs neighbouring dopings that show it at this share of their points.
    slope_rest: float = 0.25  # A slope along the field is real if at most this share of the scatter remains without it,
    band_slope_rest: float = 0.4  # and this share within one doping.
    repeat_share: float = 0.5  # A strong peak at fewer points than this share is a repeat of a longer one
    repeat_common: float = 0.95  # that is there at this share of its points,
    repeat_longer: float = 2.0  # has so many times more points,
    repeat_scatter: float = 3.0  # and whose other side is so many times steadier.
    fixed_smooth_mev: float = 1.0  # A peak that hardly changes is searched in the mean spectrum, smoothed by this.
    fixed_height: float = 5.0  # It stands out by so many times the smallest change of a strong peak,
    fixed_around_mev: float = 50.0  # against what is within this,
    fixed_distance_mev: float = 9.0  # and is this far from the next one.
    fixed_share: float = 0.5  # More than this share of the points shows it,
    fixed_light: float = 0.5  # and the reference has this share of its light there.
    fixed_reach_mev: tuple = (17.0, 30.0)  # Its valley is searched this far out, further only if there is none.
    fixed_edge_mev: float = 12.0  # The spectrum goes on for this much on both sides.
    fixed_shift_mev: float = 7.0  # From its place in the mean spectrum, at most.
    fixed_reference_mev: float = 4.0  # A valley of the reference this close makes it a feature of the reference.
    ripple_distance_mev: float = 6.0  # Between two crests of a ripple, at least.
    ripple_scatter: float = 0.2  # Three gaps between crests that differ by less than this share are a ripple.


@dataclass(frozen=True)
class PeakConfig:
    window_mev: float = 4.0  # Savitzky-Golay window of the second derivative, and the Gaussian after it.
    polynomial: int = 3
    smooth_mev: float = 0.55
    separation_mev: tuple = (1.3, 4.6)  # Between the two extrema of a pair.
    scales: tuple = (1.0, 2.2, 4.8)  # The same for wider peaks.
    change_smooth_mev: float = 2.7  # Of the change of the contrast over the scan, which shows the strong peaks.
    change_prominence: float = 0.002
    change_distance_mev: float = 9.0
    width_share: float = 0.1  # Gaussian sigma for a strong peak against its width, within these limits.
    width_smooth_mev: tuple = (0.55, 4.5)
    width_shift: float = 0.15  # What a strong peak may move between points of the same doping, against its width.
    pairs_instead: float = 0.8  # Pairs at this share of the points can describe a peak of the first way better:
    strong_width: float = 0.25  # if they are narrower than this against its width, or if it moves by more than its width.
    pair_snr: float = 5.0
    side_snr: float = 1.6
    contrast: float = 5.0  # The pair against the usual second derivative around it. A ripple has less.
    around_mev: float = 100.0
    side_lobe: float = 1.5  # A pair that shares an extremum with one this much stronger is only its side.
    max_pairs: int = 12  # In one spectrum, for each width.
    neighbours: int = 4  # Points on each side at the same doping.
    needed: int = 3
    share: float = 0.5
    shift_mev: float = 2.0  # Of both extrema between points of the same doping.
    travel_mev: float = 40.0  # Over the whole E-field. A coarse scan allows this divided by its points.
    band_shift_mev: float = 2.5  # Between neighbouring dopings.
    band_travel_mev: float = 90.0
    max_step_mev: float = 6.0
    band_points: int = 4
    band_share: float = 0.25
    max_jump_mev: float = 25.0  # A peak moves no further than this from one doping to the next.
    peak_span_mev: float = 60.0  # One peak stays within this over the whole scan, with its jumps. What is further apart is two.
    gap_share: float = 0.12  # Of all dopings, without the peak, between two parts of it.
    strength_ratio: float = 6.0  # Between the parts of one peak.
    common_share: float = 0.2  # More dopings that show both make them two peaks.
    max_peaks: int = 24
    min_points: int = 12
    certain_fraction: float = 0.03  # Of all points, for a dark mark.
    min_change: float = 0.08  # Relative change of strength that a dark mark needs, or a shift.
    side_mev: float = 8.0  # The background of a weak peak is taken this far outside of the peak and its valley,
    side_channels: int = 5  # as the mean of so many channels.
    similar_share: float = 0.2  # A top and its valley that leave the background by less than this share apart are alike.
    strength_percent: float = 95.0  # Each point counts by its strength in this, up to this percentile of all.
    changed_share: float = 0.05  # A valley that is on the other side of its top at this share of the points has changed sides.
    margin_mev: float = 2.0
    outer_percent: float = 0.5  # Of the positions at each end of a part that the range may leave out.
    edge_mev: float = 8.0  # A peak this close to the end of the spectrum is doubtful.
    dark_background: float = 0.03
    background_share: float = 0.5
    spike: float = 10.0  # Single channels this many noise widths off are replaced.
    dense: DenseConfig = DenseConfig()


@dataclass(frozen=True)
class Grouping:
    """Which axis lets a peak jump, and along which it goes on. Both in any units; None if nobody knows."""
    jump: np.ndarray
    along: np.ndarray
    step: float  # Of ``jump`` between neighbouring groups.


@dataclass
class Finder:
    """What finds pairs in spectra on one energy axis."""
    order: np.ndarray  # Usable channels by rising energy.
    energy: np.ndarray
    kernels: list  # Smoothed second derivative and the same smoothing alone, for each scale.
    profile: np.ndarray  # Relative noise of the channels.
    config: PeakConfig


@dataclass
class PeakScan:
    finder: Finder
    energies: np.ndarray  # (peak, frame), NaN where it is not found.
    contrast: np.ndarray  # From the valley to the peak, see :func:`peak_height`.
    high: np.ndarray  # The energies of the peak and its valley.
    low: np.ndarray
    left: np.ndarray  # The pair of extrema.
    right: np.ndarray
    certain: np.ndarray  # One flag for each peak.
    direct: np.ndarray  # One flag for each peak: strong enough to be measured in the spectrum itself.
    parts: np.ndarray  # (peak, frame): which part between two jumps, -1 without the peak.
    channels: np.ndarray = None  # ``energies``, ``high`` and ``low`` at whole channels, if a range is recommended from these.
    sides: np.ndarray = None  # (2, peak, frame): the energies of the top and of its valley. ``energies`` are one of these.
    dip: np.ndarray = None  # One flag for each peak: ``energies`` are those of the valley.

    @property
    def places(self):
        """The energies that say whether a peak is in a range."""
        return self.energies if self.channels is None else self.channels[0]


def on_side(scan, dip):
    """The same peaks at their tops or, where ``dip`` is set, at their valleys. A peak has one side in the whole scan."""
    dip = np.broadcast_to(np.asarray(dip, bool), scan.direct.shape)
    energies, channels = np.where(dip[:, None], scan.sides[1], scan.sides[0]), scan.channels
    if channels is not None:
        axis = scan.finder.energy
        near = np.clip(np.searchsorted(axis, np.nan_to_num(energies)), 1, axis.size - 1)
        near -= energies - axis[near - 1] < axis[near] - energies
        moved = np.where(np.isfinite(energies), axis[near], np.nan)
        channels = np.array([np.where((dip == scan.dip)[:, None], channels[0], moved), channels[1], channels[2]])
    return replace(scan, energies=energies, channels=channels, dip=dip.copy())


def _links(near, group=None, along=None):
    """Points beside each other, within a doping and in the next one, as two lists of frames."""
    if group is not None:
        near = np.c_[near, _across(group, along, 1)]
    first, column = np.nonzero(near >= 0)
    return first, near[first, column]


def _steady_side(high, low, links, config):
    """Whether the valley of a peak goes on over the scan where the top jumps to its other side, or the reverse.

    None if they keep their order. Otherwise the one that jumps would show a step that the peak itself does not have.
    """
    first, second = links
    found, beyond = np.isfinite(high) & np.isfinite(low), low > high
    if not found.any() or min(share := beyond[found].mean(), 1 - share) < config.changed_share:
        return None
    changes = found[first] & found[second] & (beyond[first] != beyond[second])
    if not changes.any():
        return None
    top, valley = (np.median(np.abs(v[first] - v[second])[changes]) for v in (high, low))
    return bool(valley < top)


def _leaves_more(above, below, before, config):
    """Whether the valleys of one peak leave the background more than its tops. If both are alike, it stays as ``before``.

    A point counts by its strength, from the valley to the top. Many weak points would otherwise decide for the few
    where the peak is clear. The limit keeps single points from deciding alone.
    """
    known = np.isfinite(above) & np.isfinite(below)
    above, below = above[known], below[known]
    strength = np.maximum(above + below, 0)
    if not strength.any():
        return before
    weight = np.minimum(strength, np.percentile(strength, config.strength_percent))
    if not weight.any():
        weight = strength
    above, below = float(np.average(above, weights=weight)), float(np.average(below, weights=weight))
    if max(above, below) <= 0 or abs(above - below) < config.similar_share * max(above, below):
        return before
    return below > above


@dataclass(frozen=True)
class Range:
    low: float
    high: float
    points: int
    mixed_fraction: float  # Of these points, where another peak is in the range too.


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError('Megasweep operation cancelled')


def gate_grouping(x, y, first, second):
    """Points by ``first`` = a·x + b·y, in the order of ``second``. For scans of both gates and of doping itself."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    step = 0.
    for weight, values in zip(first, (x, y)):
        levels = np.unique(np.round(values[np.isfinite(values)], 6))
        if levels.size > 1:
            step = max(step, abs(weight) * float(np.median(np.diff(levels))))
    return Grouping(first[0] * x + first[1] * y, second[0] * x + second[1] * y, step or 1.)


def make_finder(energy, sample, config=PeakConfig()):
    """Prepare for one energy axis. ``sample`` are some of its spectra. None if it has too few channels."""
    from scipy.ndimage import median_filter, uniform_filter1d
    from scipy.signal import savgol_coeffs
    energy, sample = np.asarray(energy, float), np.atleast_2d(np.asarray(sample, float))
    usable = np.flatnonzero(np.isfinite(energy) & (np.isfinite(sample).mean(axis=0) > .5))
    order = usable[np.argsort(energy[usable], kind='stable')]
    order = order[np.r_[True, np.diff(energy[order]) > 0]] if order.size else order
    x = energy[order]
    if x.size < 32:
        return None
    spacing = 1000 * float(np.median(np.diff(x)))
    kernels, last = [], 0
    for scale in config.scales:
        width = max(config.polynomial + 2, int(round(scale * config.window_mev / spacing)) | 1)
        sigma = max(.8, scale * config.smooth_mev / spacing)
        reach = int(np.ceil(3 * sigma))
        gauss = np.exp(-.5 * (np.arange(-reach, reach + 1) / sigma)**2)
        gauss /= gauss.sum()
        second, smooth = (np.convolve(savgol_coeffs(width, config.polynomial, deriv=n, use='dot'), gauss) for n in (2, 0))
        if second.size > x.size // 2 or width == last:
            continue
        last = width
        separation = [max(scale * value, least * spacing) for value, least in zip(config.separation_mev, (1.9, 5))]
        kernels.append((second, smooth, (separation[0] / 1000, separation[1] / 1000)))
    if not kernels:
        return None
    # Noise differs over the detector, mostly with the light on it.
    third = np.abs(np.diff(sample[np.isfinite(sample[:, order]).sum(axis=1) > 8][:, order], n=3, axis=1))
    with np.errstate(all='ignore'):
        scale = np.nanmedian(third, axis=1, keepdims=True) if len(third) else 1.
        relative = np.where(scale > 0, third / scale, np.nan)
    relative = relative[np.isfinite(relative).any(axis=1)]
    profile = np.ones(x.size)
    if len(relative) > 20:
        width = max(9, x.size // 16)
        middle = np.nan_to_num(np.nanmedian(relative, axis=0), nan=1.)
        middle = uniform_filter1d(median_filter(middle, width, mode='nearest'), width, mode='nearest')
        profile = np.interp(np.arange(x.size), np.arange(middle.size) + 1.5, np.maximum(middle, .1))
    return Finder(order, x, kernels, profile, config)


def _prepared(finder, spectra):
    """Spectra by rising energy without gaps and cosmic rays, their noise, and which are empty."""
    rows = np.array(np.asarray(spectra)[:, finder.order], np.float64)
    missing = ~np.isfinite(rows)
    empty = missing.mean(axis=1) > .2
    channels = np.arange(rows.shape[1])
    for i in np.flatnonzero(missing.any(axis=1) & ~empty):
        rows[i, missing[i]] = np.interp(channels[missing[i]], channels[~missing[i]], rows[i, ~missing[i]])
    rows[empty] = 0
    noise = np.median(np.abs(np.diff(rows, n=3, axis=1)) / finder.profile[1:-2], axis=1) / (.67448975 * np.sqrt(20))
    # A cosmic ray is one or two channels wide and would look like a strong narrow peak.
    bend = np.abs(rows[:, 2:-2] - .5 * (rows[:, :-4] + rows[:, 4:]))
    limit = finder.config.spike * noise[:, None] * finder.profile[2:-2]
    beside = np.maximum(np.abs(rows[:, 4:] - rows[:, :-4]), limit)
    spikes = np.argwhere((bend > limit) & (bend > 4 * beside) & (noise[:, None] > 0))
    if len(spikes):
        original = rows.copy()
        for i, j in spikes:
            rows[i, j + 2] = np.median(original[i, max(0, j - 3):j + 8])
    # Without noise, rounding is what remains.
    return rows, np.maximum(noise, 1e-6 * np.abs(rows - rows.mean(axis=1, keepdims=True)).max(axis=1)), empty


def _usual(values, cells):
    """The usual size of ``values`` around each channel: the median over the parts of the axis around it."""
    edges = np.linspace(0, values.shape[1], cells + 1).astype(int)
    parts = np.stack([np.median(values[:, a:b], axis=1) for a, b in zip(edges[:-1], edges[1:])], axis=1)
    padded = np.pad(parts, ((0, 0), (2, 2)), mode='reflect' if cells > 2 else 'edge')
    near = np.median(np.lib.stride_tricks.sliding_window_view(padded, 5, axis=1), axis=2)
    return near[:, np.minimum(np.searchsorted(edges, np.arange(values.shape[1]), side='right') - 1, cells - 1)]


def _pairs(finder, rows, noise, scale):
    """The pairs of one width in each spectrum: frame, lower and higher energy, their signed heights, and strength."""
    from scipy.ndimage import convolve1d
    c, x = finder.config, finder.energy
    second, _, (nearest, furthest) = finder.kernels[scale]
    bend = convolve1d(rows, second[::-1], axis=1, mode='nearest')
    level = np.maximum(noise[:, None] * finder.profile * np.sqrt((second**2).sum()), 1e-300)
    edge = second.size // 2 + 1
    inner = bend[:, 1:-1]
    top = (inner > bend[:, :-2]) & (inner >= bend[:, 2:]) & (inner >= c.side_snr * level[:, 1:-1])
    bottom = (inner < bend[:, :-2]) & (inner <= bend[:, 2:]) & (inner <= -c.side_snr * level[:, 1:-1])
    extrema = top | bottom
    extrema[:, :edge - 1] = extrema[:, x.size - edge - 1:] = False
    frame, at = np.nonzero(extrema)
    at += 1
    if frame.size < 2:
        return np.empty((6, 0))
    value = bend[frame, at]
    spacing = (x[-1] - x[0]) / (x.size - 1)
    error = .25 * furthest / spacing * level[frame, at] / np.abs(value)
    energy = _refined(x, at, bend[frame, at - 1], value, bend[frame, at + 1], error)
    cells = max(3, int(round(1000 * (x[-1] - x[0]) / (c.around_mev / 5))))
    usual = _usual(np.abs(bend), cells)[frame, at]
    gap = energy[1:] - energy[:-1]
    size = np.abs(value[1:] - value[:-1])
    snr = size / np.maximum(level[frame, at][1:], level[frame, at][:-1])
    good = ((frame[1:] == frame[:-1]) & (value[1:] * value[:-1] < 0) & (gap >= nearest) & (gap <= furthest)
            & (snr >= c.pair_snr) & (size >= c.contrast * np.maximum(usual[1:], usual[:-1])))
    strength = np.where(good, snr, 0)
    beside = np.maximum(np.r_[0, strength[:-1]], np.r_[strength[1:], 0])  # A good pair next to it is of the same spectrum.
    good &= beside < c.side_lobe * snr
    return np.array([frame[:-1], energy[:-1], energy[1:], value[:-1], value[1:], snr])[:, good]


def _tables(finder, rows, noise, scale):
    """:func:`_pairs` as (5, frame, pair): lower and higher energy, their heights, and strength."""
    found = _pairs(finder, rows, noise, scale)
    table = np.full((5, len(rows), finder.config.max_pairs), np.nan)
    if found.shape[1]:
        found = found[:, np.lexsort((-found[5], found[0]))]
        frame = found[0].astype(int)
        place = np.arange(frame.size) - np.searchsorted(frame, frame)
        kept = place < finder.config.max_pairs
        table[:, frame[kept], place[kept]] = found[1:, kept]
    return table


def _strong_candidates(finder, spread):
    """Where the contrast changes most over the scan: energy, width, and the borders to search between."""
    from scipy.ndimage import gaussian_filter1d
    from scipy.signal import find_peaks, peak_widths
    c, x = finder.config, finder.energy
    spacing = 1000 * float(np.median(np.diff(x)))
    change = gaussian_filter1d(spread, max(1.2, c.change_smooth_mev / spacing), mode='nearest')
    at, _ = find_peaks(change, prominence=c.change_prominence, distance=max(1, c.change_distance_mev / spacing))
    if not at.size:
        return []
    widths = peak_widths(change, at, rel_height=.5)[0] * spacing / 1000
    found = []
    for i, (place, width) in enumerate(zip(at, widths)):
        first = at[i - 1] + int(np.argmin(change[at[i - 1]:place])) if i else 0
        last = place + int(np.argmin(change[place:at[i + 1]])) if i + 1 < at.size else x.size - 1
        found.append((float(x[place]), float(width), max(float(x[first]), x[place] - width), min(float(x[last]), x[place] + width)))
    return found


def _strong_kernels(finder, width):
    """Second derivative and smoothing for a peak of this width."""
    c = finder.config
    spacing = float(np.median(np.diff(finder.energy)))
    sigma = max(1.2, np.clip(c.width_share * width, *(v / 1000 for v in c.width_smooth_mev)) / spacing)
    at = np.arange(-int(np.ceil(4 * sigma)), int(np.ceil(4 * sigma)) + 1)
    gauss = np.exp(-.5 * (at / sigma)**2)
    gauss /= gauss.sum()
    second = gauss * (at**2 / sigma**2 - 1) / sigma**2
    return second - second.mean(), gauss


def _strong_table(finder, rows, noise, candidate, kernels, sign):
    """The peaks (sign 1) or dips (-1) of each spectrum near a strong one, like :func:`_tables`."""
    from scipy.ndimage import convolve1d
    c, x = finder.config, finder.energy
    _, width, low, high = candidate
    second, gauss = kernels
    first, last = np.searchsorted(x, (low, high))
    first, last = max(first - 1, 1), min(last + 1, x.size - 1)
    margin = gauss.size
    piece = slice(max(0, first - margin), min(x.size, last + margin))
    smooth = sign * convolve1d(rows[:, piece], gauss, axis=1, mode='nearest')
    bend = -sign * convolve1d(rows[:, piece], second, axis=1, mode='nearest')
    level = noise[:, None] * finder.profile[piece] * np.sqrt((second**2).sum())
    inner = smooth[:, 1:-1]
    peak = (inner > smooth[:, :-2]) & (inner >= smooth[:, 2:]) & (bend[:, 1:-1] >= c.pair_snr * level[:, 1:-1])
    place = np.arange(piece.start, piece.stop)[1:-1]
    peak &= (place >= first) & (place <= last)
    frame, at = np.nonzero(peak)
    at += 1
    table = np.full((5, len(rows), 4), np.nan)
    if frame.size:
        strength = bend[frame, at]
        error = gauss.size / 8 * level[frame, at] / strength
        energy = _refined(x, at + piece.start, smooth[frame, at - 1], smooth[frame, at], smooth[frame, at + 1], error)
        order = np.lexsort((-strength, frame))
        frame, energy, strength, ratio = (v[order] for v in (frame, energy, strength, strength / level[frame, at]))
        k = np.arange(frame.size) - np.searchsorted(frame, frame)
        kept = k < 4
        table[:, frame[kept], k[kept]] = np.array([energy - width / 3, energy + width / 3, -sign * strength, -sign * strength, ratio])[:, kept]
    return table


def peak_height(energy, spectra, smooth, high, low, direct, config=PeakConfig()):
    """How far each peak rises above its valley, in the unit of the spectra. How this is measured is decided here alone.

    There is one row of ``spectra`` for each peak at ``high`` with its valley at ``low``. ``smooth`` are the same
    spectra as the search smoothed them. For a strong peak, ``direct``, the difference of the spectrum itself counts.
    A weak one lies on a wider background: a straight line through both sides is taken off the smoothed spectrum.
    Empty where the peak is not above the valley, or a side is outside the spectrum.
    """
    rows = np.arange(len(spectra))
    at = [np.abs(energy - place[:, None]).argmin(axis=1) for place in (high, low)]
    if direct:
        height = spectra[rows, at[0]] - spectra[rows, at[1]]
    else:
        slope, _, _, inside = _background_line(energy, smooth, high, low, config)
        height = smooth[rows, at[0]] - smooth[rows, at[1]] - slope * (energy[at[0]] - energy[at[1]])
        height = np.where(inside, height, np.nan)
    return np.where(height > 0, height, np.nan)


def _background_line(energy, smooth, high, low, config):
    """The straight line through both sides of each peak and its valley: slope, a point of it, and whether it is in the spectrum."""
    rows, half, reach = np.arange(len(smooth)), config.side_channels // 2, config.side_mev / 1000
    sides = [np.minimum(high, low) - reach, np.maximum(high, low) + reach]
    inside = (sides[0] >= energy[0]) & (sides[1] <= energy[-1])
    ends, places = [], []
    for side in sides:
        middle = np.abs(energy - side[:, None]).argmin(axis=1)
        inside &= (middle >= half) & (middle < energy.size - half)
        near = np.clip(middle, half, energy.size - 1 - half)[:, None] + np.arange(-half, half + 1)
        ends.append(smooth[rows[:, None], near].mean(axis=1))
        places.append(energy[near].mean(axis=1))
    return (ends[1] - ends[0]) / (places[1] - places[0]), places[0], ends[0], inside


def _from_background(energy, smooth, high, low, config):
    """How far each top is above the straight line of :func:`peak_height`, and its valley below it. NaN without such a line.

    The sides are as close for a strong peak. Further away is often the next one.
    """
    slope, place, value, inside = _background_line(energy, smooth, high, low, config)
    rows, off = np.arange(len(smooth)), []
    for side in (high, low):
        at = np.abs(energy - side[:, None]).argmin(axis=1)
        off.append(np.where(inside, smooth[rows, at] - value - slope * (energy[at] - place), np.nan))
    return off[0], -off[1]


def _other_ends(energy, smooth, place, reach, sign):
    """The valleys beside a peak (sign 1), or the tops beside a dip (-1).

    The deeper of the nearest ones on both sides, by its channel and between the channels.
    """
    values, rows, channels = sign * smooth, np.arange(len(smooth)), np.arange(energy.size)
    at = np.abs(energy - place[:, None]).argmin(axis=1)[:, None]
    near = np.abs(energy - place[:, None]) <= reach
    rises = np.diff(values, axis=1) >= 0
    stop = np.c_[rises, np.ones(len(rows), bool)] | ~np.c_[near[:, 1:], np.zeros(len(rows), bool)]
    right = (stop & (channels >= at)).argmax(axis=1)
    stop = np.c_[np.ones(len(rows), bool), ~rises] | ~np.c_[np.zeros(len(rows), bool), near[:, :-1]]
    left = energy.size - 1 - (stop & (channels <= at))[:, ::-1].argmax(axis=1)
    deeper = np.where(values[rows, left] < values[rows, right], left, right)
    inner = np.clip(deeper, 1, energy.size - 2)
    return energy[deeper], _refined(energy, deeper, *(smooth[rows, inner + k] for k in (-1, 0, 1)), np.where(inner == deeper, 0., np.inf))


def _excess(energy, spectrum, left, right):
    """High minus low point of one spectrum around a peak, above the straight line through both sides."""
    gap = right - left
    start = int(np.clip(np.searchsorted(energy, left - gap), 1, energy.size - 4))
    stop = int(np.clip(np.searchsorted(energy, right + gap), start + 3, energy.size - 2))
    ends = [spectrum[at - 1:at + 2].mean() for at in (start, stop)]
    above = spectrum - np.interp(energy, energy[[start, stop]], ends)
    return float(np.ptp(above[start:stop + 1]))


def _by_group(grouping):
    """The group of each frame, and its place along the group."""
    known = np.isfinite(grouping.jump) & np.isfinite(grouping.along)
    group = np.full(known.size, -1)
    if known.any():
        group[known] = np.round((grouping.jump[known] - grouping.jump[known].min()) / grouping.step).astype(int)
        group[known] = np.unique(group[known], return_inverse=True)[1]
    return group


def _neighbours_in_group(group, along, reach):
    """The frames up to ``reach`` places before and after each one in its group, or -1."""
    order = np.lexsort((along, group))
    order = order[group[order] >= 0]
    near = np.full((group.size, 2 * reach), -1)
    for k in range(1, reach + 1):
        a, b = order[:-k], order[k:]
        same = group[a] == group[b]
        near[a[same], 2 * k - 2] = b[same]
        near[b[same], 2 * k - 1] = a[same]
    return near


def _across(group, along, distance):
    """For each frame, the one with the nearest place in the group ``distance`` further on, or -1."""
    found = np.full(group.size, -1)
    members = [np.flatnonzero(group == g) for g in range(group.max() + 1)]
    members = [m[np.argsort(along[m])] for m in members]
    steps = [np.median(np.diff(np.unique(along[m]))) for m in members if np.unique(along[m]).size > 1]
    reach = 1.01 * float(np.median(steps)) if steps else np.inf
    for a, b in zip(members, members[distance:]):
        if a.size and b.size:
            at = np.clip(np.searchsorted(along[b], along[a]), 1, max(1, b.size - 1)) if b.size > 1 else np.zeros(a.size, int)
            if b.size > 1:
                at = np.where(np.abs(along[b][at - 1] - along[a]) <= np.abs(along[b][at] - along[a]), at - 1, at)
            close = np.abs(along[b][at] - along[a]) <= reach
            found[a[close]] = b[at[close]]
    return found


def _neighbours_on_grid(x, y, reach):
    """The frames around each one on both axes. Points without a grid are neighbours in the order of acquisition."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    valid = np.isfinite(x) & np.isfinite(y)
    a, b = np.unique(x[valid]), np.unique(y[valid])
    places = None
    if valid.any() and a.size * b.size <= 10 * valid.sum():
        rows, columns = np.searchsorted(a, x[valid]), np.searchsorted(b, y[valid])
        places = np.full((a.size, b.size), -1)
        places[rows, columns] = np.flatnonzero(valid)
        if (places >= 0).sum() != valid.sum():
            places = None
    if places is None:
        places = np.arange(x.size)[None, :]
    if min(places.shape) == 1:
        line = places.ravel()
        group = np.full(x.size, -1)
        group[line[line >= 0]] = 0
        along = np.zeros(x.size)
        along[line[line >= 0]] = np.flatnonzero(line >= 0)
        return _neighbours_in_group(group, along, reach), max(places.shape)
    padded = np.pad(places, 1, constant_values=-1)
    near = np.full((x.size, 8), -1)
    at = np.nonzero(places >= 0)
    for k, (i, j) in enumerate((i, j) for i in (0, 1, 2) for j in (0, 1, 2) if (i, j) != (1, 1)):
        near[places[at], k] = padded[at[0] + i, at[1] + j]
    return near, min(places.shape)


def _agreeing(table, frames, others, shift):
    """For the pairs of ``frames``, the nearest pair of ``others`` with the same order of signs, or -1."""
    a, b = table[:, frames], table[:, others]
    off = np.maximum(np.abs(a[0][:, :, None] - b[0][:, None]), np.abs(a[1][:, :, None] - b[1][:, None]))
    with np.errstate(invalid='ignore'):
        off = np.where((off <= shift) & ((a[2][:, :, None] > 0) == (b[2][:, None] > 0)), off, np.inf)
    k = off.argmin(axis=2)
    return np.where(np.isfinite(np.take_along_axis(off, k[:, :, None], 2)[:, :, 0]), k, -1)


def _joined(count, links):
    """The number of the connected part that each of ``count`` items is in."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    if not len(links):
        return np.arange(count)
    links = np.asarray(links)
    return connected_components(coo_matrix((np.ones(len(links)), (links[:, 0], links[:, 1])), (count, count)), False)[1]


@dataclass
class _Part:
    """A peak between two jumps: its pair at each frame."""
    frames: np.ndarray
    pairs: np.ndarray  # (5, n) like the tables
    scale: int
    groups: np.ndarray = None

    def without(self, drop):
        return _Part(self.frames[~drop], self.pairs[:, ~drop], self.scale, None if self.groups is None else self.groups[~drop])

    @property
    def places(self):
        return self.pairs[:2].mean(axis=0)


def _supported(table, near, shift, config):
    """Which pairs their neighbours show too, and the links between these. ``shift`` has a value for each column of ``near``."""
    frames = np.arange(len(near))
    known = np.isfinite(table[0])
    count, support, found = np.zeros(len(near)), np.zeros(known.shape), []
    for k in range(near.shape[1]):
        have = near[:, k] >= 0
        match = np.full(known.shape, -1)
        match[have] = _agreeing(table, frames[have], near[have, k], shift[k])
        count += have
        support += match >= 0
        found.append(match)
    needed = np.minimum(config.needed, np.maximum(count, 1))[:, None]
    keep = known & (support >= needed) & (support >= config.share * count[:, None])
    width, links = known.shape[1], []
    for k, match in enumerate(found):
        i, p = np.nonzero(keep & (match >= 0))
        j, q = near[i, k], match[i, p]
        good = keep[j, q]
        links.append(np.stack([i * width + p, j * width + q], axis=1)[good])
    return keep, np.concatenate(links)


def _one_each(ids, parts, strength):
    """In each frame of a part only its strongest pair."""
    order = np.lexsort((-strength, ids, parts))
    first = np.r_[True, (parts[order][1:] != parts[order][:-1]) | (ids[order][1:] != ids[order][:-1])]
    return order[first]


def _parts(table, scale, near, group, along, shifts, config, needed):
    """The parts of one width: pairs that agree with their neighbours, joined over the dopings where they go on."""
    width, count = table.shape[2], table.shape[1]
    keep, links = _supported(table, near, shifts[0], config)
    chosen = np.flatnonzero(keep.ravel())
    if not chosen.size:
        return []
    label = _joined(count * width, links)
    if group is not None:
        sizes = np.bincount(group[group >= 0])
        pieces, members = np.unique(label[chosen], return_inverse=True)
        frames = chosen // width
        # A piece is within one group. Frames, as one of them can hold two pairs of a piece.
        own = _one_each(frames, members, table[4].ravel()[chosen])
        size = np.bincount(members[own], minlength=pieces.size)
        of = np.zeros(pieces.size, int)
        of[members] = group[frames]
        good = (size >= config.band_points) & (size >= config.band_share * sizes[of])
        allowed = np.zeros(count * width, bool)
        allowed[chosen[good[members]]] = True
        between = []
        for distance in (1, 2):
            to = _across(group, along, distance)
            have = np.flatnonzero(to >= 0)
            match = _agreeing(table, have, to[have], shifts[1])
            i, p = np.nonzero(match >= 0)
            links = np.stack([have[i] * width + p, to[have[i]] * width + match[i, p]], axis=1)
            links = links[allowed[links].all(axis=1)]
            if len(links):
                ends, times = np.unique(label[links], axis=0, return_counts=True)
                piece_size = np.bincount(label[chosen], minlength=count * width)
                enough = times >= np.maximum(2, .3 * np.minimum(*piece_size[ends].T))
                between.append(ends[enough])
        label = _joined(count * width, np.concatenate(between))[label] if between else label
        chosen = np.flatnonzero(allowed)
        if not chosen.size:
            return []
    parts, frames = label[chosen], chosen // width
    own = _one_each(frames, parts, table[4].ravel()[chosen])
    result = []
    order = own[np.argsort(parts[own], kind='stable')]
    for members in np.split(order, np.flatnonzero(np.diff(parts[order])) + 1):
        at = frames[members]
        pairs = table[:, at, chosen[members] % width]
        part = _Part(at, pairs, scale, group[at] if group is not None else None)
        if _large_enough(part, needed, group):
            result.append(part)
    return result


def _large_enough(part, needed, group):
    if group is None:
        return part.frames.size >= needed
    return part.frames.size >= min(needed, 8) and np.unique(part.groups).size >= min(2, group.max() + 1)


def _beside(part, others, count):
    """Where a part is within one of the ``others``."""
    drop = np.zeros(part.frames.size, bool)
    for other in others:
        at = np.full(count, -1)
        at[other.frames] = np.arange(other.frames.size)
        both = at[part.frames] >= 0
        low, high = other.pairs[:2, at[part.frames]]
        close = 1e-4 + .25 * (high - low)
        drop |= both & (part.pairs[0] <= high + close) & (part.pairs[1] >= low - close)
    return drop


def _nothing(finder, count):
    empty = np.full((0, count), np.nan)
    return PeakScan(finder, *[empty] * 6, np.zeros(0, bool), np.zeros(0, bool), np.zeros((0, count), int), sides=np.stack([empty] * 2),
                    dip=np.zeros(0, bool))


def _separated(parts, count, group, needed, weight=lambda part: 1.):
    """Each pair of extrema belongs to one part. The strongest part comes first, for its ``weight``."""
    kept = []
    for part in sorted(parts, key=lambda p: -float(np.sqrt(p.frames.size) * np.sum(p.pairs[4])) / weight(p)):
        part = part.without(_beside(part, kept, count))
        if part.frames.size and _large_enough(part, needed, group):
            kept.append(part)
    return kept


def _stays(candidate, own, parts, shared, config):
    """Whether the change over the scan shows a peak as wide as it is, not a narrow one that moves about."""
    places = np.concatenate([p.places for p in own])
    outer = config.outer_percent
    if np.ptp(np.percentile(places, (outer, 100 - outer))) > candidate[1]:
        return False
    widths = [(p.pairs[1] - p.pairs[0])[drop] for p, drop in zip(parts, shared)]
    widths = np.concatenate(widths or [np.empty(0)])
    return not widths.size or np.median(widths) >= config.strong_width * candidate[1]


def _bounded(position, group, config):
    """Whether these places can be one peak: not too far apart, and no larger step between neighbouring dopings."""
    if not position.size or np.ptp(position) > config.peak_span_mev / 1000:
        return False
    if group is None or np.ptp(position) <= config.max_jump_mev / 1000:
        return True
    order = np.argsort(group)
    bands, splits = np.unique(group[order], return_index=True)
    centers = [np.median(v) for v in np.split(position[order], splits[1:])]
    return not np.any((np.diff(bands) == 1) & (abs(np.diff(centers)) > config.max_jump_mev / 1000))


def _peaks_of_parts(parts, group, shift, config):
    """Which parts are one peak: one begins where the other ends, close in energy and similar in strength."""
    peaks = [[part] for part in parts if _bounded(part.places, part.groups, config)]
    middle = lambda part, at: float(np.median(part.pairs[:2, at]))
    strength = lambda part, at: float(np.median(np.abs(part.pairs[2:4, at]).max(axis=0)))

    def cost(first, second):
        components = first + second
        if max(p.places.max() for p in components) - min(p.places.min() for p in components) > config.peak_span_mev / 1000:
            return np.inf
        if group is not None and not _bounded(np.concatenate([p.places for p in components]),
                                              np.concatenate([p.groups for p in components]), config):
            return np.inf
        frames = [np.concatenate([p.frames for p in peak]) for peak in (first, second)]
        common = np.intersect1d(*frames).size
        if group is None:
            near = min(abs(middle(a, slice(None)) - middle(b, slice(None))) for a in first for b in second)
            return near if not common and near <= shift else np.inf
        groups = [np.unique(np.concatenate([p.groups for p in peak])) for peak in (first, second)]
        smaller = min(g.size for g in groups)
        shared = np.intersect1d(*groups)
        if common <= .1 * min(f.size for f in frames) and shared.size:
            # The same peak, seen in some points only by another width.
            places = [np.concatenate([p.places for p in peak]) for peak in (first, second)]
            of = [np.concatenate([p.groups for p in peak]) for peak in (first, second)]
            off = [abs(np.median(places[0][of[0] == g]) - np.median(places[1][of[1] == g])) for g in shared]
            if np.median(off) <= shift:
                return float(np.median(off))
        if shared.size > max(1, config.common_share * smaller) or common > .1 * min(f.size for f in frames):
            return np.inf
        best = np.inf
        for left in first:
            for right in second:
                a, b = sorted((left, right), key=lambda part: part.groups.min())
                gap = b.groups.min() - a.groups.max()
                if gap > max(3, config.gap_share * (group.max() + 1)) or b.groups.max() <= a.groups.max():
                    continue
                ends = a.groups >= a.groups.max() - 2, b.groups <= b.groups.min() + 2
                jump = abs(middle(a, ends[0]) - middle(b, ends[1]))
                ratio = strength(a, ends[0]) / strength(b, ends[1])
                if jump <= config.max_jump_mev / 1000 and not (a.scale == b.scale and max(ratio, 1 / ratio) > config.strength_ratio):
                    best = min(best, jump + .001 * max(gap - 1, 0))
        return best
    # Recompute only the pairs touching a changed component.
    active = dict(enumerate(peaks))
    costs = {(i, j): cost(a, b) for i, a in active.items() for j, b in active.items() if i > j}
    while costs:
        i, j = min(costs, key=costs.get)
        if not np.isfinite(costs[i, j]):
            break
        active[j] += active.pop(i)
        costs = {pair: v for pair, v in costs.items() if i not in pair and j not in pair}
        for k, other in active.items():
            if k != j:
                costs[max(k, j), min(k, j)] = cost(active[j], other)
    peaks = list(active.values())
    return peaks


def _field_runs(ok, group, along, high, low, c):
    """The points of ``ok`` that lie in an unbroken run along the field at one doping, however far the run goes in total."""
    idx = np.flatnonzero(ok)
    kept = np.zeros_like(ok)
    if not idx.size:
        return kept
    idx = idx[np.lexsort((along[idx], group[idx]))]
    gap = np.diff(along[idx])
    same = np.diff(group[idx]) == 0
    step = gap[same & (gap > 0)]
    if not step.size:
        return kept
    stride = np.maximum(1, gap / np.median(step))
    limit = np.minimum(c.max_step_mev, c.shift_mev * stride) / 1000
    broken = ~same | (stride > c.neighbours + 1)
    for loc in high, low:
        broken |= abs(np.diff(loc[idx])) > limit
    for run in np.split(idx, np.flatnonzero(broken)+1):
        if run.size >= c.band_points:
            kept[run] = True
    return kept


def _dense_scan(finder, part, group, along, background, cancelled):
    """Dense gate scans have enough repeats per doping to vote directly on each resonance."""
    from scipy.ndimage import convolve1d, gaussian_filter1d, median_filter
    from scipy.signal import find_peaks, peak_widths
    c, d, e = finder.config, finder.config.dense, finder.energy
    step = np.median(np.diff(e))
    sigma = max(1.2, c.smooth_mev / 1000 / step)
    # Visit every spectrum, limiting spike rejection scratch space to one block.
    raw = np.empty((group.size, e.size))
    rows = np.empty_like(raw)
    empty = np.empty(group.size, bool)
    for start in range(0, group.size, 256):
        _check(cancelled)
        block = slice(start, start + 256)
        block_data = part(block)
        raw[block] = block_data[:, finder.order]
        rows[block], _, empty[block] = _prepared(finder, block_data)
    sample = np.flatnonzero(~empty)
    if not sample.size:
        return _nothing(finder, group.size)
    if empty.any():
        rows = rows[sample]
    spread = gaussian_filter1d(rows.std(0), c.change_smooth_mev / 1000 / step)
    at, props = find_peaks(spread, prominence=c.change_prominence, distance=max(1, c.change_distance_mev / 1000 / step))
    widths = peak_widths(spread, at)[0]
    # Find narrow moving lobes missed by the spectrum of standard deviations.
    kernel = finder.kernels[0][0]
    bend = convolve1d(rows, kernel, axis=1)
    variability = gaussian_filter1d(bend.std(0), d.lobe_smooth)
    base = median_filter(variability, max(9, int(d.lobe_around_mev / 1000 / step)))
    seeds = find_peaks(variability / np.maximum(base, 1e-15), height=d.lobe_height, distance=max(1, d.lobe_distance_mev / 1000 / step))[0]
    # A short doping interval may have little weight in the global variance.
    order = np.argsort(group[sample])
    sections = np.split(order, np.flatnonzero(np.diff(group[sample][order])) + 1)
    local = np.zeros_like(e)
    for section in sections:
        if section.size >= c.band_points:
            local = np.maximum(local, bend[section].std(0))
    # Include features present for a short interval but constant along field.
    means = [bend[section].mean(0) for section in sections if section.size >= c.band_points]
    if means:
        local = np.maximum(local, np.ptp(means, axis=0))
    del bend
    local = gaussian_filter1d(local, d.lobe_smooth)
    floor = median_filter(local, max(9, int(d.lobe_around_mev / 1000 / step)))
    extra = find_peaks(local / np.maximum(floor, 1e-15), height=d.lobe_height,
                       distance=max(1, d.lobe_distance_mev / 1000 / step))[0]
    seeds = np.union1d(seeds, [i for i in extra if np.all(abs(e[seeds]-e[i]) > c.max_jump_mev/1000)]).astype(int)
    strong = []
    for center, width, prom in zip(at, widths, props['prominences']):
        w = width * np.gradient(e)[center]
        if prom >= max(c.change_prominence, d.strong_share * spread.max()):
            strong.append((e[center], w, width))
    # Two narrow, weak change maxima may be the two states of one jumping line.
    narrow = [v for v in strong if v[1] < c.window_mev * d.pair_width / 1000 and
              np.interp(v[0], e, spread) < d.pair_share * spread.max()]
    paired = [v for v in narrow if any(0 < abs(v[0]-u[0]) <= c.max_jump_mev/1000 for u in narrow)]
    strong = [v for v in strong if v not in paired]
    clusters = []
    for seed in np.unique(np.r_[e[seeds], [v[0] for v in paired]]):
        if any(abs(seed - center) < max(d.strong_around_mev / 1000, d.strong_flank * w) for center, w, _ in strong):
            continue
        if clusters and seed - clusters[-1][0] <= c.max_jump_mev / 1000:
            clusters[-1].append(seed)
        else:
            clusters.append([seed])
    near = _neighbours_in_group(group, along, c.neighbours)
    valid, links = near >= 0, _links(near, group, along)
    required = np.maximum(c.needed, c.share * valid.sum(1))
    result = []
    doubt = _background_doubt(finder, background)

    def supported(strict, weak, tol, *positions):
        votes = valid & weak[near]
        for pos in positions:
            votes &= abs(pos[:, None] - pos[near]) <= tol
        return strict & (votes.sum(1) >= required) & votes[:, :4].any(1)

    def record(ok, high, low, fine_high, fine_low, height, direct, smooth):
        """Keep a peak. It is chosen by its channels, and the finer places only replace them afterwards."""
        pos = high if direct else low
        ok &= np.isfinite(height) & (height > 0)
        if ok.sum() < c.min_points:
            return
        if ok.mean() < c.certain_fraction:
            populated = np.bincount(group[ok], minlength=group.max()+1)
            dense = populated >= np.maximum(c.band_points, d.full_band * np.bincount(group))
            if not np.any(dense[1:] & dense[:-1]):
                return
        # Compare at a common field for a verified sloping track. Never waive
        # the jump and total span checks for unrelated doping segments.
        check = pos[ok]
        if not direct and np.ptp(check) > c.peak_span_mev / 1000:
            x = along[ok] - np.mean(along[ok])
            bands = group[ok]
            count = np.maximum(1, np.bincount(bands))
            within = x - (np.bincount(bands, weights=x) / count)[bands]
            slope = within @ check / max(within @ within, 1e-15)
            residual = check - slope * x
            if residual.std() < d.slope_rest * check.std():
                check = residual
        if not _bounded(check, group[ok], c):
            return
        for _, previous, *_ in result:
            shared = ok & np.isfinite(previous[0])
            if shared.sum() > .5 * ok.sum() and np.median(abs(pos[shared] - previous[0, shared])) <= c.band_shift_mev / 1000:
                return
        left, right = np.minimum(high, low), np.maximum(high, low)
        reliable = not doubt(np.median(left[ok]), np.median(right[ok]), np.median(height[ok]))
        if direct:
            center = np.searchsorted(e, np.median(pos[ok]))
            close = abs(e - e[center]) < d.lobe_beside_mev / 1000
            changes = np.max(variability[close] / np.maximum(base[close], 1e-15))
            if changes > d.sure_change and ok.mean() > d.sure_coverage and background is not None:
                counts = np.asarray(background)[finder.order]
                reliable = counts[center] > c.dark_background * np.nanpercentile(counts, 95)
        fine = fine_high if direct else fine_low
        values = [fine, height, fine_high, fine_low, np.minimum(fine_high, fine_low), np.maximum(fine_high, fine_low)]
        # Use all detections to see whether the top or the valley leaves the background more.
        shown = ok[sample]
        pad = c.side_mev / 1000 + (4 * smooth + c.side_channels) * np.max(np.diff(e))
        segment = slice(*np.searchsorted(e, [left[ok].min() - pad, right[ok].max() + pad]))
        off = _from_background(e[segment], gaussian_filter1d(rows[:, segment][shown], smooth, axis=1),
                               high[ok], low[ok], c)
        sides = np.where(ok, [fine_high, fine_low], np.nan)
        steady = _steady_side(*sides, links, c)
        result.append((np.where(ok, values, np.nan), np.where(ok, [pos, high, low], np.nan), reliable, direct, sides,
                       _leaves_more(*off, not direct, c) if steady is None else steady))

    def piece(lo, hi):
        _check(cancelled)
        a, b = np.searchsorted(e, [lo, hi])
        return e[a:b], raw[:, a:b]

    frames = np.arange(group.size)

    def finer(axis, curve, at):
        """The place of the extremum at this channel of each curve, between the channels."""
        inner = np.clip(at, 1, axis.size - 2)
        return _refined(axis, at, *(curve[frames, inner + k] for k in (-1, 0, 1)), np.where(inner == at, 0., np.inf))

    moving = {}
    for center, w, width in strong:
        below, above = (min(d.strong_reach_mev, max(d.strong_least_mev, 1000 * share * w)) / 1000 for share in (d.strong_below, d.strong_flank))
        # The width of a change maximum includes motion. Measure the
        # instantaneous pair before smoothing on that much broader scale.
        if w > d.moving_width * c.window_mev / 1000:
            radius = max(w * d.moving_reach, d.strong_least_mev / 1000)
            axis, data = piece(center - radius, center + radius)
            probe = gaussian_filter1d(data, sigma)
            k, h = probe.argmax(1), probe.argmin(1)
            apart = abs(axis[k] - axis[h])
            close = (apart < c.separation_mev[1] / 1000) & (k > 1) & (h > 1)
            if close.mean() > d.moving_close and np.ptp(np.percentile(axis[k[close]], [5, 95])) > w * d.moving_travel:
                moving[center] = max(0., radius - d.weak_reach_mev / 1000)
                clusters.append([center])
                continue
        # When a companion changes sides, both change maxima must see
        # the central extremum and both possible companions.
        adjacent = [u for u, _, _ in strong if 0 < abs(center-u) < d.strong_around_mev / 1000]
        if adjacent:
            mid = (center + min(adjacent, key=lambda u: abs(u-center))) / 2
            axis, data = piece(mid - d.strong_least_mev/1000, mid + d.strong_least_mev/1000)
            probe = gaussian_filter1d(data, sigma)
            high, low = axis[probe.argmax(1)], axis[probe.argmin(1)]
            if _steady_side(high, low, links, c) is not None and min(np.std(high), np.std(low)) < d.steady_side * max(np.std(high), np.std(low)):
                center = mid
                below = above = d.strong_least_mev / 1000
        before = len(result)
        for reach in (0., c.peak_span_mev / 1000):
            # Retry a clipped pair only if its two lobes are resolved and isolated.
            axis, data = piece(center - max(reach, below), center + max(reach, above))
            if axis.size < 9:
                continue
            softness = np.clip(width * c.width_share, 1.2, 10)
            smooth = gaussian_filter1d(data, softness)
            k, h = smooth.argmax(1), smooth.argmin(1)
            high, low = axis[k], axis[h]
            height = data[frames, k] - data[frames, h]
            noise = np.median(abs(np.diff(data, n=2)), axis=1) / 1.65
            good = (k > 2) & (k < axis.size - 3) & (h > 1) & (h < axis.size - 2) & (abs(high - low) > d.strong_apart_mev / 1000)
            good = supported(good & (height > c.pair_snr * noise), good & (height > d.strong_weak_snr * noise), max(.002, w * c.width_shift), high)
            if reach:
                good &= (abs(high-low) < reach) & (np.minimum(abs(high-center),abs(low-center)) < min(below,above))
            record(good, high, low, finer(axis, smooth, k), finer(axis, smooth, h), height, True, softness)

            if len(result) > before or not ((h <= 1) | (h >= axis.size-2) | (k <= 2) | (k >= axis.size-3)).any():
                break

        if len(result) == before and w > d.weak_reach_mev / 1000 and not any(
                abs(center - np.nanmedian(v[0])) < w / 2 for v, *_ in result):
            moving[center] = w
            clusters.append([center])

    for cluster in clusters:
        center = np.mean(cluster)
        drift = moving.get(center, 0.) if len(cluster) == 1 else 0.
        radius = d.weak_window_mev / 1000 + drift
        axis, data = piece(center - radius, center + radius)
        if axis.size < kernel.size:
            continue
        bend = convolve1d(data, kernel, axis=1) / np.gradient(axis)**2
        smooth = gaussian_filter1d(data, sigma)
        # Estimate noise on the quieter flank, away from the moving peak.
        inner, outer = (v / 1000 for v in d.weak_flanks_mev)
        inner, outer = inner + drift, outer + drift
        sides = [abs(bend[:, (axis > center + a) & (axis < center + b)]) for a, b in [(-outer, -inner), (inner, outer)]]
        if min(side.shape[1] for side in sides) < 4:
            continue
        noise = min(sides, key=np.nanmedian)
        noise = np.median(noise, axis=1) * 1.4826
        noise = np.maximum(noise, .7 * np.nanmedian(noise))
        maxima = (bend[:, 1:-1] > bend[:, :-2]) & (bend[:, 1:-1] >= bend[:, 2:]) & (bend[:, 1:-1] > 0)
        minima = (bend[:, 1:-1] < bend[:, :-2]) & (bend[:, 1:-1] <= bend[:, 2:]) & (bend[:, 1:-1] < 0)
        i, j = np.nonzero((minima | maxima) & (abs(axis[1:-1] - center) < drift + d.weak_reach_mev / 1000))
        j += 1
        spacing = np.median(np.diff(axis))
        best = np.zeros(group.size)
        l = np.zeros(group.size, int)
        h = l.copy()
        # Pick a single orientation for this family, including inverted pairs. Spectra with gaps do not count.
        nearest, furthest = (v / 1000 for v in c.separation_mev)
        gaps = range(max(2, round(nearest / spacing)), round(furthest / spacing) + 1)
        sign = np.sign(np.sum([np.nansum((bend[:, gap:] - bend[:, :-gap])**3) for gap in gaps]))
        for gap in gaps:
            use = (j + gap < axis.size - 1)
            a, b = i[use], j[use]
            use = (minima[a, b - 1] & maxima[a, b + gap - 1] if sign >= 0 else
                   maxima[a, b - 1] & minima[a, b + gap - 1])
            a, b = a[use], b[use]
            u, v = abs(bend[a, b]), abs(bend[a, b + gap])
            score = (u + v + np.minimum(u, v)) * np.exp(-.5 * ((gap * spacing - d.weak_apart_mev / 1000) / (d.weak_apart_spread_mev / 1000))**2)
            np.maximum.at(best, a, score)
            take = best[a] == score
            l[a[take]], h[a[take]] = b[take], b[take] + gap
        first = bend[frames, l] < 0
        a, b = abs(bend[frames, l]), abs(bend[frames, h])
        weak = (best > 0) & (a + b >= d.weak_pair_snr * noise) & (np.minimum(a, b) >= d.weak_side_snr * noise)
        strict = weak & (a + b >= c.pair_snr * noise) & (np.minimum(a, b) >= c.side_snr * noise)
        ok = supported(strict, weak, c.shift_mev / 1000, axis[l], axis[h])
        # Follow neighbours in field order. Keep coherent runs per band;
        # a large accumulated displacement is not evidence of a jump.
        runs = _field_runs(strict, group, along, axis[l], axis[h], c)
        for ids in sections:
            band = sample[ids]
            path = band[runs[band]]
            if path.size >= c.band_points and np.ptp(along[path]) > 0:
                x = along[path] - np.mean(along[path])
                y = axis[l[path]]
                trend = x * (x @ (y - y.mean()) / (x @ x))
                if np.ptp(trend) > c.band_shift_mev / 1000 and np.std(y - trend) < d.band_slope_rest * np.std(y):
                    ok[band] = runs[band]
                    continue
            for loc in (axis[l], axis[h]):
                good = band[ok[band]]
                if good.size:
                    ok[band] &= abs(loc[band] - np.median(loc[good])) <= c.band_shift_mev / 1000
        valid_band = np.bincount(group[ok], minlength=group.max() + 1) >= np.maximum(c.band_points, c.band_share * np.bincount(group))
        ok &= (valid_band & (np.r_[False, valid_band[:-1]] | np.r_[valid_band[1:], False]))[group]
        top, valley = np.where(first, l, h), np.where(first, h, l)
        high, low = axis[top], axis[valley]
        height = peak_height(axis, data, smooth, high, low, False, c)
        record(ok, high, low, finer(axis, bend, top), finer(axis, bend, valley), height, False, sigma)
    # A common line may disappear in the variance spectrum. Offer it
    # only as a hint: persistence alone cannot establish its origin.
    if background is not None and sample.size > group.size / 2:
        counts = np.asarray(background)[finder.order]
        blur = max(1.2, d.fixed_smooth_mev / 1000 / step)
        mean = gaussian_filter1d(rows.mean(0), blur)
        tops, _ = find_peaks(mean, prominence=d.fixed_height * c.change_prominence,
                             wlen=max(3, round(d.fixed_around_mev / 1000 / step)), distance=max(1, d.fixed_distance_mev / 1000 / step))
        crests = e[find_peaks(mean, prominence=c.change_prominence,
                              distance=max(1, d.ripple_distance_mev / 1000 / step))[0]]
        for index in tops:
            _check(cancelled)
            center = e[index]
            if any(abs(center - np.nanmedian(item[0][0])) < d.strong_around_mev/1000 for item in result):
                continue
            if not np.isfinite(counts[index]) or counts[index] < d.fixed_light * np.nanpercentile(counts, 95):
                continue
            # Reject repeated spacings and inverse structure in the reference.
            gaps = np.diff(crests)
            if any(np.ptp(gaps[j:j+3]) < d.ripple_scatter * np.mean(gaps[j:j+3]) and
                   crests[j] <= center <= crests[j+3] for j in range(len(gaps)-2)):
                continue
            # Broaden only the companion search if a wide line has no
            # resolved minimum nearby. Keep the same crest search.
            for radius in (reach / 1000 for reach in d.fixed_reach_mev):
                axis, data = piece(center-radius, center+radius)
                if axis.size < 11 or min(center-axis[0], axis[-1]-center) < d.fixed_edge_mev / 1000:
                    break
                ref = gaussian_filter1d(counts[np.searchsorted(e, axis)].astype(float), blur)
                troughs = find_peaks(-ref, prominence=c.change_prominence*counts[index])[0]
                if np.any(abs(axis[troughs]-center) < d.fixed_reference_mev / 1000):
                    break
                smooth = gaussian_filter1d(data, blur)
                inside = np.flatnonzero(abs(axis-center) <= d.fixed_shift_mev / 1000)
                k = inside[smooth[:, inside].argmax(1)]
                left = np.where(axis < axis[k,None], smooth, np.inf).argmin(1)
                right = np.where(axis > axis[k,None], smooth, np.inf).argmin(1)
                # Pair only with an actual local minimum, never a cut edge.
                valleys = np.zeros_like(smooth, dtype=bool)
                valleys[:,1:-1] = ((smooth[:,1:-1] < smooth[:,:-2]) &
                                  (smooth[:,1:-1] <= smooth[:,2:]))
                valleys &= abs(axis - axis[k,None]) >= d.strong_apart_mev / 1000
                h = np.where(valleys, smooth, np.inf).argmin(1)
                prominence = smooth[frames,k] - np.maximum(smooth[frames,left], smooth[frames,right])
                ok = ~empty & (h > 0) & (k > inside[0]) & (k < inside[-1]) & (prominence > c.change_prominence)
                if ok.mean() <= d.fixed_share:
                    continue
                high, low = axis[k], axis[h]
                fine, valley = finer(axis, smooth, k), finer(axis, smooth, h)
                height = data[frames,k] - data[frames,h]
                ok &= np.isfinite(height) & (height > 0)
                if ok.mean() > d.fixed_share:
                    values = [fine, height, fine, valley, np.minimum(fine,valley), np.maximum(fine,valley)]
                    result.append((np.where(ok, values, np.nan), np.where(ok, [high,high,low], np.nan),
                                   False, True, np.where(ok, [fine,valley], np.nan), False))
                    break
    if not result:
        return _nothing(finder, group.size)
    # A clipped search can pair a real extremum with a noisy flank.
    # Only suppress a short subset when the longer trace reproduces
    # that extremum to sub-channel accuracy with a steadier companion.
    keep = []
    for item in result:
        sides = item[4]
        seen = np.isfinite(sides[0])
        duplicate = False
        if item[3] and seen.sum() < d.repeat_share * group.size:
            for other in result:
                shared = seen & np.isfinite(other[4][0])
                if (not other[3] or shared.sum() < d.repeat_common * seen.sum() or
                        np.isfinite(other[4][0]).sum() < d.repeat_longer * seen.sum()):
                    continue
                a, b = sides[:, shared], other[4][:, shared]
                same = np.percentile(abs(a - b), 95, axis=1) < step / 2
                spread_a, spread_b = (np.std(pair[0] - pair[1]) for pair in (a, b))
                if same.all() or (same.any() and spread_a > max(step, d.repeat_scatter * spread_b)):
                    duplicate = True
                    break
        if not duplicate:
            keep.append(item)
    result = keep
    values, channels, certain, direct, sides, dip = map(np.asarray, zip(*result[:c.max_peaks]))
    found = PeakScan(finder, *values.transpose(1, 0, 2), certain, direct, np.where(np.isfinite(values[:, 0]), 0, -1), channels.transpose(1, 0, 2),
                     sides.transpose(1, 0, 2), ~direct)
    return on_side(found, dip)


def track_peaks(energy, spectra, x, y, *, grouping=None, background=None, config=PeakConfig(), cancelled=None, finder=None):
    """Find the peaks of every spectrum and follow each over the scan.

    ``spectra`` is an array of (frame, channel), or a function that gives those of a slice of frames.
    ``grouping`` says along which direction a peak goes on and across which it can jump. Without it only the
    points beside each other are compared, and no jump is followed. ``background`` is the reference spectrum.
    None if the axis has too few channels.
    """
    x = np.asarray(x, float)
    count = x.size
    part = spectra if callable(spectra) else lambda frames: np.asarray(spectra)[frames]
    if not count:
        return None
    if finder is None:
        finder = make_finder(energy, part(np.unique(np.linspace(0, count - 1, min(count, 300)).astype(int))), config)
    if finder is None:
        return None
    dense = finder.config.dense
    if grouping is not None and count >= dense.points:
        bands = _by_group(grouping)
        if bands.min() >= 0 and bands.max() >= dense.groups and np.median(np.bincount(bands)) >= dense.group_points:
            return _dense_scan(finder, part, bands, np.asarray(grouping.along), background, cancelled)
    tables = [np.full((5, count, config.max_pairs), np.nan) for _ in finder.kernels]
    blocks = [slice(start, min(start + 256, count)) for start in range(0, count, 256)]
    total, squares, full = np.zeros(finder.energy.size), np.zeros(finder.energy.size), 0
    for frames in blocks:
        _check(cancelled)
        rows, noise, empty = _prepared(finder, part(frames))
        for scale, table in enumerate(tables):
            table[:, frames] = _tables(finder, rows, noise, scale)
        for table in tables:
            table[:, frames][:, empty] = np.nan
        total, squares, full = total + rows[~empty].sum(axis=0), squares + (rows[~empty]**2).sum(axis=0), full + (~empty).sum()
    if not full:
        return _nothing(finder, count)
    spread = np.sqrt(np.maximum(squares / full - (total / full)**2, 0))
    strong = _strong_candidates(finder, spread)
    kernels = [_strong_kernels(finder, candidate[1]) for candidate in strong]
    both = [[np.full((5, count, 4), np.nan) for _ in (1, -1)] for _ in strong]
    for frames in blocks if strong else ():
        _check(cancelled)
        rows, noise, empty = _prepared(finder, part(frames))
        for candidate, kernel, tables_of in zip(strong, kernels, both):
            for sign, table in zip((1, -1), tables_of):
                table[:, frames] = _strong_table(finder, rows, noise, candidate, kernel, sign)
                table[:, frames][:, empty] = np.nan
    needed = min(config.min_points, max(3, int(.5 * count)))
    group = along = None
    step = lambda least, travel, points: float(np.clip(travel / max(points, 1), least, config.max_step_mev)) / 1000
    if grouping is not None:
        group, along = _by_group(grouping), np.asarray(grouping.along, float)
        if group.max() < 1:
            group = along = None
    if group is None:
        near, points = _neighbours_on_grid(x, y, config.neighbours)
        shift = step(config.shift_mev, config.band_travel_mev, points)
        shifts = np.full(near.shape[1], shift), shift
    else:
        near = _neighbours_in_group(group, along, config.neighbours)
        points = np.median(np.bincount(group[group >= 0]))
        shifts = (np.repeat([step(config.shift_mev, k * config.travel_mev, points) for k in range(1, config.neighbours + 1)], 2),
                  step(config.band_shift_mev, config.band_travel_mev, group.max() + 1))
    parts = []
    for scale, table in enumerate(tables):
        _check(cancelled)
        parts += _parts(table, scale, near, group, along, shifts, config, needed)
    # More smoothing always gives less noise, but it moves the extrema apart.
    parts = _separated(parts, count, group, needed, lambda p: config.scales[p.scale])[:4 * config.max_peaks]
    signs_of = []
    for number, (candidate, tables_of) in enumerate(zip(strong, both)):
        # The peak or the dip, whichever is sharper over the scan. The other one goes with it and is not a second peak.
        table = max(tables_of, key=lambda t: np.nansum(t[4, :, 0]))
        signs_of.append(1 if table is tables_of[0] else -1)
        shift = config.width_shift * candidate[1]
        own = _parts(table, len(finder.kernels) + number, near, group, along, (np.maximum(shifts[0], shift), max(shifts[1], shift)), config, needed)
        own = _separated(own, count, group, needed)
        size = sum(p.frames.size for p in own)
        inside = lambda p: np.isfinite(p.places) & (p.places > candidate[2]) & (p.places < candidate[3])
        pairs = np.unique(np.concatenate([p.frames[inside(p)] for p in parts] or [np.empty(0, int)]))
        shared = [_beside(p, own, count) for p in parts]
        if size and (pairs.size < config.pairs_instead * size or size >= config.pairs_instead * pairs.size
                     and _stays(candidate, own, parts, shared, config)):
            parts = [p.without(drop) for p, drop in zip(parts, shared) if drop.mean() < .5]
            parts = [p for p in parts if _large_enough(p, needed, group)]
            parts += own
    smoothing = [kernel for _, kernel, _ in finder.kernels] + [gauss for _, gauss in kernels]
    _check(cancelled)
    peaks = _peaks_of_parts(parts, group, config.band_shift_mev / 1000, config)
    peaks = [p for p in peaks if sum(q.frames.size for q in p) >= needed]
    peaks = sorted(peaks, key=lambda p: -sum(q.pairs[4].sum() for q in p))[:config.max_peaks]
    for peak in peaks:
        _same_width(peak, tables)
    values = np.full((6, len(peaks), count), np.nan)
    number = np.full((len(peaks), count), -1)
    widths = np.zeros((len(peaks), count), int)
    direct = np.zeros(len(peaks), bool)
    for i, peak in enumerate(peaks):
        # One sign for the whole peak, so that only a real jump changes the energy.
        sizes = np.abs(np.concatenate([p.pairs[2:4] for p in peak], axis=1))
        signs = np.concatenate([p.pairs[2] > 0 for p in peak])
        positive = np.where(signs, sizes[0], sizes[1]).sum() >= np.where(signs, sizes[1], sizes[0]).sum()
        strong_points = sum(p.frames.size for p in peak if p.scale >= len(finder.kernels))
        direct[i] = 2 * strong_points > sum(p.frames.size for p in peak)
        for n, p in enumerate(peak):
            free = number[i, p.frames] < 0
            at, pairs = p.frames[free], p.pairs[:, free]
            values[0, i, at] = (pairs[:2].mean(axis=0) if p.scale >= len(finder.kernels) else
                                np.where((pairs[2] > 0) == positive, pairs[0], pairs[1]))
            values[1:3, i, at] = pairs[:2]
            # The second derivative is negative at the peak and positive at the valley.
            values[4:, i, at] = np.where(pairs[2] < 0, pairs[:2], pairs[1::-1])
            number[i, at], widths[i, at] = n, p.scale
    kept = _without_rests(values[0], shifts[1], config)
    kept = [i for i in kept if _bounded(values[0, i, number[i] >= 0],
                                       None if group is None else group[number[i] >= 0], config)]
    values, number, widths, direct = values[:, kept], number[kept], widths[kept], direct[kept]
    from scipy.ndimage import convolve1d
    sides, off = values[4:].copy(), np.full((2, *number.shape), np.nan)
    for frames in blocks:
        _check(cancelled)
        found = number[:, frames] >= 0
        if not found.any():
            continue
        rows, _, _ = _prepared(finder, part(frames))
        for scale, kernel in enumerate(smoothing):
            for i in np.flatnonzero((found & (widths[:, frames] == scale)).any(axis=1)):
                at = np.flatnonzero(found[i] & (widths[i, frames] == scale))
                smooth, own = convolve1d(rows[at], kernel[::-1], axis=1, mode='nearest'), at + frames.start
                if scale >= len(finder.kernels):
                    sign = signs_of[scale - len(finder.kernels)]
                    beside, fine = _other_ends(finder.energy, smooth, values[0, i, own], strong[scale - len(finder.kernels)][1], sign)
                    values[4:, i, own] = (values[0, i, own], beside)[::sign]
                    sides[:, i, own] = (values[0, i, own], fine)[::sign]
                values[3, i, own] = peak_height(finder.energy, rows[at], smooth, *values[4:, i, own], direct[i], config)
                off[:, i, own] = _from_background(finder.energy, smooth, *values[4:, i, own], config)
    doubt = _background_doubt(finder, background)
    certain = []
    for i in range(len(number)):
        at = number[i] >= 0
        place, size = values[0, i, at], values[3, i, at]
        size = size[np.isfinite(size)] if np.isfinite(size).any() else np.zeros(1)
        # What never changes with the gates can as well be a line of the lamp or a filter.
        responds = np.ptp(np.percentile(place, (3, 97))) > .0009 or np.std(size) > config.min_change * np.mean(size)
        inner = finder.energy[0] + config.edge_mev / 1000 < np.median(place) < finder.energy[-1] - config.edge_mev / 1000
        certain.append(at.sum() >= config.certain_fraction * count and responds and inner
                       and not doubt(*(float(np.median(v)) for v in (values[1, i, at], values[2, i, at], size))))
    # Which peaks there are does not depend on the side where they are marked.
    with np.errstate(invalid='ignore'):
        before = (np.abs(values[0] - values[5]) < np.abs(values[0] - values[4])).sum(axis=1) > .5 * (number >= 0).sum(axis=1)
    links = _links(near, group, along)
    dip = [_leaves_more(*off[:, i], before[i], config) if steady is None else steady
           for i, steady in enumerate(_steady_side(*sides[:, i], links, config) for i in range(len(number)))]
    return on_side(PeakScan(finder, values[0], values[3], values[4], values[5], values[1], values[2], np.array(certain, bool), direct, number,
                            sides=sides, dip=before), dip)


def _without_rests(energies, shift, config):
    """The peaks without those that are only a few points of another one, found there by another width."""
    size = np.isfinite(energies).sum(axis=1)
    ends = [np.nanpercentile(row, (config.outer_percent, 50, 100 - config.outer_percent)) for row in energies]
    return [i for i in range(len(size)) if not any(
        size[i] < .1 * size[j] and ends[j][0] - shift <= ends[i][1] <= ends[j][2] + shift for j in range(len(size)))]


def _refined(x, at, before, value, after, error):
    """The energy of an extremum by a parabola through the values around it.

    ``error`` is how far noise moves it, in channels. Above half a channel the finer place would only be made up.
    """
    curve = before - 2 * value + after
    offset = np.where(curve != 0, .5 * (before - after) / np.where(curve != 0, curve, 1), 0).clip(-.5, .5)
    return np.interp(at + np.where(error <= .5, offset, 0), np.arange(x.size), x)


def _same_width(peak, tables):
    """Take the extrema of all parts from the width that shows the peak most often. Another one puts them elsewhere."""
    scales = [scale for part in peak for scale in [part.scale] * part.frames.size]
    main = int(np.bincount(scales).argmax())
    if main >= len(tables):
        return
    for part in peak:
        if part.scale == main or part.scale >= len(tables):
            continue
        table = tables[main][:, part.frames]
        with np.errstate(invalid='ignore'):
            shared = np.minimum(table[1], part.pairs[1][:, None]) - np.maximum(table[0], part.pairs[0][:, None])
            fits = (shared > 0) & (np.abs(table[:2].mean(axis=0) - part.places[:, None]) < part.pairs[1][:, None] - part.pairs[0][:, None])
        k = np.where(fits, table[4], -np.inf).argmax(axis=1)
        rows = np.flatnonzero(fits.any(axis=1))
        part.pairs[:, rows] = table[:, rows, k[rows]]


def _background_doubt(finder, background):
    """Whether the reference explains a peak: it is nearly dark there, or has the peak itself."""
    if background is None:
        return lambda left, right, size: False
    c, x = finder.config, finder.energy
    counts = np.asarray(background, float)[finder.order]
    bright = float(np.nanpercentile(counts, 95))
    if not bright > 0 or not np.isfinite(counts).all():
        return lambda left, right, size: True
    logarithm = np.log(np.maximum(counts, 1e-3 * bright))

    def doubt(left, right, size):
        near = (x >= left) & (x <= right)
        own = _excess(x, logarithm, left, right)
        return bool(counts[near].min(initial=np.inf) < c.dark_background * bright or own > c.background_share * size)
    return doubt


def strongest(scan, peak):
    """The energy where this peak is highest."""
    height = np.where(np.isfinite(scan.contrast[peak]), scan.contrast[peak], 0) + np.where(np.isfinite(scan.energies[peak]), 0, -np.inf)
    return float(scan.energies[peak, height.argmax()])


def marks(finder, spectrum=None, scan=None, frame=None):
    """What to mark: ``energy``, ``certain``, ``here``, ``dip`` and the ``peak`` of the scan, one for each peak of the whole scan.

    The energy is the one at this ``frame``. Without a frame, or where the peak was not found (not ``here``), it is
    the one where the peak is strongest. Before the scan was searched, the peaks of one ``spectrum``
    are marked as uncertain and have no ``peak``.
    """
    if scan is not None:
        places = np.full(len(scan.energies), np.nan) if frame is None else scan.energies[:, frame]
        found = [dict(energy=float(place) if np.isfinite(place) else strongest(scan, i), certain=bool(scan.certain[i]),
                      peak=i, here=frame is None or bool(np.isfinite(place)), dip=bool(scan.dip[i])) for i, place in enumerate(places)]
        return sorted(found, key=lambda m: m['energy'])
    if finder is None or spectrum is None:
        return []
    from scipy.ndimage import convolve1d
    rows, noise, empty = _prepared(finder, np.asarray(spectrum, float)[None])
    found = []
    if not empty[0]:
        smooth = convolve1d(rows, finder.kernels[0][1][::-1], axis=1, mode='nearest')
        pairs = np.concatenate([_pairs(finder, rows, noise, scale) for scale in range(len(finder.kernels))], axis=1)
        for _, left, right, first, second, _ in pairs[:, np.argsort(-pairs[5])].T:
            if all(left > m['right'] or right < m['left'] for m in found):
                # The second derivative is negative at the top.
                ends = np.array([[left], [right]])[::1 if first < 0 else -1]
                before = (abs(first) < abs(second)) == (first < 0)
                dip = _leaves_more(*_from_background(finder.energy, smooth, *ends, finder.config), before, finder.config)
                found.append(dict(energy=float(ends[int(dip), 0]), certain=False, peak=None, here=True, dip=bool(dip),
                                  left=float(left), right=float(right)))
    return sorted(({k: m[k] for k in ('energy', 'certain', 'peak', 'here', 'dip')} for m in found), key=lambda m: m['energy'])


def nearest_peak(scan, energy, reach=.004):
    """The peak whose mark is at this energy, or None. The other side counts if no mark is there."""
    for one in () if scan is None else (scan, on_side(scan, ~scan.dip)):
        off, peak = min(((abs(m['energy'] - energy), m['peak']) for m in marks(None, scan=one)), default=(np.inf, None))
        if off <= reach:
            return peak
    return None


def recommend_range(scan, peak):
    """One energy range for the high and the low point of a peak at every place where it was found.

    It ends at the peaks beside it, as far as this peak leaves room. ``mixed_fraction`` says how often another is inside.
    """
    c, x = scan.finder.config, scan.finder.energy
    energies, tops, valleys = (scan.energies, scan.high, scan.low) if scan.channels is None else scan.channels
    at = np.isfinite(energies[peak])
    low, high = np.minimum(valleys[peak], tops[peak]), np.maximum(valleys[peak], tops[peak])
    outer = c.outer_percent
    ends = []
    for part in np.unique(scan.parts[peak, at]):
        own = scan.parts[peak] == part
        ends.append((np.percentile(low[own], outer), np.percentile(high[own], 100 - outer),
                     np.percentile(energies[peak, own], outer), np.percentile(energies[peak, own], 100 - outer)))
    lowest, highest, first, last = (f(column) for f, column in zip((min, max, min, max), zip(*ends)))
    lowest, highest = lowest - c.margin_mev / 1000, highest + c.margin_mev / 1000
    others = np.delete(np.arange(len(energies)), peak)
    for other in others:
        place = energies[other]
        place = place[np.isfinite(place)]
        near, far = np.percentile(place, (outer, 100 - outer))
        if near > last:
            highest = min(highest, max(last, .5 * (near + last)))
        elif far < first:
            lowest = max(lowest, min(first, .5 * (far + first)))
    lowest, highest = max(lowest, x[0]), min(highest, x[-1])
    lowest, highest = float(np.floor(lowest * 1e4) / 1e4), float(np.ceil(highest * 1e4) / 1e4)
    with np.errstate(invalid='ignore'):
        inside = ((energies[others] > lowest) & (energies[others] < highest)).any(axis=0)
    return Range(lowest, highest, int(at.sum()), float(inside[at].mean()))
