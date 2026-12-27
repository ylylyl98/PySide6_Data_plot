"""The colors of a cut in the corner of its page: their scale and, with enough room, how often each value occurs."""
MOST_VALUES = 200_000  # Of a large cut, evenly spread values are counted. A click stays fast.
BINS = 120


def spread_values(result, xlim, ylim, most=MOST_VALUES):
    """The finite values of the shown part of a cut, or as many of them that are spread evenly over it."""
    from math import ceil, gcd
    import numpy as np
    z, x, y = (np.asarray(result[key], dtype=float) for key in 'zxy')
    # The places are those of the grid, or one line for all rows and one for all columns.
    if x.ndim == 1: x = x[None]
    if y.ndim == 1: y = y[:, None]
    x, y = np.broadcast_to(x, z.shape), np.broadcast_to(y, z.shape)
    columns, rows = ((axis >= min(ends)) & (axis <= max(ends)) for axis, ends in ((x[0], xlim), (y[:, 0], ylim)))
    if (x[0] == x[-1]).all() and (y[:, 0] == y[:, -1]).all(): z = z[rows][:, columns]
    else: z = np.where((x >= min(xlim)) & (x <= max(xlim)) & (y >= min(ylim)) & (y <= max(ylim)), z, np.nan)
    step = max(1, ceil(z.size / most))
    while z.size and gcd(step, z.shape[1]) > 1: step += 1  # Else whole columns are left out.
    part = z.ravel()[::step]
    return part[np.isfinite(part)]


class ColorCorner:
    """The scale lies along the values. Above it stands their distribution with a line at each limit."""

    def __init__(self, figure, image, result, log, ink):
        self.image, self.result, self.log, self.ink = image, result, log, ink
        self.cut, self.room, self.held, self.ready = image.axes, False, None, False
        self.level = figure.add_axes((0, 0, 1, 1))
        self.counts = figure.add_axes((0, 0, 1, 1), sharex=self.level)
        for ax in (self.level, self.counts): ax.set_navigate(False)
        self._scale()
        self.level.set(yticks=[], ylim=(0, 1)); self.level.tick_params(labelsize=8)
        self.counts.set(yticks=[], ylim=(0, 1.04)); self.counts.tick_params(labelbottom=False, bottom=False, which='both')
        self._drawn, self._mesh, self._bars = None, None, None
        self.lines = [self.counts.plot([0, 0], [0, 1], color=ink, linewidth=1.6, marker='s', markersize=6, markevery=[1], clip_on=False,
                                       transform=self.counts.get_xaxis_transform(), scalex=False, scaley=False, zorder=5)[0] for _ in 'ab']
        self._told = image.callbacks.connect('changed', self.update)
        for name in ('xlim_changed', 'ylim_changed'): self.cut.callbacks.connect(name, self.update)

    def _scale(self):
        self.level.set_xscale('log' if self.log else 'linear')
        if not self.log: self.level.locator_params(axis='x', nbins=5)

    def follow(self, image, result, log):
        """Another cut in the same axes, or the same with other colors."""
        if image is not self.image:
            self.image.callbacks.disconnect(self._told)
            self._told = image.callbacks.connect('changed', self.update)
        self.image, self.result, self._drawn = image, result, None
        if log != self.log:
            self.log = log
            if self._mesh is not None: self._mesh.remove()
            if self._bars is not None: self._bars.remove()
            self._mesh = self._bars = None
            self.level.set_xlim(1, 10)  # Positive on either scale, until begin() sets the limits.
            self._scale()

    def show(self, visible, room):
        """Whether the corner is there, and whether it is high enough for the distribution."""
        self.level.set_visible(visible); self.counts.set_visible(visible and room)
        for ax in (self.level, self.counts): ax.set_in_layout(False)
        self.room = visible and room
        self.update()

    def _ends(self, values, low, high):
        """The scale reaches beyond the limits, so that both can be moved outward, but not to a far spike."""
        import numpy as np
        from ui_qt.quick.megasweep_plot import auto_map_limits
        from core.megasweep.megasweep_analysis import log_color_limits
        scale, back = (np.log10, lambda value: 10. ** value) if self.log else ((lambda value: value),) * 2
        usual = auto_map_limits(self.result)
        first, last = scale(np.array(log_color_limits(*usual) if self.log else usual, dtype=float))
        reach = .5 * (last - first)
        if values.size: first, last = max(first - reach, scale(values.min())), min(last + reach, scale(values.max()))
        first, last = min(first, scale(low)), max(last, scale(high))
        edge = .04 * (last - first) or .05 * abs(first) or 1.
        return first - edge, last + edge, scale, back

    def update(self, *_):
        """Follow the limits, the colors and the shown part of the cut."""
        if not self.ready or not self.level.get_visible(): return
        import numpy as np
        low, high = map(float, self.image.get_clim())
        state = low, high, self.room, self.image.get_cmap().name, self.cut.get_xlim(), self.cut.get_ylim()
        if state == self._drawn or not low < high: return
        self._drawn = state
        for line, value in zip(self.lines, (low, high)): line.set_xdata([value, value])
        if self.held is not None:  # The scale stays while a line is moved along it.
            self._mesh.set(cmap=self.image.get_cmap(), norm=self.image.norm)
            return
        if self.room:
            values = spread_values(self.result, *state[-2:])
            if self.log: values = values[values > 0]
            first, last, scale, back = self._ends(values, low, high)
            edges = back(np.linspace(first, last, BINS + 1))
            heights = np.log1p(np.histogram(scale(values), BINS, (first, last))[0])  # Else the background hides all the rest.
            if self._bars is not None: self._bars.remove()
            self._bars = self.counts.stairs(heights / (heights.max() or 1), edges, fill=True, color=self.ink, alpha=.45)
            ends = float(edges[0]), float(edges[-1])
        else: ends = low, high
        cells = np.geomspace(*ends, 257) if self.log else np.linspace(*ends, 257)
        if self._mesh is not None: self._mesh.remove()
        self._mesh = self.level.pcolormesh(cells, [0, 1], ((cells[1:] + cells[:-1]) / 2)[None], cmap=self.image.get_cmap(), norm=self.image.norm)
        self.level.set(xlim=ends, ylim=(0, 1)); self.counts.set_ylim(0, 1.04)

    def begin(self):
        """The page is drawn with its limits. Until then nothing is counted."""
        self.ready = True
        self.update()

    def let_go(self):
        self.held = self._drawn = None
        self.update()

    def close(self):
        """The plot is cleared. A logarithmic axis does not take the limits that this sets."""
        self.ready = False
        self.level.set_xscale('linear')

    def line_at(self, event):
        """The limit under the pointer, 0 or 1, or None."""
        if not self.room or event.inaxes not in (self.counts, self.level): return None
        off = [abs(self.level.transData.transform((value, 0))[0] - event.x) for value in self.image.get_clim()]
        nearest = off.index(min(off))
        return nearest if off[nearest] <= 7 * self.level.figure.canvas.device_pixel_ratio else None

    def moved(self, event):
        """Both limits with the held one under the pointer. They keep their order and stay on the scale."""
        from math import floor, log10
        ax, limits = self.level, list(map(float, self.image.get_clim()))
        place = lambda value: ax.transAxes.inverted().transform(ax.transData.transform((value, 0)))[0]
        other = place(limits[1 - self.held])
        wanted = ax.transAxes.inverted().transform((event.x, event.y))[0]
        wanted = min(max(wanted, 0.), other - .01) if self.held == 0 else max(min(wanted, 1.), other + .01)
        value = float(ax.transData.inverted().transform(ax.transAxes.transform((wanted, 0)))[0])
        step = abs(value) if self.log else ax.get_xlim()[1] - ax.get_xlim()[0]
        limits[self.held] = round(value, 3 - floor(log10(step)))  # No more digits than the pointer can choose.
        return limits
