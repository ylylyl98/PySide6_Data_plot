"""Every slice and the full-spectrum map of a PL scan, saved unattended when the scan is complete.

A scan is taken only when its record says that it was completed after the switch was turned on (without a record: when
its grid is complete and the file has rested), when its columns are wavelengths, and when a laser wavelength shows that
it is PL. Reflection scans are never taken: their background is chosen by a person.
Everything is made in a hidden folder and moved to its place when it is whole. An interrupted export goes on there.
Nothing here changes a measurement or an existing result.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import os
from pathlib import Path
import shutil
from time import sleep, time

import numpy as np

from core.drr_run_records import IN_PROGRESS, RUN_SUFFIX, STABLE_SECONDS
from core.optical_auto import SETTLE_SECONDS, Item, Survey, _saved, read

RESULTS = "Processed Data", "Megasweep"
STAGING = "Processed Data", ".megasweep"   # As long as the path of the results, because Windows limits it.
LOOK_AGAIN = 30     # seconds
SLICES, MAP = "slices", "map"
_WAVELENGTHS = 200., 3000.   # nm


class Unfit(Exception):
    """This scan gets no unattended results. The text says why."""


def _calibration_problem(columns):
    """Why the columns of the spectra are not wavelengths in nm, or ""."""
    from .megasweep_analysis import _spectral_column_wavelengths, _split_numeric_spectral_columns
    try:
        waves = _spectral_column_wavelengths(_split_numeric_spectral_columns(columns)[1])
    except ValueError as exc:
        return str(exc)
    steps = np.diff(waves)
    if not np.isfinite(waves).all() or waves.min() < _WAVELENGTHS[0] or waves.max() > _WAVELENGTHS[1]:
        return f"Its wavelengths are not valid: {waves.min():g} to {waves.max():g} nm."
    return "" if (steps > 0).all() or (steps < 0).all() else "Its wavelengths are not valid: they are not in order."


@lru_cache(maxsize=512)
def _look(path, _size, _mtime):
    """(whether it is a two-dimensional spectral scan or None if only its record can tell, problem of its wavelengths)."""
    from core.spectral_header import parse_spectral_column_name
    from .scan_table import Peek, is_map
    peek = Peek(path)
    if sum((value := parse_spectral_column_name(name)) is not None and value >= 0 for name in peek.columns) < 2:
        return False, ""
    return is_map(peek), _calibration_problem(peek.columns)


def _records(path, root):
    """The experiment records beside a scan. OSError or ValueError if one cannot be read now."""
    from core.measurement_kind import read_record
    found = []
    for folder in dict.fromkeys((path.parent, path.parent.parent)):
        if folder != root and root not in folder.parents:
            continue
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.lower().endswith(RUN_SUFFIX):
                    info = entry.stat()
                    if (record := read_record(Path(entry.path), info.st_size, info.st_mtime_ns)) is not None:
                        found.append(record)
    return found


def _why_not_pl(path, record):
    """None for a reflection scan, "" for PL, else why nobody but a person can tell."""
    from core.measurement_kind import LOOKS_REFLECTED
    from core.pl_sources import classify_pl_source
    from .acquisition import laser_of, reflection_hint
    mode = str(record.get("measurement_mode") or "").casefold() if record is not None else ""
    recorded = {"pl": "PL", "ref": "REF", "reflection": "REF"}.get(mode, "")
    named = classify_pl_source(path.name.replace("~", "_"))
    named = named if named in ("PL", "REF") else ""
    if mode and not recorded:
        return f"The record holds an unknown measurement mode: {mode}."
    if recorded and named and recorded != named:
        return f"The record says {recorded}, but the filename says {named}."
    if "REF" in (recorded, named):
        return None
    if laser_of(path):
        return ""
    if hint := reflection_hint(path):
        return f"{LOOKS_REFLECTED}. {hint}." if recorded or named else None
    return "No laser wavelength is recorded, so it is not known to be PL."


def _state(path, mtime, records, now):
    """(whether it was measured to its end, why not, points to expect or None, end, time to look again)."""
    from core.measurement_kind import record_of
    record = record_of(path, records)
    # A record lists its files only at its end. Until then one that began before the last change can be writing this one.
    begun = (record.run.started or 0.) if record is not None else -1.
    if any(r is record or begun < (r.run.started or 0.) <= mtime for r in records if r.run.running):
        return False, IN_PROGRESS, None, None, None
    if record is not None:
        run = record.run
        if run.done:
            return True, "", run.points, run.finished, None
        done = f" after {run.points} points" if run.points is not None else ""
        if run.stopped or run.status:
            return False, f"The measurement did not reach its end{done}. Its record says {run.status}.", None, None, None
    # Without a record the file itself must be complete, and nobody may still be writing it.
    if now - mtime < STABLE_SECONDS:
        return False, IN_PROGRESS, None, None, mtime + STABLE_SECONDS
    return True, "", None, None, None


def _elsewhere(path, root):
    """Whether a folder below ``root`` is the one of this sample. Then ``root`` holds several samples."""
    from .acquisition import plain_sample, sample_of
    sample = sample_of(path)
    if plain_sample(root.name).casefold() == sample:
        return False
    return any(root in folder.parents and folder.name.casefold() == sample for folder in path.parents)


def inventory(root, since):
    """(path, size, mtime_ns) of the tables below a sample that were written after ``since``. Opens nothing."""
    from core.megasweep_catalog import source_paths
    from .scan_table import is_no_scan
    stats, found = {}, []
    for path in source_paths(root, stats=stats):
        if stats[path].st_mtime < since or is_no_scan(path.relative_to(root).as_posix()):
            continue
        # Windows lists the former size of a file for as long as its writer keeps it open.
        info = os.stat(path)
        found.append((path, info.st_size, info.st_mtime_ns))
    return tuple(found)


def record_stamps(root, listed):
    """(path, size, mtime_ns) of the experiment records beside these tables. A record can change after the last row of its scan."""
    found = set()
    for folder in {f for path, *_ in listed for f in (path.parent, path.parent.parent) if f == root or root in f.parents}:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.lower().endswith(RUN_SUFFIX):
                    info = os.stat(entry.path)
                    found.add((entry.path, info.st_size, info.st_mtime_ns))
    return tuple(sorted(found))


def survey(root, *, since, postponed=None, unfit=None, listed=None):
    """(Survey, files it judged) of the PL scans of one sample, oldest first.

    ``postponed`` maps (root, name) of failed files to (stamp, time of the next attempt), and ``unfit`` those whose
    contents did not allow an export to (stamp, reason).
    """
    from core.load_cancellation import check_load_cancelled
    root, now = Path(root), time()
    listed = inventory(root, since) if listed is None else listed
    done, skipped, ready, judged, recheck = read(root), [], [], set(), None
    for path, size, mtime_ns in listed:
        check_load_cancelled()
        item, mtime = Item(root, path, size, mtime_ns, mtime_ns / 1e9), mtime_ns / 1e9
        entry = done.get(item.name)
        if entry and (entry["size"], entry.get("mtime_ns")) == item.stamp:
            continue
        try:
            found, calibration = _look(path, size, mtime_ns)
            if found is False:
                continue
            records = _records(path, root)
            if found is None:
                from .acquisition import record_of
                if record_of(path).get("type") != "gate_map_2d":
                    continue
            judged.add(path)
            from core.measurement_kind import record_of as run_of
            why = _why_not_pl(path, run_of(path, records))
            if why is None:
                continue
            ended, text, points, finished, again = _state(path, mtime, records, now)
            if text == IN_PROGRESS:
                why = ""   # Its record names the laser and the files only at the end.
        except (OSError, ValueError):
            # It or its record is open elsewhere, or half written.
            skipped.append((item.name, "It cannot be opened now, trying again.", "PL"))
            recheck = now + LOOK_AGAIN
            continue
        finished = finished or mtime
        item = Item(root, path, size, mtime_ns, finished, kind="PL", written=min(finished, mtime), scan=True, points=points)
        if item.written < since or _saved(entry, item):
            continue
        if _elsewhere(path, root):
            skipped.append((root.name, "This is a parent folder of several samples.", ""))
            continue
        stamp, reason = (unfit or {}).get((str(root), item.name), (None, ""))
        why = why or calibration or text or (reason if stamp == item.stamp else "")
        if why:
            skipped.append((item.name, why, "PL"))
            if why == IN_PROGRESS:
                recheck = min(max(again or 0., now + LOOK_AGAIN), recheck or np.inf)
        elif now - mtime < SETTLE_SECONDS:
            recheck = now + SETTLE_SECONDS
        else:
            ready.append(item)
    for item in sorted(ready, key=lambda x: x.finished):
        stamp, due = (postponed or {}).get((str(root), item.name), (None, 0.))
        if stamp == item.stamp and due > now:
            recheck = min(due, recheck or due)
        elif missing(item):
            return Survey(root, None, item, tuple(dict.fromkeys(skipped))), judged
    return Survey(root, listed, None, tuple(dict.fromkeys(skipped)), recheck), judged


# --- results

def _folder(item, places=RESULTS):
    return item.root.joinpath(*places, item.path.stem)


def _places(item):
    """The folders whose results count for this scan."""
    yield item.root
    beside = item.path.parent   # A person can open a scan without its sample folder.
    if beside != item.root:
        try:
            unattended = item.path.name in read(beside)
        except (OSError, ValueError):
            unattended = False
        # An earlier version saved beside the scan if its folder was open. No report finds these files.
        if not unattended: yield beside


def missing(item):
    """What of ``SLICES`` and ``MAP`` nobody has saved since this scan was measured."""
    from .axis_names import report_axis
    from .slice_export import SETTINGS, series_settings
    from .workflow import FULL_SPECTRUM
    axes, wanted = set(), {SLICES, MAP}
    for parent in _places(item):
        folder = parent.joinpath(*RESULTS, item.path.stem)
        try:
            entries = list(folder.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue
        for entry in entries:
            if entry.name.startswith(FULL_SPECTRUM) and entry.suffix == ".png" and entry.stat().st_mtime >= item.written:
                wanted.discard(MAP)
            elif entry.is_dir() and (settings := series_settings(entry)) and settings.get("mode") == "PL" \
                    and settings.get("status") == "complete" and (entry / SETTINGS).stat().st_mtime >= item.written:
                axes.add(report_axis((settings.get("fixed") or {}).get("name")))
    if len(axes) >= 2:   # Always both axes of a map.
        wanted.discard(SLICES)
    return wanted


def check_complete(data, points):
    """Raise Unfit for a scan with gaps. ``points`` is what its record counted, None without a record."""
    x, y = np.asarray(data["x_data"], float), np.asarray(data["y_data"], float)
    measured = np.isfinite(x) & np.isfinite(y)
    empty = int(np.count_nonzero(measured & ~np.isfinite(data["Intensity"]).any(axis=1)))
    if empty:
        raise Unfit(f"{empty} of {np.count_nonzero(measured)} points have no spectrum.")
    places = Counter(zip(x[measured].tolist(), y[measured].tolist()))
    grid = len({a for a, _ in places}) * len({b for _, b in places})
    # A scan can leave out points beyond a voltage limit. Its record then counts what it measured.
    if len(places) < grid and not (points and np.count_nonzero(measured) >= points):
        expected = points if points and points <= grid else grid
        raise Unfit(f"{expected - len(places)} of {expected} points are missing.")


def _move(source, target):
    for attempt in range(6):
        try:
            return os.rename(source, target)
        except PermissionError:   # A virus scanner or a sync client looks at the new files.
            if attempt == 5: raise
            sleep(.5)


def clean(root):
    """Remove what a DPTK left that ended while it was saving. Only the holder of the lock uses this folder."""
    shutil.rmtree(Path(root).joinpath(*STAGING), ignore_errors=True)


def export(item, data, parameters, *, same_scale=True, cancelled=None):
    """Make what is missing and put it in its place. Returns the paths that a manual export would return."""
    clean(item.root)   # Each time from the start.
    try:
        return _export(item, data, parameters, same_scale, cancelled)
    finally:
        clean(item.root)


def _export(item, data, parameters, same_scale, cancelled):
    from .baseline import pl_counts, save_table
    from .slice_export import _folder as series_folder, export_slices, series_settings
    from .workflow import export_result, full_spectrum_map
    wanted, final, staging = missing(item), _folder(item), _folder(item, STAGING)
    paths, moves = [], []
    if SLICES in wanted:
        made, notices = export_slices(data, parameters, (), staging, same_scale=same_scale, cancelled=cancelled)
        if notices:
            raise RuntimeError(" ".join(notices))   # A series without its movie is not whole. It is tried again.
        for folder in dict.fromkeys(Path(path).parent for path in made):
            recipe, name = series_settings(folder)["recipe"], folder.name
            target = series_folder(final, name, recipe)
            before = series_settings(target) if target.is_dir() else None
            if before is None or before.get("status") != "complete":
                target = target if before is None else series_folder(final, name, None)
                moves.append((folder, target))
            paths += [target / Path(path).name for path in made if Path(path).parent == folder]
    if MAP in wanted:
        result = full_spectrum_map(data, parameters, cancelled)
        paths += map(Path, export_result(result, final, parameters=result["parameters"]))
    final.mkdir(parents=True, exist_ok=True)
    save_table(pl_counts(data, parameters).dark, final)
    for folder, target in moves:
        _move(folder, target)
    return paths
