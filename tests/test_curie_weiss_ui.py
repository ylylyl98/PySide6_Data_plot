import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from core.mcd_extract import ProcessedMcdRecord, McdSeries
from ui_qt.curie_weiss_panel import CurieWeissPanel
from ui_qt.mcd_organizer_window import McdOrganizerWindow


def records(root):
    result = []
    for i, t in enumerate([3., 4., 6., 9., 15., 25.]):
        path = root / f'{i}.json'
        trace = root / f'{i}.csv'
        slope = 2 / (t + 4)
        with trace.open('w', newline='', encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(['B_increasing_T', 'corrected_signed_mean_increasing',
                             'B_decreasing_T', 'corrected_signed_mean_decreasing'])
            writer.writerows([[-.2, -.2*slope, .2, .2*slope], [0, 0, 0, 0],
                              [.2, .2*slope, -.2, -.2*slope]])
        result.append(ProcessedMcdRecord(str(i), path, trace, f'{i}.csv', 'test', '',
                      1.64, 5., 'mean', .2,
                      {'T': (t,t), 'Doping': (6.3,6.3), 'E-field': (0.,0.)},
                      {'T': 'measurement'}, slope, slope, t, t+.01))
    return result


class CurieWeissUiTests(unittest.TestCase):
    def test_three_method_comparison_preserves_default_and_exports_failures(self):
        with tempfile.TemporaryDirectory() as folder:
            panel = CurieWeissPanel()
            try:
                rr=records(Path(folder))
                panel.set_series('s',rr,{r.record_id:'G' for r in rr},('B increasing',))
                panel.refit()
                self.assertEqual(panel.method_combo.currentData(),'inverse')
                self.assertEqual(len(panel.method_comparison),3)
                self.assertEqual(panel.method_comparison[-1]['status'],'unavailable')
                self.assertEqual(panel.method_table.rowCount(),3)
                target=panel.export_method_comparison(Path(folder)/'comparison.json')
                saved=json.loads(target.read_text(encoding="utf-8"))
                self.assertEqual(len(saved['rows']),3)
                self.assertEqual(len(saved['points']),6)
                failed=[replace(r,increasing_slope_per_t=None) for r in rr]
                panel.set_series('failed',failed,{r.record_id:'G' for r in failed},('B increasing',))
                panel.refit()
                self.assertTrue(panel.method_export_btn.isEnabled())
                failure_path=panel.export_method_comparison(Path(folder)/'failed.json')
                failure=json.loads(failure_path.read_text(encoding="utf-8"))
                self.assertEqual(len(failure['rows']),3)
                self.assertEqual(failure['points'],[])
                panel.set_series('empty',[],{},('B increasing',))
                panel.refit()
                self.assertEqual(panel.method_table.rowCount(),0)
                self.assertFalse(panel.method_export_btn.isEnabled())
            finally:
                panel.close()

    def test_symmetric_controls_and_scan_preserve_applied_range(self):
        from tests.test_mcd_slope_refit import write_curved_trace
        with tempfile.TemporaryDirectory() as folder:
            r = records(Path(folder))
            for record in r:
                write_curved_trace(record)
            panel = CurieWeissPanel()
            try:
                panel.set_series('s', r, {x.record_id:'G' for x in r}, ('B increasing',))
                panel.field_refit_chk.setChecked(True)
                panel.b_halfwidth.setValue(.15)
                self.assertEqual((panel.b_min.value(), panel.b_max.value()), (-.15,.15))
                panel.asymmetric_chk.setChecked(True)
                panel.b_min.setValue(-.1)
                panel.b_max.setValue(.3)
                panel._scan_field_ranges()
                self.assertEqual((panel.b_min.value(), panel.b_max.value()), (-.1,.3))
                rows = [x for x in panel.range_scan_results if x['record_id']==r[0].record_id]
                narrow = next(x for x in rows if x['halfwidth_t']==.2)
                wide = next(x for x in rows if x['halfwidth_t']==.3)
                self.assertAlmostEqual(narrow['slope'], 2.)
                self.assertAlmostEqual(wide['slope'], 23/7)
                self.assertEqual(wide['n'], 7)
                panel.asymmetric_chk.setChecked(False)
                self.assertEqual((panel.b_min.value(), panel.b_max.value()), (-.15,.15))
                self.assertFalse(panel.range_scan_results)  # Changed settings invalidate the scan.
                panel._set_symmetric_range(.05)
                self.assertEqual((panel.b_min.value(), panel.b_max.value()), (-.05,.05))
                panel._scan_field_ranges()
                sparse = [r for r in panel.range_scan_results if r['halfwidth_t']==.05]
                self.assertTrue(sparse)
                self.assertTrue(all(r['status'] != 'ok' and r['slope'] is None for r in sparse))
            finally:
                panel.close()
                panel.deleteLater()

    def test_inverse_default_exports_errors_and_can_switch_to_slope_fit(self):
        with tempfile.TemporaryDirectory() as folder:
            r = records(Path(folder))
            for record in r:
                record.settings_path.write_text(json.dumps({'slopes': [dict(
                    branch='B increasing', region='low', status='ok',
                    center_ev=record.center_ev, width_mev=record.width_mev,
                    slope=record.increasing_slope_per_t, slope_se=.001)]}), encoding="utf-8")
            panel = CurieWeissPanel()
            try:
                panel.set_series('s', r, {x.record_id:'G' for x in r}, ('B increasing',))
                panel.refit()
                result = panel.results['B increasing']
                self.assertEqual(result.get('fit_space'), 'inverse_slope')
                self.assertAlmostEqual(result['theta_k'], -4)
                self.assertEqual(len(result['inverse_slope_se']), 6)
                self.assertAlmostEqual(result['inverse_slope_se'][0], .01225)
                self.assertEqual(len(panel.figure.axes), 1)
                self.assertTrue(panel.figure.axes[0].containers)
                from types import SimpleNamespace
                from ui_qt.matplotlib_theme import apply_display_theme, display_theme_from_resolved, LIGHT_PUBLICATION_THEME
                annotation = panel.figure.axes[0].texts[0]
                dark = display_theme_from_resolved(SimpleNamespace(name='dark'))
                apply_display_theme(panel.figure, dark)
                self.assertEqual(annotation.get_color(), dark.text)
                apply_display_theme(panel.figure, LIGHT_PUBLICATION_THEME)
                self.assertEqual(annotation.get_color(), LIGHT_PUBLICATION_THEME.text)
                target = panel.export_to(Path(folder))
                payload = json.loads((target/'fit.json').read_text(encoding="utf-8"))
                self.assertEqual(payload['fit_method'], 'inverse')
                self.assertIn('inverse_slope_se', payload['points'][0])
                panel.method_combo.setCurrentIndex(panel.method_combo.findData('slope'))
                panel.refit()
                self.assertIn('slope space', panel.results['B increasing']['method'])
                wrong_window = replace(r[0], center_ev=1.65)
                self.assertIsNone(panel._saved_slope_se(wrong_window, 'B increasing', r[0].increasing_slope_per_t))
            finally:
                panel.close()
                panel.deleteLater()

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_group_range_background_and_export_are_live(self):
        with tempfile.TemporaryDirectory() as folder:
            r = records(Path(folder))
            panel = CurieWeissPanel()
            try:
                panel.set_series('series', r, {x.record_id: 'Group 1' for x in r},
                                 ('B increasing', 'B decreasing'))
                panel.refit()
                self.assertAlmostEqual(panel.results['B increasing']['theta_k'], -4., places=4)
                panel.t_min.setValue(6)
                panel.refit()
                self.assertEqual(panel.results['B increasing']['n'], 4)
                destination = panel.export_to(Path(folder))
                saved = json.loads((destination / 'fit.json').read_text(encoding="utf-8"))
                self.assertEqual(saved['results']['B increasing']['n'], 4)
                with (destination/'points.csv').open(encoding='utf-8-sig') as handle:
                    self.assertEqual(len(list(csv.DictReader(handle))), 8)
                self.assertTrue((destination/'fit.png').is_file())
                self.assertEqual(saved['mcd_curves_index'], 'MCD_vs_B/index.csv')
                with (destination/saved['mcd_curves_index']).open(encoding='utf-8-sig') as handle:
                    curves = list(csv.DictReader(handle))
                self.assertEqual(len(curves), 4)
                self.assertEqual({float(row['temperature_K']) for row in curves}, {6., 9., 15., 25.})
                for row in curves:
                    with (destination/'MCD_vs_B'/row['csv_file']).open(encoding='utf-8-sig') as handle:
                        samples = list(csv.DictReader(handle))
                    self.assertEqual(len(samples), 3)
                    self.assertEqual([float(s['B_decreasing_T']) for s in samples], [.2, 0., -.2])
                panel.t_min.setValue(20)
                panel.refit()
                self.assertFalse(panel.results)
                self.assertFalse(panel.export_btn.isEnabled())
            finally:
                panel.close()
                panel.deleteLater()

    def test_curve_export_uses_selected_group_and_measured_temperature_with_saved_slopes(self):
        with tempfile.TemporaryDirectory() as folder:
            rr = records(Path(folder))
            other = replace(rr[0], record_id='other', center_ev=1.61)
            panel = CurieWeissPanel()
            try:
                panel.set_series('s', rr + [other],
                    {**{r.record_id: 'Group 1' for r in rr}, 'other': 'Group 2'}, ('B decreasing',))
                panel.temperature_combo.setCurrentIndex(panel.temperature_combo.findData('measured'))
                panel.t_min.setValue(6)
                panel.t_max.setValue(16)
                target = panel.export_to(Path(folder))
                self.assertFalse(panel.field_refit_chk.isChecked())
                with (target/'MCD_vs_B'/'index.csv').open(encoding='utf-8-sig') as handle:
                    curves = list(csv.DictReader(handle))
                self.assertEqual({float(row['temperature_K']) for row in curves}, {6.01, 9.01, 15.01})
                self.assertEqual({row['energy_group'] for row in curves}, {'Group 1'})
                self.assertNotIn('other', {row['record_id'] for row in curves})
                for row in curves:
                    with (target/'MCD_vs_B'/row['csv_file']).open(encoding='utf-8-sig') as handle:
                        reader = csv.DictReader(handle)
                        self.assertEqual(reader.fieldnames, ['B_decreasing_T', 'MCD_decreasing'])
            finally:
                panel.close()
                panel.deleteLater()

    def test_organizer_selection_and_non_temperature_state_clear_results(self):
        with tempfile.TemporaryDirectory() as folder:
            window = McdOrganizerWindow(Path(folder), auto_scan=False)
            try:
                r = records(Path(folder))
                window.records = r
                window.compare_combo.setCurrentIndex(window.compare_combo.findData('Temperature'))
                window._update_preview()
                panel = window.curie_weiss_panel
                panel.refit()
                self.assertEqual(panel.results['B increasing']['n'], 6)
                series = window._current_series()
                window._selected_record_ids[series.series_id] = {x.record_id for x in r[1:]}
                window._apply_inclusion_visibility()
                panel.refit()
                self.assertEqual(panel.results['B increasing']['n'], 5)
                window.compare_combo.setCurrentIndex(window.compare_combo.findData('E-field'))
                window._update_preview()
                self.assertFalse(panel.results)
                self.assertFalse(panel.export_btn.isEnabled())
            finally:
                window.close()
                window.deleteLater()

    def test_out_of_range_width_does_not_block_and_empty_selection_clears(self):
        with tempfile.TemporaryDirectory() as folder:
            r = records(Path(folder))
            r[0] = replace(r[0], width_mev=10.)
            panel = CurieWeissPanel()
            try:
                panel.set_series('s', r, {x.record_id:'G' for x in r}, ('B increasing',))
                panel.t_min.setValue(4.)
                panel.refit()
                self.assertEqual(panel.results['B increasing']['n'], 5)
                panel.set_series('s', [], {}, ('B increasing',))
                panel.refit()
                self.assertFalse(panel.results)
                self.assertNotIn('θCW =', panel.summary.toPlainText())
            finally:
                panel.close()
                panel.deleteLater()

    def test_energy_groups_and_measured_temperature_do_not_mix(self):
        with tempfile.TemporaryDirectory() as folder:
            r = records(Path(folder))
            other = [replace(x, record_id=x.record_id+'b', center_ev=1.58,
                             increasing_slope_per_t=3/(x.temperature_setpoint_k-1)) for x in r]
            groups = {x.record_id:'A' for x in r} | {x.record_id:'B' for x in other}
            panel = CurieWeissPanel()
            try:
                panel.set_series('s', r+other, groups, ('B increasing',))
                panel.refit()
                self.assertAlmostEqual(panel.results['B increasing']['theta_k'], -4, places=4)
                panel.group_combo.setCurrentIndex(panel.group_combo.findData('B'))
                panel.refit()
                self.assertAlmostEqual(panel.results['B increasing']['theta_k'], 1, places=4)
                panel.temperature_combo.setCurrentIndex(panel.temperature_combo.findData('measured'))
                panel.refit()
                self.assertAlmostEqual(panel.results['B increasing']['theta_k'], 1.01, places=4)
                panel.set_series('s', [replace(x, temperature_measured_k=None) for x in other], groups,
                                 ('B increasing',))
                panel.refit()
                self.assertFalse(panel.results)
            finally:
                panel.close()
                panel.deleteLater()

    def test_refit_field_range_updates_points_diagnostics_and_export(self):
        from tests.test_mcd_slope_refit import write_curved_trace
        with tempfile.TemporaryDirectory() as folder:
            r = records(Path(folder))
            for record in r:
                write_curved_trace(record)
                # Give each temperature a different amplitude while keeping curvature.
                text = record.trace_path.read_text(encoding="utf-8")
                rows = list(csv.reader(text.splitlines()))
                factor = 1/(record.temperature_setpoint_k + 4)
                for row in rows[1:]:
                    for i in (1,2,3,5,6,7):
                        row[i] = str(float(row[i])*factor)
                with record.trace_path.open('w', newline='', encoding="utf-8") as handle:
                    csv.writer(handle).writerows(rows)
            panel = CurieWeissPanel()
            try:
                panel.set_series('s', r, {x.record_id:'G' for x in r}, ('B increasing','B decreasing'))
                panel.field_refit_chk.setChecked(True)
                panel.refit()
                first = next(p for p in panel.points if p['record_id']=='0' and p['branch']=='B increasing')
                self.assertAlmostEqual(first['slope'], 2/7)
                panel.b_min.setValue(-.3)
                panel.b_max.setValue(.3)
                # Export must flush the pending refit and use the new bounds.
                target = panel.export_to(Path(folder))
                payload = json.loads((target/'fit.json').read_text(encoding="utf-8"))
                self.assertEqual(payload['field_range_t'], [-.3,.3])
                first = next(p for p in payload['points'] if p['record_id']=='0' and p['branch']=='B increasing')
                self.assertAlmostEqual(first['slope'], 23/49)
                self.assertEqual(first['field_point_count'], 7)
                self.assertTrue((target/'field_points.csv').is_file())
                self.assertTrue((target/'field_fit_preview.png').is_file())
                with (target/'MCD_vs_B'/'index.csv').open(encoding='utf-8-sig') as handle:
                    curves = list(csv.DictReader(handle))
                self.assertEqual(len(curves), len(r))
                with (target/'MCD_vs_B'/curves[0]['csv_file']).open(encoding='utf-8-sig') as handle:
                    curve = list(csv.DictReader(handle))
                with r[0].trace_path.open(encoding="utf-8") as handle:
                    original = list(csv.DictReader(handle))
                self.assertEqual(len(curve), len(original))
                for actual, expected in zip(curve, original):
                    self.assertAlmostEqual(float(actual['MCD_increasing']),
                                           float(expected['corrected_signed_mean_increasing']))
                panel.b_min.setValue(-.05)
                panel.b_max.setValue(.05)
                panel.refit()
                self.assertFalse(panel.results)
                self.assertFalse(panel.export_btn.isEnabled())
                self.assertTrue(panel.field_fits)
                self.assertTrue(all(f['slope'] is None for f in panel.field_fits))
                panel.field_refit_chk.setChecked(False)
                panel.refit()
                self.assertAlmostEqual(panel.results['B increasing']['theta_k'], -4, places=4)
                self.assertFalse(panel.field_fits)
            finally:
                panel.close()
                panel.deleteLater()


if __name__ == '__main__':
    unittest.main()
