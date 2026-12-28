"""Agg-only plot presentation for Megasweep Quick."""
from contextlib import contextmanager

from ui_qt.quick.megasweep_colors import ColorCorner
from ui_qt.quick.megasweep_peaks import RANGE_VIEWS, place_decimals, take_frame
from ui_qt.quick.megasweep_state import has_whole_heights
from ui_qt.quick.partial_draw import PartialDraw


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


def map_colors(cmap, low, high, log):
    """The colors of a map and what they stand for."""
    from matplotlib import colormaps
    from matplotlib.colors import Normalize
    if log:
        from core.megasweep.megasweep_analysis import LOG_NOT_POSITIVE, color_norm
        return dict(cmap=colormaps[cmap].with_extremes(bad=LOG_NOT_POSITIVE), norm=color_norm(low, high, True))
    # Points without a value are light grey, as in the saved picture.
    return dict(cmap=colormaps[cmap].with_extremes(bad=NO_VALUE), norm=Normalize(low, high))


def draw_map(ax, result, *, log=False, **colors):
    import numpy as np
    from core.megasweep.figure_text import write_empty_note
    write_empty_note(ax, result)
    z = np.asarray(result['z'])
    if 'cmap' in colors: colors = map_colors(colors['cmap'], colors['vmin'], colors['vmax'], log)
    if z.ndim == 1:
        return ax.scatter(result['x'], result['y'], c=z, **colors)
    mesh = ax.pcolormesh(result['x'], result['y'], z, shading='auto', **colors)
    if whole := (result.get('_whole') or {}).get('x'):
        ax.dataLim.intervalx = whole  # Automatic energies are those with values.
        mesh.sticky_edges.x[:] = whole
        ax.autoscale_view()
    return mesh


def name_axis(label, text):
    """Another name for this axis, in the size that it had before it was fitted. The same name stays as it is."""
    whole, _, size = getattr(label, '_before_fit', (None, None, None))
    if whole == text: return
    label.set_text(text)
    if size: label.set_fontsize(size)


@contextmanager
def kept_range(ax):
    """What marks an energy says nothing about where the spectrum has values."""
    before = ax.dataLim.get_points().copy()
    try: yield
    finally: ax.dataLim.set_points(before)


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


def _point_places(figure, maps, curves, spectrum):
    """The maps, the cut with its curves close beside it, and the spectrum of one point under the cut in the same column.

    Returns the places, that of an upright color scale, and whether the corner under the curves is free for the colors.
    """
    width, height = figure.get_size_inches()
    heights = (4, 3) if height >= 5 else (3, 2)  # On a small screen the cut needs the room.
    if maps and width < height:
        rows = figure.add_gridspec(2, 1, height_ratios=(3, 7 if spectrum else 4))
        places, right, curves, room = rows[0].subgridspec(1, maps), rows[1], 0, width
        places = [places[0, i] for i in range(maps)]
    elif maps:
        columns = figure.add_gridspec(1, 2, width_ratios=(2, 3.4))
        places, right, room = columns[0].subgridspec(maps, 1), columns[1], .63 * width
        places = [places[i] for i in range(maps)]
    else: places, right, room = [], figure.add_gridspec(1, 1)[0], width
    corner = bool(curves and spectrum)
    # The curves are as wide as the colors under them need it.
    beside = min(.45, max(.3, 2.6 / room)) * 5 / (1 - min(.45, max(.3, 2.6 / room))) if curves else 0
    ratios = [5, *[beside / max(1, curves)] * curves, *([] if corner else [.16])]
    grid = right.subgridspec(1 + spectrum, len(ratios), width_ratios=ratios, **(dict(height_ratios=heights) if spectrum else {}))
    return (places, grid[0, 0], [grid[0, 1 + i] for i in range(curves)], grid[1, 0] if spectrum else None,
            None if corner else grid[0, len(ratios) - 1], corner)


def _short_numbers(axis, values, label):
    """Sums of counts are long numbers. Their power of ten stands in the name, where it covers nothing."""
    import numpy as np
    largest = np.nanmax(np.abs(values)) if np.isfinite(values).any() else 0
    power = int(np.floor(np.log10(largest))) if largest else 0
    if abs(power) < 4: return label
    axis.set_major_formatter(lambda value, _: f'{value / 10. ** power:g}')
    name, comma, rest = label.partition(',')
    return f"{name} (×10{str(power).translate(str.maketrans('-0123456789', '⁻⁰¹²³⁴⁵⁶⁷⁸⁹'))}){comma}{rest}"


def _title_in_gap(ax, free):
    """The title takes no room of its own while the names of the curves leave a gap for it."""
    def tightbbox(*args, measure=ax.get_tightbbox, **more):
        shown = ax.title.get_visible()
        ax.title.set_visible(shown and not free())
        try: return measure(*args, **more)
        finally: ax.title.set_visible(shown)
    ax.get_tightbbox = tightbbox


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

    def __init__(self, axes, result, weights, cmaps, logs):
        from matplotlib import patheffects
        self.axes, self.weights, self.result, self.colors = axes, weights, result, (cmaps, logs)
        self._lines, self._dots = [], []
        for ax, part, cmap, log in zip(axes, maps_of(result), cmaps, logs):
            low, high = auto_map_limits(part)
            draw_map(ax, part, cmap=cmap, vmin=low, vmax=high, log=log)
            ax.set(xlabel=part['x_label'], ylabel=part['y_label'])
            if part['mode'] == 'PL': ax.set_title(part.get('quantity', part['signal_label']), fontsize=10)
            elif len(axes) > 1: ax.set_title(part['signal_label'], fontsize=10)
            ax.set_navigate(False)
            self._limits = ax.get_xlim(), ax.get_ylim()
            self._lines += ax.plot([], [], color=CUT_COLOR, linewidth=2, scalex=False, scaley=False,
                                   path_effects=[patheffects.withStroke(linewidth=4, foreground='white')])

    def recolor(self, cmaps, logs):
        """Whether these are other colors than before."""
        if self.colors == (cmaps, logs): return False
        self.colors = cmaps, logs
        for ax, part, cmap, log in zip(self.axes, maps_of(self.result), cmaps, logs):
            ax.collections[0].set(**map_colors(cmap, *auto_map_limits(part), log))
        return True

    def moving(self):
        """What moves with each click, each with its axes."""
        return [*zip(self.axes, self._lines), *zip(self.axes, self._dots)]

    def show(self, value):
        (a, b), (x, y) = self.weights, self._limits
        if abs(b) * abs(y[1] - y[0]) >= abs(a) * abs(x[1] - x[0]):
            y = [(value - a * edge) / b for edge in x]
        else:
            x = [(value - b * edge) / a for edge in y]
        for line in self._lines: line.set_data(x, y)

    def mark(self, x, y):
        """The point of the shown spectrum."""
        if self._dots:
            for dot in self._dots: dot.set_data([x], [y])
            return
        self._dots = [ax.plot([x], [y], 'o', color='white', markeredgecolor=CUT_COLOR, markeredgewidth=2, markersize=8,
                              scalex=False, scaley=False)[0] for ax in self.axes]

    def value(self, event):
        ax = event.inaxes if event.inaxes in self.axes else self.axes[0]
        x, y = ax.transData.inverted().transform((event.x, event.y))
        return float(self.weights[0] * x + self.weights[1] * y)


class MegasweepPlotMixin:
    _drawn = None, None  # The result on the canvas and its axes.
    _drawn_limits = ()
    _refreshing = False
    _cut_map = None
    _pair_axes = ()  # The two maps that are shown together.
    _pointer = None
    _cut_curves = ()
    _cut_drag = False
    _point = None  # The spectrum of one point beside its cut, with what moves when another point is chosen.
    _color_hand = False
    _color_room = False  # The next cut most likely has the same room for the distribution.
    _corner = {}  # The room for the fields of the colors.
    _show_spectrum = True  # Under the cut. Folded away, the cut has its room.
    _cut_hand = False
    _clicked = False  # A click or a step is answered at once. A drag waits for the last value.
    _spectra_zoom = None, None  # The scan and the energies that are shown of its spectra, if not all.

    def _need_canvas(self):
        if self._canvas is not None: return
        from matplotlib.figure import Figure
        from matplotlib.backend_bases import NavigationToolbar2
        from ui_qt.quick.plot_surface import QuickFigureCanvas
        self._canvas = QuickFigureCanvas(Figure(figsize=(9, 6), dpi=100, layout='constrained'))
        self._navigation = NavigationToolbar2(self._canvas)
        self._canvas.parts = PartialDraw(self._canvas, self._moving)
        self.plotBackendChanged.emit()
        for name, act in (('button_press_event', self._press_cut), ('motion_notify_event', self._drag_cut),
                          ('button_release_event', self._release_cut), ('resize_event', self._place_cut),
                          ('button_press_event', self._press_range), ('motion_notify_event', self._move_range),
                          ('button_release_event', self._release_range), ('draw_event', self._tell_corner), ('draw_event', self._place_colors),
                          ('button_press_event', self._press_colors), ('motion_notify_event', self._move_colors),
                          ('button_release_event', self._release_colors)):
            self._canvas.mpl_connect(name, act)

    def _moving(self):
        """What a click moves over the page without drawing any axes: the line and the point on the maps, and the row of the point."""
        if self._point is None: return []
        maps = self._cut_map.moving() if self._cut_map is not None else []
        return [*maps, *((row.axes, row) for row in self._point['rows'])]

    def _clear_figure(self):
        if self._point is not None: self._point['colors'].close()
        self._cut_map, self._pair_axes, self._cut_curves, self._point = None, (), (), None
        self._mark_artists, self._range_span = [], None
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
        # Places in the figure, or the axes that are there already.
        axes = [place if hasattr(place, 'dataLim') else self._canvas.figure.add_subplot(place) for place in places]
        self._cut_map = _CutMap(axes, beside, weights, (values['cmap'], values['cmap']),
                                [self._logs(part) for part in maps_of(beside)])
        self._cut_map.show(used['cut_value'])

    def _move_cut_line(self):
        """The line answers at once. The cut follows when it is calculated."""
        if self._cut_map is not None and self._steps_slice():
            self._cut_map.show(self._state['values']['cut_value'])
            if not self._clicked: self._canvas.draw_changed()  # The new cut is drawn with it.

    def _choose_cut(self, event):
        value, before = self._cut_map.value(event), self._state['values']['cut_value']
        self.setParameter('cut_value', value)
        beside, data = self._result.get('_map_of_cut'), self._cached_dataset(self._state['source'], self._mode)
        if beside is not None and data is not None and self._mode != 'Transport' and event.inaxes in self._cut_map.axes:
            # The other coordinates go on from this very place.
            from core.megasweep.workflow import scan_point
            self._state['cut_point'] = scan_point(data, beside['parameters'], event.xdata, event.ydata, bool(beside['parameters']['transformed']))
            if self._point is not None and self._current() and self._state['values']['cut_value'] == before:
                self._settle_point()  # Another point of the same cut.
                self._show_point(self._state['preview_frame'])

    def _on_cut(self, event):
        """Whether this is a place on the cut with a spectrum beside it."""
        return self._point is not None and event.inaxes is self._canvas.figure.axes[0] and not self._navigation.mode and self._current()

    def _choose_row(self, event):
        cut = self._result['data']
        row = int(abs(cut['axis_values'] - event.ydata).argmin())
        self._state['cut_point'] = float(cut['x_sel'][row]), float(cut['y_sel'][row])
        self._show_point(int(cut['frames'][row]))

    def _press_cut(self, event):
        if event.button == 1 and self._on_cut(event) and self._can_step():
            self._cut_drag = 'row'
            self._choose_row(event)
            return
        if event.button == 1 and self._cut_map is not None and event.inaxes in self._cut_map.axes and self._can_step():
            self._clicked = self._point is not None
            try: self._choose_cut(event)
            finally: self._clicked = False
            self._cut_drag = True

    def _drag_cut(self, event):
        from matplotlib.backend_tools import Cursors
        if self._cut_drag and 1 not in (getattr(event, 'buttons', None) or ()):
            self._cut_drag = False  # Released outside the window.
        if self._cut_drag == 'row':
            if self._on_cut(event) and self._can_step(): self._choose_row(event)
        elif self._cut_drag and self._cut_map is not None and self._can_step():
            self._choose_cut(event)
        hand = self._cut_drag or self._on_cut(event) or self._cut_map is not None and event.inaxes in self._cut_map.axes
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
        if self._point is not None:
            self._place_point(figure)
            return
        if self._cut_map is None: return
        places, cut_places = _cut_places(figure, len(self._cut_map.axes) > 1)
        for ax, place in zip((*self._cut_map.axes, figure.axes[0], *self._cut_curves), (*places, *cut_places)):
            ax.set_subplotspec(place)

    def _map_color_limits(self, prefix=''):
        values = self._state['values']
        part = self._result['second'] if prefix else self._result
        limits = auto_map_limits(part) if values[prefix + 'color_auto'] else (values[prefix + 'vmin'], values[prefix + 'vmax'])
        if self._logs(part):
            from core.megasweep.megasweep_analysis import log_color_limits
            return log_color_limits(*limits)
        return limits

    def _logs(self, part):
        return self._state['values']['color_log'] and self._can_log(part) and auto_map_limits(part)[1] > 0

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
        """What the maps say along the cut, each on its own axis."""
        curves = []
        for place, curve in zip(places, self._result['_curves']):
            side = fig.add_subplot(place, sharey=ax)
            side.plot([], [], '.-', color=CUT_COLOR, markersize=3, linewidth=1)
            self._fill_curve(side, *curve)
            side.tick_params(labelleft=False, labelsize=8)
            side.locator_params(axis='x', nbins=2)
            curves.append(side)
        self._cut_curves = curves

    def _fill_curve(self, side, values, label):
        from matplotlib.path import Path
        from matplotlib.ticker import ScalarFormatter
        import numpy as np
        places = self._result['data']['axis_values']
        side.lines[0].set_data(values, places)
        side.dataLim.update_from_path(Path(np.column_stack((values, places))), ignore=True)
        side.xaxis.set_major_formatter(ScalarFormatter())
        label = label.replace('Tracked RC ', 'Tracked RC\n').replace(' (', '\n(').replace(', ', ',\n')
        side.set_xlabel(_short_numbers(side.xaxis, values, label), fontsize=9)
        side.set_autoscale_on(True)
        side.autoscale_view()

    def _place_point(self, figure):
        """Put the maps, the cut, its curves, the spectrum and the colors where this window has room for them."""
        axes, curves, point = self._cut_map.axes if self._cut_map is not None else (), self._cut_curves, self._point
        shown = self._show_spectrum and figure.get_size_inches()[1] >= 2.6
        maps, cut, sides, below, upright, corner = _point_places(figure, len(axes), len(curves), shown)
        for ax, place in zip((*axes, figure.axes[0], *curves), (*maps, cut, *(sides or [None] * len(curves)))):
            if place is not None: ax.set_subplotspec(place)
        if shown: point['ax'].set_subplotspec(below)
        if upright is not None:
            point['upright'].set_subplotspec(upright)
            if not point['filled']:  # Most pages have the scale in the corner and never need this one.
                point['filled'] = True
                figure.colorbar(figure.axes[0].collections[0], cax=point['upright'], label=self._result.get('signal_label', ''))
                self._style_axes(figure)
        for ax, visible in ((point['ax'], shown), *((side, bool(sides)) for side in curves), (point['upright'], not corner)):
            ax.set_visible(visible)
            ax.set_in_layout(visible)
        point['colors'].show(corner, corner and self._color_room)
        figure.axes[0].xaxis.label.set_visible(not shown)
        name = point['ax'].yaxis.label
        name.set(text=getattr(name, '_before_fit', (None,))[0] or name.get_text(), fontsize=10 if figure.get_size_inches()[1] >= 5 else 8)
        name._before_fit = None, None, None  # Fitted again from this size.
        figure.axes[0].tick_params(labelbottom=not shown)  # The same energies stand under the spectrum.

    def _corner_places(self):
        """The color scale, the distribution above it and the top of the fields below it, in parts of the figure.

        Together they are as high as the spectrum. Without room for the distribution, the scale begins at its top.
        """
        from matplotlib.transforms import Bbox
        left, right, spectrum = self._cut_curves[0].get_position().x0, self._cut_curves[-1].get_position().x1, self._point['ax'].get_position()
        width, height = self._canvas.figure.get_size_inches()
        numbers, fields = .3 / height, .52 / height
        high = min(.25, max(.13, .1 * spectrum.height * height)) / height
        low = spectrum.y0 + fields + numbers
        room = spectrum.y1 - low - high >= .45 / height
        if not room: low = spectrum.y1 - high
        sides = left + .1 / width, right - .12 / width  # Room for half of the outer numbers.
        return (Bbox.from_extents(sides[0], low, sides[1], low + high),
                Bbox.from_extents(sides[0], low + high, sides[1], spectrum.y1) if room else None, low - numbers)

    def _place_colors(self, _=None):
        """The distribution comes and goes with the height that the layout leaves. Then the plot is drawn once more."""
        colors = self._point and self._point['colors']
        if not colors or not colors.level.get_visible(): return
        room = self._corner_places()[1] is not None
        if room != colors.room:
            self._color_room = room
            colors.show(True, room)
            self._canvas.draw_idle()

    def _draw_colors(self):
        """Only the colors of the cut are others."""
        point = self._point
        if point is None: self._canvas.draw_idle()
        else: self._canvas.draw_changed(self._map_axes(), point['upright'], point['colors'].level, point['colors'].counts)

    def _press_colors(self, event):
        colors = self._point and self._point['colors']
        if colors and event.button == 1 and not self._navigation.mode and not self._busy and self._current(): colors.held = colors.line_at(event)

    def _move_colors(self, event):
        from matplotlib.backend_tools import Cursors
        colors = self._point and self._point['colors']
        if colors and colors.held is not None:
            if 1 not in (getattr(event, 'buttons', None) or ()): self._release_colors()  # Released outside the window.
            else:
                low, high = colors.moved(event)
                self._state['values'].update(color_auto=False, vmin=low, vmax=high)
                self._map_axes().collections[0].set_clim(low, high)
                self._draw_colors()
                self.plotLimitsChanged.emit()
        hand = bool(colors) and not self._navigation.mode and (colors.held is not None or colors.line_at(event) is not None)
        if hand != self._color_hand:
            self._color_hand = hand
            self._canvas.set_cursor(Cursors.RESIZE_HORIZONTAL if hand else Cursors.POINTER)

    def _release_colors(self, event=None):
        colors = self._point and self._point['colors']
        if not colors or colors.held is None or event is not None and event.button != 1: return
        colors.let_go()  # The scale leaves room beyond the new limits, too.
        self._keep_limits()
        self._draw_colors()

    def _free_corner(self):
        """Where the page puts the fields of the colors, as parts of the plot. Empty without such a corner."""
        point = self._point
        if point is None or not point['colors'].level.get_visible(): return {}
        left, right = self._cut_curves[0].get_position().x0, self._cut_curves[-1].get_position().x1
        top = self._corner_places()[2]
        return dict(x=float(left), y=float(1 - top), width=float(right - left), height=float(top - .04 / self._canvas.figure.get_size_inches()[1]))

    def _tell_corner(self, _=None):
        corner = self._free_corner()
        if corner != self._corner:
            self._corner = corner
            self.colorCornerChanged.emit()

    def _add_point(self, fig, cut_axes):
        """The spectrum of the chosen point under its cut, on the same energies."""
        data = self._result['_spectrum']
        ax = fig.add_subplot(212, sharex=cut_axes)
        rows = []
        for part in (cut_axes, *self._cut_curves):
            with kept_range(part): rows.append(part.axhline(0, color=CUT_COLOR, linestyle='--', linewidth=1.2))
        upright, image = fig.add_subplot(212), cut_axes.collections[0]
        colors = ColorCorner(fig, image, self._result, self._logs(self._result), self._palette.get('text', '#172b4d'))
        colors.level.set_axes_locator(lambda ax, renderer: self._corner_places()[0])
        colors.counts.set_axes_locator(lambda ax, renderer: self._corner_places()[1] or self._corner_places()[0])
        self._point = dict(ax=ax, line=None, drawn=[], measured=[], rows=rows, upright=upright, filled=False, colors=colors)
        self._place_point(fig)
        _title_in_gap(ax, colors.level.get_visible)
        ax.set_xlabel('Energy (eV)')
        self._fill_point(ax, data)
        ax.callbacks.connect('xlim_changed', self._fit_point)

    def _fill_point(self, ax, data):
        """The spectrum with all that belongs to it but its marks."""
        from matplotlib.transforms import Bbox
        point = self._point
        for artist in (*point['drawn'], *point['measured']): artist.remove()
        point['measured'], before = [], set(ax.get_children())
        ax.dataLim.set(Bbox.null())
        if 'background' in data:
            point['line'], = ax.plot(data['energy'], data['shown'], linewidth=1.2, color='C0')
            name_axis(ax.yaxis.label, data['signal_label'])
        else: point['line'] = self._draw_pl_lines(ax, data, alone=False)
        point['drawn'] = [artist for artist in ax.get_children() if artist not in before]
        self._fit_point()
        self._mark_point()
        self._measure_point()

    def _measure_point(self):
        """The range or the energy of the map on this reflection spectrum, and what is measured there."""
        data, ax = self._result['_spectrum'], self._point['ax']
        if 'background' not in data: return
        from core.megasweep.figure_text import fit_title
        from matplotlib import rcParams
        for artist in self._point['measured']: artist.remove()
        limits, automatic, before = ax.get_xlim(), ax.get_autoscalex_on(), set(ax.get_children())
        self._range_span = None
        ax.set_title('')
        # The same colors at each point. The first of them is that of the spectrum.
        ax.set_prop_cycle(color=rcParams['axes.prop_cycle'].by_key()['color'][1:])
        self._mark_rc_measurement(ax, data)
        said = [ax.get_title()]
        if legend := ax.get_legend():  # Its room belongs to the spectrum. The triangles need no name.
            said += [text.get_text() for text in legend.get_texts() if text.get_text() not in ('Minimum', 'Maximum')]
            legend.remove()
        self._point['measured'] = [artist for artist in ax.get_children() if artist not in before]
        ax.set_xlim(limits, auto=automatic)  # The energies belong to the cut.
        title = ' · '.join(filter(None, (self._place_of(data).removeprefix(' · '), *said)))
        fit_title(ax.title, title, .4 * ax.figure.bbox.width, size=10, smallest=8, lines=2)

    def _fit_point(self, _=None):
        """The heights of this spectrum in the shown energies."""
        import numpy as np
        if self._point is None: return  # The figure is being cleared.
        ax, line = self._point['ax'], self._point['line']
        low, high = sorted(ax.get_xlim())
        x, y = line.get_data()
        shown = y[(x >= low) & (x <= high) & np.isfinite(y)]
        if not shown.size: return
        room = .06 * np.ptp(shown) or .05 * abs(shown[0]) or 1.
        ax.set_ylim(shown.min() - room, shown.max() + room)

    def _mark_point(self):
        """Say where the shown spectrum was measured: on the maps, on the cut and over the spectrum."""
        data = self._result['_spectrum']
        cut, point = self._result['data'], self._point
        rows = (cut['frames'] == data['frame']).nonzero()[0]
        if not len(rows): rows = [int((abs(cut['x_sel'] - data['x']) + abs(cut['y_sel'] - data['y'])).argmin())]
        for line in point['rows']: line.set_ydata([cut['axis_values'][rows[0]]] * 2)
        point['ax'].set_title(self._place_of(data).removeprefix(' · '), fontsize=10)
        if self._cut_map is not None:
            x, y, beside = data['x'], data['y'], self._result['_map_of_cut']['parameters']
            if beside['transformed']:
                from core.megasweep.megasweep_analysis import compute_transformed_coords
                x, y = compute_transformed_coords(x, y, beside['ratio'], beside['tg_is_y'], beside['convention'])
            self._cut_map.mark(float(x), float(y))

    def _point_beside(self):
        """The data of the spectrum that is shown with its cut."""
        return self._result.get('_spectrum') if self._point is not None and self._current() and not self._reflection_visible else None

    def _point_preview(self):
        return self._reflection_preview if self._reflection_visible else self._point_beside()

    def _settle_point(self):
        """The measured point of this cut nearest to the one that was chosen, or shown before."""
        import numpy as np
        state, cut, data = self._state, self._result['data'], self._result['_spectrum']
        scan, frame = data['dataset'], state.get('preview_frame')
        if frame is not None and not 0 <= frame < data['frame_count']: frame = None
        wanted = state.get('cut_point') or ((scan['x_data'][frame], scan['y_data'][frame]) if frame is not None else (0., 0.))
        off = sum(((cut[axis + '_sel'] - place) / (np.nanmax(scan[axis + '_data']) - np.nanmin(scan[axis + '_data']) or 1.)) ** 2
                  for axis, place in zip('xy', wanted))
        row = int(np.argmin(off))
        # A chosen repeat of the same point stays.
        same = frame is not None and scan['x_data'][frame] == cut['x_sel'][row] and scan['y_data'][frame] == cut['y_sel'][row]
        state['preview_frame'] = frame if same else int(cut['frames'][row])
        take_frame(data, state['preview_frame'])

    def _show_point(self, frame):
        """Another spectrum beside the same cut. Nothing is calculated or laid out again."""
        data = self._result['_spectrum']
        self._state['preview_frame'] = frame
        take_frame(data, frame)
        self._point['line'].set_ydata(data['shown'])
        self._mark_point()
        self._measure_point()
        self._draw_marks()
        self._fit_point()
        self._canvas.draw_changed(self._point['ax'])
        self._tell()

    def _go_to_point(self, x, y, frame=None):
        """Choose the cut through this measured point and its spectrum. Whether another cut is on its way."""
        if self._state['values']['view'] != 'slice' or '_spectrum' not in self._result: return False
        from core.megasweep.workflow import cut_weights
        values, before = self._state['values'], self._state['values']['cut_value']
        a, b = cut_weights(self._result['_spectrum']['dataset'], values)
        self.setParameter('cut_value', a * x + b * y)
        self._state['cut_point'] = x, y
        if frame is not None: self._state['preview_frame'] = frame
        if values['cut_value'] != before: return True
        self._settle_point()
        if self._point is not None: self._show_point(self._state['preview_frame'])
        return False

    def _page_shape(self, result):
        """What must be the same for a result that is drawn into the axes of the one before."""
        from core.megasweep.figure_text import empty_note
        import numpy as np
        if result is None or result.get('kind') != 'slice' or '_spectrum' not in result or np.ndim(result['z']) != 2: return None
        beside = result.get('_map_of_cut')
        parts = maps_of(beside) if beside is not None else ()
        if any(map(empty_note, (result, *parts))): return None
        return id(result['_spectrum']['dataset']), len(parts), len(result.get('_curves', ()))

    def _refresh(self):
        """Put the result into the axes that are drawn, and draw those that changed. False if the page needs others."""
        (former, ax), result, values, point = self._drawn, self._result, self._state['values'], self._point
        figure, cut_map = self._canvas.figure, self._cut_map
        if (point is None or point['filled'] or not figure.axes or figure.axes[0] is not ax or former is None
                or (cut_map is None) != (result.get('_map_of_cut') is None)
                or self._page_shape(result) is None or self._page_shape(former) != self._page_shape(result)): return False
        from core.megasweep.workflow import cut_weights
        import numpy as np
        colors, image, changed = point['colors'], ax.collections[0], {ax, point['colors'].level, point['colors'].counts}
        limits, beside = (ax.get_xlim(), ax.get_ylim()), result.get('_map_of_cut')
        colors.ready, self._refreshing = False, True
        try:
            low, high = self._map_color_limits()
            shown = map_colors(values['cmap'], low, high, self._logs(result))
            if result is not former:
                same = all(np.array_equal(former[key], result[key]) for key in 'xy') and np.shape(former['z']) == np.shape(result['z'])
                if same: image.set_array(np.asarray(result['z']))
                else:
                    image.remove()
                    image = draw_map(ax, result, cmap=values['cmap'], vmin=low, vmax=high, log=self._logs(result))
                ax.dataLim.set(image.get_datalim(ax.transData))
                if whole := (result.get('_whole') or {}).get('x'): ax.dataLim.intervalx = whole
                name_axis(ax.xaxis.label, result.get('x_label', ''))
                name_axis(ax.yaxis.label, result.get('y_label', ''))
                for side, curve in zip(self._cut_curves, result.get('_curves', ())): self._fill_curve(side, *curve)
                changed.update((*self._cut_curves, point['ax']))
            image.set(**shown)
            colors.follow(image, result, self._logs(result))
            if cut_map is not None:
                logs = [self._logs(part) for part in maps_of(beside)]
                if cut_map.result is not beside:
                    for each in cut_map.axes: each.clear()
                    self._cut_map = None
                    self._add_cut_map(cut_map.axes)
                    changed.update(cut_map.axes)
                else:
                    if cut_map.recolor((values['cmap'], values['cmap']), logs): changed.update(cut_map.axes)
                    if result is not former:
                        cut_map.weights = cut_weights(result['_spectrum']['dataset'], result['parameters'], bool(beside['parameters']['transformed']))
                        cut_map.show(result['parameters']['cut_value'])
            for each in (ax, point['ax']): each.set_autoscalex_on(True)
            for each in (ax, *self._cut_curves): each.set_autoscaley_on(True)
            ax.autoscale_view()
            self._apply_limits(ax)
            if result is not former:
                self._fit_title(figure, result.get('title', ''))
                changed.add(figure._suptitle)
                self._fill_point(point['ax'], result['_spectrum'])
            if ax.get_xlim() != limits[0]: changed.add(point['ax'])
            if ax.get_ylim() != limits[1]: changed.update(self._cut_curves)
            if point['ax'] in changed: self._draw_marks()
        finally:
            self._refreshing = False
        colors.begin()
        self._style_axes(figure, self._cut_map.axes if self._cut_map is not cut_map else ())
        self._fit_labels(figure)
        self._navigation.update()  # As for new axes.
        self._drawn = result, ax
        self._canvas.draw_changed(*filter(None, changed))
        self.plotLimitsChanged.emit()
        return True

    def _apply_limits(self, ax):
        values = self._state['values']
        if not values['x_auto']: ax.set_xlim(values['xmin'], values['xmax'])
        if values['view'] != 'slice' and has_whole_heights(values):
            low, high = sorted(map(float, ax.get_ylim()))  # Nothing has changed the range of the drawn map yet.
            values.update(ymin=low, ymax=high)
        if not values['y_auto'] and not (has_whole_heights(values) and self._whole_heights() is None): ax.set_ylim(values['ymin'], values['ymax'])
        ax.xaxis.set_inverted(values['x_reverse'])
        ax.yaxis.set_inverted(values['y_reverse'])

    def _render(self):
        if self._closed or not self._current(): return
        try:
            self._need_canvas()
            if self._refresh(): return
            fig = self._canvas.figure
            self._clear_figure()
            fig.set_facecolor(self._palette.get('inset', '#ffffff'))
            result = self._result
            values = self._state['values']
            beside = result.get('_map_of_cut') is not None
            pair, pair_beside = 'second' in result, beside and len(maps_of(result['_map_of_cut'])) > 1
            places, cut_places = (_cut_places(fig, pair_beside) if beside else
                                  (_pair_places(fig),) * 2 if pair else (None, [111]))
            ax = fig.add_subplot(cut_places[0])
            if result.get('kind') in ('curve', 'line'):
                ax.plot(result['x'], result.get('values', result.get('y')), color=CUT_COLOR if beside else None)
            else:
                low, high = self._map_color_limits()
                image = draw_map(ax, result, cmap=values['cmap'], vmin=low, vmax=high, log=self._logs(result))
                if '_spectrum' not in result: fig.colorbar(image, ax=ax, label=result.get('signal_label', ''))
            ax.set(xlabel=result.get('x_label', ''), ylabel=result.get('y_label', ''))
            title = result.get('title', '')
            if beside:
                self._fit_title(fig, title)
                if '_curves' in result: self._draw_curves(fig, ax, cut_places[1:] or [122])
                self._add_cut_map(places)
            elif not pair:
                self._fit_title(fig, title)
            if pair: self._draw_second(fig, ax, places[1])
            if '_spectrum' in result: self._add_point(fig, ax)
            self._apply_limits(ax)
            if self._point is not None:
                self._draw_marks()
                self._point['colors'].begin()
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
        if self._closed or self._reflection_visible or not self._current() or self._canvas is None or self._refreshing:
            return
        axes = self._canvas.figure.axes
        if axes and axes[0] is axis:
            self.plotLimitsChanged.emit()

    def plotAction(self, action):
        if action in ('home', 'back', 'forward', 'pan', 'zoom') and self._navigation:
            getattr(self._navigation, action)()
            self._plot_tool = str(self._navigation.mode.name).lower() if self._navigation.mode else ''
            self._tell()

    def _render_reflection_preview(self):
        if self._closed or not self._reflection_preview: return
        try:
            self._need_canvas()
            self._range_span = None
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
        from core.megasweep.axis_names import axis_text
        from core.megasweep.megasweep_analysis import display_axis_name
        scan = data['dataset']
        x_name, y_name = (display_axis_name(scan[f'{axis}_name']) for axis in ('x', 'y'))
        x, y = (axis_text(data[axis], place_decimals(scan)[axis]) for axis in ('x', 'y'))
        return f" · {x_name} = {x}, {y_name} = {y}"

    def _draw_pl_spectrum(self, fig, data):
        ax = fig.add_subplot(111)
        self._draw_pl_lines(ax, data)
        ax.set_xlim(data['energy'].min(), data['energy'].max())
        ax.set_xlabel('Energy (eV)')
        self._fit_title(fig, 'Sample spectrum' + self._place_of(data))
        self._style_axes(fig)
        self._draw_marks()
        self._follow_energies(data)
        self._canvas.draw_idle()

    @staticmethod
    def _draw_pl_lines(ax, data, alone=True):
        x, params = data['energy'], data['parameters']
        if alone: ax.plot(x, data['highest'], color='#9aa5b1', linewidth=1, label='Highest of the scan')
        line, = ax.plot(x, data['raw'], linewidth=1.2, color='C0', label='This point')
        if data['baseline'] is None: ax.axhline(0, color='gray', linestyle='--', linewidth=.8)
        else: ax.axhline(data['baseline'], color='gray', linestyle='--', linewidth=.8, label='Baseline')
        if params['view'] in ('intensity', 'pl_both') or params['peak_method'] == 'range':
            from ui_qt.quick.megasweep_range_text import RangeNumbers
            with kept_range(ax): span = ax.axvspan(*sorted((params['energy_min'], params['energy_max'])), alpha=.10)
            ax.add_artist(RangeNumbers(span))
        name_axis(ax.yaxis.label, data['signal_label'])
        if alone: ax.legend()
        return line

    def _mark_rc_measurement(self, ax, preview):
        import numpy as np
        from core.megasweep.megasweep_analysis import compute_rc_at_energy_map, compute_rc_peak_position
        from core.megasweep.figure_text import empty_note
        from core.megasweep.peak_maps import follows_peak, follows_position
        params = preview['parameters']
        view = params['view']
        energy = preview['energy']
        rc = preview['rc']
        derived = preview['shown'] is not rc  # The values are those of RC, not of its derivative.
        if view == 'rc_energy':
            target = params['energy_target']
            with kept_range(ax): ax.axvline(target, linestyle='--', color='gray')
            if derived: return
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
        with kept_range(ax): self._range_span = ax.axvspan(lo, hi, alpha=0.10)
        from ui_qt.quick.megasweep_range_text import RangeNumbers
        ax.add_artist(RangeNumbers(self._range_span))
        if derived: return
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

    def _style_axes(self, figure, axes=None):
        """``axes`` are those without their colors yet, if not all."""
        from core.megasweep.figure_text import plain_text
        plain_text(figure)
        text = self._palette.get('text', '#172b4d'); background = self._palette.get('inset', '#ffffff')
        for ax in figure.axes if axes is None else axes:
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
