"""Peaks of a PL scan: what is marked on its spectra, and the peak energy within a range that somebody chose.

Only positive peaks count, and no reference is used. A cosmic ray, which is one or two channels in one frame, is
taken out first. The smoothing is the Savitzky-Golay filter of the page, but never much wider than the peaks.
"""
import numpy as np

SNR = 5.0  # Height of a peak against the noise of one channel.
CERTAIN = 10.0
_SPIKE = 10.0
_WINDOW_PER_WIDTH = 1.4  # Channels of the filter against those of the narrowest peak. This keeps its height within a few percent.
_SHARE = 0.05  # Of the height of the highest peak. Less is only the uneven top of a peak that moves.
_BLOCK = 512


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError('Megasweep operation cancelled')


def _noise(rows):
    """Noise of one channel in each spectrum. Lines much wider than a channel do not count."""
    if rows.shape[1] < 8:
        return np.full(len(rows), np.nan)
    steps = np.abs(np.diff(rows, n=3, axis=1))
    # The same number either way, but several times faster where nothing is missing.
    middle = np.median(steps, axis=1, overwrite_input=True) if np.isfinite(rows).all() else np.nanmedian(steps, axis=1)
    return middle / (.67448975 * np.sqrt(20))


def _ordered(energy):
    order = np.argsort(energy, kind='stable')
    return order[np.isfinite(np.asarray(energy, float)[order])]


def without_spikes(counts, first=0, last=None, kept=None, cancelled=None, channels=None):
    """Spectra ``first`` to ``last`` of a scan without cosmic rays: what one frame shows and neither of its neighbours.

    ``kept`` is a dictionary that belongs to these counts. The rays of the scan are searched once and stay in it.
    ``channels`` are the numbers of those that are wanted, if not all.
    """
    last = len(counts) if last is None else last
    if kept is None:
        rows, places, values = _search_spikes(counts, first, last)
        rows[places[:, 0], places[:, 1]] = values
        return rows if channels is None else rows[:, channels]
    if 'rays' not in kept:
        found = []
        for start in range(0, len(counts), _BLOCK):
            _check(cancelled)
            _, places, values = _search_spikes(counts, start, min(start + _BLOCK, len(counts)))
            found.append((places + (start, 0), values))
        kept['rays'] = tuple(map(np.concatenate, zip(*found))) if found else (np.empty((0, 2), int), np.empty(0))
    places, values = kept['rays']
    here = slice(*np.searchsorted(places[:, 0], (first, last)))
    places, values = places[here] - (first, 0), values[here]
    if channels is None: rows = np.array(counts[first:last], float)
    else:  # Only these are read, which is most of the work for a narrow range.
        rows, column = np.array(counts[first:last, channels], float), np.full(counts.shape[1], -1)
        column[channels] = np.arange(len(channels))
        inside = column[places[:, 1]] >= 0
        places, values = np.column_stack((places[inside, 0], column[places[inside, 1]])), values[inside]
    rows[places[:, 0], places[:, 1]] = values
    return rows


def _search_spikes(counts, first, last):
    """(the spectra as they are, frame and channel of each ray, the counts without it)"""
    start, stop = max(0, first - 1), min(len(counts), last + 1)
    rows = np.array(counts[start:stop], float)
    if rows.shape[1] >= 8:
        bend = np.zeros_like(rows)
        bend[:, 2:-2] = rows[:, 2:-2] - .5 * (rows[:, :-4] + rows[:, 4:])
        near = np.maximum(np.maximum(bend[:, :-2], bend[:, 1:-1]), bend[:, 2:])
        near = np.pad(near, ((1, 1), (1, 1)), constant_values=-np.inf)
        beside = np.maximum(np.maximum(near[:-2], near[2:]), 0)
        # A peak also raises the channels between it and the next. A ray is as steep as the detector allows.
        steep = np.zeros_like(rows)
        steep[:, 2:-2] = np.minimum(rows[:, 2:-2] - rows[:, :-4], rows[:, 2:-2] - rows[:, 4:])
        with np.errstate(invalid='ignore'):
            limit = np.maximum(_SPIKE * _noise(rows)[:, None], 3 * beside)
            found = np.argwhere((bend > limit) & (steep > limit))
        found = found[(found[:, 0] >= first - start) & (found[:, 0] < last - start)]
        values = np.array([.5 * (min(rows[i, j - 2:j]) + min(rows[i, j + 1:j + 3])) for i, j in found], float)
    else:
        found, values = np.empty((0, 2), int), np.empty(0)
    return rows[first - start:last - start], found - (first - start, 0), values


def _maxima(values):
    return np.flatnonzero((values[1:-1] > values[:-2]) & (values[1:-1] >= values[2:])) + 1


def filter_window(energy, counts, window, polynomial, kept=None, cancelled=None):
    """The length of the filter: the chosen one, or a shorter one if a peak of the scan is narrower."""
    if kept is not None:
        key = 'window', int(window), int(polynomial)
        if key not in kept:
            without_spikes(counts, 0, 0, kept, cancelled)
            kept[key] = _filter_window(energy, counts, window, polynomial, kept)
        return kept[key]
    return _filter_window(energy, counts, window, polynomial)


def _filter_window(energy, counts, window, polynomial, kept=None):
    from scipy.signal import find_peaks, peak_widths, savgol_filter
    order, frames = _ordered(energy), np.unique(np.linspace(0, len(counts) - 1, min(len(counts), 200)).astype(int))
    least = polynomial + 2 - polynomial % 2
    least += 1 - least % 2
    window = max(least, min(int(window), order.size - 1 + order.size % 2))
    widths = []
    for i in frames:
        row = without_spikes(counts, i, i + 1, kept)[0, order]
        if not np.isfinite(row).all() or row.size < 16:
            continue
        light = savgol_filter(row, 5, 2)
        at, found = find_peaks(light, prominence=2 * CERTAIN * _noise(row[None])[0])
        if at.size:
            best = at[found['prominences'] > .1 * found['prominences'].max()]
            widths.append(peak_widths(light, best, rel_height=.5)[0].min())
    if len(widths) < max(1, .02 * frames.size):
        return window
    narrow = int(_WINDOW_PER_WIDTH * np.percentile(widths, 10))
    return max(least, min(window, narrow - 1 + narrow % 2))


def peak_energy_map(energy, counts, low, high, window, polynomial, cancelled=None, kept=None):
    """(peak energy of each spectrum within the range, length of the filter that was used).

    Empty where the spectrum is highest at an end of the range, as the peak is outside then, or where the top is
    less than :data:`SNR` times the noise above the sides within the range.
    """
    from scipy.signal import savgol_filter
    low, high = sorted((float(low), float(high)))
    order = _ordered(energy)
    x = np.asarray(energy, float)[order]
    first, last = np.searchsorted(x, low), np.searchsorted(x, high, side='right') - 1
    if last < first:
        raise ValueError(f'No energy points in the range {low:.6g}–{high:.6g} eV.')
    result = np.full(len(counts), np.nan)
    if last - first < 2:
        return result, int(window)
    window = filter_window(energy, counts, window, polynomial, kept, cancelled)
    piece = slice(max(0, first - max(window, 24)), min(x.size, last + 1 + max(window, 24)))
    a, b, places = first - piece.start, last - piece.start, x[piece]
    channels = order[piece]
    for start in range(0, len(counts), _BLOCK):
        _check(cancelled)
        rows = without_spikes(counts, start, min(start + _BLOCK, len(counts)), kept, channels=channels)
        usable = np.isfinite(rows).all(axis=1)
        if not usable.any() or rows.shape[1] < window:
            continue
        rows = rows[usable]
        smooth, i = savgol_filter(rows, window, polynomial, axis=1, mode='interp'), np.arange(len(rows))
        inside = smooth[:, a:b + 1]
        top = inside.argmax(axis=1)
        left = np.where(np.arange(inside.shape[1]) <= top[:, None], inside, np.inf).min(axis=1)
        right = np.where(np.arange(inside.shape[1]) >= top[:, None], inside, np.inf).min(axis=1)
        height = inside[i, top] - np.maximum(left, right)
        good = (top > 0) & (top < inside.shape[1] - 1) & (height >= SNR * _noise(rows)) & (height > 0)
        at = np.clip(top + a, 1, places.size - 2)
        before, value, after = smooth[i, at - 1], smooth[i, at], smooth[i, at + 1]
        curve = before - 2 * value + after
        offset = np.where(curve < 0, .5 * (before - after) / np.where(curve < 0, curve, -1), 0).clip(-.5, .5)
        found = np.interp(at + offset, np.arange(places.size), places)
        result[np.flatnonzero(usable) + start] = np.where(good, np.clip(found, low, high), np.nan)
    return result, window


def highest_spectrum(energy, counts, window, polynomial, cancelled=None, kept=None):
    """The highest smoothed value of each channel over the scan. It shows also a peak that only a few points have."""
    from scipy.signal import savgol_filter
    window = filter_window(energy, counts, window, polynomial, kept, cancelled)
    order, best = _ordered(energy), np.full(np.size(energy), np.nan)
    for start in range(0, len(counts), _BLOCK):
        _check(cancelled)
        rows = without_spikes(counts, start, min(start + _BLOCK, len(counts)), kept)[:, order]
        rows = rows[np.isfinite(rows).all(axis=1)]
        if len(rows) and rows.shape[1] >= window:
            best[order] = np.fmax(best[order], savgol_filter(rows, window, polynomial, axis=1, mode='interp').max(axis=0))
    return best, window


def _peaks_of(x, smooth, noise):
    from scipy.signal import find_peaks, peak_widths
    at, found = find_peaks(smooth, prominence=max(SNR * noise, 1e-9 * np.abs(smooth).max()))
    if not at.size:
        return []
    high = found['prominences']
    widths = peak_widths(smooth, at, rel_height=.5)[0] * float(np.median(np.diff(x)))
    return [dict(energy=float(x[i]), certain=bool(p >= CERTAIN * noise), height=float(p), width=float(w))
            for i, p, w in zip(at, high, widths) if p >= _SHARE * high.max() or p >= 4 * CERTAIN * noise]


def marks(energy, counts, frame, highest, window, polynomial, kept=None):
    """The peaks of this spectrum, and those that only other points of the scan have (not ``here``).

    ``kept`` belongs to these counts, see :func:`without_spikes`. A peak that moves has one mark: a peak here stands for the one of the ``highest`` spectrum on whose slope it is.
    """
    from scipy.signal import savgol_filter
    order = _ordered(energy)
    x, row = np.asarray(energy, float)[order], without_spikes(counts, frame, frame + 1)[0, order]
    found = []
    usual = None if kept is None else kept.get('noise')
    if usual is None:
        step = max(1, len(counts) // 200)
        usual = _noise(np.asarray(counts[::step], float)[:, order])
        usual = float(np.nanmedian(usual)) if np.isfinite(usual).any() else np.nan
        if kept is not None: kept['noise'] = usual
    if np.isfinite(row).all() and row.size >= window:
        found += _peaks_of(x, savgol_filter(row, window, polynomial, mode='interp'), float(_noise(row[None])[0]))
    if highest is not None and np.isfinite(highest[order]).all() and np.isfinite(usual):
        top, key = highest[order], ('peaks', int(window), int(polynomial))
        others = (kept or {}).get(key)
        if others is None:
            others = _peaks_of(x, top, usual)
            if kept is not None: kept[key] = others
        tops = np.searchsorted(x, [m['energy'] for m in others])
        valleys = [x[a + np.argmin(top[a:b + 1])] for a, b in zip(tops, tops[1:])]
        taken = set(np.searchsorted(valleys, [m['energy'] for m in found]).tolist())
        found += [dict(peak, here=False) for i, peak in enumerate(others) if i not in taken
                  and all(abs(peak['energy'] - m['energy']) > .5 * max(peak['width'], m['width']) for m in found)]
    return [dict(energy=m['energy'], certain=m['certain'], here=m.get('here', True)) for m in sorted(found, key=lambda m: m['energy'])]
