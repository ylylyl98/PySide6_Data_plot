"""Decide whether separate batches of one measurement may be averaged.

This compares the D2E maps, both calculated with one reference and one kernel,
so a difference comes from the sample. Time only limits how far to look.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from core.load_cancellation import check_load_cancelled

# Provisional, from 14 pairs of one sample.
AGREEMENT = .97
_STRONG = 95     # Percentile of |D2E|: weak areas mostly compare noise.
_SHIFT = 6       # Gate steps tried in both directions.
_BETTER = .001   # A shift counts only if it fits better than no shift by this.
_NEAREST = 6
MAX_GAP_SECONDS = 48 * 3600


def compare_maps(first, second):
    """Return (strong-feature correlation, gate shift in steps), or None."""
    x, y = np.asarray(first, float), np.asarray(second, float)
    if x.shape != y.shape or x.shape[0] < 3 * _SHIFT:
        return None
    valid = np.isfinite(x).all(axis=0) & np.isfinite(y).all(axis=0)
    if valid.sum() < 8:
        return None
    x, y = x[:, valid], y[:, valid]
    strong = np.abs(x) > np.percentile(np.abs(x), _STRONG)
    if strong.sum() < 8 or not x[strong].std() or not y[strong].std():
        return None
    inner = slice(_SHIFT, -_SHIFT)
    scores = {s: np.corrcoef(np.roll(y, s, 0)[inner].ravel(), x[inner].ravel())[0, 1]
              for s in range(-_SHIFT, _SHIFT + 1)}
    best = max(scores, key=scores.get)
    # A map that hardly changes with gate fits equally well at any shift.
    shift = best if scores[best] > scores[0] + _BETTER else 0
    return float(np.corrcoef(x[strong], y[strong])[0, 1]), shift


def agrees(result) -> bool:
    return result is not None and result[0] >= AGREEMENT and result[1] == 0


def matching_batches(folder, files, second, *, source, choice, energies=None, snapshot, y_axis="auto"):
    """Batches within 48 hours whose D2E map agrees with ``second``."""
    from core.data_io import load_drr_external_cube
    from core.drr_d2e import energy_second
    from core.drr_inventory import measurement_group_key
    from core.drr_quick_review import _complete, _conditions, _groups
    root, catalog, _ = snapshot
    mine = [root / name for name in files]
    finished = lambda paths: [p.stat().st_mtime for p in paths]
    own, found = finished(mine), []
    for paths in _groups(catalog):
        if (paths[0].parent != mine[0].parent or set(paths) & set(mine) or not _complete(paths, catalog)
                or measurement_group_key(paths[0].name) != measurement_group_key(mine[0].name)
                or _conditions(paths[0]) != _conditions(mine[0])):
            continue
        times = finished(paths)
        gap = max(min(times) - max(own), min(own) - max(times))
        if gap <= MAX_GAP_SECONDS:
            found.append((gap, paths))
    energy = np.asarray(second.energy, float)
    view = np.ones(energy.shape, bool) if energies is None else (energy > energies[0]) & (energy < energies[1])
    matches = []
    for gap, paths in sorted(found, key=lambda item: item[0])[:_NEAREST]:
        check_load_cancelled()
        names = tuple(p.relative_to(root).as_posix() for p in paths)
        try:
            cube = load_drr_external_cube(folder, names, (source,), baseline_which="all", y_axis=y_axis)
            if (np.shape(cube.Z) != np.shape(second.Z) or not np.allclose(cube.gate, second.gate, atol=1e-6)
                    or not np.allclose(cube.energy, energy)):
                continue
            other, _used = energy_second(cube, mode=choice.mode, window=choice.window,
                                         polyorder=choice.polyorder, sigma_mev=choice.sigma_mev)
        except (OSError, ValueError):
            continue
        result = compare_maps(np.asarray(second.Z)[:, view], np.asarray(other.Z)[:, view])
        if agrees(result):
            matches.append(dict(files=list(names), finished=max(finished(paths)),
                                correlation=round(result[0], 3), gap_hours=round(max(gap, 0) / 3600, 1)))
    return matches


def average_sets(entries):
    """Choose the averages to keep: ``[(anchor key, files), ...]``, without overlaps.

    ``entries`` are the ledger's groups. The largest set of agreeing batches wins,
    then the newest. Each batch belongs to one average at most.
    """
    proposals = []
    for key, entry in entries.items():
        # A group still missing one background is averaged with those it has.
        if (entry.get("complete") or entry.get("missing")) and not entry.get("average") and entry.get("matches"):
            files = tuple(sorted({*entry["files"], *(n for m in entry["matches"] for n in m["files"])}))
            newest = max(stamp for _, stamp in entry["stamps"])
            proposals.append((len(entry["matches"]), newest, key, files))
    chosen, used = [], set()
    for _, _, key, files in sorted(proposals, reverse=True):
        if used.isdisjoint(files):
            chosen.append((key, files))
            used.update(files)
    return chosen
