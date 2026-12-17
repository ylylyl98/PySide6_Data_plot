import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
import pandas as pd
from core.megasweep.workflow import load_dataset, load_background, analyze, default_parameters

class MegasweepCoreTests(unittest.TestCase):
    def test_compact_pl_scan_matches_script_arrays_and_handles_missing_channels(self):
        from core.megasweep.megasweep_analysis import estimate_global_baseline

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'pl.csv'
            path.write_text('Vbg,Vtg,700,710,720,730,740,750,760,Note\n'
                            '0,0,1,2,3,4,5,6,7,a\n0,1,8,,10,11,12,13,14,b\n'
                            '1,0,,inf,-inf,,,,,c\n1,1,9,1,3,4,8,6,7,d\n')
            full = load_dataset(path)
            compact = load_dataset(path, retain_tables=False)
            self.assertNotIn('df', compact)
            self.assertNotIn('raw_data', compact)
            np.testing.assert_array_equal(compact['Intensity'], full['raw_data'][:, 2:])
            spectra, energy = compact['Intensity'], compact['energy']
            original = spectra.copy()
            baseline, info = estimate_global_baseline(spectra, energy, 1.7, 1.73, return_info=True)
            outside = spectra[:, (energy <= 1.7) | (energy >= 1.73)]
            expected = [np.percentile(row[np.isfinite(row)], 10) for row in outside if np.isfinite(row).any()]
            self.assertEqual(baseline, np.median(expected))
            self.assertEqual(info['used_spectrum_count'], 3)
            np.testing.assert_array_equal(spectra, original)

    def test_cut_selection_keeps_inclusive_edges_and_first_acquired_ties(self):
        from core.megasweep.megasweep_analysis import extract_line_cut, find_all_cut_values

        x = np.array([.25, -.25, .1, 0., np.nextafter(.25, 1), 0.])
        y = np.array([2., 2., 1., 1., 3., np.nan])
        signals = np.arange(12.).reshape(6, 2)
        cut = extract_line_cut(None, x, y, [1., 2.], cut_type='x', c_value=0.,
                               epsilon=.25, spectra=signals)
        np.testing.assert_array_equal(cut['spectra'], signals[[3, 0]])
        for eps in (0., .15, .25):
            expected = [v for v in np.unique(x) if len(set(y[(np.abs(x-v) <= eps) & np.isfinite(y)])) >= 2]
            self.assertEqual(find_all_cut_values(x, y, 'x', 1., eps), expected)

        # Two adjacent rounded values share the first measured point.
        cut = extract_line_cut(None, [0., 0.], [.4e-9, 1.2e-9], [1., 2.],
                               cut_type='doping', axis_space='transformed', spectra=signals[:2])
        np.testing.assert_array_equal(cut['spectra'], signals[[0, 0]])

    def test_derivative_reuses_only_matching_grid_and_window(self):
        from unittest.mock import patch
        from core.megasweep import spectral_processing as processing

        energy = np.array([1.91, 1.72, 1.61, 1.53, 1.47, 1.41, 1.3])
        def derivative(grid, window, missing=False):
            spectra = np.array([grid**2])
            if missing:
                spectra[0, 0] = np.nan
            return processing.process_spectral_slice(
                dict(energy=grid, spectra=spectra), 'second_derivative', window)['spectra'][0]

        processing._cached_derivative_weights.cache_clear()
        with patch.object(np.linalg, 'pinv', wraps=np.linalg.pinv) as fit:
            np.testing.assert_allclose(derivative(energy, 3), 2., atol=1e-10)
            result = derivative(energy.copy(), 3, missing=True)
            self.assertTrue(np.isnan(result[:2]).all())
            np.testing.assert_allclose(result[2:], 2., atol=1e-10)
            self.assertEqual(fit.call_count, len(energy))
            np.testing.assert_allclose(derivative(energy[::-1], 5), 2., atol=1e-10)
            energy[0] += .02
            np.testing.assert_allclose(derivative(energy, 5), 2., atol=1e-10)
            self.assertEqual(fit.call_count, 3 * len(energy))

    def test_frame_weight_and_zero_denominator(self):
        with TemporaryDirectory() as d:
            p=Path(d); pd.DataFrame({'x':[0,1], 'y':[0,0], '700':[4,4], '710':[8,8]}).to_csv(p/'sample.csv',index=False)
            pd.DataFrame({'700':[0], '710':[2]}).to_csv(p/'a.csv',index=False)
            pd.DataFrame({'700':[0,0,0], '710':[6,6,6]}).to_csv(p/'b.csv',index=False)
            ds=load_dataset(p/'sample.csv',mode='Reflection')
            bg=load_background([p/'a.csv',p/'b.csv'],ds['wavelength'])
            np.testing.assert_allclose(bg,[0,5]); self.assertEqual(default_parameters()['background_average'],'all_frames')
            result=analyze(ds,{'view':'slice','auto_background_scale':False,'cut_type':'y','cut_value':0},[p/'a.csv',p/'b.csv'])
            self.assertTrue(np.isnan(result['z'][:,0]).all()); np.testing.assert_allclose(result['z'][:,1],0.6)
            pd.DataFrame({'700':[1], '711':[1]}).to_csv(p/'wrong.csv',index=False)
            with self.assertRaises(ValueError): load_background([p/'wrong.csv'],ds['wavelength'])
    def test_map_preserves_missing(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'sample.csv'; pd.DataFrame({'x':[0,0,1], 'y':[0,1,0], '700':[10,11,12], '710':[9,10,11]}).to_csv(p,index=False)
            ds=load_dataset(p); result=analyze(ds,{'view':'intensity','energy_min':1.7,'energy_max':1.8,'baseline':0,'auto_baseline':False})
            self.assertEqual(result['z'].shape,(2,2)); self.assertTrue(np.isnan(result['z'][1,1]))
            np.testing.assert_array_equal(ds['x_data'],[0,0,1])

    def test_color_limits_resist_outliers_and_preserve_manual_ranges(self):
        from core.megasweep import megasweep_analysis as a

        values = np.r_[-10000, np.arange(1, 99), 10000, np.nan, np.inf]
        limits = a.resolve_color_limits(values)
        self.assertEqual(limits, (2.0, 97.0))
        coords = np.arange(values.size)
        fig, ax = a.plot_map(coords, coords, values)
        self.assertEqual(ax.collections[0].get_clim(), limits)
        self.assertTrue(a.update_map_colors(fig, values, 'jet', 30.0, 60.0))
        self.assertEqual(ax.collections[0].get_clim(), (30.0, 60.0))
        self.assertTrue(a.update_map_colors(fig, values, 'jet'))
        self.assertEqual(ax.collections[0].get_clim(), limits)

        cut = {'energy': coords, 'axis_values': [0], 'spectra': values[None, :]}
        _, ax = a.plot_line_cut_spectrogram(cut)
        expected = np.percentile(values[np.isfinite(values)], (0.5, 99.5))
        np.testing.assert_allclose(ax.collections[0].get_clim(), expected)
        self.assertEqual(a.resolve_color_limits([np.nan, np.inf]), (0.0, 1.0))
        self.assertEqual(a.resolve_color_limits([np.nan], -2.0, 3.0), (-2.0, 3.0))
        self.assertEqual(a.resolve_color_limits([1e-12, 2e-12, np.nan]), (1e-12, 2e-12))
        self.assertEqual(a.resolve_color_limits(np.r_[np.zeros(99), 1.0]), (0.0, 1.0))
        low, high = a.resolve_color_limits([4.0, 4.0, np.nan])
        self.assertLess(low, 4.0)
        self.assertGreater(high, 4.0)

    def test_transport_and_transformed_topology(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'t.csv'; pd.DataFrame({'Vbg':[0,0,1,1], 'Vtg':[0,1,0,1], 'current':[2,3,4,5]}).to_csv(p,index=False)
            ds=load_dataset(p,mode='Transport')
            result=analyze(ds,{'view':'transport_map','x_column':'Vbg','y_column':'Vtg','channel':'current'})
            np.testing.assert_array_equal(result['z'],[[2,3],[4,5]])
            curve=analyze(ds,{'view':'slice','x_column':'Vbg','y_column':'Vtg','channel':'current','cut_type':'Vbg','cut_value':0})
            np.testing.assert_array_equal(curve['values'],[2,3])

    def test_auto_baseline_and_background_scaling(self):
        from core.megasweep import megasweep_analysis as upstream
        with TemporaryDirectory() as d:
            p=Path(d); wavelengths=[780,790,800,810,820,830,840,850,860]
            data={'x':[1,0], 'y':[1,0]}
            for n,w in enumerate(wavelengths): data[str(w)]=[10+n, 20+2*n]
            pd.DataFrame(data).to_csv(p/'data.csv',index=False)
            pd.DataFrame({str(w):[5+n/2] for n,w in enumerate(wavelengths)}).to_csv(p/'bg.csv',index=False)
            ds=load_dataset(p/'data.csv'); params={'view':'intensity','energy_min':1.49,'energy_max':1.53}
            result=analyze(ds,params)
            oracle,info=upstream.estimate_global_baseline(ds['Intensity'],ds['energy'],1.49,1.53,return_info=True)
            self.assertEqual(result['diagnostics']['baseline'],oracle)
            ds['mode']='Reflection'
            result=analyze(ds,{'view':'rc_energy','energy_target':1.5,'auto_background_scale':True,'background_scale_windows':[(1.45,1.6)]},[p/'bg.csv'])
            self.assertEqual(result['diagnostics']['background_scale_frame'],1)
            self.assertAlmostEqual(result['diagnostics']['background_scale'],4.0)

    def test_background_windows_follow_measured_spectra_or_manual_recipe(self):
        from core.megasweep.megasweep_analysis import estimate_background_scale

        self.assertFalse(default_parameters()['auto_background_scale'])
        energy = np.linspace(1.05, 1.21, 100)
        background = np.ones(100)
        sample = np.tile([1., 4.], 50)
        sample[15:25] = sample[80:90] = 2.
        background[0:10] = 0
        scale, info = estimate_background_scale(sample, background, energy, None)
        self.assertEqual(scale, 2.)
        self.assertTrue(info['automatic_windows'])
        expected_count = sum(np.count_nonzero((energy >= lo) & (energy <= hi)) for lo, hi in info['windows'])
        self.assertEqual(info['channel_count'], expected_count)
        for (lo, hi), (start, stop) in zip(info['windows'], [(15, 24), (80, 89)], strict=True):
            self.assertTrue(energy[start] <= lo < hi <= energy[stop])
        _, shifted = estimate_background_scale(sample[::-1], background[::-1], energy[::-1] + .7, None)
        np.testing.assert_allclose(shifted['windows'], np.array(info['windows']) + .7)
        with self.assertRaisesRegex(ValueError, 'found 0'):
            estimate_background_scale(sample, background, energy, [(1.53, 1.545)])
        with self.assertRaisesRegex(ValueError, 'at least three'):
            estimate_background_scale(sample[:2], background[:2], energy[:2], None)

    def test_upstream_numeric_oracles(self):
        from core.megasweep import megasweep_analysis as a
        # Source algorithms at 2612f6f: duplicate coordinates stay point-cloud;
        # absent grid points remain NaN; background zero is explicitly masked.
        payload=a.build_map_payload([0,0,1],[0,0,1],[2,3,4])
        self.assertEqual(payload['grid_kind'],'irregular')
        np.testing.assert_array_equal(payload['z_flat'],[2,3,4])
        np.testing.assert_allclose(a.compute_transformed_coords(np.array([1.,2.]),np.array([3.,4.]),.5),[[3.5,5],[2.5,3]])
        np.testing.assert_allclose(a.compute_rc_spectra([[3.,0.,8.]],[1.,0.,4.]),[[2.,np.nan,1.]],equal_nan=True)
        self.assertAlmostEqual(a.compute_rc_at_energy_map(np.array([[0.,2.]]),np.array([1.,2.]),1.25)[0],.5)
        from core.megasweep.spectral_processing import process_spectral_slice
        energy=np.array([1.,1.1,1.4,1.8,2.]); cut={'energy':energy,'spectra':np.array([energy**2])}
        np.testing.assert_allclose(process_spectral_slice(cut,'second_derivative',5)['spectra'],2,atol=1e-10)

    def test_optical_axes_guess_before_metadata_and_validate(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'sample.csv'
            pd.DataFrame({'Ibias':[1,2], 'Vtg':[3,4], 'Vbg':[5,6], '700':[10,11]}).to_csv(p,index=False)
            ds=load_dataset(p)
            self.assertEqual((ds['x_name'],ds['y_name']),('Vbg','Vtg'))
            np.testing.assert_array_equal(ds['x_data'],[5,6])
            with self.assertRaisesRegex(ValueError,'swapped'):
                load_dataset(p,x_col='Vtg',y_col='Vbg')

    def test_gate_definitions_for_maps_cuts_and_export(self):
        import json
        from core.megasweep.workflow import slice_values, export_result

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'scan.csv'
            bg = np.array([0, 2, 4])
            tg = np.array([1, 2, 3])
            pd.DataFrame({'Vbg_set': bg, 'Vtg_set': tg, '700': [10, 20, 30],
                          '710': [9, 19, 29]}).to_csv(path, index=False)
            data = load_dataset(path)
            self.assertEqual(data['top_gate_axis'], 'y')
            params = dict(transformed=True, tg_is_y=False, convention='rTG+BG', ratio=2.,
                          energy_min=1.7, energy_max=1.8, auto_baseline=False, cut_type='efield',
                          cut_value=2., min_points=2)
            fixed = np.full(3, 2.)
            for convention, doping, efield in [('TG+rBG', tg + 2*bg, tg - 2*bg),
                                                ('rTG+BG', 2*tg + bg, fixed)]:
                result = analyze(data, dict(params, convention=convention))
                raw = result['data']
                np.testing.assert_allclose(raw['x_flat'], doping[raw['idx_flat']])
                np.testing.assert_allclose(raw['y_flat'], efield[raw['idx_flat']])
                self.assertTrue(result['parameters']['tg_is_y'])
            np.testing.assert_allclose(slice_values(data, params), [2.])
            cut = analyze(data, dict(params, view='slice'))
            np.testing.assert_allclose(cut['data']['axis_values'], 2*tg + bg)
            paths = export_result(result, folder, parameters=dict(params, convention='TG+rBG', ratio=3.))
            meta = json.loads(next(Path(p) for p in paths if Path(p).suffix == '.json').read_text(encoding='utf8'))
            self.assertTrue(meta['parameters']['tg_is_y'])
            self.assertEqual(meta['parameters']['convention'], 'rTG+BG')
            self.assertEqual(meta['parameters']['ratio'], 2.)
            for first, second, expected in [('Vtg_set', 'axis_b', 'x'), ('axis_a', 'axis_b', 'manual')]:
                pd.DataFrame({first: tg, second: bg, '700': [10, 20, 30],
                              '710': [9, 19, 29]}).to_csv(path, index=False)
                data = load_dataset(path, x_col=first, y_col=second)
                self.assertEqual(data['top_gate_axis'], expected)
                result = analyze(data, dict(params, tg_is_y=expected == 'x'))
                np.testing.assert_allclose(result['data']['y_flat'], fixed[result['data']['idx_flat']])

    def test_transport_labels_use_only_supplied_units(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'transport.csv'
            p.write_text('Vbg,Vtg,Current,Extra\nV,V,nA,\n0,0,2,1\n0,1,3,2\n1,0,4,3\n1,1,5,4\n',encoding='utf8')
            data=load_dataset(p,mode='Transport')
            params={'x_column':'Vbg','y_column':'Vtg','channel':'Current'}
            result=analyze(data,dict(params,view='transport_map'))
            self.assertEqual((result['x_label'],result['y_label'],result['signal_label']),('Vbg (V)','Vtg (V)','Current (nA)'))
            curve=analyze(data,dict(params,view='transport_curve'))
            self.assertEqual(curve['y_label'],'Current (nA)')
            cut=analyze(data,dict(params,view='slice',cut_type='Vbg',cut_value=0))
            self.assertEqual((cut['x_label'],cut['y_label']),('Vtg (V)','Current (nA)'))
            unlabeled=analyze(data,dict(params,view='transport_curve',channel='Extra'))
            self.assertEqual(unlabeled['y_label'],'Extra')

if __name__=='__main__': unittest.main()
