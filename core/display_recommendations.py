"""Conservative, display-only suggestions for measured heatmaps.

Recommendations never modify the input grid or analysis settings.  A weak-feature
scale deliberately saturates strong structure, so its clipped fraction is reported.
"""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ColorRecommendation:
    low: float
    high: float
    saturated_fraction: float
    background: float
    noise: float
    message: str


def select_grid(z, row_mask, column_mask):
    """Select the Cartesian product, returning a view for rectangular crops."""
    rows, cols = np.flatnonzero(row_mask), np.flatnonzero(column_mask)
    if (rows.size and cols.size and rows[-1] - rows[0] + 1 == rows.size
            and cols[-1] - cols[0] + 1 == cols.size):
        return z[rows[0]:rows[-1]+1, cols[0]:cols[-1]+1]
    return z[np.ix_(rows, cols)]


def _selection(cube, xlim, ylim):
    x = np.asarray(cube.energy, dtype=float).reshape(-1)
    y = np.asarray(cube.gate, dtype=float).reshape(-1)
    z = np.asarray(cube.Z, dtype=float)
    if z.shape != (len(y), len(x)):
        raise ValueError("cube.Z must have shape (len(gate), len(energy))")
    xm, ym = np.isfinite(x), np.isfinite(y)
    if xlim is not None:
        lo, hi = sorted(map(float, xlim)); xm &= (x >= lo) & (x <= hi)
    if ylim is not None:
        lo, hi = sorted(map(float, ylim)); ym &= (y >= lo) & (y <= hi)
    return x[xm], y[ym], select_grid(z, ym, xm)


def _quiet_statistics(z):
    """Estimate background and within-window variation in quieter windows.

    Window scores use robust spread rather than magnitude. Center each selected
    window separately before pooling its residuals: differences between window
    baselines are not measurement noise. The returned scale remains a display
    heuristic; broad structure within a window may contribute to it.
    """
    if not z.size:
        return 0., 0.
    width = max(3, min(31, z.shape[1] // 20))
    blocks = []
    for start in range(0, z.shape[1], width):
        values = z[:, start:start + width].ravel()
        values = values[np.isfinite(values)]
        if values.size < 5:
            continue
        center = float(np.median(values))
        sigma = float(1.4826 * np.median(np.abs(values - center)))
        blocks.append((sigma, center, values))
    if not blocks:
        values = z[np.isfinite(z)]
        if not values.size:
            return 0., 0.
        center = float(np.median(values))
        return center, float(1.4826 * np.median(np.abs(values - center)))
    blocks.sort(key=lambda item: item[0])
    chosen = blocks[:max(1, (len(blocks) + 2) // 3)]
    values = np.concatenate([item[2] for item in chosen])
    center = float(np.median(values))
    residuals = np.concatenate([values - background for _, background, values in chosen])
    return center, float(1.4826 * np.median(np.abs(residuals)))


def _guard_weak_bounds(finite, low, high, strength):
    """Keep a distribution envelope visible without exceeding Overall's span.

    A quiet patch can belong to an unrepresentative baseline. Including a
    central quantile envelope limits clipping on either tail, instead of
    allowing that patch to saturate most of a map. The envelope contracts with
    strength, as does the proposed interval; intersecting with fixed Overall
    limits preserves this nesting. Tied data may clip less than the budget.
    """
    budget = float(np.interp(np.log2(strength), [-1., 0., 1., 2.], [.20, .40, .60, .75]))
    tail = budget * 50.
    overall_low, guard_low, guard_high, overall_high = np.percentile(
        finite, [1., tail, 100. - tail, 99.])
    guarded_low = float(max(overall_low, min(low, guard_low)))
    guarded_high = float(min(overall_high, max(high, guard_high)))
    adjusted = guarded_low != low or guarded_high != high
    return guarded_low, guarded_high, adjusted


def overall_limits(finite, *, log_scale=False, overwrite_input=False):
    """Overall percentile limits for an already filtered, nonempty sample."""
    low, high = np.percentile(finite, [1, 99], overwrite_input=overwrite_input)
    return _ordered_limits(low, high, log_scale)


def _ordered_limits(low, high, log_scale):
    if not high > low:
        if log_scale:
            low, high = max(float(low) / 1.01, np.finfo(float).tiny), float(high) * 1.01
        else:
            pad = max(abs(float(low)) * .01, 1e-12)
            low, high = float(low) - pad, float(high) + pad
    return float(low), float(high)


def recommend_color_bounds(cube, *, xlim=None, ylim=None, mode='overall', strength=1.0, log_scale=False):
    """Return a color suggestion for the selected view, or None if unusable.

    Overall uses the 1st/99th percentiles. Weak starts from quiet-window
    variation, then protects the data distribution from excessive saturation
    and caps the interval at Overall. Strength .5/1/2/4 permits up to roughly
    20/40/60/75 percent saturation, respectively, before UI rounding or Fix.
    Log suggestions only include positive samples and always have positive limits.
    """
    if mode not in ('overall', 'weak'):
        raise ValueError("mode must be 'overall' or 'weak'")
    strength = float(strength)
    if not np.isfinite(strength) or strength <= 0:
        raise ValueError('strength must be finite and positive')
    x, _, z = _selection(cube, xlim, ylim)
    z = z[:, np.argsort(x)]
    finite = z[np.isfinite(z)]
    if log_scale:
        finite = finite[finite > 0]
    if not finite.size:
        return None
    background, noise = _quiet_statistics(z)
    if mode == 'weak' and noise > 0 and not log_scale:
        # Put the quiet background slightly below the midpoint for a pale,
        # rather than saturated, background with common diverging colormaps.
        low, high = background - 3 * noise / strength, background + 5 * noise / strength
        low, high, adjusted = _guard_weak_bounds(finite, low, high, strength)
        low, high = _ordered_limits(low, high, log_scale)
        message = 'Weak-feature contrast from within-window variation; strong signals may saturate.'
        if adjusted:
            message += ' Background coverage protected; range capped at Overall.'
    else:
        low, high = overall_limits(finite, log_scale=log_scale, overwrite_input=True)
        message = ('Positive-data percentile scale; weak linear contrast is unavailable on a log scale.'
                   if log_scale and mode == 'weak' else 'Overall 1st–99th percentile scale.')
    fraction = float(np.mean((finite < low) | (finite > high)))
    return ColorRecommendation(float(low), float(high), fraction, background, noise, message)


def _localized_d2e_regions(x, smooth):
    """Recover a band present on only a few adjacent gate rows."""
    from scipy.ndimage import binary_opening

    if len(smooth) < 60 or len(x) < 120:
        return ()
    # Require support of the same sign on three consecutive scans. A
    # percentile over all gates alone misses short, gate-localized branches.
    magnitude = np.abs(smooth)
    floor = np.percentile(np.median(magnitude.T.copy(), axis=1, overwrite_input=True), 30)
    if not floor > 0:
        return ()
    differences = np.diff(smooth, axis=0)
    np.abs(differences, out=differences)
    noise = np.median(differences, axis=0, overwrite_input=True)
    threshold = np.maximum(8 * floor, 4 * noise)
    # Threshold before combining adjacent rows, using boolean masks in
    # place of full-size floating-point arrays of three-row minima.
    positive, negative = smooth > threshold, smooth < -threshold
    strong = ((positive[:-2] & positive[1:-1] & positive[2:])
              | (negative[:-2] & negative[1:-1] & negative[2:]))
    active = binary_opening(strong.any(axis=0), np.ones(3, dtype=bool))
    span = x[-1] - x[0]
    bands = []
    for a, b in np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2):
        if bands and x[a] - x[bands[-1][1] - 1] < .06 * span:
            bands[-1] = bands[-1][0], b
        else:
            bands.append((a, b))
    # Ignore bands confined to the derivative edges. A local feature needs
    # a neighbouring, more persistent signal with a different display scale.
    bands = [(a, b) for a, b in bands if x[b-1] > x[0] + .05 * span and x[a] < x[-1] - .05 * span]
    if len(bands) < 2:
        return ()
    local = [np.max(strong[:, a:b].mean(axis=0)) < .15 for a, b in bands]
    cuts = []
    for i, ((a, b), (c, d)) in enumerate(zip(bands, bands[1:])):
        if local[i] == local[i+1]:
            continue
        lo, hi = sorted(np.percentile(magnitude[:, s:e], 99) for s, e in ((a,b), (c,d)))
        center = float((x[b-1] + x[c]) / 2)
        if lo <= 0 or hi < 2.5 * lo or min(center - x[0], x[-1] - center) < .12 * span:
            continue
        # Veto an apparent valley crossed by a narrow or rapidly moving peak.
        margin = (c - b) // 4
        if np.any(magnitude[:, b+margin:c-margin] > 8 * floor):
            continue
        cuts.append((hi / lo, center))
    selected = []
    for _, center in sorted(cuts, reverse=True):
        if all(abs(center - previous) >= .12 * span for previous in selected):
            selected.append(center)
        if len(selected) == 2:
            break
    return tuple(sorted(selected))


def _median_three(z):
    """Three-point energy median for finite rows, with nearest edge padding."""
    left, middle, right = z[:, :-2], z[:, 1:-1], z[:, 2:]
    result = np.empty(z.shape, dtype=z.dtype)
    result[:, 0], result[:, -1] = z[:, 0], z[:, -1]
    np.clip(middle, np.minimum(left, right), np.maximum(left, right), out=result[:, 1:-1])
    return result


def recommend_d2e_regions(cube, *, xlim=None, ylim=None) -> tuple[float, ...]:
    """Find up to two broad, quiet gaps between differently scaled D2E bands.

    These are display heuristics, not estimates of physical transition energies.
    Work on signed data before taking magnitudes so isolated noise has little
    influence. A moving peak on even one row can veto a candidate valley.
    """
    x, y, z = _selection(cube, xlim, ylim)
    if len(x) < 80 or len(y) < 8 or not np.isfinite(z).all():
        return ()
    if not np.all(np.diff(x) > 0):
        order = np.argsort(x)
        x, z = x[order], z[:, order]
    step = np.diff(x)
    if np.any(step <= 0) or step.max() > 4 * np.median(step):
        return ()
    # A feature should be present on multiple rows and extend beyond a
    # single spectral cell. Exclude outer derivative/filter edge artifacts.
    smooth = _median_three(z)
    localized = _localized_d2e_regions(x, smooth)
    if localized:
        return localized
    magnitude = np.abs(smooth)
    envelope = np.percentile(magnitude, 80, axis=0)
    edge = max(3, len(x) // 20)
    interior = envelope[edge:-edge]
    floor, peak = np.percentile(interior, [20, 99])
    if peak <= 5 * floor:
        return ()
    quiet = ((envelope <= max(1.6 * floor, .01 * peak))
             & (magnitude.max(axis=0) <= max(4 * floor, .03 * peak)))
    edges = np.flatnonzero(np.diff(np.r_[False, quiet, False]))
    span = x[-1] - x[0]
    gaps = [(a, b) for a, b in edges.reshape(-1, 2)
            if a > edge and b < len(x) - edge and b - a >= 6
            and x[b - 1] - x[a] >= .03 * span]
    if not gaps:
        return ()

    # Compare the bands immediately flanking each gap, not the largest
    # values anywhere on the map. Reject incoherent high-noise patches.
    strengths = []
    for start, stop in zip([edge] + [b for _, b in gaps], [a for a, _ in gaps] + [len(x) - edge]):
        band = envelope[start:stop]
        strength = np.percentile(band, 98)
        noise = np.median(np.abs(np.diff(z[:, start:stop], axis=0)), axis=0)
        supported = (band > max(3 * floor, .35 * strength)) & (band > 3 * noise)
        strengths.append(strength if supported.sum() >= 3 else 0.)
    candidates = []
    for (a, b), left, right in zip(gaps, strengths, strengths[1:]):
        weak, strong = sorted((left, right))
        # Ignore slopes at the entrance/exit of a gap. Check its central
        # half against the weaker neighbour even on high dynamic-range maps.
        margin = (b - a) // 4
        if (weak <= 0 or strong < 2.5 * weak
                or envelope[a + margin:b - margin].max() > .25 * weak
                or magnitude[:, a + margin:b - margin].max() > .5 * weak):
            continue
        center = float((x[a] + x[b - 1]) / 2)
        candidates.append((strong / weak, center))
    cuts = []
    for _, center in sorted(candidates, reverse=True):
        if min(abs(center - p) for p in (x[0], *cuts, x[-1])) >= .12 * span:
            cuts.append(center)
        if len(cuts) == 2:
            break
    return tuple(sorted(cuts))


def _trim_residual(z):
    """Filter complete spectra independently on large maps."""
    from scipy.ndimage import gaussian_filter1d

    width = max(8., min(25., z.shape[1] / 65.))
    residual = np.empty(z.shape, dtype=z.dtype)

    def process(rows):
        # Split only across gates. No energy filter ever sees a partial row.
        out = residual[rows]
        gaussian_filter1d(z[rows], 2., axis=1, mode='nearest', output=out)
        out -= gaussian_filter1d(out, width, axis=1, mode='nearest')

    if z.size < 150_000 or len(z) < 12:
        process(slice(None))
    else:
        from concurrent.futures import ThreadPoolExecutor

        step = (len(z) + 2) // 3
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(process, slice(0, step))
            second = pool.submit(process, slice(step, 2 * step))
            process(slice(2 * step, None))
            first.result()
            second.result()
    return residual


def recommend_x_range(cubes):
    """Suggest conservative common energy bounds, or None if evidence is weak.

    Detect structure relative to local scan-to-scan variation, then add generous
    padding. A suggestion is withheld for short grids and weak/ambiguous data.
    """
    proposals = []
    for cube in cubes:
        x, y, z = _selection(cube, None, None)
        if len(x) < 30 or len(y) < 5 or not np.all(np.isfinite(z)):
            return None
        if not np.all(np.diff(x) > 0):
            order = np.argsort(x); x = x[order]; z = z[:, order]
        if not np.all(np.diff(y) > 0):
            scan_order = np.argsort(y); y = y[scan_order]; z = z[scan_order]
        if np.any(np.diff(x) <= 0) or np.any(np.diff(y) <= 0):
            return None
        # Subtract a local baseline after smoothing, and estimate the actual
        # residual noise in quiet energy windows. This does not assume adjacent
        # derivative samples are independent. The broad baseline scale is kept
        # conservative: slowly varying structure may prevent useful cropping.
        residual = _trim_residual(z)
        window = max(10, len(x) // 45)
        scales = []
        for start in range(0, len(x), window):
            values = residual[:, start:start + window].ravel()
            center = np.median(values)
            scales.append(float(1.4826 * np.median(np.abs(values - center))))
        noise = float(np.quantile(scales, .25))
        if not np.isfinite(noise) or noise <= 0:
            return None
        # Three neighboring scans and two neighboring energies reject isolated
        # fluctuations without requiring a large fraction of all scan rows.
        above = np.abs(residual) > 5 * noise
        # One three-row run already contributes all three required rows.
        support_count = (above[:-2] & above[1:-1] & above[2:]).any(axis=0)
        support = np.convolve(support_count.astype(float), np.ones(3), mode='same') >= 2
        width = 5
        indices = np.flatnonzero(support)
        if len(indices) < 2:
            return None
        pad = max(width * 2, int(.05 * len(x)))
        first, last = max(0, indices[0] - pad), min(len(x) - 1, indices[-1] + pad)
        # No meaningful cropping or structure extends close to either edge.
        if first == 0 and last == len(x) - 1:
            return None
        proposals.append((float(x[first]), float(x[last])))
    if not proposals:
        return None
    return min(v[0] for v in proposals), max(v[1] for v in proposals)
