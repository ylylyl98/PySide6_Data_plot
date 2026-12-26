"""Agg-only plot presentation for Megasweep Quick."""
from ui_qt.quick.megasweep_peaks import RANGE_VIEWS


def auto_map_limits(result):
    """Keep two display scalars for the lifetime of one analysis result."""
    # Every analysis publishes a fresh result, including reprocessing a file
    # with different parameters. Display-only edits leave its grid unchanged.
    if '_auto_map_limits' not in result:
        from core.megasweep.megasweep_analysis import resolve_color_limits
        result['_auto_map_limits'] = resolve_color_limits(result['z'], spectral_slice=result['kind'] == 'slice')
    return result['_auto_map_limits']


def maps_of(result):
    """The one map of a result, or both that are shown together."""
    return (result, result['second']) if 'second' in result else (result,)


NO_VALUE = '#e5e7eb'


def draw_map(ax, result, **colors):
    import numpy as np
    from core.megasweep.figure_text import write_empty_note
    write_empty_note(ax, result)
    from matplotlib import colormaps
    z = np.asarray(result['z'])
    if 'cmap' in colors:  # Points without a value are light grey, as in the saved picture.
        colors['cmap'] = colormaps[colors['cmap']].with_extremes(bad=NO_VALUE)
    if z.ndim == 1:
        return ax.scatter(result['x'], result['y'], c=z, **colors)
    return ax.pcolormesh(result['x'], result['y'], z, shading='auto', **colors)


def shown_limits(values, axis):
    """The limits of the drawn axes, as an export records them."""
    limits = {}
    for name, bounds in (('x', axis.get_xlim()), ('y', axis.get_ylim())):
        first, last = map(float, bounds)
        limits.update({name + '_auto': False, name + '_reverse': first > last,
                       name + 'min': min(first, last), name + 'max': max(first, last)})
    return dict(values, **limits)


def undrawn_limits(values, result):
    """:func:`shown_limits` of a map that is saved without being shown."""
    from matplotlib.figure import Figure
    ax = Figure().add_subplot(111)
    draw_map(ax, result)
    for name, setter in (('x', ax.set_xlim), ('y', ax.set_ylim)):
        if not values[name + '_auto']:
            setter(values[name + 'min'], values[name + 'max'])
    ax.xaxis.set_inverted(values['x_reverse'])
    ax.yaxis.set_inverted(values['y_reverse'])
    return shown_limits(values, ax)


# The cut, on the map and where it is drawn itself.
CUT_COLOR = '#0b9e4f'


def _cut_places(figure, pair=False):
    """The map beside its cut, or above it in a narrow window. Two maps bring a curve each beside the cut."""
    width, height = figure.get_size_inches()
    wide = width >= height
    if wide:
        grid = figure.add_gridspec(1, 2, width_ratios=(2, 3))
    else:
        grid = figure.add_gridspec(2, 1, height_ratios=(2, 3))
    if not pair: return [grid[0]], [grid[1]]
    maps = grid[0].subgridspec(*((2, 1) if wide else (1, 2)))
    cut = grid[1].subgridspec(1, 3, width_ratios=(5, 1.3, 1.3))
    return [maps[0], maps[1]], [cut[0], cut[1], cut[2]]


def _pair_places(figure):
    """Two maps side by side, or one above the other in a narrow window."""
    width, height = figure.get_size_inches()
    grid = figure.add_gridspec(*((1, 2) if width >= 1.25 * height else (2, 1)))
    return grid[0], grid[1]


class _LinkedPointer:
    """Shows on each of two maps where the pointer is on the other one."""

    def __init__(self, canvas, axes):
        self.canvas, self.axes, self._kept, self._shown = canvas, axes, None, False
        self._marks = [ax.plot([], [], marker='+', markersize=15, markeredgewidth=1.6, color=CUT_COLOR, animated=True,
                               scalex=False, scaley=False)[0] for ax in axes]
        self._events = [canvas.mpl_connect('draw_event', self._keep), canvas.mpl_connect('motion_notify_event', self._move),
                        canvas.mpl_connect('figure_leave_event', self._move)]

    def _keep(self, event):
        self._kept, self._shown = self.canvas.copy_from_bbox(self.canvas.figure.bbox), False

    def _move(self, event):
        on = getattr(event, 'inaxes', None)
        if self._kept is None or on not in self.axes and not self._shown: return
        self.canvas.restore_region(self._kept)
        self._shown = on in self.axes
        if self._shown:
            other = self.axes[0] if on is self.axes[1] else self.axes[1]
            mark = self._marks[self.axes.index(other)]
            mark.set_data([event.xdata], [event.ydata])
            other.draw_artist(mark)
        self.canvas.blit(self.canvas.figure.bbox)

    def close(self):
        for event in self._events: self.canvas.mpl_disconnect(event)


class _CutMap:
    """The map on which a cut is chosen, or both that belong together, with its line."""

    def __init__(self, axes, result, weights, cmaps):
        from matplotlib import patheffects
        self.axes, self.weights = axes, weights
        self._lines = []
        for ax, part, cmap in zip(axes, maps_of(result), cmaps):
            low, high = auto_map_limits(part)
            draw_map(ax, part, cmap=cmap, vmin=low, vmax=high)
            ax.set(xlabel=part['x_label'], ylabel=part['y_label'])
            if len(axes) > 1: ax.set_title(part['signal_label'], fontsize=10)
            ax.set_navigate(False)
            self._limits = ax.get_xlim(), ax.get_ylim()
            self._lines += ax.plot([], [], color=CUT_COLOR, linewidth=2, scalex=False, scaley=False,
                                   path_effects=[patheffects.withStroke(linewidth=4, foreground='white')])

    def show(self, value):
        (a, b), (x, y) = self.weights, self._limits
        if abs(b) * abs(y[1] - y[0]) >= abs(a) * abs(x[1] - x[0]):
            y = [(value - a * edge) / b for edge in x]
        else:
            x = [(value - b * edge) / a for edge in y]
        for line in self._lines: line.set_data(x, y)

    def value(self, event):
        ax = event.inaxes if event.inaxes in self.axes else self.axes[0]
        x, y = ax.transData.inverted().transform((event.x, event.y))
        return float(self.weights[0] * x + self.weights[1] * y)


class MegasweepPlotMixin:
    _drawn = None, None  # The result on the canvas and its axes.
    _drawn_limits = ()
    _cut_map = None
    _pair_axes = ()  # The two maps that are shown together.
    _pointer = None
    _cut_curves = ()
    _cut_drag = False
    _cut_hand = False
    _spectra_zoom = None, None  # The scan and the energies that are shown of its spectra, if not all.

    def _need_canvas(self):
        if self._canvas is not None: return
        from matplotlib.figure import Figure
        from matplotlib.backend_bases import NavigationToolbar2
        from ui_qt.quick.plot_surface import QuickFigureCanvas
        self._canvas = QuickFigureCanvas(Figure(figsize=(9, 6), dpi=100, layout='constrained'))
        self._navigation = NavigationToolbar2(self._canvas)
        self.plotBackendChanged.emit()
        for name, act in (('button_press_event', self._press_cut), ('motion_notify_event', self._drag_cut),
                          ('button_release_event', self._release_cut), ('resize_event', self._place_cut),
                          ('button_press_event', self._press_range), ('motion_notify_event', self._move_range),
                          ('button_release_event', self._release_range)):
            self._canvas.mpl_connect(name, act)

    def _clear_figure(self):
        self._cut_map, self._pair_axes, self._cut_curves = None, (), ()
        if self._pointer is not None: self._pointer.close()
        self._pointer = None
        zoom = self._spectra_zoom
        self._canvas.figure.clear()
        self._spectra_zoom = zoom  # Clearing also resets the energies of the old axes.
        self._navigation.update()  # Home and Back belong to the axes that are gone.

    def _map_axes(self, prefix=''):
        """The axes of the map or cut, or of the second map beside it."""
        axes = self._canvas.figure.axes if self._canvas else ()
        if not prefix: return axes[0] if axes else None
        return self._pair_axes[1] if self._pair_axes else None

    def _add_cut_map(self, places):
        """The map of the scan with the line of the shown cut."""
        result, values = self._result, self._state['values']
        beside = result.get('_map_of_cut')
        data = self._cached_dataset(self._state['source'], self._mode)
        if beside is None or data is None: return
        from core.megasweep.workflow import cut_weights
        used = result['parameters']
        weights = cut_weights(data, used, bool(beside['parameters']['transformed']))
        axes = [self._canvas.figure.add_subplot(place) for place in places]
        self._cut_map = _CutMap(axes, beside, weights, (values['cmap'], values['cmap']))
        self._cut_map.show(used['cut_value'])

    def _move_cut_line(self):
        """The line answers at once. The cut follows when it is calculated."""
        if self._cut_map is not None and self._steps_slice():
            self._cut_map.show(self._state['values']['cut_value'])
            self._canvas.draw_idle()

    def _choose_cut(self, event):
        value = self._cut_map.value(event)
        self.setParameter('cut_value', value)
        beside, data = self._result.get('_map_of_cut'), self._cached_dataset(self._state['source'], self._mode)
        if beside is not None and data is not None and self._mode != 'Transport' and event.inaxes in self._cut_map.axes:
            # The other coordinates go on from this very place.
            from core.megasweep.workflow import scan_point
            self._state['cut_point'] = scan_point(data, beside['parameters'], event.xdata, event.ydata, bool(beside['parameters']['transformed']))

    def _press_cut(self, event):
        if event.button == 1 and self._cut_map is not None and event.inaxes in self._cut_map.axes and self._can_step():
            self._cut_drag = True
            self._choose_cut(event)

    def _drag_cut(self, event):
        from matplotlib.backend_tools import Cursors
        if self._cut_drag and 1 not in (getattr(event, 'buttons', None) or ()):
            self._cut_drag = False  # Released outside the window.
        if self._cut_drag and self._cut_map is not None and self._can_step():
            self._choose_cut(event)
        hand = self._cut_drag or self._cut_map is not None and event.inaxes in self._cut_map.axes
        if hand != self._cut_hand:
            self._cut_hand = hand
            self._canvas.set_cursor(Cursors.HAND if hand else Cursors.POINTER)

    def _release_cut(self, event):
        if event.button == 1: self._cut_drag = False

    def _place_cut(self, event):
        figure = self._canvas.figure
        if figure._suptitle: self._fit_title(figure, self._title)
        self._fit_labels(figure)
        if self._pair_axes:
            for ax, place in zip(self._pair_axes, _pair_places(figure)): ax.set_subplotspec(place)
            self._fit_pair_titles()
        if self._cut_map is None: return
        places, cut_places = _cut_places(figure, len(self._cut_map.axes) > 1)
        for ax, place in zip((*self._cut_map.axes, figure.axes[0], *self._cut_curves), (*places, *cut_places)):
            ax.set_subplotspec(place)

    def _map_color_limits(self, prefix=''):
        values = self._state['values']
        if values[prefix + 'color_auto']:
            return auto_map_limits(self._result['second'] if prefix else self._result)
        return values[prefix + 'vmin'], values[prefix + 'vmax']

    def _fit_title(self, fig, title):
        """The conditions stay on one line if they fit, also after the window was resized."""
        from core.megasweep.figure_text import fit_title
        self._title = title
        if title: fit_title(fig._suptitle or fig.suptitle(''), title, .98 * fig.bbox.width, size=11, smallest=8, lines=3)

    @staticmethod
    def _fit_labels(figure):
        from core.megasweep.figure_text import fit_axis_labels
        fit_axis_labels(figure, smallest=8, lines=3)

    def _fit_pair_titles(self):
        """Each map has half of the page for its name and its color scale."""
        from core.megasweep.figure_text import fit_title
        for ax, part in zip(self._pair_axes, maps_of(self._result)):
            fit_title(ax.title, part['quantity'], .38 * ax.figure.bbox.width, size=11, smallest=8, lines=3)

    def _draw_second(self, fig, ax, place):
        """The other quantity beside the map. Both share their axes, so zoom and limits are the same."""
        values, second = self._state['values'], self._result['second']
        other = fig.add_subplot(place, sharex=ax, sharey=ax)
        low, high = self._map_color_limits('second_')
        image = draw_map(other, second, cmap=values['second_cmap'], vmin=low, vmax=high)
        fig.colorbar(image, ax=other, label=second.get('signal_label', ''))
        other.set(xlabel=second.get('x_label', ''), ylabel=second.get('y_label', ''))
        self._pair_axes = ax, other
        self._fit_pair_titles()
        self._fit_title(fig, self._result['conditions'])
        self._pointer = _LinkedPointer(self._canvas, (ax, other))

    def _draw_curves(self, fig, ax, places):
        """What both maps say along the cut, each on its own axis."""
        curves = []
        for place, (values, label) in zip(places, self._result['_curves']):
            side = fig.add_subplot(place, sharey=ax)
            side.plot(values, self._result['data']['axis_values'], '.-', color=CUT_COLOR, markersize=3, linewidth=1)
            side.set_xlabel(label.replace('Tracked RC ', 'Tracked RC\n').replace(' (', '\n('), fontsize=9)
            side.tick_params(labelleft=False, labelsize=8)
            side.locator_params(axis='x', nbins=2)
            curves.append(side)
        self._cut_curves = curves

    def _render(self):
        if self._closed or not self._current(): return
        try:
            self._need_canvas()
            fig = self._canvas.figure
            self._clear_figure()
            fig.set_facecolor(self._palette.get('inset', '#ffffff'))
            result = self._result
            values = self._state['values']
            beside = result.get('_map_of_cut') is not None
            pair = 'second' in result
            places, cut_places = (_cut_places(fig, '_curves' in result) if beside else
                                  (_pair_places(fig),) * 2 if pair else (None, [111]))
            ax = fig.add_subplot(cut_places[0])
            if result.get('kind') in ('curve', 'line'):
                ax.plot(result['x'], result.get('values', result.get('y')), color=CUT_COLOR if beside else None)
            else:
                low, high = self._map_color_limits()
                image = draw_map(ax, result, cmap=values['cmap'], vmin=low, vmax=high)
                fig.colorbar(image, ax=ax, label=result.get('signal_label', ''))
            ax.set(xlabel=result.get('x_label', ''), ylabel=result.get('y_label', ''))
            title = result.get('title', '')
            if beside:
                self._fit_title(fig, title)
                if '_curves' in result: self._draw_curves(fig, ax, cut_places[1:])
                self._add_cut_map(places)
            elif not pair:
                self._fit_title(fig, title)
            if pair: self._draw_second(fig, ax, places[1])
            if not values['x_auto']: ax.set_xlim(values['xmin'], values['xmax'])
            if not values['y_auto']: ax.set_ylim(values['ymin'], values['ymax'])
            ax.xaxis.set_inverted(values['x_reverse'])
            ax.yaxis.set_inverted(values['y_reverse'])
            self._style_axes(fig)
            self._fit_labels(fig)
            self._drawn = result, ax
            self._canvas.draw_idle()
            ax.callbacks.connect('xlim_changed', self._notify_map_axis_limits)
            ax.callbacks.connect('ylim_changed', self._notify_map_axis_limits)
            self.plotLimitsChanged.emit()
        except Exception as exc:
            self._message('Plot: ' + str(exc), error=True)

    def _notify_map_axis_limits(self, axis):
        if self._closed or self._reflection_visible or not self._current() or self._canvas is None:
            return
        axes = self._canvas.figure.axes
        if axes and axes[0] is axis:
            self.plotLimitsChanged.emit()

    def plotAction(self, action):
        if action in ('home', 'back', 'forward', 'pan', 'zoom') and self._navigation:
            getattr(self._navigation, action)()
            self._plot_tool = str(self._navigation.mode.name).lower() if self._navigation.mode else ''
            self.snapshotChanged.emit()

    def _render_reflection_preview(self):
        if self._closed or not self._reflection_preview: return
        try:
            self._need_canvas()
            self._range_span = None
            self._mark_artists = []
            self._clear_figure()
            fig = self._canvas.figure; fig.set_facecolor(self._palette.get('inset', '#ffffff'))
            data = self._reflection_preview; x = data['energy']
            if 'background' not in data:
                self._draw_pl_spectrum(fig, data)
                return
            top, bottom = fig.subplots(2, 1, sharex=True)
            top.plot(x, data['raw'], label='Measured')
            top.plot(x, data['background'], label='Reference')
            if data.get('scale', 1.) != 1.:
                top.plot(x, data['scaled_background'], label=f"Scaled reference (×{data['scale']:.5g})")
            top.legend(); top.set_ylabel('Intensity')
            bottom.plot(x, data['rc']); bottom.set(xlabel='Energy (eV)', ylabel='Reflection contrast')
            title = 'Sample spectrum'
            if 'dataset' in data:
                from core.megasweep.workflow import rc_map_labels
                if data['parameters']['view'] in ('rc_p2p', 'rc_energy', 'rc_peak', 'rc_both'):
                    both = data['parameters']['view'] == 'rc_both'
                    peak = self._followed(data) if data['parameters']['view'] == 'rc_peak' else None
                    metric, _ = rc_map_labels(dict(data['parameters'], view='rc_p2p') if both else data['parameters'], bool(peak and peak[5]))
                    title = f'{metric} · {title}'
                title += self._place_of(data)
                self._mark_rc_measurement(bottom, data)
            self._fit_title(fig, title)
            self._style_axes(fig)
            self._draw_marks()
            self._follow_energies(data)
            self._canvas.draw_idle()
        except Exception as exc: self._message('Preview: ' + str(exc), error=True)

    def _follow_energies(self, data):
        """Fit the heights of the spectra to the energies that are shown.

        The energies stay when the same scan is drawn again, for example at another point. Home shows all of them.
        """
        import numpy as np
        axes, scan = list(self._canvas.figure.axes), data.get('dataset')
        ends = np.nanmin(data['energy']), np.nanmax(data['energy'])
        whole = [ax.get_ylim() for ax in axes]
        curves = [[(line.get_xdata(), line.get_ydata()) for line in ax.lines if np.array_equal(line.get_xdata(), data['energy'])] for ax in axes]
        fitting = False

        def fit(changed):
            nonlocal fitting
            if fitting: return
            fitting = True
            try:
                low, high = sorted(changed.get_xlim())
                everything = low <= ends[0] and high >= ends[1]
                self._spectra_zoom = (None, None) if everything else (scan, changed.get_xlim())
                for ax, limits, lines in zip(axes, whole, curves):
                    if not everything:
                        shown = np.concatenate([y[(x >= low) & (x <= high) & np.isfinite(y)] for x, y in lines])
                        if not shown.size: continue
                        room = .05 * np.ptp(shown) or .05 * abs(shown[0]) or 1.
                        limits = shown.min() - room, shown.max() + room
                    ax.set_ylim(limits)
            finally:
                fitting = False
        kept, energies = self._spectra_zoom
        self._navigation.push_current()
        for ax in axes:
            for name in ('xlim_changed', 'ylim_changed'): ax.callbacks.connect(name, fit)
        if kept is not None and kept is scan:
            axes[0].set_xlim(energies)
            self._navigation.push_current()

    @staticmethod
    def _place_of(data):
        from core.megasweep.axis_names import axis_decimals, axis_text
        from core.megasweep.megasweep_analysis import display_axis_name
        scan = data['dataset']
        x_name, y_name = (display_axis_name(scan[f'{axis}_name']) for axis in ('x', 'y'))
        x, y = (axis_text(data[axis], axis_decimals(scan[axis + '_data'])) for axis in ('x', 'y'))
        return f" · {x_name} = {x}, {y_name} = {y}"

    def _draw_pl_spectrum(self, fig, data):
        ax = fig.add_subplot(111)
        x, params = data['energy'], data['parameters']
        ax.plot(x, data['highest'], color='#9aa5b1', linewidth=1, label='Highest of the scan')
        ax.plot(x, data['raw'], linewidth=1.2, label='This point')
        ax.axhline(data['baseline'], color='gray', linestyle='--', linewidth=.8, label='Baseline')
        if params['view'] in ('intensity', 'pl_both') or params['peak_method'] == 'range':
            from ui_qt.quick.megasweep_range_text import RangeNumbers
            ax.add_artist(RangeNumbers(ax.axvspan(*sorted((params['energy_min'], params['energy_max'])), alpha=.10)))
        ax.set_xlim(x.min(), x.max())
        ax.set(xlabel='Energy (eV)', ylabel='Intensity')
        ax.legend()
        self._fit_title(fig, 'Sample spectrum' + self._place_of(data))
        self._style_axes(fig)
        self._draw_marks()
        self._follow_energies(data)
        self._canvas.draw_idle()

    def _mark_rc_measurement(self, ax, preview):
        import numpy as np
        from core.megasweep.megasweep_analysis import compute_rc_at_energy_map, compute_rc_peak_position
        from core.megasweep.figure_text import empty_note
        from core.megasweep.peak_maps import follows_peak, follows_position
        params = preview['parameters']
        view = params['view']
        energy = preview['energy']
        rc = preview['rc']
        if view == 'rc_energy':
            target = params['energy_target']
            ax.axvline(target, linestyle='--', color='gray')
            if energy.min() <= target <= energy.max() and np.isfinite(energy).sum() >= 2:
                value = compute_rc_at_energy_map(rc[None, :], energy, target)[0]
                ax.plot(target, value, 'o', label=f'{target:.5g} eV · RC {value:.5g}')
                ax.legend()
            else:
                ax.set_title('Target energy outside usable spectrum')
            return
        if view not in RANGE_VIEWS:
            return
        lo, hi = sorted((params['energy_min'], params['energy_max']))
        self._range_span = ax.axvspan(lo, hi, alpha=0.10)
        from ui_qt.quick.megasweep_range_text import RangeNumbers
        ax.add_artist(RangeNumbers(self._range_span))
        indices = np.flatnonzero((energy >= lo) & (energy <= hi) & np.isfinite(rc))
        if not len(indices):
            ax.set_title('No valid RC in the selected window')
            return
        peak = self._followed(preview) if follows_peak(params) else None
        missing = 'The peak was not found here' if peak is None or peak[4] else empty_note(dict(diagnostics=dict(tracked_points=0), parameters=params))
        if view != 'rc_peak' and params['p2p_mode'] == 'peak':
            if peak is not None and np.isfinite(peak[1]):
                for place, marker, label in ((peak[3], 'v', 'Minimum'), (peak[2], '^', 'Maximum')):
                    ax.plot(place, np.interp(place, energy, rc) if energy[0] < energy[-1] else np.interp(place, energy[::-1], rc[::-1]),
                            marker, label=label)
                ax.set_title(f'Peak-to-peak RC of the peak = {peak[1]:.5g}')
                ax.legend()
            elif peak is not None and np.isfinite(peak[0]): ax.set_title('The height of the peak is not known here')
            elif peak is not None: ax.set_title(missing)
        elif view != 'rc_peak':
            low = indices[np.argmin(rc[indices])]
            high = indices[np.argmax(rc[indices])]
            ax.plot(energy[low], rc[low], 'v', label='Minimum')
            ax.plot(energy[high], rc[high], '^', label='Maximum')
            ax.set_title(f'Peak-to-peak RC = {rc[high] - rc[low]:.5g}')
            ax.legend()
        if view != 'rc_p2p' and follows_position(params):
            if peak is not None and np.isfinite(peak[0]):
                order = slice(None, None, 1 if energy[0] < energy[-1] else -1)
                ax.plot(peak[0], np.interp(peak[0], energy[order], rc[order]), 'o', label=f'{"Dip" if peak[5] else "Peak"} at {peak[0]:.5f} eV')
                ax.legend()
            elif peak is not None and missing not in ax.get_title():
                ax.set_title(f'{ax.get_title()} · {missing}'.removeprefix(' · '))
        elif view != 'rc_p2p':
            position, value = compute_rc_peak_position(energy, rc, lo, hi, params['sg_window'],
                                                       params['sg_poly'], params['rc_feature'])
            if np.isfinite(position):
                ax.plot(position, value, 'o', label=f'Feature at {position:.5g} eV')
                ax.legend()
            else:
                ax.set_title(f'{ax.get_title()} · No feature found in the selected window'.removeprefix(' · '))

    def _style_axes(self, figure):
        from core.megasweep.figure_text import plain_text
        plain_text(figure)
        text = self._palette.get('text', '#172b4d'); background = self._palette.get('inset', '#ffffff')
        for ax in figure.axes:
            ax.set_facecolor(background)
            ax.tick_params(colors=text)
            ax.xaxis.label.set_color(text); ax.yaxis.label.set_color(text); ax.title.set_color(text)
            framed = self._cut_map is not None and ax is figure.axes[0]
            for spine in ax.spines.values():
                spine.set_color(CUT_COLOR if framed else text)
                if framed: spine.set_linewidth(2)
            legend = ax.get_legend()
            if legend:
                for label in legend.get_texts(): label.set_color(text)
                legend.get_frame().set_facecolor(background)
        if figure._suptitle: figure._suptitle.set_color(text)
