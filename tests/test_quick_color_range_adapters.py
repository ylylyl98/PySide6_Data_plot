import unittest
from types import SimpleNamespace
import numpy as np
from ui_qt.quick.color_range_adapters import CompareColorAdapter, McdColorAdapter


class ColorRangeAdapterTests(unittest.TestCase):
    def test_compare_ranges_are_independent_and_recolor_atomically(self):
        cube = SimpleNamespace(Z=np.array([[1., 2., 3., 4.]]), energy=np.array([0., 1., 2., 3.]))
        v = dict(view='intensity', split=True, log=False, xmin=0, xmax=4, ymin=0, ymax=1, splitX=2,
                 leftMin=1., leftMax=2., rightMin=3., rightMax=4., vmin=1., vmax=4., vpMin=-1., vpMax=1.)
        fixed = {key: False for key in ('leftMin', 'leftMax', 'rightMin', 'rightMax', 'vmin', 'vmax', 'vpMin', 'vpMax')}
        updates = []
        b = SimpleNamespace(_values=v, _fixed=fixed, _derived={'KK': cube}, _busy=False, _closed=False,
            _assignments={}, _heatmap_renders={'KK': True}, _roi=lambda cube, side: cube.Z.ravel(),
            _update_plot_colors=lambda: updates.append((v['leftMin'], v['leftMax'])), _publish=lambda: None,
            _canvas=SimpleNamespace(last_render_ms=25.))
        adapter = CompareColorAdapter(b)
        self.assertEqual(adapter.render_seconds(), .025)
        self.assertEqual([g['id'] for g in adapter.describe()['groups']], ['left', 'right'])
        self.assertTrue(adapter.apply_pair('left', 5., 6.))
        self.assertEqual(updates, [(5., 6.)])
        self.assertEqual((v['rightMin'], v['rightMax']), (3., 4.))
        fixed['leftMin'] = True
        self.assertTrue(adapter.apply_pair('left', 4., 6.))
        self.assertTrue(fixed['leftMin'])
        v['view'] = 'vp'
        self.assertEqual([g['id'] for g in adapter.describe()['groups']], ['vp'])
        self.assertFalse(adapter.apply_pair('vp', -2., 1.))

    def test_mcd_map_controls_follow_compact_panel_and_fix(self):
        cube = SimpleNamespace(Z=np.array([[-1., 1.]]))
        result = SimpleNamespace(cube=lambda name: cube)
        values = dict(map='Combo', panel='spectra', xmin=0., xmax=1., ymin=-1., ymax=1., vmin=-1., vmax=1., fixColors=False, centerZero=False)
        calls = []
        b = SimpleNamespace(_closed=False, _exporting=False, _compact=False, _current=lambda: True,
            _products=SimpleNamespace(result=result), _values=values, _recolor_map=lambda: calls.append('recolor') or True,
            _publish=lambda: None, _canvas=None)
        adapter = McdColorAdapter(b)
        self.assertEqual(adapter.render_seconds(), 0.)
        self.assertEqual(len(adapter.describe()['groups']), 1)
        self.assertTrue(adapter.apply_pair('map', -2., 3.))
        self.assertEqual(calls, ['recolor'])
        values['centerZero'] = True
        self.assertTrue(adapter.describe()['groups'][0]['symmetric'])
        self.assertTrue(adapter.apply_pair('map', -4., 3.))
        self.assertEqual((values['vmin'], values['vmax']), (-4., 3.))
        values['fixColors'] = True
        self.assertTrue(adapter.apply_pair('map', -3., 3.))
        self.assertTrue(values['fixColors'])
        b._compact = True
        self.assertEqual(adapter.describe()['groups'], [])

    def _mcd_auto_fixture(self, z):
        from functools import partial
        from matplotlib.figure import Figure
        from core.loader import DataCube
        from ui_qt.quick.color_range_controller import ColorRangeController
        from ui_qt.quick.mcd_bridge import McdBridge

        xlim, ylim = (1., 3.), (-1., 1.)
        cube = DataCube(np.array([1., 2., 3.]), np.array([-1., 0., 1.]), np.array(z, dtype=float),
                        'B field', 'MCD color test', 'MCD')
        axis = Figure().add_subplot()
        axis.set_xlim(xlim)
        axis.set_ylim(ylim)
        mesh = axis.pcolormesh(cube.energy, cube.gate, cube.Z, vmin=-1., vmax=1.)
        values = dict(map='Combo', panel='map', xmin=xlim[0], xmax=xlim[1], ymin=ylim[0], ymax=ylim[1],
                      vmin=-1., vmax=1., fixX=False, fixY=False, fixColors=False, centerZero=False)

        def recolor():
            mesh.set_clim(values['vmin'], values['vmax'])
            return True

        result = SimpleNamespace(cube=lambda name: cube)
        bridge = SimpleNamespace(_closed=False, _exporting=False, _compact=False, _current=lambda: True,
                                 _products=SimpleNamespace(result=result), _values=values, _axes={'map': axis},
                                 _heatmap_cube=cube, _heatmap_params=SimpleNamespace(xlim=xlim, ylim=ylim),
                                 _recolor_map=recolor, _publish=lambda: None, _canvas=None)
        bridge._visible_color_limits = partial(McdBridge._visible_color_limits, bridge)
        bridge._auto_ranges = partial(McdBridge._auto_ranges, bridge)
        return bridge, ColorRangeController(McdColorAdapter(bridge)), axis, mesh

    def test_mcd_auto_colors_follow_visible_energy_and_field(self):
        bridge, controller, axis, mesh = self._mcd_auto_fixture([[100, 3, 4], [100, 6, 7], [100, 100, 100]])
        axis.set_xlim(3.1, 1.9)
        axis.set_ylim(-1.1, .1)
        controller.autoRange('map')
        expected = np.percentile([3, 4, 6, 7], [.01, 99.99])
        self.assertEqual(controller.snapshot['error'], '')
        np.testing.assert_allclose(mesh.get_clim(), expected)
        np.testing.assert_allclose(axis.get_xlim(), (3.1, 1.9))
        np.testing.assert_allclose(axis.get_ylim(), (-1.1, .1))

        # An axis edit queued before redraw supersedes the displayed viewport.
        bridge._values['xmax'] = 1.5
        controller.autoRange('map')
        self.assertEqual(mesh.get_clim(), (99., 101.))

    def test_mcd_auto_colors_handle_constant_empty_and_fixed_maps(self):
        bridge, controller, axis, mesh = self._mcd_auto_fixture(np.zeros((3, 3)))
        bridge._auto_ranges()
        self.assertLess(bridge._values['vmin'], 0.)
        self.assertGreater(bridge._values['vmax'], 0.)
        controller.autoRange('map')
        low, high = mesh.get_clim()
        self.assertEqual(controller.snapshot['error'], '')
        self.assertLess(low, 0.)
        self.assertGreater(high, 0.)

        axis.set_xlim(10., 11.)
        controller.autoRange('map')
        self.assertIn('no finite', controller.snapshot['error'])
        self.assertEqual(mesh.get_clim(), (low, high))

        bridge._values['fixColors'] = True
        axis.set_xlim(1., 3.)
        controller.autoRange('map')
        self.assertIn('fixed', controller.snapshot['error'])
        self.assertEqual(mesh.get_clim(), (low, high))


if __name__ == '__main__':
    unittest.main()
