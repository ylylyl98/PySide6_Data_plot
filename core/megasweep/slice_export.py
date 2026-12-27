"""All cuts of a scan along both axes of its map: one folder for each axis, with one scale, one table of contents
and one settings file.

A folder holds a PNG and a CSV for each fixed value, a movie, ``index.csv`` and ``settings.json``. The settings hold
what decides the content. The same settings use their folder again and only add what is missing. Others get a new one.
After a cancel ``status`` stays "incomplete" and the table of contents names what is there. No report takes such a folder.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import tempfile

import numpy as np

from core.provenance import sha256_file
from . import baseline as pl_background
from . import workflow as w
from .axis_names import file_token, report_axis
from .spectral_movie import MovieCancelled, MovieOptions, export_movie, frame_limits, resolve_sequence_view

FORMAT, INDEX, SETTINGS = 'dptk-megasweep-slices', 'index.csv', 'settings.json'
VERSION = 1
WORKERS = 2 if (os.cpu_count() or 1) > 4 else 1   # Cuts that are written at once. A measurement on this computer keeps its cores.
_BACKGROUNDS = {'bn': 'BN', 'n': 'N', 'p': 'P'}
# What changes the numbers or the pictures of a series.
_RECIPE = ('derivative', 'derivative_window', 'epsilon', 'min_points', 'exact_coordinates', 'background_role',
           'background_average', 'background_scale', 'auto_background_scale', 'background_scale_frame', 'background_scale_x',
           'background_scale_y', 'auto_scale_windows', 'background_scale_windows', 'cmap', 'x_reverse', 'y_reverse', 'export_dpi')


class SeriesCancelled(InterruptedError):
    pass


# The display of other maps and the cut on the page say nothing about a series.
_UNSTATED = (*w.TRACK_KEYS, 'peak_method', '_display_states', 'cut_value')


def _axes(dataset, parameters):
    """Both axes of the map, each with the parameters of its cuts and their fixed values."""
    p = w._params(parameters, dataset)
    found = []
    for axis in w.cut_axes(dataset, p):
        q = dict(p, view='slice', cut_type=axis['key'])
        if axis['key'] != p['cut_type']:  # Limits of the other axis say nothing about this one.
            q.update(y_reverse=False)
        found.append((axis, q, w.slice_choices(dataset, q)))
    return found


def plan(dataset, parameters):
    """How many cuts there are along each axis, and about how many bytes they take."""
    counts, size = [], 0
    channels = len(dataset['energy'])
    for axis, q, values in _axes(dataset, parameters):
        counts.append((axis['name'], len(values)))
        points = int(np.sum(w.slice_point_counts(dataset, q, values))) if values else 0
        subtracted = pl_background.pl_counts(dataset, q).subtracted and q['derivative'] == 'spectrum'
        size += int(points * channels * (17 if subtracted else 12.7)) + len(values) * 50_000
    return dict(counts=counts, bytes=size)


def _write(path, content):
    """Put a whole file in its place, or none."""
    descriptor, name = tempfile.mkstemp(prefix='.series-', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            if callable(content): content(stream)
            else: stream.write(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_json(path, value):
    _write(path, json.dumps(value, default=w._json_default, indent=2, ensure_ascii=False).encode('utf-8'))


def series_settings(folder):
    """The settings of an exported series, or None for any other folder."""
    try:
        found = json.loads((folder / SETTINGS).read_text(encoding='utf-8'))
        return found if isinstance(found, dict) and found.get('format') == FORMAT else None
    except (OSError, ValueError):
        return None


def _index_rows(folder):
    """The lines of the table of contents by their fixed values. Empty without one that can be read."""
    try:
        with (folder / INDEX).open(encoding='utf-8', newline='') as stream:
            return {row['fixed_value']: row for row in csv.DictReader(stream) if row.get('csv') and row.get('png')}
    except (OSError, ValueError, KeyError):
        return {}


def _has_all_files(folder, settings):
    """Whether every file that a finished series names is still there."""
    try:
        rows = _index_rows(folder).values()
        names = [settings['movie'], *(row[key] for row in rows for key in ('csv', 'png'))]
        return len(rows) == settings['count'] and all((folder / name).is_file() for name in names if name)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _folder(parent, name, recipe):
    """The folder of exactly these settings, or the next free one."""
    known = json.loads(json.dumps(recipe, default=w._json_default))
    pattern, numbers = re.compile(re.escape(name) + r'(?:_(\d{3,}))?', re.I), []
    for entry in sorted(parent.iterdir()) if parent.is_dir() else ():
        match = pattern.fullmatch(entry.name)
        if not match: continue
        if entry.is_dir() and (settings := series_settings(entry)) and settings.get('recipe') == known: return entry
        numbers.append(int(match[1] or 1))
    number = max(numbers, default=0) + 1
    return parent / (name if number == 1 else f'{name}_{number:03d}')


def recorded_axis(axis):
    return dict(axis, name=report_axis(axis['name']))


def folder_name(dataset, axis, p, same_scale=True):
    parts = ['fixed', file_token(axis['name']), w.cut_kind(dataset, p)]
    if dataset['mode'] == 'Reflection':
        average = {'first_frame': 'first', 'last_frame': 'last'}.get(p['background_average'], 'bg')
        parts.append(_BACKGROUNDS.get(p['background_role'], average))
    return '_'.join(parts + ([] if same_scale else ['own']))


def export_slices(dataset, parameters, background_paths, directory, *, same_scale=True, cancelled=None, progress=None):
    """Export every cut along both axes. Returns the tables of contents, settings,
    movies and one picture of each, and what failed."""
    from core.typography import undisturbed_render
    from .slice_picture import SlicePictures
    paths, notices = [], []
    p = w._params(parameters, dataset)
    manual = not p['color_auto']
    same_scale = same_scale or manual
    series = [entry for entry in _axes(dataset, p) if entry[2]]
    if not series: raise ValueError('No measured slices are available for export.')
    reference, base = None, dict(source_path=dataset['source_path'], mode=dataset['mode'], diagnostics={},
                                 background_paths=[str(Path(v).resolve()) for v in background_paths])
    if dataset['mode'] == 'Reflection':
        try:
            found = w.reflection_preview(dataset, p, background_paths, cancelled)
        except InterruptedError as exc:
            raise SeriesCancelled('Export cancelled. Nothing was saved.') from exc
        reference = found['background'], found['scale']
        if found['scale_info']: p['background_scale_windows'] = found['scale_info']['windows']
        base.update(background_role=found['background_role'], background_sources=found['background_sources'],
                    diagnostics=dict(background_scale=found['scale'], background_scale_info=found['scale_info']))
    else:
        base['background_paths'] = []
        if (dark := pl_background.pl_counts(dataset, p).dark) is not None:
            base['diagnostics'] = dict(background=dark.about())
    digests = dict(source=sha256_file(dataset['source_path']), backgrounds=[sha256_file(v) for v in base['background_paths']])
    total = 2 * sum(len(values) for _, _, values in series)  # Each cut is drawn as a picture and for the movie.
    done, finished = 0, []

    class Cancel:
        stopped = False   # Also when the pictures beside a movie failed.
        def is_set(self): return self.stopped or bool(cancelled and cancelled())
    cancel = Cancel()

    def check(folder):
        if not cancel.is_set(): return
        parts = ['Export cancelled.', *(f'{name} is complete.' for name in finished)]
        if (series_settings(folder) or {}).get('status') == 'incomplete':
            parts.append(f'{folder.name} is incomplete. Export again to add the rest.')
        elif folder.is_dir(): parts.append(f'{folder.name} is unchanged.')
        elif not finished: parts.append('Nothing was saved.')
        raise SeriesCancelled(' '.join(parts))

    for axis, q, values in series:
        q['background_scale_windows'] = p['background_scale_windows']
        whole = w.slice_range(dataset, q)
        if q['x_auto'] and whole['x']: q.update(x_auto=False, xmin=whole['x'][0], xmax=whole['x'][1])
        # Every picture and frame has the range of all cuts along this axis, whatever the page shows.
        q['y_auto'] = not whole['y']
        if whole['y']: q.update(ymin=whole['y'][0], ymax=whole['y'][1])
        ranges = {name: dict(auto=False, min=q[name + 'min'], max=q[name + 'max']) for name in 'xy' if not q[name + '_auto']}
        q.update({name + '_limits': (ranges[name]['min'], ranges[name]['max']) if name in ranges else None for name in 'xy' if name + '_limits' in q})
        colors = dict(min=q['vmin'], max=q['vmax']) if manual else {}
        mode = 'manual' if manual else 'global' if same_scale else 'frame'
        log = w.log_colors(dict(mode=dataset['mode'], kind='slice'), q)
        if not log: q.pop('color_log', None)  # What has no effect is not stated.
        movie_options = {key: value for key, value in q['movie_options'].items() if key not in ('color_mode', 'cmap', 'x_reverse', 'y_reverse')}
        options = MovieOptions(**movie_options, color_mode=mode, cmap=q['cmap'], x_reverse=q['x_reverse'], y_reverse=q['y_reverse'],
                               color_log=log)
        options.validate()
        gates = w.uses_ratio(dataset, q)
        recipe = dict(version=VERSION, digests=digests, axes=[dataset['x_name'], dataset['y_name']], cut_type=q['cut_type'],
                      ratio=[q['ratio'], q['convention'], q['tg_is_y']] if gates else None, same_scale=same_scale, ranges=ranges, colors=colors,
                      movie=movie_options, **{key: q[key] for key in _RECIPE}, **(dict(color_log=True) if log else {}),
                      **(dict(background=base['diagnostics']['background']) if dataset['mode'] == 'PL' and base['diagnostics'] else {}))
        parent = Path(directory)
        folder = _folder(parent, folder_name(dataset, axis, q, same_scale), recipe)
        make = lambda value, q=q: w.finished_cut(dataset, dict(q, cut_value=value), reference)
        tell = lambda text: progress and progress(done, total, f"{axis['name']}: {text}")
        try:
            view = resolve_sequence_view(make, values, ranges, mode, colors, cancel=cancel, progress=lambda current, count, _:
                                         tell(f'finding the shared scale, {current} of {count} slices'))
        except MovieCancelled:
            check(folder)
        shown = set(view['values'])
        decimals, kind = w.cut_decimals(values), w.cut_kind(dataset, q)
        description = w.cut_description(dataset, q, base['background_paths'])
        conditions = w.measured_under(dataset)
        settings = dict(format=FORMAT, version=VERSION, status='incomplete', created_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                        kind='slice', **base, sample=conditions.get('sample', ''), point=conditions.get('point', ''), source_sha256=digests['source'],
                        fixed=recorded_axis(description['fixed']), varying=recorded_axis(description['varying']), definition=description['definition'],
                        lever_arm_ratio=description['ratio'], lever_arm_convention=q['convention'] if gates else None,
                        same_scale=same_scale, view={key: view[key] for key in ('xlim', 'ylim', 'clim', 'color_mode')},
                        index=INDEX, movie=None, count=len(values), parameters={k: v for k, v in q.items() if k not in _UNSTATED}, recipe=recipe)
        before = series_settings(folder) or {}
        settings['created_utc'] = before.get('created_utc', settings['created_utc'])
        whole = before.get('status') == 'complete' and _has_all_files(folder, before)
        check(folder)
        folder.mkdir(parents=True, exist_ok=True)  # Not before its scale is known, so that a cancel leaves no empty folder.
        if dataset['mode'] == 'PL' and base['diagnostics']:  # Beside the folders, as one background serves the whole scan.
            settings['diagnostics'] = dict(background=pl_background.save_table(dark, parent))
        if not whole: _write_json(folder / SETTINGS, settings)
        rows, former = [], _index_rows(folder) if before else {}

        def write_index(known):
            table = io.StringIO()
            writer = csv.DictWriter(table, ('fixed_axis', 'fixed_value', 'unit', 'points', 'csv', 'png', 'csv_sha256', 'title'), lineterminator='\n')
            writer.writeheader(); writer.writerows(known[key] for value in values if (key := repr(float(value))) in known)
            content = table.getvalue().encode('utf-8')
            if not (folder / INDEX).is_file() or (folder / INDEX).read_bytes() != content: _write(folder / INDEX, content)

        def save(value):
            """The table and the picture of one cut, and its line in the table of contents. None after a cancel."""
            if stop.is_set(): return None
            stem = w.cut_name(axis, value, decimals, kind)
            table, png = folder / (stem + '.csv'), folder / (stem + '.png')
            cut = make(value)
            result = w.slice_result(dataset, dict(q, cut_value=value), base, cut)
            if not table.is_file(): _write(table, w.slice_table(cut, description).encode('utf-8'))
            if not png.is_file():
                clim = frame_limits(cut, view) if value in shown else view['clim']
                with undisturbed_render(): picture = pictures.png(result, q, clim, view['xlim'], view['ylim'])
                _write(png, picture)
            return dict(fixed_axis=report_axis(axis['name']), fixed_value=repr(float(value)), unit=axis['unit'], points=len(cut['axis_values']),
                        csv=table.name, png=png.name, csv_sha256=sha256_file(table), title=result['title'])

        movie = folder / f"fixed_{file_token(axis['name'])}_{kind}.mp4"
        frames = [0, 1]   # Of the movie, which is made at the same time.

        def encoded(current, count, _): frames[:] = (current, count) if count else (1, 1)

        def film():
            if movie.is_file(): return
            export_movie(make, view['values'], movie, options=options, cancel=stop, view=view, progress=encoded)
        started, finished_slices, pictures = done, 0, SlicePictures()
        stop = Cancel()

        def tell_both(text=None):
            nonlocal done
            done = started + finished_slices + len(values) * frames[0] / frames[1]
            tell(text or f'{finished_slices} of {len(values)} slices')
        with ThreadPoolExecutor(WORKERS + 1, thread_name_prefix='dptk-slices') as threads:
            video = threads.submit(film)
            waiting, left = deque(), iter(values)
            try:
                try:
                    while True:
                        while len(waiting) < 2 * WORKERS and (value := next(left, None)) is not None: waiting.append(threads.submit(save, value))
                        if not waiting: break
                        check(folder)
                        if wait([waiting[0]], timeout=.1).done:
                            if (row := waiting.popleft().result()) is None: check(folder)
                            rows.append(row)
                            finished_slices += 1
                        tell_both()
                finally:
                    if len(rows) < len(values):   # Cancelled or failed. What is being written is still finished.
                        stop.stopped = True
                        for task in waiting: task.cancel()
                        for task in waiting:
                            if not task.cancelled() and task.exception() is None and task.result() is not None: rows.append(task.result())
                            else: break
                    # A cancel forgets no slice of an earlier export. A report knows the table of a series that was complete.
                    write_index({**former, **{row['fixed_value']: row for row in rows}})
                while not video.done():
                    tell_both(f'video frame {frames[0]} of {frames[1]}' if frames[0] else 'video')
                    wait([video], timeout=.1)
                video.result()
                settings['movie'] = movie.name
            except MovieCancelled:
                check(folder)
            except Exception as exc:
                if not video.done() or video.exception() is not exc: raise
                notices.append(f"The {axis['name']} movie could not be made: {str(exc) or type(exc).__name__}")
            finally:
                stop.stopped = True
                pictures.close() if len(rows) == len(values) else None
        done = started + 2 * len(values)
        settings['movie_sha256'] = sha256_file(movie) if settings['movie'] else None
        settings['cover'] = rows[len(rows) // 2]['png']  # The picture that stands for the series in a report.
        settings['status'] = 'complete'
        if before != json.loads(json.dumps(settings, default=w._json_default)): _write_json(folder / SETTINGS, settings)
        finished.append(folder.name)
        paths += [folder / INDEX, folder / SETTINGS, *([movie] if settings['movie'] else []), folder / settings['cover']]
    return [str(path) for path in paths], notices


def slice_records(folder):
    """The pictures of a series, by name, with their tables."""
    if series_settings(Path(folder)) is None: return {}
    try:
        with (Path(folder) / INDEX).open(encoding='utf-8', newline='') as stream:
            return {row['png']: row['csv'] for row in csv.DictReader(stream)}
    except (OSError, ValueError, KeyError):
        return {}


def slice_record(png):
    """The recipe of one picture of a series, as a single save would have written it beside the picture, or None."""
    png = Path(png)
    settings = series_settings(png.parent)
    if settings is None: return None
    try:
        with (png.parent / INDEX).open(encoding='utf-8', newline='') as stream:
            row = next((row for row in csv.DictReader(stream) if row['png'] == png.name), None)
        if row is None: return None
        view = settings['view']
        shown = dict(cut_value=float(row['fixed_value']))
        for name, low, high, auto in (('xlim', 'xmin', 'xmax', 'x_auto'), ('ylim', 'ymin', 'ymax', 'y_auto'), ('clim', 'vmin', 'vmax', 'color_auto')):
            if view[name] is not None: shown.update({low: view[name][0], high: view[name][1], auto: False})
        return dict({key: settings.get(key) for key in ('source_path', 'mode', 'kind', 'background_paths', 'background_role',
                                                        'background_sources', 'diagnostics')},
                    title=row['title'], units={}, parameters=dict(settings['parameters'], **shown))
    except (OSError, ValueError, KeyError, TypeError):
        return None
