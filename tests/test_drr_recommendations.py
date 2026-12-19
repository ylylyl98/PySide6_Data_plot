"""Integration coverage for DRR display recommendations in a separate Qt process."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class DrrRecommendationIntegrationTests(unittest.TestCase):
    def test_isolated_recommendations(self):
        with TemporaryDirectory() as temporary:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                       QT_SCALE_FACTOR="1", MPLBACKEND="agg", MPLCONFIGDIR=temporary,
                       XDG_CONFIG_HOME=temporary, XDG_CACHE_HOME=temporary)
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--isolated"],
                                    cwd=Path(__file__).resolve().parents[1], env=env,
                                    capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def _isolated():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import time
    from dataclasses import replace
    import numpy as np
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings, Qt, QUrl
    from PySide6.QtGui import QGuiApplication, QMouseEvent
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuick import QQuickWindow
    from core.loader import DataCube
    from ui_qt.quick.drr_display_state import DrrDisplayState

    app = QGuiApplication([])
    # Windows' offscreen plugin cannot enumerate installed fonts by itself.
    from ui_qt.typography import install_application_font
    install_application_font(app)

    def settle():
        for _ in range(40):
            app.processEvents()
            time.sleep(.001)

    class Cases(unittest.TestCase):
        def setUp(self):
            self.tmp = TemporaryDirectory()
            self.addCleanup(self.tmp.cleanup)
            self.state = DrrDisplayState(settings=QSettings(self.tmp.name + '/settings.ini', QSettings.Format.IniFormat))
            self.addCleanup(self.state.close)
            x = np.linspace(1., 3., 121)
            y = np.linspace(-1., 1., 21)
            rng = np.random.default_rng(7)
            z = rng.normal(0, .02, (len(y), len(x)))
            z[:, 30:90] += np.sin(y[:, None] * 3) * np.sin(x[None, 30:90] * 12)
            self.raw = DataCube(x, y, z, 'Gate', 'Raw DRR', 'ΔR/R')
            self.second = replace(self.raw, Z=z * .01, title='Second derivative')
            self.state.sync_cube(self.raw, self.second)

        def value(self, key):
            return self.state.snapshot['numbers'][key]['value']

        def distinct_bands(self):
            x = self.second.energy
            z = np.random.default_rng(1).normal(0., .01, self.second.Z.shape)
            for center, height in ((1.4, 1.), (2., 8.), (2.6, 1.)):
                z += height * np.exp(-((x - center) / .07) ** 2)
            self.state.sync_cube(self.raw, replace(self.second, Z=z))

        def separated_products(self):
            x = np.linspace(0, 10, 501)
            y = np.linspace(-1, 1, 40)
            noise = np.random.default_rng(3).normal(0, .01, (40, len(x)))
            raw = noise + 5 * np.exp(-((x - 2.8) / .14) ** 2)
            second = noise + 10 * np.exp(-((x - 4) / .14) ** 2) + np.exp(-((x - 7) / .14) ** 2)
            self.state.sync_cube(replace(self.raw, energy=x, gate=y, Z=raw),
                                 replace(self.second, energy=x, gate=y, Z=second))

        def test_preview_trim_then_split_compare_and_restore_full_spectrum(self):
            self.separated_products()
            before = self.state._numbers.copy()
            settings = self.state.settings.allKeys()
            self.assertTrue(self.state.apply_preview_trim())
            self.assertTrue(0 < self.value('axis.xmin') < 2.8)
            self.assertTrue(7 < self.value('axis.xmax') < 10)
            for key in before.keys() - {'axis.xmin', 'axis.xmax'}:
                self.assertEqual(self.value(key), before[key])
            cut, = self.state.apply_preview_regions()
            self.assertTrue(4 < cut < 7)
            self.assertEqual(self.state.apply_preview_contrast(), 2)
            self.assertEqual(self.state.settings.allKeys(), settings)
            self.assertTrue(self.state.setNumber('second.right_vmax', '25'))
            before_compare = self.state._numbers.copy()
            self.state.sync_cube(replace(self.state._raw, Z=self.state._raw.Z * 2),
                                 replace(self.state._second, Z=self.state._second.Z * 4),
                                 preserve_view=True)
            self.assertEqual(self.state._numbers, before_compare)
            self.assertEqual(self.state._split_scale('second').split_x, cut)
            self.assertTrue(self.state.invoke('auto.x'))
            self.assertEqual((self.value('axis.xmin'), self.value('axis.xmax')), (0., 10.))
            self.assertEqual(self.state._split_scale('second').split_x, cut)
            self.assertFalse(self.state._memory.preview_trimmed)

        def test_preview_trim_protects_viewport_user_and_fixed_limits(self):
            self.separated_products()
            self.state._memory.viewport = dict(xlim=(.5, 9.))
            self.assertFalse(self.state.apply_preview_trim())
            self.state._memory.viewport.clear()
            self.assertTrue(self.state.setFlag('fix.axis.xmax', True))
            self.assertFalse(self.state.apply_preview_trim())
            self.assertTrue(self.state.setFlag('fix.axis.xmax', False))
            self.assertTrue(self.state.setNumber('axis.xmin', '.75'))
            self.assertFalse(self.state.apply_preview_trim())
            self.separated_products()
            self.assertTrue(self.state.apply_preview_trim())
            self.separated_products()
            self.assertFalse(self.state._memory.preview_trimmed)
            self.assertEqual((self.value('axis.xmin'), self.value('axis.xmax')), (0., 10.))
            self.assertTrue(self.state.invoke('auto.x'))
            self.assertFalse(self.state.apply_preview_trim())

        def test_preview_regions_are_temporary_and_shared_by_both_products(self):
            self.distinct_bands()
            actions = []
            self.state.actionRequested.connect(actions.append)
            settings = self.state.settings.allKeys()
            raw = {k: v for k, v in self.state._numbers.items() if k.startswith('raw.')}
            cuts = self.state.apply_preview_regions()
            self.assertEqual(len(cuts), 2)
            self.assertEqual(self.state.apply_preview_contrast(), 3)
            self.assertEqual(self.state.apply_preview_regions(), ())
            for product in ('raw', 'second'):
                scale = self.state._split_scale(product, validate=True)
                self.assertEqual((scale.split_x, scale.split_x2), cuts)
            self.assertEqual(raw, {key: self.value(key) for key in raw})
            self.assertEqual(actions, [])
            self.assertEqual(settings, self.state.settings.allKeys())
            self.state.sync_cube(replace(self.raw), self.second)
            self.assertIsNone(self.state._split_scale('second'))
            self.assertFalse(self.state._memory.borrowed)

        def test_new_preview_band_recovers_dormant_out_of_range_raw_scale(self):
            self.distinct_bands()
            self.state._numbers.update({'raw.middle_vmin': 5., 'raw.middle_vmax': 6.})
            self.assertEqual(len(self.state.apply_preview_regions()), 2)
            limits = self.state._split_scale('raw')
            self.assertLess(limits.middle_vmin, 0.)
            self.assertTrue(self.state.invoke('auto.raw.middle'))
            self.assertEqual(self.state._split_scale('raw'), limits)

        def test_preview_regions_preserve_existing_single_and_split_layouts(self):
            self.distinct_bands()
            memory = self.state._memory
            memory._borrow('choices', 'regionCount', 0, origin='F')
            self.assertEqual(self.state.apply_preview_regions(), ())
            memory.reset_borrowed()
            self.assertTrue(self.state.setFlag('fix.axis.xmin', True))
            self.assertEqual(self.state.apply_preview_regions(), ())
            self.assertTrue(self.state.setFlag('fix.axis.xmin', False))
            self.assertTrue(self.state.setChoice('regionCount', 1))
            self.assertEqual(self.state.apply_preview_regions(), ())
            self.assertTrue(self.state.setChoice('regionCount', 0))
            self.assertEqual(self.state.apply_preview_regions(), ())

        def test_preview_overall_uses_visible_data_and_stays_automatic(self):
            viewport = dict(xlim=(1.75, 2.25), ylim=(-.5, .5))
            self.state._memory.viewport = viewport.copy()
            before = self.state._numbers.copy()
            actions = []
            self.state.actionRequested.connect(actions.append)
            self.assertEqual(self.state.apply_preview_contrast(), 1)
            self.assertTrue(self.state.second_auto_scale)
            self.assertEqual(self.state._memory.viewport, viewport)
            self.assertEqual(actions, [])
            limits = ('second.vmin', 'second.vmax')
            self.assertEqual({k: self.value(k) for k in before if k not in limits},
                             {k: v for k, v in before.items() if k not in limits})
            visible = self.second.Z[5:16, 45:76]
            for key, expected in zip(limits, np.percentile(visible, [1, 99])):
                self.assertEqual(self.value(key), self.state._quantize(key, expected))
            self.assertTrue(self.state.setNumber('second.vmin', '-3'))
            self.assertEqual(self.state.apply_preview_contrast(), 0)
            self.assertEqual(self.value('second.vmin'), -3)
            self.state.sync_cube(self.raw)
            self.assertEqual(self.state.apply_preview_contrast(), 0)

        def test_preview_split_regions_match_independent_overall_commands(self):
            for count, sides in ((2, ('left', 'right')), (3, ('left', 'middle', 'right'))):
                self.assertTrue(self.state.setChoice('regionCount', count - 1))
                self.assertTrue(self.state.setFlag('fix.second.left_vmin', True))
                saved = self.value('second.left_vmin')
                before = self.state._numbers.copy()
                self.assertEqual(self.state.apply_preview_contrast(), count)
                self.assertEqual(self.value('second.left_vmin'), saved)
                preview = self.state._numbers.copy()
                for key in before:
                    if not key.startswith('second.'):
                        self.assertEqual(preview[key], before[key])
                for side in sides:
                    self.assertTrue(self.state.invoke('recommend.overall.second.' + side))
                self.assertEqual(self.state._numbers, preview)

        def test_preview_skips_fixed_protected_or_empty_regions(self):
            self.assertTrue(self.state.setChoice('regionCount', 2))
            for bound in ('vmin', 'vmax'):
                self.assertTrue(self.state.setFlag('fix.second.left_' + bound, True))
                self.state._memory.protected.add('second.middle_' + bound)
            before = self.state._numbers.copy()
            self.assertEqual(self.state.apply_preview_contrast(), 1)
            for key in before:
                if not key.startswith('second.right_'):
                    self.assertEqual(self.value(key), before[key])
            self.state._memory.viewport = dict(xlim=(1., 1.5))
            self.assertEqual(self.state.apply_preview_contrast(), 0)
            self.assertFalse(self.state.error)

        def test_single_product_strength_fix_auto_and_data_are_preserved(self):
            original = [a.copy() for a in (self.raw.energy, self.raw.gate, self.raw.Z, self.second.Z)]
            cmap = self.state.heatmap_params(self.second, 'second').cmap
            raw_before = (self.value('raw.vmin'), self.value('raw.vmax'))
            self.assertTrue(self.state.setNumber('raw.vmin', '-2'))
            self.assertTrue(self.state.setFlag('fix.raw.vmin', True))
            raw_before = (self.value('raw.vmin'), self.value('raw.vmax'))
            self.assertTrue(self.state.setFlag('zero', True))
            for strength in range(4):
                self.assertTrue(self.state.setChoice('recommendStrength', strength))
                self.assertTrue(self.state.invoke('recommend.weak.second'), self.state.error)
                self.assertFalse(self.state.snapshot['flags']['zero']['checked'])
                self.assertEqual(self.state.heatmap_params(self.second, 'second').cmap, cmap)
                self.assertEqual((self.value('raw.vmin'), self.value('raw.vmax')), raw_before)
            self.assertIn('0p60', cmap.lower())
            self.assertTrue(self.state.invoke('recommend.weak.raw'), self.state.error)
            self.assertEqual(self.value('raw.vmin'), -2)
            self.assertTrue(self.state.snapshot['flags']['fix.raw.vmin']['checked'])
            self.assertTrue(self.state.invoke('auto.raw'))
            self.assertEqual(self.value('raw.vmin'), -2)
            self.assertTrue(self.state.invoke('auto.second'))
            self.assertEqual(self.value('raw.vmin'), -2)
            for actual, expected in zip((self.raw.energy, self.raw.gate, self.raw.Z, self.second.Z), original):
                np.testing.assert_array_equal(actual, expected)

        def test_split_recommendations_are_independent_and_saved(self):
            from core.drr_display_settings import find_candidates, save_snapshot
            self.assertTrue(self.state.setChoice('regionCount', 2))
            before = {k: self.value(k) for k in ('raw.left_vmin', 'raw.left_vmax', 'second.left_vmin', 'second.left_vmax', 'second.right_vmin', 'second.right_vmax')}
            self.assertTrue(self.state.invoke('recommend.overall.second.middle'), self.state.error)
            self.assertEqual(before, {k: self.value(k) for k in before})
            middle = (self.value('second.middle_vmin'), self.value('second.middle_vmax'))
            self.assertTrue(self.state.invoke('recommend.weak.raw.left'), self.state.error)
            self.assertEqual(middle, (self.value('second.middle_vmin'), self.value('second.middle_vmax')))
            expected = (self.value('raw.left_vmin'), self.value('raw.left_vmax'))
            save_snapshot(self.tmp.name, self.state.capture_state(['a_720nmc.csv']))
            restored = DrrDisplayState(settings=QSettings(self.tmp.name + '/restored.ini', QSettings.Format.IniFormat))
            self.addCleanup(restored.close)
            restored.sync_cube(self.raw, self.second)
            self.assertTrue(restored.restore_candidates(find_candidates(self.tmp.name, ['a_720nmc.csv']), folder=self.tmp.name, files=['a_720nmc.csv']))
            self.assertEqual(expected, (restored.snapshot['numbers']['raw.left_vmin']['value'], restored.snapshot['numbers']['raw.left_vmax']['value']))

        def test_auto_uses_saved_zoom_and_rejects_hidden_or_fixed_regions(self):
            self.assertTrue(self.state.setChoice('regionCount', 1))
            self.state._memory.viewport = dict(xlim=(1.25, 1.75), ylim=(-.5, .5))
            right = (self.value('raw.right_vmin'), self.value('raw.right_vmax'))
            self.assertFalse(self.state.invoke('auto.raw.right'))
            self.assertIn('visible', self.state.error)
            self.assertEqual(right, (self.value('raw.right_vmin'), self.value('raw.right_vmax')))
            self.assertTrue(self.state.invoke('auto.raw.left'))
            expected = np.percentile(self.raw.Z[5:16, 15:46], [.01, 99.99])
            np.testing.assert_allclose([self.value('raw.left_vmin'), self.value('raw.left_vmax')],
                                       np.round(expected, 6))
            for bound in ('vmin', 'vmax'):
                self.assertTrue(self.state.setFlag('fix.raw.left_' + bound, True))
            self.assertFalse(self.state.invoke('auto.raw.left'))
            self.assertIn('fixed', self.state.error)
            self.assertTrue(self.state.setFlag('fix.raw.left_vmin', False))
            self.assertTrue(self.state.invoke('auto.raw.left'))
            self.assertFalse(self.state.error)

        def test_tiny_positive_range_survives_auto_recommendation_and_restore(self):
            z = np.linspace(1e-7, 2e-7, self.raw.Z.size).reshape(self.raw.Z.shape)
            tiny = replace(self.raw, Z=z)
            self.state.sync_cube(tiny)
            self.assertTrue(self.state.setFlag('log', True), self.state.error)
            for command, percentiles in (('auto.raw', (.01, 99.99)), ('recommend.overall.raw', (1, 99))):
                self.assertTrue(self.state.invoke(command), self.state.error)
                expected = np.percentile(z, percentiles)
                np.testing.assert_allclose([self.value('raw.vmin'), self.value('raw.vmax')], expected)
            saved = self.state.capture_state(['tiny.csv'])
            self.assertTrue(self.state.restore_candidates({'exact': saved}, folder=self.tmp.name, files=['tiny.csv']))
            params = self.state.heatmap_params(tiny)
            np.testing.assert_allclose([params.vmin, params.vmax], expected)

        def test_empty_region_reports_error_without_changes(self):
            self.raw.Z[:, :] = np.nan
            before = (self.value('raw.vmin'), self.value('raw.vmax'))
            self.assertFalse(self.state.invoke('recommend.weak.raw'))
            self.assertTrue(self.state.error)
            self.assertEqual(before, (self.value('raw.vmin'), self.value('raw.vmax')))

        def test_x_recommendation_keeps_boundary_fixed_axis_and_colors(self):
            self.assertTrue(self.state.setChoice('regionCount', 1))
            self.state.setFlag('fix.axis.xmin', True)
            keys = ('axis.xmin', 'axis.ymin', 'axis.ymax', 'boundary.x0', 'raw.left_vmin', 'raw.left_vmax', 'second.right_vmin', 'second.right_vmax')
            before = {key: self.value(key) for key in keys}
            self.assertTrue(self.state.invoke('recommend.x'), self.state.error)
            self.assertEqual(before, {key: self.value(key) for key in keys})
            self.assertLess(self.value('axis.xmin'), self.value('boundary.x0'))
            self.assertGreater(self.value('axis.xmax'), self.value('boundary.x0'))
            self.assertTrue(self.state.invoke('auto.x'))
            self.assertEqual(self.value('axis.xmin'), before['axis.xmin'])
            self.assertAlmostEqual(self.value('axis.xmax'), self.raw.energy.max())

        def test_x_recommendation_actually_trims_empty_edges(self):
            x = np.linspace(0, 10, 501)
            y = np.linspace(-1, 1, 40)
            rng = np.random.default_rng(3)
            z = rng.normal(0, .1, (40, len(x)))
            z += 100 * np.exp(-((x - 4) / .2) ** 2)
            z += 1.2 * np.exp(-((x - 7) / .22) ** 2)
            raw = DataCube(x, y, z, 'Gate', 'Raw', 'ΔR/R')
            self.state.sync_cube(raw, replace(raw, Z=z * .01))
            self.assertTrue(self.state.invoke('auto.x'))
            self.assertTrue(self.state.invoke('recommend.x'), self.state.error)
            self.assertGreater(self.value('axis.xmin'), 0)
            self.assertLess(self.value('axis.xmin'), 3.8)
            self.assertGreater(self.value('axis.xmax'), 7.2)
            self.assertLess(self.value('axis.xmax'), 10)
            self.assertTrue(self.state.invoke('auto.x'))
            self.assertEqual((self.value('axis.xmin'), self.value('axis.xmax')), (0, 10))

        def test_qml_recommend_button_click_updates_limits(self):
            engine = QQmlEngine()
            component = QQmlComponent(engine, QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / 'ui_qt/quick/qml/Display.qml')))
            self.assertTrue(component.isReady(), str(component.errors()))
            panel = component.createWithInitialProperties({'bridge': self.state})
            self.assertIsNotNone(panel, str(component.errors()))
            window = QQuickWindow()
            window.resize(360, 2000)
            panel.setWidth(360)
            panel.setHeight(2000)
            panel.setParentItem(window.contentItem())
            window.show()
            settle()
            def find(item, name):
                if item.objectName() == name:
                    return item
                return next((found for child in item.childItems() if (found := find(child, name)) is not None), None)
            button = find(panel, 'drr_action_recommend.weak.raw')
            self.assertIsNotNone(button)
            self.assertTrue(button.isVisible())
            before = (self.value('raw.vmin'), self.value('raw.vmax'))
            point = button.mapToScene(button.boundingRect().center())
            global_point = window.mapToGlobal(point.toPoint())
            for kind, buttons in ((QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                QCoreApplication.sendEvent(window, QMouseEvent(kind, point, global_point, Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier))
            settle()
            self.assertNotEqual(before, (self.value('raw.vmin'), self.value('raw.vmax')))
            shot = window.grabWindow()
            self.assertFalse(shot.isNull())
            if os.environ.get('DRR_RECOMMEND_SCREENSHOT'):
                self.assertTrue(shot.save(os.environ['DRR_RECOMMEND_SCREENSHOT']))
            self.assertTrue(self.state.setChoice('regionCount', 2))
            self.assertTrue(self.state.setChoice('colorProduct', 1))
            settle()
            for side in ('left', 'middle', 'right'):
                for mode in ('overall', 'weak'):
                    item = find(panel, 'drr_action_recommend.' + mode + '.second.' + side)
                    self.assertIsNotNone(item)
                    self.assertTrue(item.isVisible())
                    left = item.mapToItem(panel, item.boundingRect().topLeft()).x()
                    right = item.mapToItem(panel, item.boundingRect().topRight()).x()
                    self.assertGreaterEqual(left, 0, item.objectName())
                    self.assertLessEqual(right, 360, item.objectName())
            if os.environ.get('DRR_RECOMMEND_SCREENSHOT_SPLIT'):
                self.assertTrue(window.grabWindow().save(os.environ['DRR_RECOMMEND_SCREENSHOT_SPLIT']))
            panel.setParentItem(None)
            panel.deleteLater()
            window.close()
            window.deleteLater()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            settle()

    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Cases))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(_isolated()) if '--isolated' in sys.argv else unittest.main()
