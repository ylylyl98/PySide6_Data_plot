"""Compare measured references by the D2E map they produce.

The residual is a display-quality cue: weak structure left where no strong peak
dominates. A low value does not prove that a reference is physically correct.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Lock

import numpy as np

from core.drr_d2e_settings import DEFAULT_SIGMA_MEV
from core.load_cancellation import check_load_cancelled

# Provisional, from 40 groups of one sample. See the user guide for the limits.
CLOSE = 1.25
SAME_KIND = 2.
HIGH_RESIDUAL = 1.5
PER_KIND = 2
KINDS = ("bn", "p", "n")

_CACHE = OrderedDict()
_LOCK = Lock()


@dataclass(frozen=True)
class D2eChoice:
    """One derivative kernel, shared by every compared reference."""
    mode: str = "auto"
    sigma_mev: float = DEFAULT_SIGMA_MEV
    window: int = 21
    polyorder: int = 2


def d2e_columns(cube) -> np.ndarray:
    """Median |D2E| over gates at each energy, NaN where a gate is unsupported."""
    values = np.abs(np.asarray(cube.Z, float))
    valid = np.isfinite(values).all(axis=0)
    result = np.full(values.shape[1], np.nan)
    if valid.any():
        result[valid] = np.median(values[:, valid], axis=0)
    return result


def residuals(columns) -> list[float | None]:
    """Quiet-energy level on the energy range shared by every candidate.

    The lower quartile over energy ignores strong peaks, which are signal.
    """
    columns = [np.asarray(c, float) for c in columns]
    if not columns or len({c.shape for c in columns}) != 1:
        return [None] * len(columns)
    shared = np.isfinite(columns).all(axis=0)
    if shared.sum() < 8:
        return [None] * len(columns)
    return [float(np.percentile(c[shared], 25)) for c in columns]


def _stamp(path):
    info = Path(path).stat()
    return str(path), info.st_size, info.st_mtime_ns


def _derive(folder, measurement, source, choice, y_axis):
    from core.data_io import load_drr_external_cube
    from core.drr_d2e import energy_second
    cube = load_drr_external_cube(folder, (measurement,), (source,), baseline_which="all", y_axis=y_axis)
    second, used = energy_second(cube, mode=choice.mode, window=choice.window,
                                 polyorder=choice.polyorder, sigma_mev=choice.sigma_mev)
    return d2e_columns(second), used


def _fixed(used):
    """Reuse the first automatic setting so smoothing cannot favour a reference."""
    if used.method == "gaussian":
        return D2eChoice("gaussian", used.sigma_mev)
    return D2eChoice(used.method, window=used.window, polyorder=used.polyorder)


def compared(items) -> tuple:
    """The nearest references of each type. Only these are calculated."""
    picked, seen = [], {}
    for item in items:
        if item.kind in KINDS and seen.get(item.kind, 0) < PER_KIND:
            seen[item.kind] = seen.get(item.kind, 0) + 1
            picked.append(item)
    return tuple(picked)


def rank_references(folder, files, items, *, choice=D2eChoice(), preferred="", y_axis="auto"):
    """Return recommendations with the automatic default first.

    ``items`` are already compatible and ordered by acquisition evidence. Any
    reference that cannot be differentiated keeps its place after scored ones.
    """
    root, picked = Path(folder), compared(items)
    if len(picked) < 2:
        return tuple(items)
    try:
        key = (_stamp(root / files[0]), tuple(_stamp(root / x.source) for x in picked), choice, y_axis)
    except OSError:
        return tuple(items)
    with _LOCK:
        levels = _CACHE.get(key)
    if levels is None:
        columns, kernel = {}, choice
        for index, item in enumerate(picked):
            check_load_cancelled()
            try:
                columns[index], used = _derive(folder, files[0], item.source, kernel, y_axis)
            except (OSError, ValueError, np.linalg.LinAlgError):
                continue
            if kernel.mode == "auto":
                kernel = _fixed(used)
        scores = dict(zip(columns, residuals(columns.values())))
        levels = tuple(scores.get(index) for index in range(len(picked)))
        if key != (_stamp(root / files[0]), tuple(_stamp(root / x.source) for x in picked), choice, y_axis):
            raise ValueError("A reference changed while comparing D2E results.")
        with _LOCK:
            _CACHE[key] = levels
            while len(_CACHE) > 256:
                _CACHE.popitem(last=False)
    return order_by_residual(items, {x.source: v for x, v in zip(picked, levels)}, preferred)


def order_by_residual(items, levels, preferred=""):
    """Apply the selection rule to measured residuals. Pure, for direct tests."""
    items = tuple(items)
    scored = {k: v for k, v in levels.items() if v is not None and np.isfinite(v) and v > 0}
    if len(scored) < 2:
        return items
    lowest = min(scored.values())
    items = tuple(replace(x, residual=scored[x.source] / lowest) if x.source in scored else x for x in items)
    order = {x.source: i for i, x in enumerate(items)}
    # Types compete by their quietest file. Within a type the nearer file is
    # used: on real maps, differences up to about 1.6x were not visible.
    best, floor = [], {}
    for kind in KINDS:
        members = [x for x in items if x.kind == kind and x.residual is not None]
        if members:
            floor[kind] = min(x.residual for x in members)
            best.append(min((x for x in members if x.residual < floor[kind] * SAME_KIND),
                            key=lambda x: order[x.source]))
    close = [x for x in best if floor[x.kind] <= CLOSE]
    winner = min(close, key=lambda x: (x.kind != preferred, order[x.source]))
    tied = sorted({x.kind for x in close})
    names = " and ".join(k.upper() for k in tied)
    if len(tied) == 1:
        reason = f"Best D2E of {len(scored)}"
    elif winner.kind == preferred:
        reason = f"{names} D2E are close, using {preferred.upper()} as last time"
    else:
        reason = f"{names} D2E are close, chosen by run and time"
    winner = replace(winner, reason=reason, uncertain=len(tied) > 1 and winner.kind != preferred)
    rest = [x for x in best if x.kind != winner.kind]
    used = {winner.source, *(x.source for x in rest)}
    return (winner, *sorted(rest, key=lambda x: x.residual), *(x for x in items if x.source not in used))


def quality(item) -> str:
    if item.kind.startswith("self"):
        return "temporary"
    return "high_residual" if item.residual is not None and item.residual >= HIGH_RESIDUAL else "ok"
