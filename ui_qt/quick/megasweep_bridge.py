"""Qt Quick Megasweep session and asynchronous analysis bridge."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Event
from time import perf_counter
from PySide6.QtCore import QObject, Property, QStandardPaths, QTimer, QUrl, Signal, Slot
from core.megasweep import display_axis_name
from core.megasweep.axis_names import axis_decimals, axis_text, classify_axis_role
from ui_qt.quick.megasweep_state import (COLOR_KEYS, DISPLAY_KEYS as _DISPLAY_KEYS, PAGE_KEYS, TYPED, WHOLE, change_view, display_places, forget_automatic_heights, forget_default_heights, has_whole_heights, new_state, restore_display,
                                         restore_export_resolution, store_display)
from ui_qt.quick.megasweep_peaks import RANGE_VIEWS, MegasweepPeaksMixin, pl_point, place_decimals, rc_point, scan_points, take_frame, use_known_range
from ui_qt.quick.megasweep_plot import NO_VALUE, MegasweepPlotMixin, auto_map_limits, maps_of, shown_limits, undrawn_limits

_BACKGROUND_ROLES = ('custom', 'p', 'n', 'bn')
_BACKGROUND_OPTIONS = (('custom', 'Custom'), ('p', 'P'), ('n', 'N'), ('bn', 'BN'))
_MAP_COLORMAPS = {'PL': ('turbo', 'RdBu_r', 'RdBu'), 'Reflection': ('RdBu_r', 'RdBu'), 'Transport': ('RdBu_r', 'RdBu')}
_SECOND_KEYS = tuple('second_' + key for key in COLOR_KEYS)


def _scan_snapshot(cached, path, mode, values):
    if cached is not None:
        return cached
    from core.megasweep.workflow import load_dataset
    return load_dataset(path, mode, values.get('x_column') or None,
                        values.get('y_column') or None, retain_tables=False)


def _resolve_reflection_energies(data, values):
    if not (values['auto_energy_window'] or values['auto_energy_target']):
        return
    import numpy as np
    from core.megasweep.workflow import measured_channels
    measured = data['energy'][measured_channels(data)]
    if not measured.size:
        raise ValueError('No finite energies in the reflection scan.')
    lo, hi = float(measured.min()), float(measured.max())
    if values['auto_energy_window']:
        values.update(energy_min=lo, energy_max=hi)
    if values['auto_energy_target']:
        values['energy_target'] = float(measured[np.argmin(np.abs(measured - (lo + hi) / 2))])


_CUT_KEYS = ('cut_type', 'cut_value')
# Any of these can change which fixed values are measured.
_CUT_SETTINGS = ('view', 'transformed', 'ratio', 'convention', 'tg_is_y', 'epsilon', 'min_points', 'exact_coordinates')


def _find_ratio(data, path):
    """Look for the recorded ratio. While there is none, a scan can still get its record."""
    if data.get('top_gate_axis') is None or data.get('recorded_ratio') is not None:
        return
    if perf_counter() - data.get('_ratio_checked', float('-inf')) < 30:
        return
    from core.megasweep.acquisition import find_ratio
    data['recorded_ratio'], data['ratio_source'] = find_ratio(path)
    data['_ratio_checked'] = perf_counter()


def _resolve_ratio(data, path, values):
    _find_ratio(data, path)
    ratio = data.get('recorded_ratio')
    if ratio is not None:
        # The acquisition defines D = TG + r BG. The other definition scales TG by the inverse.
        values['ratio'] = ratio if values['convention'] == 'TG+rBG' else 1 / ratio


def _ratio_unknown(data, values, automatic, earlier):
    return automatic and not earlier and values['ratio'] == 1 and data.get('recorded_ratio') is None


def _settle_peak_groups(data, values, unknown, reopened):
    """Peaks are followed along the E-field only with a known ratio. A reopened figure keeps how it was made."""
    if not reopened: values['peak_groups'] = 'adjacent' if unknown else 'doping'


def _settle_cut(data, values, kept=False):
    """Move the fixed value of a cut to the nearest one that is measured. ``kept`` leaves a saved cut that has points."""
    from core.megasweep.workflow import match_cut_axis, slice_choices, slice_point_counts
    axis = values['cut_type']
    match_cut_axis(data, values)
    kept = kept and axis == values['cut_type']
    choices = slice_choices(data, values)
    if not choices:
        return
    if kept and data['mode'] != 'Transport' and slice_point_counts(data, values, [values['cut_value']])[0]:
        return
    values['cut_value'] = min(choices, key=lambda value: abs(value - values['cut_value']))


# What changes the map beside a cut. Its own settings do not.
_MAP_SETTINGS = ('x_column', 'y_column', 'channel', 'direction', 'pass_index', 'transformed', 'energy_min', 'energy_max',
                 'energy_target', 'baseline', 'auto_baseline', 'pl_background', 'sg_window', 'sg_poly', 'rc_feature', 'p2p_mode', 'track_energy', 'peak_groups', 'peak_method', 'background_role',
                 'background_average', 'background_scale', 'auto_background_scale', 'background_scale_frame',
                 'background_scale_x', 'background_scale_y', 'auto_scale_windows', 'background_scale_windows')


def _map_of_cut(data, values, backgrounds, view, cancelled):
    """The map on which the fixed value is chosen. Kept with the dataset, as each step asks again."""
    import numpy as np
    from core.megasweep.workflow import analyze
    used = [values.get(key) for key in _MAP_SETTINGS]
    if values['transformed']:
        used += [values[key] for key in ('ratio', 'convention', 'tg_is_y')]
    key = repr((view, used, backgrounds))
    kept = data.setdefault('_maps_of_cut', {})
    if key in kept: return kept[key]
    result = None
    try:
        result = analyze(data, dict(values, view=view), backgrounds, cancelled)
        if view in ('intensity', 'pl_both') and not np.isfinite(np.asarray(result['z'], float)).any():
            energy = data['energy'][np.isfinite(data['energy'])]
            result = analyze(data, dict(values, view=view, energy_min=float(energy.min()), energy_max=float(energy.max())),
                             backgrounds, cancelled)
        for item in maps_of(result): auto_map_limits(item)
    except InterruptedError:
        raise
    except Exception:
        # The cut itself needs no map.
        result = _map_of_cut(data, dict(values, transformed=False), backgrounds, view, cancelled) if values['transformed'] else None
    while len(kept) > 3: kept.pop(next(iter(kept)))  # Both coordinates of the last two.
    kept[key] = result
    return result


def _forget_transformed_limits(values):
    """Doping and E-field limits chosen for another lever-arm ratio would crop the map."""
    for key, display in values['_display_states'].items():
        if key.endswith('/transformed'):
            for name in _DISPLAY_KEYS:
                if name[0] in 'xy': display.pop(name, None)


def effective_values(chosen, background_groups):
    """What an analysis or an export gets from the choices of the page."""
    values = {key: deepcopy(value) for key, value in chosen.items() if key not in PAGE_KEYS}
    # The whole range of a map is found where it is drawn.
    if chosen['view'] != 'slice' and has_whole_heights(chosen): values['y_auto'] = True
    for place, display in values['_display_states'].items():
        if display.pop('y_typed', None) == WHOLE and not place.startswith('slice/'): display['y_auto'] = True
    if not values['pl_background']: del values['pl_background']  # Only PL has it, and only since it subtracts a dark spectrum.
    values['background_groups'] = deepcopy(background_groups)
    values.update(color_min=None if values['color_auto'] else values['vmin'], color_max=None if values['color_auto'] else values['vmax'], x_limits=None if values['x_auto'] else (values['xmin'], values['xmax']), y_limits=None if values['y_auto'] else (values['ymin'], values['ymax']))
    return values


class _Saved(list):
    """The saved paths, and why the save is incomplete."""
    error = notice = ''


def _export_maps(data, shown, other, second_colors, backgrounds, directory, cancelled):
    """Save every shown quantity, and with ``other`` parameters also in the other coordinates. Keep what was saved."""
    from core.megasweep.workflow import BatchCancelled, analyze, export_result
    result, values = shown
    sets, saved = [(result, values)], _Saved()
    if other is not None:
        try:
            second = analyze(data, other, backgrounds, cancelled)
            sets.append((second, undrawn_limits(other, second)))
        except InterruptedError:
            raise
        except Exception as exc:
            saved.error = str(exc) or type(exc).__name__
    for item, used in sorted(sets, key=lambda pair: pair[1]['transformed']):
        for part, colors in zip(maps_of(item), ({}, second_colors)):
            if cancelled():
                raise BatchCancelled(saved)
            used = dict(used, **colors, view=part['parameters']['view'])
            unused = ('_display_states', 'last_map_view', 'cut_type', 'cut_axis', 'cut_coordinates',
                      *(() if used['transformed'] else ('ratio', 'convention')))
            if used['transformed']:
                part = dict(part, export_label=part.get('export_label', part['title']) + '_D-E')
            try:
                saved += export_result(part, directory, parameters=used, unused=unused)
            except Exception as exc:
                saved.error = str(exc) or type(exc).__name__
    if not saved:
        raise RuntimeError(saved.error)
    return saved


class MegasweepBridge(MegasweepPlotMixin, MegasweepPeaksMixin, QObject):
    snapshotChanged = Signal()
    plotBackendChanged = Signal()
    plotLimitsChanged = Signal()
    colorCornerChanged = Signal()
    statusMessage = Signal(str)
    logMessage = Signal(str)
    sourceDialogRequested = Signal(str, bool)
    operationCompleted = Signal(str, float)
    exportCompleted = Signal(str, object)
    savedFigureCloseRequested = Signal()
    ratioNeeded = Signal()
    _completed = Signal(int, str, object, str, float)
    _exportProgress = Signal(object, float, str)
    _peaksFound = Signal(object, object)

    def __init__(self, *, settings, parent=None, session_directory=None):
        super().__init__(parent)
        self.settings = settings
        from ui_qt.quick.settings_storage import settings_storage_dir
        self._session_directory = Path(session_directory) if session_directory else settings_storage_dir(settings) / 'megasweep-sessions'
        self._legacy_directory = None if session_directory else Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)) / 'MegasweepAnalysis' / 'sessions'
        self._dataset_cache = {}
        self._known_paths = {}
        self._told, self._telling = None, False
        self._states = {mode: new_state(mode) for mode in ('PL', 'Reflection', 'Transport')}
        self._restore_locations()
        self._mode = 'PL'
        self._folder = self._states['PL']['picker_folder']
        self._status = 'Select a Megasweep CSV file.'
        self._error = ''
        self._busy = self._closed = False
        self._operation = ''
        self._result = None
        self._result_sequence = -1
        self._sequence = 0
        self._cancel = None
        self._result_paths = []
        self._saved_figure = None
        self._measurement_workspace = None
        self._reflection_preview = None
        self._reflection_visible = False
        self._reopen_reference = False
        self._export_fraction = -1.
        self._plot_tool = ''
        self._palette = {'inset':'#ffffff', 'text':'#172b4d'}
        self._canvas = self._navigation = None
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='dptk-megasweep')
        self._pending = set()
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.timeout.connect(self._load)
        self._completed.connect(self._finish)
        self._exportProgress.connect(self._show_export_progress)
        from ui_qt.quick.background_source_catalog import MegasweepBackgroundSourceCatalogBridge
        self._background = MegasweepBackgroundSourceCatalogBridge(settings=settings, parent=self, inline=True)
        self._background.selectionEdited.connect(self._background_edited)
        self._background.dialogRequested.connect(self.sourceDialogRequested)
        self._background_mode = None
        self._background_error = ''
        self._reference_check = None
        self._init_peaks()
        self._show_spectrum = settings.value('quick/megasweep/point_spectrum', True, type=bool)
        self._former_point = {}
        self._ratio_wanted = False  # Doping and E-field were asked for before the ratio was known.
        self._same_scale = settings.value('quick/megasweep/same_color_scale', True, type=bool)

    def _existing_path(self, value, *, directory):
        """The snapshot asks several times for each action, and on a network drive every answer takes time."""
        if not value: return ''
        key, now = (str(value), directory), perf_counter()
        known = self._known_paths.get(key)
        if known and now - known[1] < 1: return known[0]
        try:
            path = Path(str(value)).expanduser().resolve()
            found = str(path) if (path.is_dir() if directory else path.is_file()) else ''
        except (OSError, ValueError, TypeError): found = ''
        if found: self._known_paths[key] = found, now
        else: self._known_paths.pop(key, None)
        return found

    def _restore_locations(self):
        for mode, state in self._states.items():
            prefix = 'quick/megasweep/locations/' + mode + '/'
            for key in ('picker_folder', 'experiment_root', 'background_folder'):
                state[key] = self._existing_path(self.settings.value(prefix + key, ''), directory=True)
            for role in _BACKGROUND_ROLES:
                state['background_folders'][role] = self._existing_path(self.settings.value(prefix + 'background_folders/' + role, ''), directory=True)
            if not state['background_folders']['custom']:
                state['background_folders']['custom'] = state['background_folder']
            state['recent_source'] = self._existing_path(self.settings.value(prefix + 'recent_source', ''), directory=False)
            if not state['picker_folder']:
                state['picker_folder'] = (state['experiment_root'] or
                    (str(Path(state['recent_source']).parent) if state['recent_source'] else ''))

    def _save_locations(self):
        if self._saved_figure is not None: return
        prefix = 'quick/megasweep/locations/' + self._mode + '/'
        for key in ('picker_folder', 'experiment_root', 'recent_source', 'background_folder'):
            self.settings.setValue(prefix + key, self._state[key])
        for role in _BACKGROUND_ROLES:
            self.settings.setValue(prefix + 'background_folders/' + role, self._state['background_folders'][role])

    def _picker_folder(self):
        state = self._state
        return (self._existing_path(state['picker_folder'], directory=True)
                or self._existing_path(state['experiment_root'], directory=True)
                or (str(Path(recent).parent) if (recent := self._existing_path(state['recent_source'], directory=False)) else ''))

    def _background_mismatch(self):
        state = self._state
        if self._mode == 'PL':
            return (self._cached_dataset(state['source'], 'PL') or {}).get('_reflection_hint', '')
        if self._mode != 'Reflection' or not state['source'] or not state['backgrounds']: return ''
        if self._reference_check is None:
            from ui_qt.quick.reference_check import ReferenceCheck
            self._reference_check = ReferenceCheck(self, complete=False)
            self._reference_check.changed.connect(self.snapshotChanged)
        return self._reference_check.note(self._folder, (((state['source'],), tuple(state['backgrounds'])),))

    def _background_folder(self):
        state = self._state
        return (self._existing_path(state['background_folders'][state['values']['background_role']], directory=True)
                or self._existing_path(state['experiment_root'], directory=True)
                or self._picker_folder())

    @property
    def _state(self): return self._states[self._mode]
    def _current(self): return self._result is not None and self._result_sequence == self._sequence
    @Property(QObject, notify=plotBackendChanged)
    def plotBackend(self): return self._canvas.backend if self._canvas else None
    @Property('QVariantMap', notify=colorCornerChanged)
    def colorCorner(self): return self._corner
    @Property(QObject, constant=True)
    def backgroundSelectionBridge(self): return self._background
    def _tell(self):
        """All parts of the page ask for the snapshot when it changes. Within one change it is put together once."""
        self._told, self._telling = None, True
        try: self.snapshotChanged.emit()
        finally: self._told, self._telling = None, False

    @Property('QVariantMap', notify=snapshotChanged)
    def snapshot(self):
        if self._told is not None: return self._told
        made = self._snapshot()
        if self._telling: self._told = made
        return made

    def _snapshot(self):
        state = self._state; result = self._result if self._current() else None
        former = self._keeps_former()
        summary = ''
        if result or former:
            result = self._result
            summary = str(result.get('title', '')) + ' · ' + Path(state['source']).name
            dataset = next((data for key, data in self._dataset_cache.items() if key[0] == state['source'] and key[1] == self._mode), None)
            if dataset and dataset.get('x_name') and dataset.get('y_name'):
                summary += ' · X: ' + str(dataset['x_name']) + ' · Y: ' + str(dataset['y_name'])
                validation = dataset.get('axis_validation', {})
                if validation.get('message'): summary += ' · ' + str(validation['message'])
            if result.get('kind') == 'slice':
                summary += f" · {len(result['data']['axis_values'])} measured points in cut"
            diagnostics = result.get('diagnostics', {})
            for key, label in (('grid_kind','Grid'), ('missing_count','Missing cells'), ('background_scale_factor','Background scale'), ('background_scale_frame','Reference frame')):
                if key in diagnostics and isinstance(diagnostics[key], (str, int, float)):
                    summary += ' · ' + label + ': ' + str(diagnostics[key])
        result = self._result if self._current() else None
        # The point stays with the former cut, so that its fields keep their place on the page.
        beside = self._point_beside() is not None
        point = self._reference_point() if beside or self._reflection_visible or not former or self._point is None else self._former_point
        if beside: self._former_point = point
        groups, reference_groups = self._groups()
        picker_folder = self._picker_folder()
        return dict(workflow='megasweep', title='Megasweep', mode=self._mode, values=deepcopy(state['values']),
            parameterGroups=groups, referenceParameterGroups=reference_groups, status=self._status, error=self._error, busy=self._busy,
            savedFigureActive=self._saved_figure is not None,
            progress=-1 if self._busy else 0, canExport=bool(result) and not self._busy and not self._error and not self._reflection_visible, reflectionPreviewVisible=self._reflection_visible,
            sourcePath=picker_folder, sourceFile=state['source'], selectedSources=[state['source']] if state['source'] else [],
            pickerFolder=picker_folder,
            experimentRoot=self._existing_path(state['experiment_root'], directory=True),
            pickerSelected=[selected] if (selected := self._existing_path(state['source'] or state['recent_source'], directory=False)) else [],
            backgroundFolder=self._background_folder(),
            referenceFrame=(self._reflection_preview or {}).get('frame', 0),
            referencePoint=point, pointBeside=beside or bool(former and self._point is not None and self._former_point), spectrumShown=self._show_spectrum, canExportSlices=self._can_export_slices(), peakMarks=self._show_marks, sliceExport=self._slice_export(), coordinateButtons=self._can_transform(), ratioMissing=self._ratio_is_missing(),
            backgroundFiles=list(state['backgrounds']), backgroundSelectionError=self._background_error, backgroundMismatch=self._background_mismatch(),
            backgroundRole=state['values']['background_role'],
            backgroundGroups=deepcopy(state['background_groups']),
            backgroundRoleOptions=[dict(value=role, label=label) for role, label in _BACKGROUND_OPTIONS], summary=summary, plotTool=self._plot_tool,
            exportProgress=self._export_fraction if self._busy and self._operation == 'export' else -1.,
            resultPaths=list(self._result_paths), inspectionVisible=bool(result) or former, canStepSlice=self._can_step(), workspaceMessage=self._error or self._status)

    def _can_export_slices(self):
        """Every page of a scan can export its slices, also the spectra before the first map."""
        if self._mode == 'Transport' or self._busy or self._error: return False
        data = self._cached_dataset(self._state['source'], self._mode)
        if data is None or not (self._current() or self._reflection_visible): return False
        return not self._current() or self._result.get('_plan') is not None

    def _can_step(self):
        return (self._state['values']['view'] == 'slice' and not (self._busy and self._operation == 'export')
                and self._cached_dataset(self._state['source'], self._mode) is not None)

    def _keeps_former(self):
        """The former map or cut and all that describes it stay on the page until the next one is drawn."""
        drawn, axes = self._drawn
        return bool(drawn is not None and drawn is self._result and drawn.get('source_path') == self._state['source']
                    and drawn['mode'] == self._mode and not self._error and not self._reflection_visible
                    and self._canvas.figure.axes and self._canvas.figure.axes[0] is axes)

    def _steps_slice(self):
        """The former cut stays on the page until the next one is drawn."""
        return bool(self._result and self._result.get('kind') == 'slice' and self._result.get('source_path') == self._state['source']
                    and self._result['mode'] == self._mode and not self._error and self._can_step())

    def _can_transform(self):
        """Only the two gates can be shown as doping and E-field. Earlier choices for unknown names can be undone."""
        data = self._cached_dataset(self._state['source'], self._mode)
        if data is None or self._mode == 'Transport': return False
        from core.megasweep.workflow import is_gate_scan
        return is_gate_scan(data) or self._state['values']['transformed'] and data.get('top_gate_axis') is not None

    def _ratio_is_missing(self):
        return self._can_transform() and self._ratio_is_unknown(self._cached_dataset(self._state['source'], self._mode))

    def _slice_export(self):
        plan = self._result.get('_plan') if self._result and self._mode != 'Transport' else None
        text = ''
        if plan:
            size = plan['bytes'] / 1e6
            text = (' + '.join(f'{count} {name}' for name, count in plan['counts'])
                    + (f' · about {size / 1000:.1f} GB' if size >= 1000 else f' · about {max(1, round(size))} MB'))
        manual = not self._state['values']['color_auto']
        return dict(sameScale=self._same_scale or manual, canChoose=not manual, plan=text)

    @Slot(bool)
    def setSameScale(self, same):
        self._same_scale = bool(same)
        self.settings.setValue('quick/megasweep/same_color_scale', self._same_scale)
        self._tell()

    @Slot(bool)
    def setCoordinates(self, transformed):
        """Show map, cut and export in doping and E-field, or in the gates."""
        data = self._cached_dataset(self._state['source'], self._mode)
        if transformed and data is not None and self._ratio_is_unknown(data):
            self._ratio_wanted = True
            self._message('Enter the lever-arm ratio (r) to show doping and E-field.')
            self.ratioNeeded.emit()
            return
        self._ratio_wanted = False
        self.setParameter('transformed', transformed)

    def _message(self, text, *, error=False):
        self._status = str(text); self._error = self._status if error else ''
        self.statusMessage.emit(self._status); self.logMessage.emit(self._status); self._tell()

    def _save(self):
        if self._saved_figure is not None: return
        state = self._state
        if not state['source']: return
        from core.megasweep_store import save_session
        # What a reopened figure needs is no choice for the next visit to its scan.
        skipped = PAGE_KEYS if state.get('reopened') else ()
        values = {key: value for key, value in state['values'].items() if key not in skipped}
        if state.get('earlier_ratio') and not state.get('reopened'):
            values['auto_ratio'] = False
        try: save_session(self._session_directory, state['source'], self._mode, values, state['backgrounds'], state.get('source_root', ''), state.get('output_directory', ''), background_groups=state['background_groups'])
        except (OSError, ValueError, TypeError) as exc: self.logMessage.emit('Could not save Megasweep session: ' + str(exc))

    def _restore(self):
        state = self._state
        from core.megasweep_store import load_session
        try:
            data = load_session(self._session_directory, state['source'], self._mode)
            if not data and self._legacy_directory:
                data = load_session(self._legacy_directory, state['source'], self._mode)
            for notice in data.get('migration_notices', []): self.logMessage.emit('Megasweep session migration: ' + str(notice))
            saved = data.get('values', {})
            state['new_scan'] = self._mode == 'PL' and not saved
            if self._mode == 'Reflection' and 'auto_energy_window' not in saved:
                # Older sessions stored the fixed defaults even before a first analysis.
                state['values']['auto_energy_window'] = all(
                    saved.get(key, state['values'][key]) == state['values'][key]
                    for key in ('energy_min', 'energy_max')
                )
            if self._mode == 'Reflection' and 'auto_energy_target' not in saved:
                default_target = state['values']['energy_target']
                state['values']['auto_energy_target'] = saved.get('energy_target', default_target) == default_target
            if self._mode == 'Reflection' and 'auto_scale_windows' not in saved and 'background_scale_windows' in saved:
                from core.megasweep import has_legacy_scale_windows
                state['values']['auto_scale_windows'] = has_legacy_scale_windows(saved['background_scale_windows'])
            if saved: state['values']['pl_background'] = ''  # An earlier result keeps its numbers until Update.
            state['kept_cut'] = saved.get('view') == 'slice' and 'cut_value' in saved
            if saved and not saved.get('ratio_typed') and not saved.get('auto_ratio'):
                # Earlier sessions stored the default ratio 1 without anyone choosing it, and kept it from then on.
                # The record takes precedence. Without one, a map or cut made with 1 still opens.
                chosen = saved.get('ratio', 1.0) != 1.0
                state['values']['auto_ratio'] = not chosen
                state['earlier_ratio'] = not chosen and bool(
                    saved.get('transformed') or saved.get('view') == 'slice' and (
                        saved.get('cut_coordinates') == 'transformed' or saved.get('cut_type') in ('doping', 'efield')))
                saved = {key: value for key, value in saved.items() if key != 'auto_ratio'}
            for key, value in saved.items():
                if key in state['values']: state['values'][key] = value
            from core.megasweep.workflow import name_fixed_axis
            name_fixed_axis(state['values'], self._mode)
            restore_export_resolution(state['values'])
            if saved and 'y_typed' not in saved and self._mode != 'Transport': forget_automatic_heights(state['values'])
            if saved and self._mode == 'PL': forget_default_heights(state['values'])
            for display in (state['values'], *state['values']['_display_states'].values()):
                for key in ('cmap', 'second_cmap'):
                    # Earlier sessions of PL hold the colors of reflection, which nobody chose.
                    if key in display and (display[key] not in _MAP_COLORMAPS[self._mode]
                                           or self._mode == 'PL' and 'color_log' not in saved and display[key] == 'RdBu_r'):
                        display[key] = _MAP_COLORMAPS[self._mode][0]
            state['opens_cut'] = self._mode == 'PL' and 'last_map_view' not in saved
            if state['opens_cut'] and saved:
                if saved.get('view', 'slice') != 'slice': state['values']['last_map_view'] = saved['view']
                change_view(state['values'], 'slice', new_state('PL')['values'])
            state['background_groups'] = {role: list(data.get('background_groups', {}).get(role, [])) for role in _BACKGROUND_ROLES}
            state['backgrounds'] = list(state['background_groups'][state['values']['background_role']])
            if data.get('source_root'):
                saved_root = Path(data['source_root']).expanduser().resolve()
                if Path(state['source']).resolve().is_relative_to(saved_root): state['source_root'] = str(saved_root)
            state['output_directory'] = str(data.get('output_directory', ''))
        except (OSError, ValueError, TypeError) as exc: self.logMessage.emit('Could not restore Megasweep session: ' + str(exc))

    def _invalidate(self):
        self._timer.stop(); self._sequence += 1
        self._reopen_reference = False
        self._reflection_visible = False; self._reflection_preview = None
        if self._cancel: self._cancel.set()
        self._busy = False; self._operation = ''; self._result_paths = []

    def _cached_dataset(self, path, mode):
        if mode != 'Transport':
            values = self._states[mode]['values']
            return self._dataset_cache.get((path, mode, values['x_column'], values['y_column']))
        return next((data for key, data in self._dataset_cache.items() if key[0] == path and key[1] == mode), None)

    def _effective_values(self, chosen=None):
        return effective_values(chosen or self._state['values'], self._state['background_groups'])

    def _export_values(self):
        values = self._effective_values()
        if self._canvas and self._canvas.figure.axes:
            axes = self._canvas.figure.axes[0]
            values = shown_limits(values, axes)
            if self._result['kind'] == 'slice' and axes.get_autoscaley_on() and (whole := self._whole_heights()):
                values.update(ymin=whole[0], ymax=whole[1])  # Saved cuts have the same heights, whatever the page shows.
        return values

    def _can_save_both(self, data):
        from core.megasweep.workflow import is_gate_scan
        return ((self._mode == 'PL' or self._state['values']['view'] != 'slice') and self._saved_figure is None
                and data is not None and is_gate_scan(data))

    def _ratio_is_unknown(self, data):
        """Nobody typed a ratio and none was found. A saved one was found earlier."""
        values = self._state['values']
        return (values['auto_ratio'] and values['ratio'] == 1.0 and not self._state.get('earlier_ratio')
                and data.get('top_gate_axis') is not None and data.get('recorded_ratio') is None)

    def _other_coordinates(self, values):
        """The export parameters of the shown map after a change of its coordinates."""
        other = dict(values, transformed=not values['transformed'])
        defaults = dict(new_state(self._mode)['values'], y_auto=True)  # The whole map.
        saved = values['_display_states'].get(display_places(other)[0], {})
        for name in _DISPLAY_KEYS:
            if name[0] in 'xy' and name in other:  # Both maps show the same colors.
                other[name] = saved.get(name, defaults[name])
        for name in 'xy':
            other[name + '_limits'] = None if other[name + '_auto'] else (other[name + 'min'], other[name + 'max'])
        return other

    def _map_export_values(self, beside):
        """The export parameters of the map beside a cut: those that its own page would use."""
        values = deepcopy(self._state['values'])
        change_view(values, values['last_map_view'], new_state(self._mode)['values'])
        values = self._effective_values(values)
        values.update({key: beside['parameters'][key] for key in ('energy_min', 'energy_max', 'transformed')})
        return undrawn_limits(values, beside)

    def _slice_display(self):
        """The colors and ranges of the slice, also while another picture is shown."""
        values = self._state['values']
        shown = dict(deepcopy(values), view='slice')
        if values['view'] != 'slice': restore_display(shown, new_state(self._mode)['values'])
        else:
            axes = self._map_axes()
            if axes is not None and self._current() and self._result['kind'] == 'slice' and not self._reflection_visible:
                if shown['x_auto'] and not axes.get_autoscalex_on():  # Zoomed energies count as well. The heights are always those of all cuts.
                    low, high = sorted(map(float, axes.get_xlim()))
                    shown.update(x_auto=False, xmin=low, xmax=high)
        return shown

    def open_saved_figure(self, record):
        """Open the original scan with the exported recipe in an isolated workspace."""
        from core.pptx_figure_edit import experiment_root
        if self._busy and self._operation == 'export':
            raise ValueError('Wait for the Megasweep export to finish.')
        recipe = record.snapshot
        root = experiment_root(record.png_path)

        def source_file(value):
            path = Path(value)
            if not path.is_absolute():
                path = root / path
            else:
                # A copied experiment may still contain paths from its previous machine.
                for parent in path.parents:
                    if parent.name.casefold() == root.name.casefold():
                        local = root / path.relative_to(parent)
                        if local.is_file():
                            path = local
                        break
            if not path.is_file():
                raise FileNotFoundError(f'Original Megasweep CSV could not be found: {path}')
            return str(path.resolve())

        source = source_file(recipe['source_path'])
        backgrounds = [source_file(path) for path in recipe.get('background_paths', [])]
        mode, state = self._reopened_state(root, recipe, source, backgrounds)

        if self._saved_figure is None:
            self._save()
            axis = self._canvas.figure.axes[0] if self._canvas and self._canvas.figure.axes else None
            self._measurement_workspace = dict(
                states=self._states, mode=self._mode, folder=self._folder, cache=self._dataset_cache,
                result=self._result if self._current() else None, paths=self._result_paths,
                preview=self._reflection_preview if self._reflection_visible else None,
                limits=(axis.get_xlim(), axis.get_ylim()) if axis and not self._reflection_visible else None,
                status=self._status, error=self._error, pending=self._timer.isActive() or self._busy)
        self._invalidate()
        self.invalidateBackgroundSelection()
        self._saved_figure = record
        self._states = {key: new_state(key) for key in self._states}
        self._states[mode] = state
        self._mode, self._folder = mode, state['picker_folder']
        self._dataset_cache = {}
        self._result = None
        if self._canvas:
            self._clear_figure(); self._canvas.draw_idle()
        self._queue(immediate=True, force=True)

    def _reopened_state(self, root, recipe, source, backgrounds):
        mode = recipe['mode']
        if mode not in self._states:
            raise ValueError(f'Unknown Megasweep mode: {mode}')
        state = new_state(mode)
        values = state['values']
        params = recipe['parameters']
        values.update({key: deepcopy(params[key]) for key in values if key in params})
        if 'pl_background' not in params: values['pl_background'] = ''
        # A reopened figure keeps its ratio and is saved alone, so that it replaces itself.
        values.update(auto_ratio=False, save_both_maps=False)
        if values.get('last_map_view') == 'rc_both': values['last_map_view'] = 'rc_p2p'
        from core.megasweep.workflow import name_fixed_axis
        name_fixed_axis(values, mode)
        values['y_typed'] = values['cut_type'] if values['view'] == 'slice' else TYPED
        if mode == 'PL': forget_default_heights(values)  # Those of the other pictures. This one stays as it was saved.
        if values['view'] == 'slice' and mode != 'Transport':
            values['transformed'] = values['cut_type'] in ('doping', 'efield')  # The map follows the saved cut.
        restore_export_resolution(values)
        if mode == 'Reflection':
            # Early exports recorded the actual energies without their later Auto flags.
            for flag in ('auto_energy_window', 'auto_energy_target', 'auto_scale_windows'):
                if flag not in params: values[flag] = False
        role = values['background_role']
        if role not in _BACKGROUND_ROLES:
            raise ValueError(f'Unknown Megasweep background role: {role}')
        groups = params.get('background_groups') or {}
        state['background_groups'].update({key: list(groups.get(key, [])) for key in _BACKGROUND_ROLES})
        state['background_groups'][role] = backgrounds
        state.update(opens_cut=False, source=source, recent_source=source, source_root=str(root), reopened=True, kept_cut=True,
                     experiment_root=str(root), picker_folder=str(Path(source).parent), backgrounds=backgrounds)
        if backgrounds:
            state['background_folders'][role] = str(Path(backgrounds[0]).parent)
        return mode, state

    def open_report_figure(self, root, recipe):
        if self._closed or (self._busy and self._operation == 'export'):
            raise ValueError('Wait for the Megasweep export to finish.')
        if self._saved_figure is not None:
            raise ValueError('Close the PowerPoint figure editor before opening a report plot.')
        try:
            mode, state = self._reopened_state(root, recipe, recipe['source_path'], recipe['background_paths'])
        except (TypeError, KeyError, AttributeError) as error:
            raise ValueError('The original Megasweep settings are incomplete.') from error
        self.invalidateBackgroundSelection()
        self._states[mode] = state
        self._mode, self._folder = mode, state['picker_folder']
        self._dataset_cache = {key: value for key, value in self._dataset_cache.items() if key[1] != mode}
        self._result = None
        if self._canvas:
            self._clear_figure(); self._canvas.draw_idle()
        self._queue(immediate=True, force=True, save=False)

    def saved_figure_export_request(self):
        """Capture the displayed result on the UI thread for the slide export worker."""
        from core.megasweep.workflow import export_result
        if self._saved_figure is None or not self.snapshot['canExport']:
            raise ValueError('Wait for the edited map or cut to finish processing before saving.')
        from core.megasweep.slice_export import SETTINGS
        directory = self._saved_figure.png_path.parent
        # A picture of a series is saved beside the series, which stays as it is.
        if (directory / SETTINGS).is_file(): directory = directory.parent
        result, values = self._result, self._export_values()
        return lambda: export_result(result, directory, parameters=values, unused=('cut_axis', 'cut_coordinates', *(('transformed',) if result['kind'] == 'slice' else ())))

    def close_saved_figure(self):
        if self._saved_figure is None: return
        self._invalidate()
        self.invalidateBackgroundSelection()
        previous = self._measurement_workspace
        self._states, self._mode, self._folder = previous['states'], previous['mode'], previous['folder']
        self._measurement_workspace = self._saved_figure = None
        self._dataset_cache = previous['cache']
        self._result, self._result_paths = previous['result'], previous['paths']
        self._result_sequence = self._sequence if self._result is not None else -1
        self._status, self._error = previous['status'], previous['error']
        if previous['pending']:
            self._queue(immediate=True, force=True)
        elif previous['preview'] is not None:
            self._reflection_visible = True
            self._reflection_preview = previous['preview']
            self._render_reflection_preview()
        elif self._current():
            self._render()
            if previous['limits'] and self._canvas and self._canvas.figure.axes:
                xlim, ylim = previous['limits']
                self._canvas.figure.axes[0].set(xlim=xlim, ylim=ylim)
                self._canvas.draw_idle()
        elif self._canvas:
            self._clear_figure(); self._canvas.draw_idle()
        self._tell()

    def _queue(self, immediate=False, force=False, keep_reference=False, *, save=True):
        reopen = keep_reference and (self._reflection_visible or self._reopen_reference) and not self._behind
        kept = self._reflection_preview if self._behind and self._reflection_visible else None
        self._invalidate()
        if kept is not None:
            self._reflection_visible, self._reflection_preview = True, kept
        if save:
            self._save()
        self._reopen_reference = reopen
        if self._state['source']:
            self._status = 'Waiting to update Megasweep…'; self._error = ''
            if self._state['values'].get('auto_update', True) or force: self._timer.start(0 if immediate else 180)
            else: self._status = 'Parameters changed. Select Update to process.'
        self._tell()

    def _rebind_background(self):
        if self._background_mode == self._mode and self._background.snapshot['selectionOpen'] and self._background_folder():
            self._background.open_inline_selection(self._background_folder(), self._state['values']['background_role'], self._state['backgrounds'],
                                                   scans=[self._state['source']] if self._state['source'] else [])

    def _update_normalization(self):
        if self._reflection_visible or self._operation in ('reflection-preview', 'background-preview'):
            self._invalidate()
            self._save()
            self.invoke('reflection-preview')
        else:
            self._queue()

    @Slot()
    def restBackgroundList(self):
        """Nobody looks at the closed list. The next opening checks the folder again."""
        self._background._stop_watches()

    @Slot()
    def invalidateBackgroundSelection(self):
        self._background_error = ''
        self._background_mode = None
        self._background._stop_selection()
        self._background.snapshotChanged.emit()

    @Slot(str)
    def setExperimentFolder(self, value):
        if self._saved_figure is not None: return
        if not value or self._closed or (self._busy and self._operation == 'export'): return
        url = QUrl(str(value)); folder = Path(url.toLocalFile() if url.isLocalFile() else str(value)).expanduser().resolve()
        if not folder.is_dir(): self._message('Experiment folder does not exist.', error=True); return
        changed = str(folder) != self._folder or str(folder) != self._state['experiment_root']
        self._folder = self._state['picker_folder'] = self._state['experiment_root'] = str(folder)
        self._save_locations()
        if changed: self._rebind_background()
        self._tell()

    @Slot('QVariantList')
    def selectFiles(self, values):
        if self._saved_figure is not None:
            self.statusMessage.emit('Leave figure editing before opening another scan.')
            return
        if self._closed or not values or (self._busy and self._operation == 'export'): return
        raw = values[0]; url = raw if isinstance(raw, QUrl) else QUrl(str(raw)); raw = str(raw)
        path = Path(url.toLocalFile() if url.isLocalFile() else raw).expanduser()
        if not path.is_absolute() and self._folder: path = Path(self._folder) / path
        path = path.resolve()
        if not path.is_file(): self._message('Source file does not exist: ' + str(path), error=True); return
        experiment = self._existing_path(self._state['experiment_root'], directory=True)
        external = not experiment or not path.is_relative_to(Path(experiment))
        if external:
            self._state['experiment_root'] = str(path.parent)
        if str(path) != self._state['source']:
            self._background_error = ''
            self._stop_peaks(); self._peaks = None
            self._ratio_wanted = False
            self._save(); self._state['source'] = str(path)
            self._state['preview_frame'] = None
            root = Path(self._state['experiment_root']).resolve()
            self._state['source_root'] = str(root if path.is_relative_to(root) else path.parent)
            self._state['values'] = new_state(self._mode)['values']; self._state['backgrounds'] = []
            self._state['opens_cut'] = self._mode == 'PL'
            self._state.update(reopened=False, earlier_ratio=False, kept_cut=False, cut_point=None)
            self._state['background_groups'] = {role: [] for role in _BACKGROUND_ROLES}
            self._restore()
            self._rebind_background()
        if external: self._state['source_root'] = str(path.parent)
        self._folder = self._state['picker_folder'] = str(path.parent)
        self._state['recent_source'] = str(path)
        self._save_locations()
        self._queue(immediate=True)

    @Slot(str, 'QVariantList')
    def openFiles(self, purpose, values):
        if self._busy and self._operation == 'export': return
        if purpose.startswith('inline-catalog:'):
            try: token = int(purpose.split(':', 1)[1])
            except ValueError: return
            if self._background_mode == self._mode: self._background.accept_external(token, values)
        elif purpose in ('sources', 'select-files', 'source'): self.selectFiles(values)
        elif purpose == 'background': self._background_accepted('drr', values)

    @Slot(str, 'QVariant')
    def setParameter(self, key, value):
        if self._closed: return
        if key == 'ratio' and self._ratio_wanted:
            self._ratio_wanted = False
            self.setParameter(key, value)
            if self._state['values']['ratio_typed']: self.setParameter('transformed', True)
            return
        if self._busy and self._operation == 'export':
            self.statusMessage.emit('Wait for export to finish or cancel it first.'); return
        if key == 'mode':
            if self._saved_figure is not None: return
            mode = 'Reflection' if str(value) == 'DRR' else str(value)
            if mode not in self._states or mode == self._mode: return
            previous_root = self._existing_path(self._state['experiment_root'], directory=True)
            self._save(); self._invalidate(); self.invalidateBackgroundSelection(); self._mode = mode
            if not self._state['experiment_root']:
                self._state['experiment_root'] = previous_root
            if not self._state['picker_folder']:
                self._state['picker_folder'] = self._existing_path(self._folder, directory=True)
            self._folder = self._picker_folder()
            self._save_locations()
            if self._canvas:
                self._clear_figure(); self._canvas.draw_idle()
            self._queue(immediate=True); return
        values = self._state['values']
        if key == 'background_role':
            role = str(value).lower()
            if role not in _BACKGROUND_ROLES or role == values['background_role']: return
            self._background_error = ''
            values['background_role'] = role
            self._state['backgrounds'] = list(self._state['background_groups'][role])
            self._rebind_background()
            self._queue()
            return
        if key.startswith('scale_window_'):
            try:
                _, _, index, bound = key.split('_'); index, bound = int(index), int(bound)
                windows = [list(pair) for pair in values['background_scale_windows']]
                windows[index][bound] = float(value)
                values['background_scale_windows'] = windows
                values['auto_scale_windows'] = False
                self._update_normalization()
            except (ValueError, IndexError, TypeError): self._message('Invalid background scaling window.', error=True)
            return
        if key not in values or key in ('cut_coordinates', 'cut_axis'): return
        if key in ('cmap', 'second_cmap') and value not in _MAP_COLORMAPS[self._mode]: return
        old = values[key]
        try:
            if key in ('background_scale_frame','pass_index'): value = None if value in ('', None) else int(value)
            elif key == 'direction': value = None if value in ('', None) else str(value)
            elif isinstance(old, bool): value = bool(value)
            elif isinstance(old, int): value = int(value)
            elif isinstance(old, float): value = float(value)
            elif isinstance(old, str): value = str(value)
            if isinstance(value, float):
                from math import isfinite
                if not isfinite(value): raise ValueError('Value must be finite')
            if key in ('sg_window', 'derivative_window') and (value < 3 or value % 2 != 1): raise ValueError('Window must be odd and at least 3')
            if key in ('sg_poly', 'background_scale_frame') and value is not None and value < 0: raise ValueError('Value cannot be negative')
            if key == 'min_points' and value < 1: raise ValueError('Minimum points must be positive')
            if key == 'epsilon' and value < 0: raise ValueError('Tolerance cannot be negative')
            cached = self._cached_dataset(self._state['source'], self._mode)
            if key == 'cut_value' and cached:
                typed = dict(values, cut_value=value)
                _settle_cut(cached, typed)
                value = typed['cut_value']
            if key == 'ratio' and value == old and not values['ratio_typed']:
                values.update(auto_ratio=False, ratio_typed=True)
                self._state['earlier_ratio'] = False
                if self._current(): self._save(); self._tell()
                else: self._queue()
                return
            if key in ('energy_min', 'energy_max', 'auto_energy_window'): self._pending_mark = None
            if value == old and key not in ('x_reverse', 'y_reverse'): return
            if key in ('view', 'transformed'):
                store_display(values)
            if key == 'view' and old != 'slice':
                if self._mode != 'Transport': values['last_map_view'] = old
            if key == 'auto_scale_windows' and not value:
                from core.megasweep import has_legacy_scale_windows
                info = self._reference_scale_info()
                if info.get('windows') and has_legacy_scale_windows(values['background_scale_windows']):
                    values['background_scale_windows'] = list(info['windows'])
            values[key] = value
            if key in ('ymin', 'ymax'): values['y_typed'] = values['cut_type'] if values['view'] == 'slice' else TYPED
            if key == 'view': self._state['opens_cut'] = False  # Somebody chose.
            if key == 'derivative' and self._mode == 'PL' and values['cmap'] == ('turbo' if old == 'spectrum' else 'RdBu_r'):
                values['cmap'] = 'turbo' if value == 'spectrum' else 'RdBu_r'  # A derivative has two signs.
            if key == 'rc_feature' and old == 'track' and value in ('peak', 'dip') and values['track_energy'] is None and self._result:
                # The same peak from its other side, also if nobody has clicked it.
                values['track_energy'] = next((part['diagnostics']['tracked_peak_ev'] for part in maps_of(self._result) if 'tracked_side' in part['diagnostics']), None)
            if key == 'save_both_maps':
                self._save(); self._tell(); return
            if key == 'ratio':
                values.update(auto_ratio=False, ratio_typed=True)
                self._state['earlier_ratio'] = False
                values['peak_groups'] = 'doping'
            if key == 'p2p_mode' and value == 'peak':
                self._follow_position()  # Both maps show the same peak.
            if key == 'convention' and values['auto_ratio'] and values['ratio'] != 1:
                values['ratio'] = 1 / values['ratio']
            if key in ('ratio', 'convention'):
                _forget_transformed_limits(values)
            if self._mode == 'Reflection' and key in ('energy_min', 'energy_max'):
                values['auto_energy_window'] = False
                self._keep_range()
            if self._mode == 'PL' and key in ('energy_min', 'energy_max'):
                self._use_typed_range(cached)
            if self._mode == 'Reflection' and key == 'energy_target':
                values['auto_energy_target'] = False
            if key in ('view', 'transformed', 'cut_type'):
                self._state['earlier_ratio'] = False  # Only the saved picture itself was made with 1.
            if key == 'transformed' and cached and not self._ratio_is_unknown(cached):
                from core.megasweep.workflow import match_cut_axis
                match_cut_axis(cached, values, self._state.get('cut_point'))
            elif key in _CUT_KEYS: self._state['cut_point'] = None
            if key in _CUT_KEYS or key in _CUT_SETTINGS and values['view'] == 'slice' and key != 'view':
                self._state['kept_cut'] = False
            if key == 'cut_value': self._move_cut_line()
            clicked = self._clicked or key in ('cut_type', 'transformed') and values['view'] == 'slice'
            if key == 'cut_type':
                values['cut_value'] = 0.  # A value of the former axis says nothing about this one.
            if cached and values['view'] == 'slice' and (key == 'cut_type' or key in _CUT_SETTINGS):
                _settle_cut(cached, values, self._state.get('kept_cut'))
            if key in ('view', 'transformed'):
                colors = {name: values[name] for name in (*COLOR_KEYS, *_SECOND_KEYS)}
                restore_display(values, new_state(self._mode)['values'])
                if key == 'transformed':  # The same numbers, only in other places.
                    values.update(colors); store_display(values)
            if key in _DISPLAY_KEYS or key in _SECOND_KEYS:
                color_artist = None
                prefix = 'second_' if key in _SECOND_KEYS else ''
                if (key[len(prefix):] in ('color_auto', 'cmap') and self._current() and (self._point is None or key == 'color_auto') and not self._reflection_visible
                        and (axes := self._map_axes(prefix)) is not None and axes.collections):
                    color_artist = axes.collections[0]
                    if key == prefix + 'color_auto' and not value:
                        values[prefix + 'vmin'], values[prefix + 'vmax'] = map(float, color_artist.get_clim())
                store_display(values)
                self._save()
                if self._reflection_visible: self._render_reflection_preview()
                elif color_artist is not None:
                    if key == prefix + 'cmap':
                        from matplotlib import colormaps
                        color_artist.set_cmap(colormaps[value].with_extremes(bad=NO_VALUE))
                    else:
                        color_artist.set_clim(*self._map_color_limits(prefix))
                    self._draw_colors()
                    self.plotLimitsChanged.emit()
                elif key in ('x_reverse', 'y_reverse') and self._current() and self._canvas and self._canvas.figure.axes:
                    ax = self._canvas.figure.axes[0]
                    axis = ax.xaxis if key == 'x_reverse' else ax.yaxis
                    axis.set_inverted(value)
                    self._canvas.draw_idle()
                else: self._render()
                self._tell()
            elif key in ('auto_background_scale', 'auto_scale_windows', 'background_average',
                         'background_scale', 'background_scale_frame', 'background_scale_x', 'background_scale_y'):
                self._update_normalization()
            elif key == 'auto_update':
                self._save()
                if value and not self._current(): self._queue()
                else: self._tell()
            else: self._queue(
                # A map needs time, a cut is there at once. Its number and its picture never differ.
                force=key in _CUT_KEYS and values['view'] == 'slice' and cached is not None,
                immediate=clicked,
                keep_reference=self._mode == 'PL' and key not in _CUT_KEYS and (key, value) != ('view', 'slice')
                or self._mode == 'Reflection' and values['view'] in (*RANGE_VIEWS, 'rc_energy'))
        except (ValueError, TypeError) as exc: self._message('Invalid parameter: ' + str(exc), error=True)

    @Slot('QVariantList')
    def _background_edited(self, paths):
        if self._background_mode == self._mode:
            self._background_accepted('drr', paths)

    @Slot(str, 'QVariantList')
    def _background_accepted(self, workflow, paths):
        if self._closed or (self._busy and self._operation == 'export'): return
        normalized = [str(Path(p.toLocalFile() if isinstance(p, QUrl) and p.isLocalFile() else str(p)).expanduser().resolve()) for p in paths]
        role = self._state['values']['background_role']
        try:
            from core.megasweep.background_roles import validate_background_role
            validate_background_role(role, normalized)
        except ValueError as exc:
            self._background.rebind_inline_selection(self._state['backgrounds'])
            self._background_error = str(exc)
            self.statusMessage.emit(self._background_error)
            self.logMessage.emit(self._background_error)
            self._tell()
            return
        self._background_error = ''
        self._state['backgrounds'] = normalized
        self._state['background_groups'][role] = list(normalized)
        if normalized:
            path = Path(normalized[-1])
            if path.parent.is_dir():
                self._state['background_folders'][role] = str(path.parent)
                if role == 'custom': self._state['background_folder'] = str(path.parent)
        self._save_locations()
        if normalized and self._mode == 'Reflection' and self._state['source']:
            self._invalidate()
            self._save()
            self.invoke('background-preview')
        else:
            self._queue(immediate=True)

    @Slot(object, float, str)
    def _show_export_progress(self, cancel, fraction, message):
        if self._closed or cancel is not self._cancel or cancel.is_set() or self._operation != 'export':
            return
        self._export_fraction = fraction
        self._status = message
        self._tell()

    def _start(self, kind, fn):
        current = self._current()
        self._sequence += 1; sequence = self._sequence
        if current and kind in ('export', 'reflection-preview'): self._result_sequence = sequence
        self._cancel = Event(); cancel = self._cancel
        self._busy = True; self._operation = kind
        if kind == 'export': self._background.set_edit_enabled(False)
        start = perf_counter(); future = self._executor.submit(fn, cancel)
        self._pending.add(future)
        def done(task):
            self._pending.discard(task)
            try: payload, error = task.result(), ''
            except Exception as exc:
                payload, error = None, str(exc) or type(exc).__name__
                completed = getattr(exc, 'completed_paths', ())
                if completed: error += ' Completed files remain: ' + ', '.join(map(str, completed))
            if not self._closed: self._completed.emit(sequence, kind, payload, error, (perf_counter()-start)*1000)
        future.add_done_callback(done); self._tell()

    def _load(self):
        state = self._state; path = state['source']; mode = self._mode
        if not path or self._closed: return
        values = self._effective_values(); backgrounds = tuple(state['backgrounds'])
        auto_ratio = state['values']['auto_ratio']
        earlier_ratio, kept_cut, reopened = state.get('earlier_ratio'), state.get('kept_cut'), state.get('reopened')
        opens_cut = state.get('opens_cut')
        known_range = self._pl_ranges() if mode == 'PL' and state.get('new_scan') else None
        self._status = 'Processing Megasweep…'
        def work(cancel):
            from core.megasweep.workflow import analyze, match_cut_axis, slice_range, uses_ratio
            cache_key = (path, mode, values.get('x_column'), values.get('y_column'))
            data = _scan_snapshot(self._dataset_cache.get(cache_key), path, mode, values)
            if cancel.is_set(): raise InterruptedError('Cancelled')
            if mode == 'Reflection':
                _resolve_reflection_energies(data, values)
            if mode != 'Transport' and (data.get('top_gate_axis') is None or data.get('axis_space') == 'transformed'):
                values['transformed'] = False  # The axes of the scan itself are all there is.
            if mode == 'PL':
                if '_reflection_hint' not in data:
                    from core.megasweep.acquisition import reflection_hint
                    data['_reflection_hint'] = reflection_hint(path)
                if known_range is not None: use_known_range(data, values, known_range)
            map_view = 'transport_map' if mode == 'Transport' else values['last_map_view']
            before = values['ratio']
            if auto_ratio and mode != 'Transport':
                _resolve_ratio(data, path, values)
            if mode == 'Transport':
                suggestion = data.get('axis_suggestion', {})
                values['x_column'] = values['x_column'] or suggestion.get('x') or ''
                values['y_column'] = values['y_column'] or suggestion.get('y') or ''
                if suggestion.get('kind') == 'curve' and not values['y_column']: values['view'] = 'transport_curve'
                candidates = [col for col in data.get('columns', []) if col not in (values['x_column'], values['y_column'])]
                suggested_channel = suggestion.get('channel')
                if suggested_channel not in candidates: suggested_channel = ''
                values['channel'] = values['channel'] or suggested_channel or (candidates[0] if candidates else '')
                if values['cut_type'] not in (values['x_column'], values['y_column']):
                    values['cut_type'] = values['x_column'] or values['y_column']
                    if values['cut_type']:
                        values['cut_value'] = 0.
                        _settle_cut(data, values)
            try:
                unknown = _ratio_unknown(data, values, auto_ratio, earlier_ratio)
                _settle_peak_groups(data, values, unknown, reopened)
                if opens_cut and values['view'] == 'slice' and not values['transformed']:
                    match_cut_axis(data, values)  # Its default is none of the axes of this map.
                if unknown and uses_ratio(data, values):
                    raise ValueError('Enter the lever-arm ratio (r). No record of this sample states it.')
                if values['view'] == 'slice':
                    _settle_cut(data, values, kept_cut and values['ratio'] == before)
                try:
                    result = analyze(data, values, backgrounds, cancelled=cancel.is_set)
                except ValueError:
                    # Not every scan can be cut. The page then opens with the map alone.
                    if not opens_cut or values['view'] != 'slice': raise
                    change_view(values, map_view, new_state(mode)['values'])
                    result = analyze(data, values, backgrounds, cancelled=cancel.is_set)
                error = ''
                if values['view'] == 'slice' and mode != 'Transport': result['_whole'] = slice_range(data, values)
                if values['view'] == 'slice':
                    shown = dict(values, transformed=False) if unknown else values
                    beside = result['_map_of_cut'] = _map_of_cut(data, shown, backgrounds, map_view, cancel.is_set)
                    if mode == 'PL': result['_spectrum'] = pl_point(data, dict(values, view=map_view), None, cancel.is_set)
                    elif mode == 'Reflection': result['_spectrum'] = rc_point(data, dict(values, view=map_view), result)
                    if beside is not None and ('second' in beside or '_spectrum' in result):
                        # The same quantities along the cut, from the values of the maps.
                        result['_curves'] = [(part['data']['flat'][result['data']['frames']], part['quantity' if mode == 'PL' else 'signal_label']) for part in maps_of(beside)]
                if mode != 'Transport':
                    from core.megasweep.slice_export import plan
                    slices = plan(data, values)
                    if any(count for _, count in slices['counts']): result['_plan'] = slices
                if result['kind'] in ('map', 'slice') and not cancel.is_set():
                    # Calculate the initial scale on the analysis worker.
                    for part in maps_of(result): auto_map_limits(part)
            except Exception as exc:
                result = None; error = str(exc) or type(exc).__name__
            return (cache_key, data, values, result, error)
        self._start('load', work)

    @Slot(int, str, object, str, float)
    def _finish(self, sequence, kind, payload, error, elapsed):
        if self._closed or sequence != self._sequence:
            return
        self._busy = False; self._operation = ''
        if kind == 'export': self._background.set_edit_enabled(True)
        if error:
            self._message(error, error=True)
            return
        if kind in ('reflection-preview', 'background-preview'):
            if kind == 'background-preview':
                values = self._state['values']
                key = (self._state['source'], self._mode, values['x_column'], values['y_column'])
                self._dataset_cache = {k: v for k, v in self._dataset_cache.items() if k[1] != self._mode}
                self._dataset_cache[key] = payload['dataset']
                for name in ('energy_min', 'energy_max', 'energy_target'):
                    values[name] = payload['parameters'][name]
                self._accept_ratio(payload['parameters']['ratio'])
            self._reflection_preview = payload; self._reflection_visible = True
            selected_frame = self._state.get('preview_frame')
            if selected_frame is not None and selected_frame < payload.get('frame_count', 0):
                self._select_reference_frame(selected_frame)
            self._message('Reference spectra preview ready.' if self._mode == 'Reflection' else 'Spectra ready.')
            if self._mode == 'Reflection': self._request_peaks(payload)
            self._render_reflection_preview()
        elif kind == 'load':
            cache_key, data, used_values, result, analysis_error = payload
            if self._mode == 'Reflection':
                for key in ('energy_min', 'energy_max', 'energy_target'):
                    self._state['values'][key] = used_values[key]
                self._state['values']['peak_groups'] = used_values['peak_groups']
            if self._mode == 'PL' and self._state.pop('new_scan', False):
                for key in ('energy_min', 'energy_max', 'peak_method', 'last_map_view'): self._state['values'][key] = used_values[key]
                if used_values['peak_method'] == 'range': self._save()
            if self._mode == 'PL' and self._state['values']['view'] != used_values['view']:
                change_view(self._state['values'], used_values['view'], new_state('PL')['values'])
            if self._mode != 'Transport':
                self._accept_ratio(used_values['ratio'])
                if self._state['values']['transformed'] != used_values['transformed']:
                    self._state['values']['transformed'] = used_values['transformed']
                if used_values['view'] == 'slice':
                    for key in ('cut_type', 'cut_value'): self._state['values'][key] = used_values[key]
            if self._state.get('earlier_ratio') and data.get('recorded_ratio') is not None:
                self._state['earlier_ratio'] = False
            if self._mode == 'Transport':
                for key in ('x_column', 'y_column', 'channel', 'view', 'cut_type', 'cut_value'): self._state['values'][key] = used_values[key]
            self._dataset_cache = {key: value for key, value in self._dataset_cache.items() if key[1] != cache_key[1]}
            self._dataset_cache[cache_key] = data
            if analysis_error:
                self._message(analysis_error, error=True); return
            self._result = result; self._result_sequence = sequence
            self._use_whole_heights()
            if '_spectrum' in result:
                self._settle_point()
                if self._mode == 'Reflection': self._request_peaks(result['_spectrum'])
            if self._reopen_reference:
                self._reopen_reference = False
                self.invoke('reflection-preview')
            else:
                self._message(self._finished_note())
                if not self._reflection_visible: self._render()
                if self._point is not None: self._tell()  # With the point that is drawn now.
        else:
            self._result_paths = [str(p) for p in (payload.values() if isinstance(payload, dict) else payload if isinstance(payload, (list, tuple)) else [payload])]
            if self._result_paths: self.exportCompleted.emit(self._export_root, list(self._result_paths))
            if getattr(payload, 'error', ''):
                self._message(('Only one map was saved: ' if len(payload) == 3 else 'Not every map was saved: ') + payload.error, error=True)
            else:
                self._message(getattr(payload, 'notice', '') or 'Megasweep export complete.')
        self.operationCompleted.emit(kind, elapsed)

    def _whole_heights(self):
        return (self._result.get('_whole') or {}).get('y') if self._result else None

    def _use_whole_heights(self):
        """Fill in the range of all cuts of this scan along this axis, unless others were chosen for it."""
        values, whole = self._state['values'], self._whole_heights()
        if whole and has_whole_heights(values): values.update(ymin=whole[0], ymax=whole[1], y_typed='')

    def _accept_ratio(self, ratio):
        values = self._state['values']
        if values['auto_ratio'] and values['ratio'] != ratio:
            values['ratio'] = ratio
            _forget_transformed_limits(values)

    def _step_slice(self, direction):
        """To the next measured value. Fast steps draw only the last one."""
        data, values = self._cached_dataset(self._state['source'], self._mode), self._state['values']
        if data is None or values['view'] != 'slice': return
        from core.megasweep.workflow import slice_choices
        now = values['cut_value']
        ahead = [value for value in slice_choices(data, values) if (value - now) * direction > 1e-9 * max(1e-3, abs(now))]
        if ahead:
            self._clicked = True  # Answered at once, and the page is drawn once.
            try: self.setParameter('cut_value', min(ahead, key=lambda value: abs(value - now)))
            finally: self._clicked = False

    def _reference_point(self):
        preview = self._point_preview()
        if not preview or 'points' not in preview:
            return {}
        x, y = preview['x'], preview['y']
        frames, data = preview['points'].get((x, y), []), preview['dataset']
        from core.megasweep.workflow import cut_axes, map_places
        shown, decimals, names = (x, y), place_decimals(data), [display_axis_name(data[axis + '_name']) for axis in 'xy']
        if self._state['values']['transformed'] and self._can_transform():
            shown = tuple(map(float, map_places(data, self._state['values'], x, y)))
            decimals, names = dict(x=3, y=3), [axis['name'] for axis in cut_axes(data, self._state['values'])]
        return dict(xName=names[0], yName=names[1], x=shown[0], y=shown[1], scanX=x, scanY=y,
                    xText=axis_text(shown[0], decimals['x']), yText=axis_text(shown[1], decimals['y']),
                    repeats=len(frames), repeat=frames.index(preview['frame']) + 1 if frames else 0)

    @Slot(str, float)
    def setReferenceCoordinate(self, axis, value):
        from math import isfinite
        preview = self._point_preview()
        if not preview or not preview['points']:
            return
        if axis not in ('x', 'y') or not isfinite(value):
            return
        import numpy as np
        points = list(preview['points'])
        shown = self._reference_point()
        places = np.array(points, float).T
        if self._state['values']['transformed'] and self._can_transform():
            from core.megasweep.workflow import map_places
            places = np.array(map_places(preview['dataset'], self._state['values'], *places))
        along, across = (places if axis == 'x' else places[::-1])
        # Sums of two gates differ in their last digits.
        nearest = np.lexsort((np.abs(across - shown['y' if axis == 'x' else 'x']), np.round(np.abs(along - value), 9)))[0]
        point = points[nearest]
        if point != (preview['x'], preview['y']):
            if self._point_beside() is not None: self._go_to_point(*point)
            else: self.setReferenceFrame(preview['points'][point][0])

    @Slot(float, float, int)
    def setReferencePoint(self, x, y, repeat):
        preview = self._point_preview()
        frames = preview['points'].get((x, y), []) if preview else []
        if not 1 <= repeat <= len(frames): return
        if self._point_beside() is not None:
            if (x, y) == (preview['x'], preview['y']): self._show_point(frames[repeat - 1])
            else: self._go_to_point(x, y)
        else:
            self.setReferenceFrame(frames[repeat - 1])

    def _select_reference_frame(self, frame):
        take_frame(self._reflection_preview, frame)

    @Slot(bool)
    def setSpectrumShown(self, shown):
        """Fold the spectrum under the cut away, or show it again."""
        self._show_spectrum = bool(shown)
        self.settings.setValue('quick/megasweep/point_spectrum', self._show_spectrum)
        if self._point is not None:
            self._place_point(self._canvas.figure)
            self._fit_labels(self._canvas.figure)
            self._canvas.draw_idle()
        self._tell()

    @Slot(bool)
    def setPeakMarks(self, shown):
        self._set_peak_marks(shown)

    @Slot(int)
    def setReferenceFrame(self, frame):
        if not self._reflection_visible or not 0 <= frame < self._reflection_preview.get('frame_count', 0):
            return
        self._state['preview_frame'] = frame
        self._select_reference_frame(frame)
        self._render_reflection_preview()
        self._tell()

    def _finished_note(self):
        """A map without the peak that it follows says so."""
        from core.megasweep.figure_text import empty_note
        dark = self._result.get('_dark')
        return next(filter(None, (*map(empty_note, maps_of(self._result)), dark and dark.note())), 'Megasweep analysis complete.')

    @Slot(str)
    def invoke(self, action):
        if self._closed: return
        if action == 'close-slide-figure':
            if self._saved_figure is not None: self.savedFigureCloseRequested.emit()
            return
        if self._busy and self._operation == 'export' and action != 'cancel':
            self.statusMessage.emit('Wait for export to finish or cancel it first.'); return
        if action in ('return-to-map', 'show-spectral-cut'):
            self._reopen_reference = False
            seen = self._reflection_preview if self._reflection_visible else None
            self._reflection_visible = False; self._reflection_preview = None
            values = self._state['values']
            if action == 'show-spectral-cut' and values['view'] != 'slice':
                self.setParameter('view', 'slice')
                return
            if action == 'return-to-map' and self._mode != 'Transport' and values['view'] == 'slice':
                self.setParameter('view', values['last_map_view'])
                return
            if self._current():
                if seen and 'x' in seen and self._go_to_point(seen['x'], seen['y'], seen['frame']): return  # The cut through the point that was looked at.
                self._render(); self._message(self._finished_note())
            else:
                if self._canvas:
                    self._clear_figure(); self._canvas.draw_idle()
                self._queue(immediate=True, force=True)
        elif action == 'select-files': self.sourceDialogRequested.emit('sources', False)
        elif action == 'choose-background':
            self._background_error = ''
            if self._background_folder():
                self._background_mode = self._mode
                self._background.open_inline_selection(self._background_folder(), self._state['values']['background_role'], self._state['backgrounds'],
                                                   scans=[self._state['source']] if self._state['source'] else [])
                self._tell()
            else: self._message('Select an experiment folder first.', error=True)
        elif action == 'clear-background':
            self._background_error = ''
            self._state['backgrounds'] = []
            self._state['background_groups'][self._state['values']['background_role']] = []
            self._rebind_background(); self._queue()
        elif action in ('update', 'reload'):
            if action == 'reload': self._dataset_cache.clear()
            elif self._mode == 'PL': self._state['values']['pl_background'] = 'dark_spectrum'
            self._queue(immediate=True, force=True)
        elif action == 'cancel':
            if self._busy and self._operation == 'export':
                if self._cancel: self._cancel.set()
                self._message('Cancelling export; completed files will be retained.')
                return
            self._invalidate()
            self._message('Megasweep operation cancelled.')
        elif action in ('slice-previous', 'slice-next'):
            self._step_slice(1 if action == 'slice-next' else -1)
        elif action in ('reflection-preview', 'background-preview'):
            state = self._state; path = state['source']; mode = self._mode; values = self._effective_values(); backgrounds = tuple(state['backgrounds'])
            if mode == 'Transport' or not path: return
            cached = self._cached_dataset(path, mode); auto_ratio = state['values']['auto_ratio']
            earlier_ratio, reopened = state.get('earlier_ratio'), state.get('reopened')
            def reflection_preview(cancel):
                from core.megasweep.workflow import reflection_preview
                data = _scan_snapshot(cached, path, mode, values)
                _resolve_reflection_energies(data, values)
                if auto_ratio: _resolve_ratio(data, path, values)
                _settle_peak_groups(data, values, _ratio_unknown(data, values, auto_ratio, earlier_ratio), reopened)
                preview = reflection_preview(data, values, backgrounds, cancelled=cancel.is_set)
                if values['view'] == 'slice':
                    values['view'] = values['last_map_view']
                preview.update(dataset=data, frame_count=len(data['Intensity']), parameters=values,
                               points=scan_points(data), shown=preview['rc'])
                return preview
            self._start(action, reflection_preview if mode == 'Reflection' else self._pl_preview(cached, path, values))
        elif action in ('home', 'back', 'forward', 'pan', 'zoom'): self.plotAction(action)
        elif action in ('export', 'save', 'export-batch'):
            slices = action == 'export-batch' and self._mode != 'Transport'
            if not (self._can_export_slices() if slices else self.snapshot['canExport']):
                self.statusMessage.emit('Return to the current processed map before exporting.'); return
            state = self._state; path = state['source']; mode = self._mode; values = self._effective_values(); backgrounds = tuple(state['backgrounds']); result = self._result
            cached = self._cached_dataset(path, mode)
            if action in ('export', 'save'):
                values = self._export_values()
            values.pop('last_map_view', None) if mode == 'PL' else None
            # A PL map beside its cut is saved with it.
            beside = result.get('_map_of_cut') if mode == 'PL' and action in ('export', 'save') and self._point is not None and self._saved_figure is None else None
            map_values = values if beside is None else self._map_export_values(beside)
            map_values.pop('last_map_view', None) if mode == 'PL' else None
            other = (self._other_coordinates(map_values) if action in ('export', 'save')
                     and state['values']['save_both_maps'] and self._can_save_both(cached) else None)
            # Without a record nobody has chosen the ratio yet, unless its map is on the screen.
            unknown_ratio = other is not None and self._ratio_is_unknown(cached)
            second_colors = {key: state['values']['second_' + key] for key in COLOR_KEYS}
            second_colors.update(zip(('color_min', 'color_max'), (None, None) if second_colors['color_auto'] else (second_colors['vmin'], second_colors['vmax'])))
            self._export_root = str(state.get('source_root') or Path(path).parent)
            directory = (Path(state['output_directory']) / Path(path).stem if state.get('output_directory') else Path(self._export_root) / 'Processed Data' / 'Megasweep' / Path(path).stem)
            # The page names the fixed axis itself now, so these no longer tell two results apart.
            unused = ('_display_states', 'cut_axis', 'cut_coordinates', *(('cut_type', 'last_map_view') if values['view'] != 'slice' else ('transformed',)))
            def work(cancel):
                from core.megasweep.workflow import export_result, export_batch
                if other is not None or beside is not None or action in ('export', 'save') and 'second' in result:
                    cut = [] if beside is None else export_result(result, directory, parameters=values, unused=unused)
                    saved = _export_maps(cached, (beside or result, map_values), None if unknown_ratio else other, second_colors, backgrounds, directory, cancel.is_set)
                    if unknown_ratio and not saved.error:
                        saved.notice = 'Saved the BG–TG map. Enter the lever-arm ratio to save the D–E map too.'
                    saved[:0] = cut
                    return saved
                if action in ('export', 'save'): return export_result(result, directory, parameters=values, unused=unused)
                data = _scan_snapshot(cached, path, mode, values)
                if not slices:
                    return export_batch(data, values, backgrounds, directory, cancelled=cancel.is_set)
                last_update, begun = 0., perf_counter()
                def progress(current, total, message):
                    nonlocal last_update
                    now = perf_counter()
                    if current != total and now - last_update < .15:
                        return
                    last_update = now
                    if current and total and now - begun > 2:
                        left = (now - begun) * (total - current) / current
                        message += f' · about {left:.0f} s left' if left < 90 else f' · about {left / 60:.0f} min left'
                    self._exportProgress.emit(cancel, current / total if total else -1., message)
                from core.megasweep.slice_export import SeriesCancelled, export_slices
                try:
                    paths, notices = export_slices(data, values, backgrounds, directory, same_scale=same_scale,
                                                   cancelled=cancel.is_set, progress=progress)
                except SeriesCancelled as exc: paths, notices = [], [str(exc)]
                saved = _Saved(paths)
                saved.notice = ' '.join(notices)
                return saved
            same_scale = self._same_scale
            if slices:
                shown = self._slice_display()
                values.update({key: shown[key] for key in _DISPLAY_KEYS if key != 'y_typed'})
            self._export_fraction = -1.
            self._start('export', work); self._message('Exporting Megasweep…')

    @Slot('QVariantMap')
    def setPalette(self, colors):
        palette = {**self._palette, **dict(colors)}
        if palette == self._palette: return
        self._palette = palette
        # New colors leave the drawn range as it is.
        if self._canvas is None or self._closed: return
        self._canvas.figure.set_facecolor(palette['inset'])
        self._style_axes(self._canvas.figure)
        self._canvas.draw_idle()

    def _limit_decimals(self, axis, limits):
        """The digits of the scan steps. A closer view shows more of them."""
        import numpy as np
        from math import floor, log10
        if axis not in ('X', 'Y'): return {}
        result = self._result
        if '_decimals' not in result:
            cut = result['data'] if result['kind'] == 'slice' else None
            axes = ((cut['energy'], cut['axis_values']) if cut else (result['x'], result['values']) if result['kind'] == 'curve'
                    else [result['data'].get(axis + '_flat', result[axis]) for axis in 'xy'])
            result['_decimals'] = [axis_decimals(np.ravel(values)) for values in axes]
        span = abs(limits[1] - limits[0])
        if not span or max(map(abs, limits)) < 1e-2: return {}
        return dict(decimals=max(result['_decimals'][axis == 'Y'], min(12, floor(-log10(span)) + 3)))

    @Slot(result='QVariantList')
    def mapLimits(self):
        if not self._current() and self._keeps_former(): return self._drawn_limits
        if not self._current() or self._reflection_visible or not self._canvas or not self._canvas.figure.axes:
            return []
        ax = self._canvas.figure.axes[0]
        values = self._state['values']
        bounds = [('x_auto', 'X', ax.get_xlabel(), ax.get_xlim()), ('y_auto', 'Y', ax.get_ylabel(), ax.get_ylim())]
        if self._result.get('kind') in ('map', 'slice') and ax.collections:
            bounds += [(prefix + 'color_auto', 'Color', part['signal_label'], self._map_axes(prefix).collections[0].get_clim())
                       for prefix, part in zip(('', 'second_'), maps_of(self._result))]
        rows = [dict(key=key, axis=axis, label=label, automatic=values[key], reversed=bool(limits[0] > limits[1]),
                     low=float(min(limits)), high=float(max(limits)), **self._limit_decimals(axis, limits))
                for key, axis, label, limits in bounds]
        for row in rows[2:]:
            row.update(cmap=values[row['key'].replace('color_auto', 'cmap')], colormaps=list(_MAP_COLORMAPS[self._mode]))
        if len(rows) > 2 and self._mode == 'PL' and self._can_log(self._result): rows[2]['log'] = values['color_log']
        self._drawn_limits = rows
        return rows

    def _keep_limits(self, tell=True):
        store_display(self._state['values'])
        self._save()
        if tell:
            self.plotLimitsChanged.emit()
            self._tell()

    @Slot('QVariantList', result=str)
    def applyMapLimits(self, rows):
        from math import isfinite
        if not self._current() or self._reflection_visible or self._busy:
            return 'Update the analysis map before setting limits.'
        values = self._state['values']
        keys = [('x_auto', 'xmin', 'xmax'), ('y_auto', 'ymin', 'ymax')]
        if self._result.get('kind') in ('map', 'slice'):
            keys += [(prefix + 'color_auto', prefix + 'vmin', prefix + 'vmax')
                     for prefix, _ in zip(('', 'second_'), maps_of(self._result))]
        if len(rows) == 1:
            keys = [entry for entry in keys if entry[0] == rows[0].get('key')]
        changes = {}
        try:
            for row, (key, low, high) in zip(rows, keys, strict=True):
                changes[key] = bool(row['automatic'])
                if not changes[key]:
                    left, right = float(row['low']), float(row['high'])
                    if not (isfinite(left) and isfinite(right) and left < right):
                        raise ValueError()
                    changes.update({low: left, high: right})
        except (ValueError, TypeError, KeyError):
            return 'Enter two finite numbers with Min below Max.'
        typed = changes.get('ymin'), changes.get('ymax')
        drawn = tuple(sorted(map(float, self._canvas.figure.axes[0].get_ylim())))
        if 'y_auto' in changes and self._result.get('kind') != 'slice':
            whole = drawn if self._canvas.figure.axes[0].get_autoscaley_on() else (values['ymin'], values['ymax']) if has_whole_heights(values) else None
            changes['y_typed'] = '' if changes['y_auto'] else WHOLE if typed == whole else TYPED
        elif 'y_auto' in changes:
            # Without Auto each cut has the heights of all, until others are typed.
            left = whole if (whole := self._whole_heights()) and typed == drawn and (values['y_auto'] or has_whole_heights(values)) else None
            if left: changes.update(ymin=left[0], ymax=left[1])
            changes['y_typed'] = '' if changes['y_auto'] or left else values['cut_type']
        values.update(changes)
        self._keep_limits(tell=False)
        ax = self._canvas.figure.axes[0]
        for key, low, high in keys:
            if key.endswith('color_auto'):
                prefix = key[:-len('color_auto')]
                self._map_axes(prefix).collections[0].set_clim(*self._map_color_limits(prefix))
            else:
                name = key[0]
                axis = ax.xaxis if name == 'x' else ax.yaxis
                if values[key]:
                    ax.autoscale(enable=True, axis=name)
                else:
                    bounds = (values[low], values[high])
                    setter = ax.set_xlim if name == 'x' else ax.set_ylim
                    if values[name + '_reverse']:
                        bounds = bounds[::-1]
                    setter(*bounds)
                axis.set_inverted(values[name + '_reverse'])
        if all(key.endswith('color_auto') for key, _, _ in keys): self._draw_colors()
        elif self._point is None: self._canvas.draw_idle()
        else: self._canvas.draw_changed(ax, *self._cut_curves, self._point['ax'], self._point['colors'].level, self._point['colors'].counts, self._point['upright'])
        self.plotLimitsChanged.emit()
        self._tell()
        return ''

    @Slot(str)
    def plotAction(self, action):
        super().plotAction(action)

    @Slot()
    def close(self):
        if self._closed: return
        self._save(); self._closed = True; self._invalidate(); self._stop_peaks()
        self._background.close()
        if self._reference_check is not None: self._reference_check.close()
        # Cancel queued work while letting queued preview cleanup run.
        for future in self._pending.copy():
            future.cancel()
        self._executor.shutdown(wait=False)
        if self._canvas: self._canvas.close()

    def _reference_scale_info(self):
        if self._reflection_visible and self._reflection_preview:
            return self._reflection_preview.get('scale_info', {})
        if self._current():
            return self._result.get('diagnostics', {}).get('background_scale_info', {})
        return {}

    def _can_log(self, result):
        from core.megasweep.workflow import log_colors
        return log_colors(result, dict(self._state['values'], color_log=True, view=result['parameters']['view'] if 'parameters' in result else ''))

    @staticmethod
    def _fixed_axes(data, values):
        """What a cut can hold fixed: the two axes of the map beside it."""
        names = {'tg': 'TG', 'bg': 'BG', 'doping': 'Doping', 'efield': 'E-field'}
        if not data:
            return [(values['cut_type'], names.get(values['cut_type'], values['cut_type'].upper()))]
        transport = data['mode'] == 'Transport'
        if not transport:
            from core.megasweep.workflow import cut_axes
            return [(axis['key'], axis['name']) for axis in cut_axes(data, values)]
        columns = [values[axis + '_column'] for axis in 'xy']
        roles = [classify_axis_role(column) for column in columns]
        titles = [names.get(role) if roles.count(role) == 1 else None for role in roles]
        titles = [title or display_axis_name(column) for title, column in zip(titles, columns)]
        return [(column, title) for column, title in zip(columns, titles) if column]

    def _groups(self):
        from core.megasweep.peak_maps import follows_position
        values = self._state['values']; enabled = not (self._busy and self._operation == 'export')
        view = values['view']; mode = self._mode
        # What the page of a cut shows beside it. Its settings stand on that page, too.
        shown_map = values['last_map_view'] if mode != 'Transport' and view == 'slice' else view
        choices = {'view': [('intensity','Total PL'),('peak','Peak energy'),*(() if self._saved_figure else (('pl_both','Total PL + peak energy'),)),('slice','Spectral slice'),('ibias','Bias current'),('resistance','Resistance')] if mode == 'PL' else [('rc_p2p','RC peak-to-peak'),('rc_energy','RC at fixed energy'),('rc_peak','RC peak position'),*(() if self._saved_figure else (('rc_both','RC peak-to-peak + position'),)),('slice','Spectral slice'),('ibias','Bias current'),('resistance','Resistance')] if mode == 'Reflection' else [('transport_map','Transport map'),('transport_curve','Transport curve'),('slice','Transport cut')],
            'convention':[('TG+rBG', 'D = TG + r × BG\nE = TG − r × BG'),
                          ('rTG+BG', 'D = r × TG + BG\nE = r × TG − BG')],
            'derivative':[('spectrum','Spectrum'),('second_derivative','Second derivative')],
            'background_average':[('all_frames','All frames equally'),('file_equal','Files equally'),('first_frame','First frame'),('last_frame','Last frame')],
            'p2p_mode':[('range','Fixed range'),('peak','Tracked peak')],
            'rc_feature':[('track','Tracked peak'),('auto','Automatic'),('peak','Peak'),('dip','Dip')]}
        cache = next((data for key,data in self._dataset_cache.items() if key[0] == self._state['source'] and key[1] == mode), None)
        current_data = self._dataset_cache.get((self._state['source'], mode, values['x_column'], values['y_column']))
        if mode == 'PL' and current_data:
            absent = [name for name, needed in (('ibias', ('ibias_data',)), ('resistance', ('ibias_data', 'vbias_data'))) if any(current_data.get(key) is None for key in needed)]
            choices['view'] = [choice for choice in choices['view'] if choice[0] not in absent or choice[0] in (view, shown_map)]
        axes = {}
        for axis in ('x', 'y'):
            name = values[axis + '_column'] or (current_data or {}).get(axis + '_name', '')
            axes[axis] = f'{axis.upper()} ({display_axis_name(name)})' if name else axis.upper()
        labels = dict(energy_target='Target energy (eV)', x_column='X column', y_column='Y column',
                      tg_is_y='Top gate (TG)', auto_scale_windows='Auto-select scale windows',
                      convention='Doping (D) and E-field (E)', ratio='Lever-arm ratio (r)', save_both_maps='Save BG–TG and D–E maps',
                      background_scale_x='Reference ' + axes['x'], background_scale_y='Reference ' + axes['y'],
                      background_scale_frame='Reference frame (blank uses X/Y)')
        choices['tg_is_y'] = [(True, axes['y']), (False, axes['x'])]
        if view == 'slice':
            choices['cut_type'] = self._fixed_axes(cache if mode == 'Transport' else current_data, values)
            labels.update(cut_type='Fixed axis', cut_value='Fixed value', derivative='Curve', epsilon='Tolerance',
                          min_points='Minimum points')
        if cache:
            columns = cache['columns'] if mode == 'Transport' else cache['axis_columns']
            for key in ('x_column', 'y_column', 'channel'):
                label = 'Select signal' if key == 'channel' else 'Detect from CSV'
                choices[key] = [('', label)] + [(str(c), str(c)) for c in columns]
        def field(key):
            value=values[key]; item=dict(key=key,label=labels.get(key, key.replace('_',' ').title()),value=value,enabled=enabled)
            if key in ('x_column', 'y_column') and mode != 'Transport':
                if not value and current_data:
                    item['value'] = current_data['x_name' if key == 'x_column' else 'y_name']
                item['description'] = 'Choose a scan coordinate. A _set column is the requested setpoint and _meas is the instrument readback.'
            if key in ('background_scale_frame','pass_index'): item['type']='text'; item['value']='' if value is None else str(value)
            elif key in choices: item.update(type='choice', options=[dict(value=k,label=v) for k,v in choices[key]])
            elif isinstance(value,bool): item['type']='flag'
            elif isinstance(value,(float,int)): item.update(type='number',min=-1000000000,max=1000000000,step=1 if isinstance(value,int) else .01,decimals=0 if isinstance(value,int) else 6)
            else: item['type']='text'; item['value']='' if value is None else value
            if item['type'] == 'number':
                item['inputWidth'] = 128
                # The stored number stays as it is. Its last digits are only noise of the arithmetic.
                item['valueText'] = f'{value:.6g}'
            if key == 'ratio' and current_data:
                item['unset'] = self._ratio_is_unknown(current_data)
                if values['auto_ratio'] and current_data.get('ratio_source'):
                    from core.megasweep.acquisition import RATIO_SOURCES
                    item['description'] = RATIO_SOURCES[current_data['ratio_source']]
            if key == 'cut_type': item.update(equals='cut_value', buttons=True)
            if key == 'p2p_mode': item['buttons'] = True
            if key in ('cut_value', 'epsilon') and view == 'slice' and (current_data or mode == 'Transport' and cache):
                from core.megasweep.workflow import fixed_axis_unit
                item['unit'] = fixed_axis_unit(current_data or cache, values)
                if key == 'epsilon' and item['unit']: item['label'] += f" ({item['unit']})"
            if key == 'cut_value' and mode == 'Transport' and cache and view == 'slice':
                from core.megasweep.workflow import slice_choices
                item['choices'] = slice_choices(cache, values)
                decimals = axis_decimals([*item['choices'], value])
                item.update(displayDecimals=decimals, valueText=axis_text(value, decimals))
            if key == 'cut_value' and current_data and mode != 'Transport' and view == 'slice':
                from core.megasweep.workflow import slice_choices, uses_ratio
                if self._ratio_is_unknown(current_data) and uses_ratio(current_data, values):
                    return dict(item, enabled=False, unset=True, valueText='')
                item['choices'] = slice_choices(current_data, values)
                decimals = axis_decimals([*item['choices'], value])
                item.update(displayDecimals=decimals, valueText=axis_text(value, decimals))
            if key in ('energy_min', 'energy_max'):
                item.update(pair='energy_window', pairLabel='Energy (eV)')
            return item
        data = ['x_column', 'y_column', 'view', 'auto_update']
        if mode == 'Transport': data += ['channel','direction','pass_index']
        processing=[]
        if mode != 'Transport':
            if mode == 'Reflection' and shown_map in RANGE_VIEWS:
                processing.append('auto_energy_window')
            if shown_map in ('intensity', 'pl_both', *RANGE_VIEWS) or shown_map == 'peak' and values['peak_method'] == 'range': processing += ['energy_min','energy_max']
            if shown_map == 'rc_energy': processing += ['auto_energy_target', 'energy_target']
            if shown_map in ('intensity', 'pl_both'): processing += ['auto_baseline','baseline']
            if shown_map in ('peak', 'pl_both'): processing += ['sg_window','sg_poly']
        groups = [dict(key='data', title='Scan axes and signal' if mode == 'Transport' else 'Scan axes',
                       fields=[field(k) for k in data])]
        if mode != 'Transport':
            top_gate = current_data.get('top_gate_axis') if current_data else None
            uses_gate_transform = values['transformed']
            gate_fields = []
            both = self._can_save_both(current_data)
            if both:
                gate_fields.append(field('save_both_maps'))
                uses_gate_transform = uses_gate_transform or values['save_both_maps']
            if uses_gate_transform and top_gate is not None:
                if top_gate == 'manual':
                    gate_fields.append(field('tg_is_y'))
                gate_fields.append(field('convention'))
                if not self._ratio_is_missing(): gate_fields.append(field('ratio'))  # Its field stands under the coordinates.
            if gate_fields:
                groups.append(dict(key='coordinates', title='Gate coordinates', fields=gate_fields))
        if view == 'slice':
            group = dict(key='slice', title='Fixed value', fields=[field(k) for k in ('cut_type', 'cut_value')])
            if mode != 'Transport':
                group['fields'].append(field('derivative'))
                if values['derivative'] != 'spectrum': group['fields'].append(field('derivative_window'))
                # Doping and E-field are calculated. Gate values are always compared exactly.
                matching = ['epsilon', 'min_points', *(['exact_coordinates'] if values['cut_type'] in ('doping', 'efield') else [])]
                folded = [dict(field(k), fold=True) for k in matching]
                defaults = new_state(mode)['values']
                group.update(foldTitle='Matching points', foldChanged=' · '.join(
                    item['label'] if item['type'] == 'flag' else f"{labels[item['key']]} {item['valueText']} {item.get('unit', '')}".rstrip()
                    for item in folded if item['value'] != defaults[item['key']]))
                group['fields'] += folded
            groups.insert(0, group)
        if processing:
            title = {**dict.fromkeys(RANGE_VIEWS, 'Energy window'), 'rc_energy': 'Target energy'}.get(shown_map, 'Processing')
            group = dict(key='processing', title=title, fields=[field(k) for k in processing])
            if mode == 'PL' and 'energy_min' in processing:
                folded = processing[2:]
                defaults = new_state(mode)['values']
                group.update(title='Energy range', foldTitle='Baseline and smoothing', foldChanged=' · '.join(
                    field(k)['label'] for k in folded if values[k] != defaults[k]), fields=[dict(field(k), fold=k in folded) for k in processing])
            groups.insert(1 if view == 'slice' else len(groups), group)
        if shown_map in ('rc_p2p', 'rc_both'):
            groups.append(dict(key='peak_to_peak', title='Peak-to-peak', fields=[field('p2p_mode')]))
        if shown_map in ('rc_peak', 'rc_both'):
            groups.append(dict(key='peak_detection', title='Peak detection',
                               fields=[field(k) for k in ('rc_feature', *(() if follows_position(values) else ('sg_window', 'sg_poly')))]))
        reference_groups = []
        if mode == 'Reflection':
            normalization = [field('background_average'), field('auto_background_scale')]
            if values['auto_background_scale']:
                normalization.append(field('auto_scale_windows'))
                if values['auto_scale_windows']:
                    info = self._reference_scale_info()
                    if info.get('automatic_windows'):
                        ranges = ', '.join(f'{lo:.6g}–{hi:.6g}' for lo, hi in info['windows'])
                        normalization.append(dict(key='selected_scale_windows', type='summary',
                                                  value=f'Selected windows: {ranges} eV'))
            else:
                normalization.append(field('background_scale'))
            reference_groups.append(dict(key='background_normalization', title='Background normalization', fields=normalization))
            fields = [field('background_scale_frame')]
            if values['background_scale_frame'] is None:
                fields.extend([field('background_scale_x'), field('background_scale_y')])
            if values['auto_background_scale'] and not values['auto_scale_windows']:
                for index, pair in enumerate(values['background_scale_windows']):
                    for bound, value in enumerate(pair): fields.append(dict(key=f'scale_window_{index}_{bound}',pair=f'scale_window_{index}',label=f'Scale window {index+1} '+('minimum' if not bound else 'maximum')+' (eV)',type='number',value=value,min=0,max=100,step=.001,decimals=6,enabled=enabled))
            reference_groups.append(dict(key='reference_settings', title='Advanced reference settings', advanced=True, fields=fields))
        return groups, reference_groups
