"""Shared selection must retain Megasweep identities without DRR filtering."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QCoreApplication, QSettings, QUrl
from core.megasweep_catalog import scan, inventory
from ui_qt.quick.source_catalog import SourceCatalogBridge


OPTICAL = 'Vbg,Vtg,700,701\n0,0,3,4\n1,0,3,4\n0,1,3,4\n1,1,3,4\n'


class MegasweepCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Match the project suite's Widgets-capable test application. A bare
        # QCoreApplication here would prevent later GUI tests creating widgets.
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_candidates_include_scalar_and_optical_but_not_exports(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'optical.csv').write_text(OPTICAL, encoding="utf-8")
            (root / 'transport.csv').write_text('# acquisition\nVbg,Vtg,Current\n0,0,1e-9\n', encoding="utf-8")
            output = root / 'Processed Data' / 'Megasweep'
            output.mkdir(parents=True)
            (output / 'map.csv').write_text('x,y,z\n0,0,1\n', encoding="utf-8")
            rows = scan(root)['files']
            self.assertEqual({row['kind'] for row in rows}, {'Optical', 'Transport'})
            self.assertEqual(len(inventory(root)), 2)
            self.assertTrue(all(Path(row['id']).is_absolute() for row in rows))

    def test_picker_single_selection_and_no_pl_or_drr_filter_leak(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            first, second = root / 'first.csv', root / 'second.csv'
            first.write_text(OPTICAL, encoding="utf-8")
            second.write_text('X,Y,I\n0,0,3\n', encoding="utf-8")
            settings = QSettings(str(root / 'test.ini'), QSettings.IniFormat)
            picker = SourceCatalogBridge(settings=settings)
            try:
                self.assertTrue(picker._configure('megasweep', str(root), []))
                picker._catalog = scan(root)
                picker._catalog_validated = True
                picker._refresh_models()
                self.assertEqual(picker.filesModel.rowCount(), 2)
                picker.selectFile(str(first), True)
                picker.selectFile(str(second), True)
                self.assertEqual(picker.snapshot['selected'], [str(second.resolve())])
                picker.addExternal([QUrl.fromLocalFile(str(first))])
                self.assertEqual(picker.snapshot['selected'], [str(first.resolve())])
                self.assertTrue(picker.snapshot['canAccept'])
            finally:
                picker.close()


    def test_scope_selection_mode_isolation_and_reopen(self):
        from time import monotonic, sleep
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve(); current=root/'measurement'; nested=current/'nested'; other=root/'other'
            nested.mkdir(parents=True); other.mkdir()
            paths=[current/'current.csv',nested/'nested.csv',other/'other.csv']
            for path in paths: path.write_text(OPTICAL, encoding="utf-8")
            settings=QSettings(str(root/'picker.ini'),QSettings.IniFormat)
            picker=SourceCatalogBridge(settings=settings)
            def wait():
                until=monotonic()+10
                while picker.snapshot['busy'] and monotonic()<until:
                    self.app.processEvents(); sleep(.005)
                self.app.processEvents()
                self.assertFalse(picker.snapshot['busy']); self.assertFalse(picker.snapshot['error'])
            def shown(): return {row['id'] for row in picker.filesModel.rows}
            try:
                picker.openMegasweep(str(current),str(root),'PL',[str(paths[0])]); wait()
                self.assertEqual(picker.snapshot['megasweepScope'],'experiment'); self.assertEqual(shown(),{str(p) for p in paths})
                picker.setParameter('megasweepScope','folder'); wait()
                self.assertEqual(shown(),{str(paths[0])})
                picker.setParameter('query','does not exist')
                picker.openMegasweep(str(current),str(root),'PL',[str(paths[0])]); wait()
                self.assertEqual(picker.snapshot['query'],''); self.assertEqual(picker.snapshot['focused'],str(paths[0])); self.assertEqual(shown(),{str(paths[0])})
                picker.setParameter('megasweepScope','subfolders'); wait()
                self.assertEqual(shown(),{str(paths[0]),str(paths[1])})
                picker.setParameter('megasweepScope','experiment'); wait()
                self.assertEqual(shown(),{str(p) for p in paths})
                picker.openMegasweep(str(current),str(root),'Transport',[str(paths[0])]); wait()
                self.assertEqual(picker.snapshot['megasweepScope'],'experiment'); self.assertEqual(shown(),{str(paths[0])})
                picker.openMegasweep(str(current),str(root),'PL',[str(paths[1])]); wait()
                self.assertEqual(picker.snapshot['megasweepScope'],'experiment'); self.assertEqual(shown(),{str(p) for p in paths})
                self.assertEqual(picker.snapshot['focused'],str(paths[1]))
                picker.open('pl',str(current),[],False); wait()
                self.assertEqual(picker.snapshot['workflow'],'pl'); self.assertFalse(picker.snapshot['includeAll'])
            finally: picker.close()

    def test_only_two_dimensional_scans_below_a_sample_folder(self):
        from unittest.mock import patch
        import core.megasweep_catalog as catalog
        waves = ','.join(f'{700 + i / 4:.4f}' for i in range(400))
        columns = 'run_id,point_id,backend,Vtg_axis_a_set,Vbg_axis_b_set,Vtg_set,Vbg_set,Doping_set,Efield_set,' + waves
        flat = ',' + ','.join(['100.25'] * 400)
        def table(path, points, header=columns, run='run'):
            path.parent.mkdir(parents=True, exist_ok=True)
            rows = [f'{run},{i},PIXIS,{t},{b},{t},{b},nan,nan{flat}' for i, (t, b) in enumerate(points, 1)]
            path.write_text('\n'.join([header, *rows, '']), encoding="utf-8")
            return path
        grid = [(round(-3 + .2 * i, 3), round(-3 + .1 * j, 3)) for i in range(20)
                for j in (range(30) if i % 2 == 0 else reversed(range(30)))]
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve() / 'lab' / 'S900'
            name = 'S900~tg-3to0.8x20_bg-3to-0.1x30~VbNC~{}~pa_{}.csv'
            pixis = table(root / 'megasweep' / 'again' / name.format('760nm_0.1sx20', 'PIXIS'), grid)
            andor = table(root / 'megasweep' / 'again' / name.format('1100nm_0.2sx5', 'Andor_InGaAs'), grid)
            plain = table(root / 'renamed.csv', grid, run='other')
            for other, points in {
                    'Initial Data/tg.csv': [(t / 10, 0) for t in range(-60, 60)],
                    'Initial Data/hysteresis.csv': [(1, b / 10) for b in [*range(-60, 60), *range(60, -60, -1)]],
                    'Initial Data/doping.csv': [(round(1.25 * b / 50, 3), b / 50) for b in range(-300, 300)],
                    'Initial Data/REF/map.csv': grid, 'S900_pa_Nback_PIXIS.csv': grid,
                    'megasweep/again/x_pairs.csv': grid, 'Processed Data/Megasweep/x/slice.csv': grid}.items():
                table(root / other, points)
            cache = Path(folder) / 'cache' / 'tables.json'
            for start in (root, root.parent):
                with self.subTest(start=start.name):
                    rows = [r for r in scan(start, cache_path=cache)['files'] if r['kind'] == 'Optical']
                    self.assertEqual({r['id'] for r in rows}, {str(p) for p in (pixis, andor, plain)})
                    names = [r['id'] for r in rows]
                    self.assertEqual(abs(names.index(str(pixis)) - names.index(str(andor))), 1)
                    text = next(r['scan'] for r in rows if r['id'] == str(pixis))
                    self.assertIn('20 × 30', text); self.assertIn('Same scan: Andor InGaAs 1100 nm', text)
                    self.assertNotIn('Same scan', next(r['scan'] for r in rows if r['id'] == str(plain)))
            # Unchanged tables are not opened again.
            with patch.object(catalog, 'Peek', side_effect=AssertionError):
                self.assertEqual(sum(r['kind'] == 'Optical' for r in scan(root.parent, cache_path=cache)['files']), 3)
            self.assertFalse(scan(root / 'Processed Data')['files'])

    def test_a_large_table_is_recognized_from_a_small_part(self):
        from core.megasweep.scan_table import Peek, is_map
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'large.csv'
            spectrum = ',' + ','.join(['100.25'] * 300)
            header = 'Vtg_set,Vbg_set,' + ','.join(f'{700 + i}' for i in range(300)) + '\n'
            for expected, points in ((True, [(t, b) for t in range(40) for b in range(100)]),
                                     (False, [(1.25 * b, b) for b in range(4000)])):
                path.write_text(header + ''.join(f'{t},{b}{spectrum}\n' for t, b in points) + '3,4,10', encoding="utf-8")
                read = 0
                class Counted(Peek):
                    def _lines(self, data, *, whole):
                        nonlocal read
                        read += len(data)
                        return Peek._lines(data, whole=whole)
                self.assertIs(is_map(Counted(path)), expected)
                self.assertLess(read, path.stat().st_size / 20)

    def test_scanner_defaults_remain_recursive_for_backgrounds(self):
        from core.megasweep_catalog import source_paths
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve(); (root/'child').mkdir(); (root/'a.csv').write_text('a,b\n1,2\n', encoding="utf-8"); (root/'child'/'b.csv').write_text('a,b\n1,2\n', encoding="utf-8")
            self.assertEqual(len(list(source_paths(root))),2)
            self.assertEqual(len(list(source_paths(root,recursive=False))),1)
            self.assertEqual(len(inventory(root,recursive=False)),1)

    def test_mode_default_filter_and_selected_exception(self):
        from time import monotonic, sleep
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve(); optical=root/'optical.csv'; transport=root/'transport.csv'
            optical.write_text(OPTICAL, encoding="utf-8"); transport.write_text('Vbg,Vtg,I\n0,0,1\n', encoding="utf-8")
            picker=SourceCatalogBridge(settings=QSettings(str(root/'test.ini'),QSettings.IniFormat))
            def wait():
                limit=monotonic()+10
                while picker.snapshot['busy'] and monotonic()<limit: self.app.processEvents(); sleep(.005)
                self.app.processEvents(); self.assertFalse(picker.snapshot['busy'])
            try:
                picker.openMegasweep(str(root),str(root),'PL',[]); wait()
                self.assertEqual(picker.snapshot['megasweepType'],'Optical')
                self.assertEqual({row['id'] for row in picker.filesModel.rows},{str(optical)})
                picker.openMegasweep(str(root),str(root),'Transport',[]); wait()
                self.assertEqual(picker.snapshot['megasweepType'],'Transport')
                self.assertEqual({row['id'] for row in picker.filesModel.rows},{str(transport)})
                picker.openMegasweep(str(root),str(root),'PL',[str(transport)]); wait()
                self.assertEqual(picker.snapshot['focused'],str(transport))
                self.assertIn(str(transport),{row['id'] for row in picker.filesModel.rows})
                picker.setParameter('megasweepType','All')
                self.assertEqual(picker.filesModel.rowCount(),2)
            finally: picker.close()

    def test_rapid_scope_change_discards_stale_result(self):
        from threading import Event
        from time import monotonic, sleep
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve(); nested=root/'nested'; nested.mkdir()
            (root/'a.csv').write_text(OPTICAL, encoding="utf-8"); (nested/'b.csv').write_text(OPTICAL, encoding="utf-8")
            picker=SourceCatalogBridge(settings=QSettings(str(root/'test.ini'),QSettings.IniFormat))
            entered=Event(); release=Event(); original=picker._scan_catalog
            def slow(folder,workflow,**kwargs):
                if workflow=='megasweep' and not kwargs['include_all']:
                    entered.set(); release.wait(5)
                return original(folder,workflow,**kwargs)
            picker._scan_catalog=slow
            try:
                picker.settings.setValue('quick/catalog/megasweepScope/PL','folder')
                picker.openMegasweep(str(root),str(root),'PL',[])
                self.assertTrue(entered.wait(5))
                picker.setParameter('megasweepScope','subfolders'); release.set()
                limit=monotonic()+10
                while picker.snapshot['busy'] and monotonic()<limit: self.app.processEvents(); sleep(.005)
                self.app.processEvents()
                self.assertFalse(picker.snapshot['busy']); self.assertEqual(picker.snapshot['megasweepScope'],'subfolders')
                self.assertEqual({row['name'] for row in picker.filesModel.rows},{'a.csv','b.csv'})
                self.assertIn(str(nested),picker._watcher.directories())
            finally: release.set(); picker.close()

if __name__ == '__main__':
    unittest.main()
