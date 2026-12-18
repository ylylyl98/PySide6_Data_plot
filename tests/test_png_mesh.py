"""Compare standalone heatmap PNG exports with unmodified Agg rasterization."""
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from PIL import Image

from core import export, png_mesh
from core.loader import DataCube
from core.plotting import HeatmapParams, SplitColorScale


class PngMeshTests(unittest.TestCase):
    def test_heatmap_exports_keep_agg_pixels_and_resolution(self):
        x = 1240 / np.linspace(850, 610, 1340)
        gates = np.geomspace(.2, 8., 123)
        z = np.random.default_rng(73).uniform(.1, 1.8, (len(gates), len(x)))
        z[5:22, 190:270] = np.nan
        before = z.copy()
        cube = DataCube(x, gates, z, 'Gate', 'Demo', 'DR/R')
        params = HeatmapParams('Demo', 'Energy (eV)', 'Gate', 'DR/R', .2, 1.6,
                               (x[0], x[-1]), (gates[0], gates[-1]))
        variants = ((True, params),
                    (True, replace(params, split_scale=SplitColorScale(1.65, .1, 1., .3, 1.2,
                                                                         True, 1.84, .2, 1.5),
                                   png_width_scale=2., cmap='RdBu_r')),
                    (False, replace(params, xlim=(1.95, 1.5), ylim=(6., .25),
                                    log_scale=True, y_axis_log=True, cmap='jet')))
        with TemporaryDirectory() as directory:
            expected, actual = (Path(directory) / name for name in ('expected.png', 'actual.png'))
            for drr, variant in variants:
                with self.subTest(drr=drr, scale=variant.png_width_scale):
                    with patch('core.png_render_timing.fast_png_meshes', return_value=nullcontext()):
                        export._save_heatmap_png(expected, cube, variant, drr=drr)
                    hits = []
                    draw = png_mesh._draw_rectangles

                    def record(*args):
                        handled = draw(*args)
                        hits.append(handled)
                        return handled

                    with patch.object(png_mesh, '_draw_rectangles', record):
                        export._save_heatmap_png(actual, cube, variant, drr=drr)
                    self.assertTrue(any(hits))
                    with Image.open(expected) as ref, Image.open(actual) as result:
                        self.assertEqual(result.size, ref.size)
                        self.assertEqual(result.info, ref.info)
                        self.assertEqual(result.mode, ref.mode)
                        self.assertEqual(result.tobytes(), ref.tobytes())
        np.testing.assert_array_equal(z, before)

    def test_unusual_meshes_delegate_and_restore_renderer(self):
        fig = Figure(figsize=(4., 4.), dpi=100)
        canvas = FigureCanvasAgg(fig)
        renderer = canvas.get_renderer()
        original = renderer.draw_quad_mesh
        x, y = np.meshgrid(np.linspace(0, 1, 251), np.linspace(0, 1, 131))
        z = np.random.default_rng(4).normal(size=(130, 250))
        for variant in ('skew', 'alpha', 'unsnapped', 'half_pixel_clip'):
            with self.subTest(variant=variant):
                fig.clear()
                ax = fig.add_axes([.1, .02625 if variant == 'half_pixel_clip' else .1, .8, .8])
                ax.pcolormesh(x + y * .03 if variant == 'skew' else x, y, z,
                              snap=variant != 'unsnapped', alpha=.5 if variant == 'alpha' else 1.)
                with patch.object(renderer, 'draw_quad_mesh', wraps=original) as fallback:
                    with png_mesh.fast_png_meshes(renderer):
                        canvas.draw()
                    fallback.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            with png_mesh.fast_png_meshes(renderer):
                raise RuntimeError('interrupted')
        self.assertIs(renderer.draw_quad_mesh, original)
