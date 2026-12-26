"""The peaks of a loaded reflection scan, shared by the marks on the spectra and by the maps that follow one peak.

The search itself is in :mod:`core.megasweep.peaks`. It runs once for a scan, its background and its lever-arm ratio.
"""
from hashlib import sha256
from threading import RLock

import numpy as np

from . import megasweep_analysis as a
from . import peaks

TRACK_KEYS = ('p2p_mode', 'track_energy', 'peak_groups')
_KEPT = 2  # Searches that stay with a scan.
_new_lock = RLock()


def chosen_side(scan, parameters):
    """The peaks at their tops or valleys if the user asked for one of these, else at what stands out more."""
    feature = parameters.get('rc_feature')
    return scan if feature not in ('peak', 'dip') else peaks.on_side(scan, feature == 'dip')


def follows_position(parameters):
    """Whether the position is that of one peak over the scan. Peak and Dip say which side of a chosen peak this is."""
    feature = parameters.get('rc_feature')
    return feature == 'track' or feature in ('peak', 'dip') and (
        parameters.get('track_energy') is not None or parameters['view'] == 'rc_both' and parameters.get('p2p_mode') == 'peak')


def follows_peak(parameters):
    """Whether this map follows one peak instead of looking at the whole energy range in every spectrum."""
    view = parameters['view']
    return (view in ('rc_p2p', 'rc_both') and parameters.get('p2p_mode') == 'peak'
            or view in ('rc_peak', 'rc_both') and follows_position(parameters))


def grouping(dataset, parameters):
    """Across which direction a peak of this scan can jump, or None if nobody can say."""
    x, y = dataset['x_data'], dataset['y_data']
    roles = [a.classify_axis_role(dataset[axis + '_name']) for axis in 'xy']
    if set(roles) == {'bg', 'tg'}:
        if parameters.get('peak_groups') == 'adjacent':
            return None  # The lever-arm ratio is not known.
        first, second = a.compute_transformed_coords(np.array([1., 0.]), np.array([0., 1.]), float(parameters['ratio']),
                                                     roles[1] == 'tg', parameters['convention'])
        return peaks.gate_grouping(x, y, first, second)
    if 'unknown' in roles or roles[0] == roles[1]:
        return None
    jump = (0., 1.) if roles[1] == 'doping' or roles[0] == 'efield' and roles[1] != 'doping' else (1., 0.)
    return peaks.gate_grouping(x, y, jump, jump[::-1])


def _key(dataset, background, parameters):
    found = grouping(dataset, parameters)
    # The two definitions of doping differ by a factor only, and so do ratio and inverse ratio.
    ways = None
    if found is not None:
        ways = sha256(np.round(np.r_[found.jump, found.along] / found.step, 6).tobytes()).hexdigest()
    return sha256(np.asarray(background, float).tobytes()).hexdigest(), ways


def known_scan(dataset, background, parameters):
    """The peaks if they were searched before. Never waits."""
    return dict(dataset.get('_peak_scans', ())).get(_key(dataset, background, parameters))


def scan_peaks(dataset, background, parameters, cancelled=None, first=None):
    """The peaks of the whole scan. ``first`` is called with the finder before the search over all spectra."""
    with _new_lock:
        lock = dataset.setdefault('_peak_lock', RLock())
    while not lock.acquire(timeout=.1):  # The page and a map can ask at the same time.
        peaks._check(cancelled)
    try:
        key = _key(dataset, background, parameters)
        known = dict(dataset.get('_peak_scans', ()))
        if key not in known:
            counts, energy = dataset['Intensity'], dataset['energy']
            spectra = lambda frames: a.compute_rc_spectra(counts[frames], background)
            finder = peaks.make_finder(energy, spectra(slice(None, None, max(1, len(counts) // 300))))
            if finder is None:
                raise ValueError('The spectra have too few channels to look for peaks.')
            peaks._check(cancelled)
            if first: first(finder)
            found = peaks.track_peaks(energy, spectra, dataset['x_data'], dataset['y_data'],
                                      grouping=grouping(dataset, parameters), background=background, cancelled=cancelled,
                                      finder=finder)
            # A new list, as others may be reading the present one.
            dataset['_peak_scans'] = [*dataset.get('_peak_scans', ())][1 - _KEPT:] + [(key, found)]
            return found
        return known[key]
    finally:
        lock.release()


def tracked_peak(scan, parameters):
    """The chosen peak. Only choose by coverage when the user did not specify a mark."""
    low, high = sorted((float(parameters['energy_min']), float(parameters['energy_max'])))
    places = scan.places
    with np.errstate(invalid='ignore'):
        inside = ((places >= low) & (places <= high)).sum(axis=1)
    if not inside.size or not inside.any():
        return None
    chosen = parameters.get('track_energy')
    if chosen is not None:
        peak = peaks.nearest_peak(scan, float(chosen))
        return peak if peak is not None and inside[peak] else None
    return int(inside.argmax())


def tracked_values(scan, parameters, scale=1.):
    """Energy and height of the chosen peak at every point. Empty where it is not found or not in the energy range.

    The height does not depend on the side that the user asked for.
    """
    low, high = sorted((float(parameters['energy_min']), float(parameters['energy_max'])))
    peak = tracked_peak(scan, parameters)
    if peak is None:
        empty = np.full(scan.energies.shape[1], np.nan)
        return empty, empty.copy(), None
    shown = chosen_side(scan, parameters)
    energy, height = shown.energies[peak].copy(), scan.contrast[peak] / float(scale)  # The reference is multiplied by the scale.
    for values, places in ((energy, shown.places[peak]), (height, scan.places[peak])):
        with np.errstate(invalid='ignore'):
            values[~((places >= low) & (places <= high))] = np.nan
    return energy, height, peak
