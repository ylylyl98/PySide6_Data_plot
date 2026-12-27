"""Marks of likely peaks on the reference spectra, and the energy range chosen with them."""
from threading import Event

RANGE_VIEWS = ('rc_p2p', 'rc_peak', 'rc_both')
_REACH = 6  # Pixels around a line that belong to it.
_SAME_PEAK = .004  # eV. A new background or ratio moves a mark a little.


def _range_key(data):
    from core.megasweep.workflow import measured_under
    scan = measured_under(data)
    return f"{scan['sample'].casefold()}|{scan['detector']}"


def known_ranges(settings):
    """The energy ranges that were typed for PL, by sample and detector."""
    import json
    try:
        found = json.loads(settings.value('quick/megasweep/pl_ranges', '{}', type=str))
        return {str(key): (float(low), float(high)) for key, (low, high) in found.items()}
    except (ValueError, TypeError, AttributeError):
        return {}


def use_known_range(data, values, ranges):
    """Fill in the range that was typed last for this sample and detector, if this scan has these energies."""
    import numpy as np
    from core.megasweep.workflow import measured_channels
    found = ranges.get(_range_key(data))
    energy = data['energy'][measured_channels(data)]
    if not energy.size: return
    if found is None or found[0] >= energy.max() or found[1] <= energy.min():
        if values['energy_min'] >= energy.max() or values['energy_max'] <= energy.min():  # Nobody chose the default range.
            values.update(energy_min=float(energy.min()), energy_max=float(energy.max()))
        # Not beyond the energies of this detector. Their first and last channel still count.
        low, high = float(np.nextafter(energy.min(), 0)), float(np.nextafter(energy.max(), np.inf))
        values.update(energy_min=max(values['energy_min'], low), energy_max=min(values['energy_max'], high))
        return
    values.update(energy_min=found[0], energy_max=found[1], peak_method='range')
    if values['last_map_view'] == 'intensity': values['last_map_view'] = 'pl_both'


def pl_point(data, values, frame, cancelled):
    """The spectrum of one point with the highest one of the scan, and where every point is."""
    from core.megasweep.workflow import pl_preview
    preview = pl_preview(data, values, frame, cancelled)
    preview.update(dataset=data, frame_count=len(data['Intensity']), parameters=values, points=scan_points(data))
    take_frame(preview, preview['frame'])
    return preview


def rc_point(data, values, result):
    """The same for reflection, as the cut of this result shows it: with its reference, its scale and its derivative."""
    background, scale = result['_reference']
    preview = dict(dataset=data, frame_count=len(data['Intensity']), parameters=values, points=scan_points(data), energy=data['energy'],
                   background=background, scale=scale, signal_label=result['signal_label'], curve=(values['derivative'], int(values['derivative_window'])))
    take_frame(preview, 0)
    return preview


def scan_points(data):
    """The frames of every measured point. Kept with the scan."""
    if '_points' not in data:
        from math import isfinite
        points = {}
        for i, (x, y) in enumerate(zip(data['x_data'], data['y_data'])):
            if isfinite(x) and isfinite(y): points.setdefault((float(x), float(y)), []).append(i)
        data['_points'] = points
    return data['_points']


def take_frame(preview, frame):
    """Put another spectrum of the scan into this preview. ``shown`` is what stands under a cut."""
    data = preview['dataset']
    preview.update(frame=frame, x=float(data['x_data'][frame]), y=float(data['y_data'][frame]))
    if 'background' not in preview:
        preview['raw'] = preview['shown'] = preview['counts'][frame]
        return
    from core.megasweep.megasweep_analysis import compute_rc_spectra
    from core.megasweep.spectral_processing import process_spectral_slice
    preview['raw'] = data['Intensity'][frame]
    preview['rc'] = preview['shown'] = compute_rc_spectra(preview['raw'], preview['background'], preview['scale'])
    if preview.get('curve', ('spectrum',))[0] != 'spectrum':
        preview['shown'] = process_spectral_slice(dict(energy=preview['energy'], spectra=preview['rc'][None]), *preview['curve'], is_rc=True)['spectra'][0]


def place_decimals(scan):
    """The digits of both scan axes. Kept with the scan, as each point asks again."""
    if '_place_decimals' not in scan:
        from core.megasweep.axis_names import axis_decimals
        scan['_place_decimals'] = {axis: axis_decimals(scan[axis + '_data']) for axis in 'xy'}
    return scan['_place_decimals']


class MegasweepPeaksMixin:
    """Peaks are searched on a worker, once for a scan and its background. The page only draws them."""

    def _init_peaks(self):
        self._show_marks = self.settings.value('quick/megasweep/peak_marks', True, type=bool)
        self._peaks = None  # The finder of this scan and background, then also every tracked feature.
        self._peak_cancel = None
        self._pending_mark = None
        self._mark_artists, self._marks = [], []
        self._range_span = self._range_drag = self._pressed = None
        self._edge_hand = False
        self._behind = False
        self._peaksFound.connect(self._accept_peaks)

    def _stop_peaks(self):
        if self._peak_cancel is not None: self._peak_cancel.set()
        self._peak_cancel = self._pending_mark = None

    def _request_peaks(self, preview):
        """Search in the background, unless this scan was already searched with this reference."""
        data = preview.get('dataset') if preview else None
        if data is None: return
        from core.megasweep import peak_maps
        background, values = preview['background'], dict(preview['parameters'])
        key = peak_maps._key(data, background, values)
        if self._peaks is not None and self._peaks['data'] is data and self._peaks['key'] == key: return
        self._stop_peaks()
        found = self._peaks = dict(data=data, key=key, finder=None, scan=peak_maps.known_scan(data, background, values))
        if found['scan'] is not None:
            found['finder'] = found['scan'].finder
            return
        self._peak_cancel = cancel = Event()

        def ready(finder):
            found['finder'] = finder
            self._peaksFound.emit(cancel, found)

        def search():
            try:
                found['scan'] = peak_maps.scan_peaks(data, background, values, cancel.is_set, ready)
                found['finder'] = found['scan'].finder
            except InterruptedError:
                return
            except Exception as exc:
                self.logMessage.emit('Peaks were not found: ' + (str(exc) or type(exc).__name__))
                return
            if not cancel.is_set(): self._peaksFound.emit(cancel, found)
        future = self._executor.submit(search)
        self._pending.add(future)
        future.add_done_callback(self._pending.discard)

    def _accept_peaks(self, cancel, found):
        if self._closed or cancel is not self._peak_cancel or found is not self._peaks: return
        if self._reflection_visible and found['scan'] is not None and self._reflection_preview.get('dataset') is found['data']:
            self._render_reflection_preview()  # The followed peak is known now, too.
        elif self._point_preview():
            if self._point_beside() is not None: self._measure_point()
            self._draw_marks()
            self._draw_spectrum()
        if found['scan'] is not None and self._pending_mark is not None:
            pending, self._pending_mark = self._pending_mark, None
            self._choose_mark(*pending)

    def _set_peak_marks(self, shown):
        if shown == self._show_marks: return
        self._show_marks = bool(shown)
        self.settings.setValue('quick/megasweep/peak_marks', self._show_marks)
        if self._point_preview() and self._canvas:
            self._draw_marks()
            self._draw_spectrum()
        self._tell()

    def _draw_marks(self):
        for artist in self._mark_artists: artist.remove()
        self._mark_artists, self._marks = [], []
        preview, found = self._point_preview(), self._peaks
        ax = self._spectrum_axes()
        if self._show_marks and preview and 'highest' in preview and ax is not None:
            from core.megasweep import pl_peaks
            data, values = preview['dataset'], preview['parameters']
            self._marks = pl_peaks.marks(data['energy'], preview['counts'], preview['frame'], preview['highest'], preview['window'], int(values['sg_poly']), preview['kept'])
            self._draw_mark_lines(ax)
            return
        if (not self._show_marks or not preview or ax is None or found is None or found['finder'] is None
                or preview.get('dataset') is not found['data']): return
        from core.megasweep.peak_maps import chosen_side
        from core.megasweep.peaks import marks
        scan = found['scan'] and chosen_side(found['scan'], self._state['values'])
        self._marks = marks(found['finder'], preview['rc'], scan, preview['frame'])
        self._draw_mark_lines(ax)

    def _draw_spectrum(self):
        if self._point is not None: self._canvas.draw_changed(self._point['ax'])
        else: self._canvas.draw_idle()

    def _spectrum_axes(self):
        """Where the energies are marked: under a cut, or on the last plot of the spectra."""
        if self._point is not None: return self._point['ax']
        axes = self._canvas.figure.axes if self._canvas and self._reflection_visible else ()
        return axes[-1] if axes else None

    def _draw_mark_lines(self, ax):
        color = self._palette.get('text', '#172b4d')
        limits, last, level = ax.get_xlim(), None, 0
        # Beside a cut the energies belong to both, and stay automatic for an export.
        automatic = self._point is not None and ax.get_autoscalex_on()
        for mark in self._marks:
            alpha, style = (.9, '-') if mark['certain'] and mark['here'] else (.35, '--')
            line = ax.axvline(mark['energy'], color=color, alpha=alpha, linewidth=1, linestyle=style)
            place = ax.transData.transform((mark['energy'], 0))[0]
            level = (level + 1) % 3 if last is not None and place - last < 13 * self._canvas.device_pixel_ratio else 0
            last = place
            text = ax.annotate(f"{mark['energy']:.3f} eV{' dip' if mark.get('dip') else ''}", (mark['energy'], .98 - .31 * level), xycoords=ax.get_xaxis_transform(),
                               xytext=(-1, 0), textcoords='offset points', rotation=90, ha='right', va='top', fontsize=8,
                               color=color, alpha=alpha, annotation_clip=True)
            text.set_in_layout(False)
            self._mark_artists += [line, text]
        ax.set_xlim(limits, auto=automatic)

    def _mark_at(self, event):
        ax = self._spectrum_axes()
        if event.inaxes is not ax or not self._marks: return None
        off = lambda mark: abs(ax.transData.transform((mark['energy'], 0))[0] - event.x)
        nearest = min(self._marks, key=off)
        return nearest if off(nearest) <= _REACH * self._canvas.device_pixel_ratio else None

    def _edge_at(self, event):
        ax = self._spectrum_axes()
        if event.inaxes is not ax or self._range_span is None: return None
        left = self._range_span.get_x()
        edges = left, left + self._range_span.get_width()
        off = [abs(ax.transData.transform((edge, 0))[0] - event.x) for edge in edges]
        return edges[int(off[0] > off[1])] if min(off) <= _REACH * self._canvas.device_pixel_ratio else None

    def _can_choose_range(self):
        # The marks of PL only show energies. Its range is typed.
        preview = self._point_preview()
        return (preview and 'background' in preview and 'parameters' in preview and self._spectrum_axes() is not None and not (self._busy and self._operation == 'export')
                and not (self._navigation and self._navigation.mode))

    def _press_range(self, event):
        self._pressed = self._range_drag = None
        if event.button != 1 or not self._can_choose_range(): return
        edge = self._edge_at(event)
        self._pressed = event.x, edge, self._mark_at(event)

    def _move_range(self, event):
        from matplotlib.backend_tools import Cursors
        if not self._can_choose_range():
            self._pressed = self._range_drag = None
            if not self._edge_hand: return
        if self._pressed and 1 not in (getattr(event, 'buttons', None) or ()):
            self._pressed = None  # Released outside the window.
            if self._range_drag: self._draw_range()
            self._range_drag = None
        ax = self._spectrum_axes()
        if self._pressed and self._pressed[1] is not None and (
                self._range_drag or abs(event.x - self._pressed[0]) > 3 * self._canvas.device_pixel_ratio):
            left = self._range_span.get_x()
            edges = self._range_drag or (left, left + self._range_span.get_width())
            fixed = edges[1] if self._pressed[1] == edges[0] else edges[0]
            moved = float(ax.transData.inverted().transform((event.x, event.y))[0])
            energy = self._point_preview()['energy']
            moved = min(max(moved, float(energy.min())), float(energy.max()))
            self._pressed = self._pressed[0], moved, None
            self._range_drag = tuple(sorted((fixed, moved)))
            self._range_span.set_x(self._range_drag[0])
            self._range_span.set_width(self._range_drag[1] - self._range_drag[0])
            self._draw_spectrum()
        edge = bool(self._range_drag) or self._can_choose_range() and self._edge_at(event) is not None
        hand = 'edge' if edge else 'mark' if self._can_choose_range() and self._mark_at(event) else False
        if hand != self._edge_hand:
            self._edge_hand = hand
            self._canvas.set_cursor({'edge': Cursors.RESIZE_HORIZONTAL, 'mark': Cursors.HAND}.get(hand, Cursors.POINTER))

    def _release_range(self, event):
        if event.button != 1 or not self._pressed: return
        (_, _, mark), drag = self._pressed, self._range_drag
        self._pressed = self._range_drag = None
        if drag:
            self._pending_mark = None
            if drag[1] > drag[0]: self._set_range(round(drag[0], 5), round(drag[1], 5))
        elif mark is not None:
            self._choose_mark(mark['energy'], self._point_preview()['frame'], mark['peak'])

    def _choose_mark(self, energy, frame, peak=None):
        """Follow the peak of this mark, in its own range: the one it had last, or the recommended one."""
        found = self._peaks
        if found is None or found['finder'] is None or not self._can_choose_range(): return
        scan = found['scan']
        if scan is None:
            self._pending_mark = energy, frame
            return
        import numpy as np
        from core.megasweep import peak_maps, peaks
        if peak is None:
            off = np.abs(scan.energies[:, frame] - energy)
            peak = int(np.nanargmin(off)) if (off < .002).any() else peaks.nearest_peak(scan, energy)
        if peak is None:
            self._message('This peak was not found at enough points of the scan.')
            return
        # Its name is the energy where it is marked by itself, also if the user asks for the other side.
        energy = next(mark['energy'] for mark in peaks.marks(None, scan=scan) if mark['peak'] == peak)
        values = self._state['values']
        kept = self._range_of_peak(energy)
        # A second click on the same mark goes back to the recommended range.
        if kept is None or self._is_chosen(energy):
            chosen = peaks.recommend_range(peak_maps.chosen_side(scan, values), peak)
            kept = chosen.low, chosen.high
        values['track_energy'] = energy
        self._follow_position()
        self._set_range(*kept)

    def _follow_position(self):
        """Peak and Dip stay, as they say which side of the followed peak is shown."""
        values = self._state['values']
        if values['rc_feature'] not in ('peak', 'dip'): values['rc_feature'] = 'track'

    def _is_chosen(self, energy):
        chosen = self._state['values']['track_energy']
        return chosen is not None and abs(chosen - energy) < _SAME_PEAK

    def _range_of_peak(self, energy):
        return next(((low, high) for place, low, high in self._state['values']['peak_ranges'] if abs(place - energy) < _SAME_PEAK), None)

    def _keep_range(self):
        """The range in use belongs to the chosen peak."""
        values = self._state['values']
        energy = values['track_energy']
        if energy is None or values['auto_energy_window']: return
        values['peak_ranges'] = [row for row in values['peak_ranges'] if abs(row[0] - energy) >= _SAME_PEAK] + [
            [energy, values['energy_min'], values['energy_max']]]

    # PL. The range is typed, and stays the same for the next scan of this sample with this detector.

    def _pl_ranges(self):
        return known_ranges(self.settings)

    def _use_typed_range(self, data):
        values = self._state['values']
        shown = 'last_map_view' if values['view'] == 'slice' else 'view'
        if values['peak_method'] != 'range' and values[shown] in ('intensity', 'peak') and self._saved_figure is None and not self._state.get('reopened'):
            from ui_qt.quick.megasweep_state import change_view, new_state
            if shown == 'view': change_view(values, 'pl_both', new_state('PL')['values'])
            else: values[shown] = 'pl_both'
        if self._state.get('reopened') and values['view'] != 'pl_both': return
        values['peak_method'] = 'range'
        self._state['new_scan'] = False
        if data is not None and values['energy_min'] < values['energy_max']:
            import json
            ranges = self._pl_ranges()
            key = _range_key(data)
            ranges.pop(key, None)
            ranges[key] = values['energy_min'], values['energy_max']
            self.settings.setValue('quick/megasweep/pl_ranges', json.dumps(dict(list(ranges.items())[-200:])))

    def _pl_preview(self, cached, path, values):
        frame = self._state.get('preview_frame')

        def work(cancel):
            from core.megasweep.workflow import load_dataset
            data = cached if cached is not None else load_dataset(path, 'PL', values.get('x_column') or None, values.get('y_column') or None, retain_tables=False)
            if values['view'] == 'slice': values['view'] = values['last_map_view']
            return pl_point(data, values, frame, cancel.is_set)
        return work

    def _followed(self, preview):
        """Energy, height, and high and low place of the followed peak in the shown spectrum. None while it is searched.

        Then whether the peak is anywhere in the energy range, and whether its position is that of a dip.
        """
        found = self._peaks
        if found is None or found['scan'] is None or found['data'] is not preview.get('dataset'): return None
        from core.megasweep.peak_maps import chosen_side, tracked_values
        scan, frame = found['scan'], preview['frame']
        energies, heights, peak = tracked_values(scan, preview['parameters'], preview.get('scale', 1.))
        if peak is None: return *(float('nan'),) * 4, False, False
        return *map(float, (energies[frame], heights[frame], scan.high[peak, frame], scan.low[peak, frame])), True, bool(chosen_side(scan, preview['parameters']).dip[peak])

    def _draw_range(self):
        """The range as it is chosen, on the spectra that are shown."""
        if self._reflection_visible: self._render_reflection_preview()
        elif self._point_beside() is not None:
            self._measure_point()
            self._draw_marks()
            self._draw_spectrum()

    def _set_range(self, low, high):
        """Use this range for the maps. The spectra stay on the page while the maps are calculated behind them."""
        values, preview = self._state['values'], self._point_preview()
        if self._point_beside() is not None:  # The map beside the cut follows, the cut stays.
            if values['last_map_view'] not in RANGE_VIEWS: values['last_map_view'] = RANGE_VIEWS[0]
            values.update(energy_min=float(low), energy_max=float(high), auto_energy_window=False)
            self._keep_range()
            preview['parameters'].update({key: values[key] for key in ('energy_min', 'energy_max', 'track_energy', 'rc_feature')}, view=values['last_map_view'])
            self._draw_range()
            self._queue(immediate=True, force=True)
            return
        self._behind = True
        try:
            if values['view'] not in RANGE_VIEWS: self.setParameter('view', RANGE_VIEWS[0])
            values.update(energy_min=float(low), energy_max=float(high), auto_energy_window=False)
            self._keep_range()
            preview['parameters'].update({key: values[key] for key in ('view', 'energy_min', 'energy_max', 'track_energy', 'rc_feature')})
            self._queue(immediate=True)
        finally:
            self._behind = False
        self._render_reflection_preview()
