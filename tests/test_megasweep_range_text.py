"""The energies at both ends of the shaded range. All values are made up."""
import unittest

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
import numpy as np

from ui_qt.quick.megasweep_range_text import RangeNumbers


class RangeTextTests(unittest.TestCase):
    def plot(self, low, high, *, marks=(), points=(), size=(9, 3.5), limits=(1.70, 1.95)):
        fig = Figure(figsize=size, layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        energy = np.linspace(1.70, 1.95, 600)
        ax.plot(energy, np.exp(-.5 * ((energy - 1.83) / .004) ** 2))
        for x, y in points: ax.plot(x, y, "v", label="Minimum")
        if points: ax.legend()
        for place in marks:
            ax.axvline(place)
            ax.annotate(f"{place:.3f} eV", (place, .98), xycoords=ax.get_xaxis_transform(), rotation=90, ha="right", va="top", fontsize=8)
        ax.set_xlim(limits)
        numbers = RangeNumbers(ax.axvspan(low, high, alpha=.1))
        ax.add_artist(numbers)
        fig.canvas.draw()
        return fig, ax, numbers

    def edges(self, ax, *energies):
        return [ax.transData.transform((energy, 0))[0] for energy in energies]

    def test_both_ends_are_inside_near_the_bottom(self):
        fig, ax, numbers = self.plot(1.8, 1.86)
        left, right = self.edges(ax, 1.8, 1.86)
        first, second = numbers.boxes
        self.assertTrue(left < first.x0 and first.x1 < second.x0 and second.x1 < right)
        self.assertLess(max(first.y1, second.y1), ax.bbox.y0 + .5 * ax.bbox.height)

    def test_a_level_line_does_not_run_through_them(self):
        fig, ax, numbers = self.plot(1.8, 1.86)
        ax.axhline(ax.transData.inverted().transform((0, numbers.boxes[0].y0 + 4))[1])
        fig.canvas.draw()
        level = ax.transData.transform((0, ax.lines[-1].get_ydata()[0]))[1]
        for box in numbers.boxes: self.assertFalse(box.y0 <= level <= box.y1)

    def test_a_narrow_range_has_them_outside(self):
        fig, ax, numbers = self.plot(1.828, 1.834)
        left, right = self.edges(ax, 1.828, 1.834)
        self.assertTrue(numbers.boxes[0].x1 < left and numbers.boxes[1].x0 > right)

    def test_they_leave_marks_and_triangles_free(self):
        marks, points = (1.805, 1.83, 1.856), ((1.806, .02), (1.83, 1.), (1.851, .02))
        fig, ax, numbers = self.plot(1.8, 1.86, marks=marks, points=points)
        renderer = fig.canvas.get_renderer()
        for box in numbers.boxes:
            for text in ax.texts: self.assertFalse(box.overlaps(text.get_window_extent(renderer)))
            for x, y in points:
                place = ax.transData.transform((x, y))
                self.assertFalse(box.padded(3).contains(*place), (box, place))
            self.assertFalse([m for m in self.edges(ax, *marks) if box.x0 < m < box.x1])
        self.assertFalse(numbers.boxes[0].overlaps(numbers.boxes[1]))

    def test_they_follow_the_range_the_zoom_and_the_size(self):
        fig, ax, numbers = self.plot(1.8, 1.86)
        numbers.span.set_x(1.75)
        fig.canvas.draw()
        self.assertGreater(numbers.boxes[0].x0, self.edges(ax, 1.75)[0])
        self.assertLess(numbers.boxes[0].x0, self.edges(ax, 1.76)[0])
        ax.set_xlim(1.78, 1.95)
        fig.canvas.draw()
        self.assertEqual(len(numbers.boxes), 1, "An end that is not in view has no number")
        ax.set_xlim(1.70, 1.95)
        fig.set_size_inches(5, 3)
        fig.canvas.draw()
        for box in numbers.boxes: self.assertTrue(ax.bbox.x0 <= box.x0 and box.x1 <= ax.bbox.x1)


if __name__ == "__main__":
    unittest.main()
