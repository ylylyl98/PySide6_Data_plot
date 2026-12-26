"""The energies at both ends of the range that is shaded on the spectra."""
from matplotlib.artist import Artist
from matplotlib.transforms import Bbox
import numpy as np

_SIZE = 8  # As the energies of the marks.
_LEVELS = [.03 + .08 * i for i in range(7)]  # From the bottom of the plot.


class RangeNumbers(Artist):
    """Written whenever the plot is drawn, so that they follow the range, the zoom and the size of the window.

    They stand inside the range near the bottom, or outside if it is too narrow. Marks, their energies, the legend and
    the plotted points come first. The numbers move up or out where these are.
    """

    def __init__(self, span):
        super().__init__()
        self.span = span
        self.set_zorder(5)
        self.set_in_layout(False)
        self.boxes = []

    def _taken(self, renderer):
        """What the numbers must not cover, and what they cover only if there is no other place."""
        ax = self.axes
        legend = ax.get_legend()
        firm = [text.get_window_extent(renderer) for text in ax.texts if text.get_visible() and text.get_text()]
        firm += [legend.get_window_extent(renderer)] if legend else []
        upright, curves = [], []
        for line in ax.lines:
            points = line.get_transform().transform(line.get_xydata())
            if line.get_marker() not in ('None', None, '', ' '):
                half = .5 * renderer.points_to_pixels(line.get_markersize()) + 1
                firm += [Bbox.from_extents(x - half, y - half, x + half, y + half) for x, y in points]
            elif len(points) == 2 and points[0][0] == points[1][0]: upright.append(points[0][0])
            else: curves.append(points[np.argsort(points[:, 0], kind='stable')].T)
        return firm, upright, curves

    def draw(self, renderer):
        self.boxes = []
        if not self.get_visible() or self.axes is None: return
        from matplotlib.text import Text
        ax, area = self.axes, self.axes.bbox
        low, high = self.span.get_x(), self.span.get_x() + self.span.get_width()
        ends = [ax.transData.transform((energy, 0))[0] for energy in (low, high)]
        gap, texts = renderer.points_to_pixels(3), []
        for value in (f'{low:.4f}', f'{high:.4f} eV'):
            text = Text(0, 0, value, fontsize=_SIZE, color=ax.xaxis.label.get_color(), va='bottom', ha='left', parse_math=False)
            text.set_figure(self.get_figure())
            texts.append((text, text.get_window_extent(renderer)))
        narrow = abs(ends[1] - ends[0]) < sum(box.width for _, box in texts) + 3 * gap
        firm, upright, curves = self._taken(renderer)
        for number, ((text, size), edge) in enumerate(zip(texts, ends)):
            if not area.x0 - 1 <= edge <= area.x1 + 1: continue  # This end is not in view.
            choices = []
            for outside in (False, True):
                right = (number == 0) != outside  # The number stands to the right of its edge.
                x = edge + gap if right else edge - gap - size.width
                for level, height in enumerate(_LEVELS):
                    y = area.y0 + height * area.height
                    box = Bbox.from_bounds(x, y, size.width, size.height)
                    near = box.padded(1)
                    cost = .1 * level + 1.5 * outside + 50 * (box.x0 < area.x0 or box.x1 > area.x1) + 20 * (narrow and not outside)
                    cost += 10 * sum(near.overlaps(other) for other in (*firm, *self.boxes))
                    cost += 4 * sum(near.x0 <= place <= near.x1 for place in upright)
                    across = np.linspace(near.x0, near.x1, 9)
                    heights = [np.interp(across, *curve, np.nan, np.nan) for curve in curves]
                    cost += any((high.max() > near.y0) and (high.min() < near.y1) for high in heights if np.isfinite(high).all())
                    choices.append((cost, len(choices), box))
            box = min(choices)[2]
            self.boxes.append(box)
            text.set_position((box.x0, box.y0))
            text.draw(renderer)
        self.stale = False
