"""Region boundaries a person confirmed for automatic DRR results.

One hidden file beside the exports. Only an explicit confirmation writes it.
Color limits are never stored: every map scales each region from its own data.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
from threading import RLock

import numpy as np

NAME = ".drr_region_presets.json"
MIN_COLUMNS = 20  # Fewer energy points give no meaningful percentile limits.
_LOCK = RLock()


def _path(folder):
    return Path(folder) / "Processed Data" / "DRR" / NAME


def series_key(names) -> str:
    """Device, spot, field, temperature, center wavelength and swept axis.

    Angle, fixed voltage, direction, repeat and background share boundaries.
    Returns "" when the filenames disagree or do not state center and axis.
    """
    from core.drr_display_settings import center_key
    from core.report.catalog import _conditions, _scan
    names = [Path(str(name)).name for name in names]
    center = center_key(names) if names else None
    keys = set()
    for name in names:
        found = _conditions(name, "drr")
        keys.add((found["device"], found["position"].casefold(), found["field"], found["temperature"],
                  _scan(name, {}, {})))
    if center is None or len(keys) != 1 or not (key := keys.pop())[-1]:
        return ""
    return json.dumps([*key[:4], center, key[4]], ensure_ascii=False)


def _valid(item):
    try:
        low, high = (float(x) for x in item["xlim"])
        cuts = tuple(float(x) for x in item["boundaries"])
    except (KeyError, TypeError, ValueError):
        return False
    return (all(isfinite(x) for x in (low, high, *cuts)) and len(cuts) in (1, 2)
            and all(a < b for a, b in zip((low, *cuts), (*cuts, high))))


def read(folder) -> dict:
    """Raises ValueError for a damaged file, and never discards it."""
    try:
        data = json.loads(_path(folder).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Cannot read {NAME}.") from exc
    series = data.get("series") if isinstance(data, dict) else None
    if data.get("version") != 1 or not isinstance(series, dict) or not all(
            isinstance(items, list) and all(isinstance(i, dict) and _valid(i) for i in items)
            for items in series.values()):
        raise ValueError(f"Unsupported or damaged {NAME}.")
    return series


def _write(folder, series):
    from core.drr_display_settings import _write as replace_json
    path = _path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(path, dict(version=1, series=series))


def _inside(xlim, confirmed):
    """A confirmed layout says nothing about energies outside the confirmed view."""
    slack = .02 * (confirmed[1] - confirmed[0])
    return confirmed[0] - slack <= min(xlim) and max(xlim) <= confirmed[1] + slack


def presets(folder, names) -> tuple:
    """Confirmed layouts of this series as ((boundaries, view), ...), narrowest view first."""
    key = series_key(names)
    items = read(folder).get(key, ()) if key else ()
    found = [(tuple(map(float, i["boundaries"])), tuple(map(float, i["xlim"]))) for i in items]
    return tuple(sorted(found, key=lambda x: x[1][1] - x[1][0]))


def choose(items, xlim, energies) -> tuple[float, ...]:
    """The narrowest confirmed layout that covers this view and divides these data."""
    from core.plotting import resolve_split_boundary
    low, high = sorted(map(float, xlim))
    for cuts, confirmed in items:
        if not _inside((low, high), confirmed):
            continue
        try:
            for energy in energies:
                energy = np.asarray(energy, float)
                edges = (low, *(resolve_split_boundary(energy, cut)[1] for cut in cuts), high)
                if any(np.count_nonzero((energy >= a) & (energy <= b)) < MIN_COLUMNS
                       for a, b in zip(edges, edges[1:])):
                    break
            else:
                return cuts
        except ValueError:
            continue
    return ()


def confirm(folder, names, boundaries, xlim) -> str:
    """Record a person's choice, replacing one for the same energy range."""
    key = series_key(names)
    if not key:
        raise ValueError("The filenames do not identify one series with a center wavelength and gate axis.")
    item = dict(boundaries=[float(x) for x in boundaries], xlim=[float(x) for x in sorted(xlim)],
                confirmed_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if not _valid(item):
        raise ValueError("Set one or two increasing boundaries inside the displayed energy range.")
    with _LOCK:
        series = read(folder)
        # A narrower layout keeps serving its own detail view.
        kept = [i for i in series.get(key, []) if not (_inside(i["xlim"], item["xlim"]) and _inside(item["xlim"], i["xlim"]))]
        series[key] = [*kept, item]
        _write(folder, series)
    return key


def clear(folder, names) -> bool:
    with _LOCK:
        series = read(folder)
        if series.pop(series_key(names), None) is None:
            return False
        _write(folder, series)
        return True
