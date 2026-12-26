"""Marks of likely peaks on the reference spectra, and the energy range chosen with them."""
from threading import Event

RANGE_VIEWS = ('rc_p2p', 'rc_peak', 'rc_both')
_REACH = 6  # Pixels around a line that belong to it.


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

    def _request_peaks(self):
        """Search in the background, unless this scan was already searched with this reference."""
        preview = self._reflection_preview
        data = preview.get('dataset') if preview else None
        if data is None: return
        import numpy as np
        background = np.asarray(preview['background'], float)
        key = background.tobytes()
        if self._peaks is not None and self._peaks['data'] is data and self._peaks['key'] == key: return
        self._stop_peaks()
        found = self._peaks = data.get('_peaks')
        if found is not None and found['key'] == key: return
        found = self._peaks = dict(data=data, key=key, finder=None, scan=None)
        self._peak_cancel = cancel = Event()

        def search():
            from core.megasweep import peaks
            from core.megasweep.megasweep_analysis import compute_rc_spectra
            counts = data['Intensity']
            spectra = lambda frames: compute_rc_spectra(counts[frames], background)
            try:
                step = max(1, len(counts) // 300)
                found['finder'] = peaks.make_finder(data['energy'], spectra(slice(None, None, step)))
                if found['finder'] is None or cancel.is_set(): return
                self._peaksFound.emit(cancel, found)
                found['scan'] = peaks.track_peaks(data['energy'], spectra, data['x_data'], data['y_data'], intensity=counts,
                                                  background=background, cancelled=cancel.is_set)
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
        if found['scan'] is not None:
            # Kept with the scan, so that nothing is searched again on the next visit.
            found['data']['_peaks'] = found
        if self._reflection_visible:
            self._draw_marks()
            self._canvas.draw_idle()
        if found['scan'] is not None and self._pending_mark is not None:
            pending, self._pending_mark = self._pending_mark, None
            self._choose_mark(*pending)

    def _set_peak_marks(self, shown):
        if shown == self._show_marks: return
        self._show_marks = bool(shown)
        self.settings.setValue('quick/megasweep/peak_marks', self._show_marks)
        if self._reflection_visible and self._canvas:
            self._draw_marks()
            self._canvas.draw_idle()
        self.snapshotChanged.emit()

    def _draw_marks(self):
        for artist in self._mark_artists: artist.remove()
        self._mark_artists, self._marks = [], []
        preview, found = self._reflection_preview, self._peaks
        axes = self._canvas.figure.axes if self._canvas else ()
        if (not self._show_marks or not preview or len(axes) < 2 or found is None or found['finder'] is None
                or preview.get('dataset') is not found['data']): return
        from core.megasweep.peaks import marks
        self._marks = marks(found['finder'], preview['rc'], found['scan'], preview['frame'])
        ax, color = axes[1], self._palette.get('text', '#172b4d')
        limits, last, level = ax.get_xlim(), None, 0
        for mark in self._marks:
            alpha = .9 if mark['certain'] else .35
            line = ax.axvline(mark['energy'], color=color, alpha=alpha, linewidth=1)
            place = ax.transData.transform((mark['energy'], 0))[0]
            level = (level + 1) % 3 if last is not None and place - last < 13 * self._canvas.device_pixel_ratio else 0
            last = place
            text = ax.annotate(f"{mark['energy']:.3f} eV", (mark['energy'], .98 - .31 * level), xycoords=ax.get_xaxis_transform(),
                               xytext=(-1, 0), textcoords='offset points', rotation=90, ha='right', va='top', fontsize=8,
                               color=color, alpha=alpha, annotation_clip=True)
            text.set_in_layout(False)
            self._mark_artists += [line, text]
        ax.set_xlim(limits)

    def _mark_at(self, event):
        ax = self._canvas.figure.axes[1]
        if event.inaxes is not ax or not self._marks: return None
        off = lambda mark: abs(ax.transData.transform((mark['energy'], 0))[0] - event.x)
        nearest = min(self._marks, key=off)
        return nearest if off(nearest) <= _REACH * self._canvas.device_pixel_ratio else None

    def _edge_at(self, event):
        ax = self._canvas.figure.axes[1]
        if event.inaxes is not ax or self._range_span is None: return None
        left = self._range_span.get_x()
        edges = left, left + self._range_span.get_width()
        off = [abs(ax.transData.transform((edge, 0))[0] - event.x) for edge in edges]
        return edges[int(off[0] > off[1])] if min(off) <= _REACH * self._canvas.device_pixel_ratio else None

    def _can_choose_range(self):
        return (self._reflection_visible and self._reflection_preview and 'parameters' in self._reflection_preview
                and len(self._canvas.figure.axes) > 1 and not (self._busy and self._operation == 'export')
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
            if self._range_drag: self._render_reflection_preview()
            self._range_drag = None
        ax = self._canvas.figure.axes[1] if len(self._canvas.figure.axes) > 1 else None
        if self._pressed and self._pressed[1] is not None and (
                self._range_drag or abs(event.x - self._pressed[0]) > 3 * self._canvas.device_pixel_ratio):
            left = self._range_span.get_x()
            edges = self._range_drag or (left, left + self._range_span.get_width())
            fixed = edges[1] if self._pressed[1] == edges[0] else edges[0]
            moved = float(ax.transData.inverted().transform((event.x, event.y))[0])
            energy = self._reflection_preview['energy']
            moved = min(max(moved, float(energy.min())), float(energy.max()))
            self._pressed = self._pressed[0], moved, None
            self._range_drag = tuple(sorted((fixed, moved)))
            self._range_span.set_x(self._range_drag[0])
            self._range_span.set_width(self._range_drag[1] - self._range_drag[0])
            self._canvas.draw_idle()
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
            self._choose_mark(mark['center'], self._reflection_preview['frame'])

    def _choose_mark(self, center, frame):
        """Fill in the range of this peak once. Whatever is entered later stays."""
        found = self._peaks
        if found is None or found['finder'] is None or not self._can_choose_range(): return
        if found['scan'] is None:
            self._pending_mark = center, frame
            return
        import numpy as np
        from core.megasweep import peaks
        from core.megasweep.megasweep_analysis import compute_rc_spectra
        scan = found['scan']
        off = np.abs(scan.energies[:, frame] - center) if len(scan.energies) else np.array([np.nan])
        if np.isfinite(off).any() and np.nanmin(off) < 5e-4:
            chosen = peaks.recommend_range(scan, int(np.nanargmin(off)))
        else:
            data = found['data']
            background = np.frombuffer(found['key'], float)
            chosen = peaks.single_range(found['finder'], compute_rc_spectra(data['Intensity'][frame], background), center)
        if chosen.high > chosen.low: self._set_range(chosen.low, chosen.high)

    def _set_range(self, low, high):
        """Use this range for the maps. The spectra stay on the page while the maps are calculated behind them."""
        values, preview = self._state['values'], self._reflection_preview
        self._behind = True
        try:
            if values['view'] not in RANGE_VIEWS: self.setParameter('view', RANGE_VIEWS[0])
            values.update(energy_min=float(low), energy_max=float(high), auto_energy_window=False)
            preview['parameters'].update({key: values[key] for key in ('view', 'energy_min', 'energy_max')})
            self._queue(immediate=True)
        finally:
            self._behind = False
        self._render_reflection_preview()
