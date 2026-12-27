"""The fast ways to write numbers and pictures give what the plain ones give, byte for byte. All data is made up."""
from io import BytesIO
from time import sleep
import unittest
from unittest.mock import patch

import numpy as np

from core.megasweep import number_text, slice_picture, spectral_movie, workflow as w


def plain(values):
    return [",".join(row) for row in np.asarray(values, np.float32).astype("U").tolist()]


def cut(rng, value=0., rows=40, columns=700, gap=False):
    energy, axis = np.linspace(1.4, 1.9, columns), np.linspace(-6, 6, rows)
    if gap: axis = np.delete(axis, [3, 4, 20])
    spectra = 900 * np.exp(-((energy - 1.6 - .01 * axis[:, None] - .01 * value) / .02) ** 2) + rng.normal(0, 5, (len(axis), columns))
    return dict(energy=energy, axis_values=axis, spectra=spectra, axis_label="Vtg", signal_label="PL counts", processing="spectrum",
                cut_type="x", c_value_used=value, fixed_axis_label="Vbg")


class FastExportTests(unittest.TestCase):
    def test_numbers(self):
        rng = np.random.default_rng(4)
        sets = [rng.normal(0, 8, (60, 700)), rng.integers(0, 65536, (60, 700)), rng.normal(0, .05, (60, 700)), np.round(rng.normal(0, 90, (60, 700)), 2),
                rng.integers(0, 2 ** 32, (60, 700), dtype=np.uint32).view(np.float32), 10 ** rng.uniform(-7, 9, (60, 700)), rng.integers(0, 10 ** 7, (60, 700)) / 16,
                np.nextafter(np.round(rng.uniform(.001, 1000, (60, 700)), 3).astype(np.float32), np.float32(0)), 2. ** rng.integers(-20, 25, (9, 50)),
                [[np.nan, np.inf, -np.inf, 0, -0., 1e6, 999999, 1e-3, 9.999e-4, 1e16, .1, 1, 10, 123456.7, 5e-324, .99999994]], np.zeros((3, 0)), np.zeros((0, 3))]
        for number, values in enumerate(sets):
            with self.subTest(number), np.errstate(over="ignore", invalid="ignore"):
                self.assertEqual(number_text.text_rows(values), plain(values))
        few = sets[0].astype(np.float32); few[3, 5], few[7, 0], few[-1, -1] = np.nan, 1e-6, 3e7   # Written by NumPy among the others.
        self.assertEqual(number_text.text_rows(few), plain(few))

    def test_pictures(self):
        rng = np.random.default_rng(5)
        base = dict(w.default_parameters(), view="slice", cmap="turbo")
        for more, clim, xlim, ylim in ((dict(), (-10, 900), (1.4, 1.9), (-6, 6)), (dict(color_log=True), (3, 900), (1.5, 1.73), (-3, 4.4)),
                                       (dict(cmap="RdBu_r", x_reverse=True, y_reverse=True, export_dpi=150), (-900, 900), (1.4, 1.9), (-9, 7))):
            p, pictures = dict(base, **more), slice_picture.SlicePictures()
            for number in range(7):
                data = cut(rng, number, gap=number == 3)
                if number == 5: data["spectra"][4:6, 100:300] = np.nan
                title = "YZ900 · BG = %d V" % number + " · a long condition" * (4 if number % 2 else 0)
                x, y = np.meshgrid(data["energy"], data["axis_values"])
                result = dict(mode="PL", kind="slice", title=title, signal_label="PL counts", data=data, x=x, y=y, z=data["spectra"])
                usual = BytesIO()
                w.save_slice_png(result, usual, p, clim, xlim, ylim)
                self.assertEqual(pictures.png(result, p, clim, xlim, ylim), usual.getvalue(), (more, number))
            self.assertTrue(pictures._works and pictures._cells.works, more)
            pictures.close()

    def test_movie_frames(self):
        for log in (False, True):
            frames = []
            for plain_cells in (False, True):
                rng, renderer = np.random.default_rng(6), spectral_movie.MovieFrameRenderer()
                view = dict(clim=(2, 900), xlim=(1.45, 1.8), ylim=(-6, 6))
                options = spectral_movie.MovieOptions(cmap="turbo", width=700, height=480, color_log=log)
                painter = patch.object(slice_picture.CellPainter, "paint", lambda _, canvas, mesh: mesh.draw(canvas.get_renderer()))
                if plain_cells: painter.start()
                try: frames.append([renderer.render(cut(rng, number, gap=number == 2), view, options) for number in range(4)])
                finally:
                    if plain_cells: painter.stop()
                if not plain_cells: self.assertTrue(renderer.cells.works)
                renderer.close()
            for fast, usual in zip(*frames): np.testing.assert_array_equal(fast, usual)

    def test_pictures_and_frames_at_the_same_time(self):
        """Logarithmic scales have powers of ten, which Matplotlib cannot read in two threads at once."""
        from concurrent.futures import ThreadPoolExecutor
        from matplotlib.mathtext import MathTextParser
        from core.typography import undisturbed_render
        rng = np.random.default_rng(7)
        data = cut(rng, rows=6, columns=30)
        x, y = np.meshgrid(data["energy"], data["axis_values"])
        result = dict(mode="PL", kind="slice", title="A cut", signal_label="PL counts", data=data, x=x, y=y, z=data["spectra"])
        p = dict(w.default_parameters(), view="slice", cmap="turbo", color_log=True)

        parse, inside, clashes = MathTextParser._parse_cached.__wrapped__, [], []
        def watched(parser, *args):
            inside.append(1)
            try:
                sleep(.0005)
                if len(inside) > 1: clashes.append(args[0])
                return parse(parser, *args)
            finally: inside.pop()

        def picture(number):
            with undisturbed_render(): w.save_slice_png(result, BytesIO(), p, (3, 900 + number), (1.4, 1.9), (-6, 6))

        def frame(number):
            spectral_movie.render_frame(data, dict(clim=(3, 900 + number), xlim=(1.4, 1.9), ylim=(-6, 6)),
                                        spectral_movie.MovieOptions(cmap="turbo", width=700, height=480, color_log=True))
        with patch.object(MathTextParser, "_parse_cached", watched), ThreadPoolExecutor(2) as threads:
            made = [threads.submit(make, number) for number in range(6) for make in (picture, frame)]
        self.assertEqual(clashes, [])
        for one in made: one.result()


if __name__ == "__main__":
    unittest.main()
