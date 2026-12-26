"""The video window. It starts with what the slice shows, and keeps what is changed in it."""
from PySide6.QtCore import QTimer

from ui_qt.quick.megasweep_state import display_places, new_state

_OPTIONS = dict(hold=.25, speed=1., fps=30, head=0., tail=0., direction='forward', repeats=1, width=1400, height=960, crf=18,
                color_mode='global', cmap='RdBu_r')
_LIMITS = dict(vmin='color', vmax='color', color_mode='color', x_min='x', x_max='x', y_min='y', y_max='y', cmap='cmap')


class MegasweepMovieMixin:
    def _init_movie(self):
        self._movie_edited = {}  # What was changed in the window for this scan, and for which signal.
        self._movie_open = False
        self._movie_timer = QTimer(self)
        self._movie_timer.setSingleShot(True)
        self._movie_timer.setInterval(350)
        self._movie_timer.timeout.connect(self._refresh_movie)

    def _show_movie(self, shown):
        self._movie_open = shown
        self._movie_timer.stop()
        if not shown: return
        if not (self._busy and self._operation == 'export'):
            before = self._movie_options()
            self._adopt_slice()
            if self._preview_session is not None and self._movie_options() != before: self._forget_preview()
            self._save()
            if self._current(): self._movie_timer.start(0)
        self.snapshotChanged.emit()

    def _refresh_movie(self):
        if not self._movie_open or self._closed or not self._current(): return
        if self._busy: self._movie_timer.start()
        else: self.invoke('movie-preview')

    def _forget_preview(self):
        current = self._current()
        self._invalidate()
        if current: self._result_sequence = self._sequence

    def _slice_display(self):
        """The colors and ranges of the slice, also while another picture is shown."""
        values = self._state['values']
        shown = {**new_state(self._mode)['values'], **values['_display_states'].get(display_places(dict(values, view='slice'))[0], {})}
        if values['view'] == 'slice':
            shown = dict(values)
            axes = self._map_axes()
            if axes is not None and self._current() and self._result['kind'] == 'slice':
                for name in 'xy':  # A zoomed view counts as well.
                    if shown[name + '_auto'] and not getattr(axes, f'get_autoscale{name}_on')():
                        low, high = sorted(map(float, getattr(axes, f'get_{name}lim')()))
                        shown.update({name + '_auto': False, name + 'min': low, name + 'max': high})
        return shown

    def _adopt_slice(self):
        values, shown = self._state['values'], self._slice_display()
        options, edited = values['movie_options'], self._movie_edited
        if edited.get('color') != values['derivative']:  # Limits of the other signal say nothing here.
            options['color_mode'] = 'global' if shown['color_auto'] else 'manual'
            values['movie_colors'] = {} if shown['color_auto'] else dict(min=shown['vmin'], max=shown['vmax'])
        if 'cmap' not in edited: options['cmap'] = shown['cmap']
        for name in 'xy':
            options[name + '_reverse'] = shown[name + '_reverse']
            if name not in edited:
                values['movie_ranges'][name] = (dict(auto=True) if shown[name + '_auto'] else
                                                dict(auto=False, min=shown[name + 'min'], max=shown[name + 'max']))

    def _movie_options(self):
        values = self._state['values']; ranges = values.get('movie_ranges', {}); colors = values.get('movie_colors', {})
        result = dict(_OPTIONS, first=None, last=None, stride=1)
        result.update(values.get('movie_options', {}))
        for key in ('first', 'last', 'stride'): result[key] = values.get('movie_' + key, result[key])
        for axis in ('x', 'y'):
            for bound in ('min', 'max'): result[axis + '_' + bound] = ranges.get(axis, {}).get(bound)
        result['vmin'] = colors.get('min'); result['vmax'] = colors.get('max')
        return result

    def _set_movie_option(self, field, value):
        self._movie_error = ''
        values, options = self._state['values'], self._state['values']['movie_options']
        shown = self._preview_session.limits if self._preview_session is not None else {}
        frame = self._preview_frame if self._preview_session is not None else None

        def bound(spec, name, limits):
            """One typed bound keeps the other as it is shown. An empty one makes both automatic."""
            if value is None:
                spec.pop('min', None); spec.pop('max', None)
                return
            if limits: spec.update({key: float(limit) for key, limit in zip(('min', 'max'), limits) if key not in spec})
            spec[name] = float(value)
        try:
            if field in _OPTIONS:
                kind = type(_OPTIONS[field])
                if kind is int and (value is None or float(value) != int(float(value))): raise ValueError('Integer required')
                if field == 'cmap' and value not in ('RdBu_r', 'RdBu'): return
                options[field] = kind(value)
                if field == 'color_mode' and value != 'manual': values['movie_colors'].clear()
                elif field == 'color_mode' and shown.get('clim'):
                    for key, limit in zip(('min', 'max'), shown['clim']): values['movie_colors'].setdefault(key, float(limit))
            elif field in ('first', 'last', 'stride'):
                if field == 'stride' and value is not None and float(value) != int(float(value)): raise ValueError('Integer required')
                values['movie_' + field] = (int(value) if field == 'stride' else float(value)) if value is not None else (1 if field == 'stride' else None)
            elif field in ('vmin', 'vmax'):
                bound(values['movie_colors'], field[1:], shown.get('clim'))
                options['color_mode'] = 'manual' if values['movie_colors'] else 'global'
            elif field in ('x_min', 'x_max', 'y_min', 'y_max'):
                axis, name = field.split('_'); spec = values['movie_ranges'].setdefault(axis, {})
                bound(spec, name, shown.get(axis + 'lim'))
                spec['auto'] = not ('min' in spec and 'max' in spec)
            else: return
        except (TypeError, ValueError) as exc:
            self._movie_error = 'Invalid movie option: ' + str(exc); self.snapshotChanged.emit(); return
        if field in _LIMITS: self._movie_edited[_LIMITS[field]] = values['derivative']
        self._forget_preview()
        self._save()
        if self._movie_open and self._current():
            self._pending_preview_frame = frame
            self._movie_timer.start()
        self.snapshotChanged.emit()
