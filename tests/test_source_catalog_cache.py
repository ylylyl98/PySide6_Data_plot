import tempfile
import json
from contextlib import contextmanager
from io import StringIO
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from core.source_catalog_cache import SourceCatalogCache
from core.data_io import PowerSeriesSource
from core.processing import PowerSeriesFile
from core.drr_sources import DrrSource


class SourceCatalogCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / 'source'
        self.folder.mkdir()
        self.cache_root = self.root / 'cache'

    def cache(self, namespace='PL', folder=None):
        return SourceCatalogCache(str(folder or self.folder), namespace, self.cache_root)

    def test_refresh_decodes_once_and_publishes_before_validation(self):
        self.cache().refresh(lambda: ['saved'])
        cache = self.cache()
        events = []
        original_inventory = cache.inventory
        def inventory():
            events.append('validate')
            return original_inventory()
        with patch.object(cache, '_read_record', wraps=cache._read_record) as read, patch.object(cache, 'inventory', inventory):
            result = cache.refresh(lambda: self.fail('unchanged'), publish_cached=lambda value: events.append(value))
        self.assertEqual(result, ['saved'])
        self.assertEqual(events, [['saved'], 'validate'])
        self.assertEqual(read.call_count, 1)

    def test_drr_snapshot_reuses_decoding_and_isolates_returned_list(self):
        source = DrrSource('a', 'a.csv', 'g', '', 1., False, spectral_grid=(1., 2., 3.))
        self.cache().refresh(lambda: [source])
        self.cache().read()
        with patch('core.source_catalog_cache.json.loads', side_effect=AssertionError('decoded twice')):
            first = self.cache().read()
            first.clear()
            self.assertEqual(self.cache().read(), [source])

    def test_shared_grid_json_preserves_exact_values_and_survives_memory_clear(self):
        from dataclasses import replace
        grid = tuple(float(i) / 7 for i in range(100))
        source = DrrSource('a', 'a.csv', 'g', '', 1., False, spectral_grid=grid)
        items = [replace(source, source=str(i)) for i in range(30)]
        self.cache().refresh(lambda: items)
        record = json.loads(self.cache().path.read_text(encoding="utf-8"))
        self.assertEqual(len(record['grids']), 1)
        self.assertLess(self.cache().path.stat().st_size, 40000)
        from core.source_catalog_cache import _DRR_SNAPSHOTS
        _DRR_SNAPSHOTS.clear()
        restored = self.cache().read()
        self.assertEqual(restored, items)
        self.assertIs(restored[0].spectral_grid, restored[-1].spectral_grid)

    def test_repeated_gate_grids_are_stored_once_with_exact_values(self):
        from dataclasses import replace
        from core.source_catalog_cache import _DRR_SNAPSHOTS
        grid = tuple((float(i) / 7, -0.) for i in range(100))
        source = DrrSource('a', 'a.csv', 'g', '', 1., False, gate_grid=grid)
        # Equal numbers with other bits, and a grid of one file, stay apart.
        items = [replace(source, source=str(i), gate_grid=tuple(grid)) for i in range(30)]
        items.append(replace(source, source='zero', gate_grid=tuple((x, 0.) for x, _ in grid)))
        self.cache().refresh(lambda: items)
        record = json.loads(self.cache().path.read_text(encoding="utf-8"))
        self.assertEqual((record['schema'], len(record['shared'])), (3, 1))
        self.assertLess(self.cache().path.stat().st_size, 40000)
        _DRR_SNAPSHOTS.clear()
        restored = self.cache().read()
        self.assertEqual([repr(item) for item in restored], [repr(item) for item in items])
        self.assertIs(restored[0].gate_grid, restored[29].gate_grid)

    def test_snapshot_with_repeated_grids_from_an_earlier_release_is_shared_on_read(self):
        from dataclasses import replace
        from core.source_catalog_cache import _DRR_SNAPSHOTS, _encode
        source = DrrSource('a', 'a.csv', 'g', '', 1., False, gate_grid=((1., 2.), (3., 4.)))
        items = [replace(source, source=str(i)) for i in range(3)]
        cache = self.cache()
        cache.cache_root.mkdir()
        cache.path.write_text(json.dumps(dict(schema=2, folder=cache._identity, namespace=cache.namespace,
                                              inventory=[], payload=_encode(items), grids=[])), encoding="utf-8")
        restored = cache.read()
        self.assertEqual(restored, items)
        self.assertIs(restored[0].gate_grid, restored[2].gate_grid)
        self.assertEqual(json.loads(cache.path.read_text(encoding="utf-8"))['schema'], 3)
        _DRR_SNAPSHOTS.clear()
        self.assertEqual(cache.read(), items)

    def test_deferred_write_certifies_the_snapshot_when_the_caller_runs_it(self):
        (self.folder / 'a.csv').write_text('data', encoding="utf-8")
        jobs = []
        self.assertEqual(self.cache().refresh(lambda: ['new'], defer_write=jobs.append), ['new'])
        self.assertIsNone(self.cache().read())
        for job in jobs:
            job()
        self.assertEqual(self.cache().refresh(lambda: self.fail('unnecessary rebuild')), ['new'])

    def test_snapshot_written_here_is_read_back_without_decoding(self):
        source = DrrSource('a', 'a.csv', 'g', '', 1., False)
        self.cache().refresh(lambda: [source])
        with patch('core.source_catalog_cache.json.loads', side_effect=AssertionError('decoded own write')):
            self.assertEqual(self.cache().read(), [source])

    def test_drr_memory_snapshot_does_not_hide_external_cache_replacement(self):
        source = DrrSource('a', 'a.csv', 'g', '', 1., False)
        self.cache().refresh(lambda: [source])
        self.cache().read()
        self.cache().path.write_text('{broken', encoding="utf-8")
        self.assertIsNone(self.cache().read())

    def test_legacy_snapshot_migrates_without_losing_grid_values(self):
        from core.source_catalog_cache import _encode
        source = DrrSource('a', 'a.csv', 'g', '', 1., False, spectral_grid=(1., 2.))
        cache = self.cache()
        cache.cache_root.mkdir()
        cache.path.write_text(json.dumps(dict(schema=1, folder=cache._identity,
                                              namespace=cache.namespace, inventory=[], payload=_encode([source]))), encoding="utf-8")
        self.assertEqual(cache.read(), [source])
        self.assertEqual(json.loads(cache.path.read_text(encoding="utf-8"))['schema'], 2)
        self.assertEqual(cache.read(), [source])

    def test_custom_inventory_ignores_unrelated_outputs(self):
        cache = SourceCatalogCache(str(self.folder), 'custom', self.cache_root, inventory_provider=lambda: [['raw.csv', 1, 2]])
        cache.refresh(lambda: ['raw'])
        (self.folder / 'output.dat').write_text('new', encoding="utf-8")
        self.assertEqual(cache.refresh(lambda: self.fail('unchanged raw files')), ['raw'])

    def test_restart_reuses_payload_without_builder(self):
        (self.folder / 'a.csv').write_text('data', encoding="utf-8")
        self.assertEqual(self.cache().refresh(lambda: {'files': ['a.csv']}), {'files': ['a.csv']})
        restarted = self.cache()
        self.assertEqual(restarted.read(), {'files': ['a.csv']})
        self.assertEqual(restarted.refresh(lambda: self.fail('unnecessary rebuild')), {'files': ['a.csv']})

    def test_changed_added_deleted_file_invalidates(self):
        path = self.folder / 'a.csv'
        path.write_text('a', encoding="utf-8")
        self.cache().refresh(lambda: 1)
        path.write_text('longer', encoding="utf-8")
        self.assertEqual(self.cache().refresh(lambda: 2), 2)
        extra = self.folder / 'nested'
        extra.mkdir()
        (extra / 'metadata.json').write_text('{}', encoding="utf-8")
        self.assertEqual(self.cache().refresh(lambda: 3), 3)
        path.unlink()
        self.assertEqual(self.cache().refresh(lambda: 4), 4)

    def test_malformed_cache_recovers(self):
        self.cache().refresh(lambda: 'old')
        next(self.cache_root.glob('*.json')).write_text('{broken', encoding="utf-8")
        self.assertIsNone(self.cache().read())
        self.assertEqual(self.cache().refresh(lambda: 'new'), 'new')

    def test_force_and_folder_namespace_isolation(self):
        self.cache().refresh(lambda: 'PL')
        self.assertIsNone(self.cache('MCD').read())
        other = self.root / 'other'
        other.mkdir()
        self.assertIsNone(self.cache(folder=other).read())
        self.assertEqual(self.cache().refresh(lambda: 'forced', force=True), 'forced')

    def test_cache_inside_source_does_not_invalidate_itself(self):
        local = self.folder / 'cache'
        cache = SourceCatalogCache(str(self.folder), 'test', local)
        cache.refresh(lambda: ['value'])
        self.assertEqual(cache.refresh(lambda: self.fail('cache counted as source')), ['value'])

    def test_serialization_preserves_containers_and_allowed_dataclasses(self):
        power = PowerSeriesSource('key', 'title', 'csv', records=(
            PowerSeriesFile('p.csv', 10.0, None, 'group', 'power'),))
        drr = DrrSource('source', 'a.csv', 'group', 'date', 1.0, False,
                        gate_grid=((1.0, 2.0),))
        payload = {'power': power, 'drr': [drr], 'nested': ({'a', 'b'}, (1, 2))}
        self.cache().refresh(lambda: payload)
        restored = self.cache().read()
        self.assertEqual(restored, payload)
        self.assertIsInstance(restored['power'], PowerSeriesSource)
        self.assertIsInstance(restored['drr'][0], DrrSource)
        self.assertIsInstance(restored['power'].records[0], PowerSeriesFile)

    def test_unknown_cached_type_is_rejected(self):
        self.cache().refresh(lambda: 'old')
        path = self.cache().path
        record = json.loads(path.read_text(encoding="utf-8"))
        record['payload'] = {'type': 'os.system', 'value': 'anything'}
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertIsNone(self.cache().read())
        self.assertEqual(self.cache().refresh(lambda: 'safe'), 'safe')

    def test_write_failure_keeps_previous_snapshot_and_returns_fresh_result(self):
        self.cache().refresh(lambda: 'old')
        with patch('core.source_catalog_cache.os.replace', side_effect=OSError('locked')):
            self.assertEqual(self.cache().refresh(lambda: 'new', force=True), 'new')
        self.assertEqual(self.cache().read(), 'old')
        self.assertEqual(list(self.cache_root.glob('*.tmp')), [])

    def test_writer_preserves_streaming_bytes_and_round_trips_grids_and_unicode(self):
        from core.source_catalog_cache import _encode
        cache = self.cache()
        source = DrrSource('测量/quoted "name".csv', '光谱.csv', 'g', '', 1., False,
                          gate_grid=((-0., 1e-12), (2.5, 3.)), spectral_grid=(700.1, 701.2))
        payload = {'source': source, 'labels': ['ΔR/R', 'line\nbreak', '\\path']}
        grids = []
        record = dict(schema=2, folder=cache._identity, namespace=cache.namespace,
                      inventory=[], payload=_encode(payload, grids, {}), grids=grids)
        reference = StringIO()
        json.dump(record, reference, ensure_ascii=False)
        cache._write([], payload)
        self.assertEqual(cache.path.read_bytes(), reference.getvalue().encode('utf-8'))
        self.assertEqual(cache.read(), payload)

    def test_writer_memory_fallback_preserves_format_and_readback(self):
        cache = self.cache()
        payload = {'unicode': '光谱', 'coordinates': (-0., 1e-12, 2.5)}
        cache._write([], payload)
        expected = cache.path.read_bytes()
        with patch('core.source_catalog_cache.json.dumps', side_effect=MemoryError):
            cache._write([], payload)
        self.assertEqual(cache.path.read_bytes(), expected)
        self.assertEqual(cache.read(), payload)

    def test_partial_write_failure_keeps_previous_snapshot_and_cleans_temporary(self):
        cache = self.cache()
        cache._write([], 'old')
        expected = cache.path.read_bytes()
        original_temporary = tempfile.NamedTemporaryFile

        @contextmanager
        def interrupted(*args, **kwargs):
            with original_temporary(*args, **kwargs) as handle:
                original_write = handle.write
                def partial_write(value):
                    original_write(value[:20])
                    raise OSError('Synthetic interrupted write')
                with patch.object(handle, 'write', side_effect=partial_write):
                    yield handle

        with patch('core.source_catalog_cache.tempfile.NamedTemporaryFile', interrupted):
            cache._write([], 'replacement')
        self.assertEqual(cache.path.read_bytes(), expected)
        self.assertEqual(cache.read(), 'old')
        self.assertEqual(list(self.cache_root.glob('*.tmp')), [])

    def test_encoding_failure_keeps_previous_snapshot_and_cleans_temporary(self):
        cache = self.cache()
        cache._write([], 'old')
        expected = cache.path.read_bytes()
        with patch('core.source_catalog_cache.json.dumps', side_effect=ValueError('Synthetic encoder failure')):
            cache._write([], 'replacement')
        self.assertEqual(cache.path.read_bytes(), expected)
        self.assertEqual(cache.read(), 'old')
        self.assertEqual(list(self.cache_root.glob('*.tmp')), [])

    def test_inventory_error_never_reuses_or_certifies_old_cache(self):
        self.cache().refresh(lambda: 'old')
        with patch.object(SourceCatalogCache, 'inventory', side_effect=OSError('offline')):
            self.assertEqual(self.cache().refresh(lambda: 'fresh'), 'fresh')
        self.assertEqual(self.cache().read(), 'old')

    def test_file_changing_during_builder_is_not_certified(self):
        path = self.folder / 'a.csv'
        path.write_text('a', encoding="utf-8")
        def build():
            path.write_text('new content', encoding="utf-8")
            return 'possibly stale'
        self.assertEqual(self.cache().refresh(build), 'possibly stale')
        self.assertIsNone(self.cache().read())

    def test_data_modes_ignore_images_but_invalidate_on_metadata(self):
        for mode in ('PL', 'MCD', 'Compare', 'SHG', 'Power', 'Power Dependent', 'DRR'):
            with self.subTest(mode=mode):
                cache = self.cache(f'{mode}-0')
                cache.refresh(lambda: 'catalog')
                image = self.folder / 'export.png'
                image.write_bytes(b'new figure')
                self.assertEqual(cache.refresh(lambda: 'unnecessary'), 'catalog')
                metadata = self.folder / 'Processed Data' / mode / 'result.metadata.json'
                metadata.parent.mkdir(parents=True, exist_ok=True)
                metadata.write_text('{"saved": true}', encoding="utf-8")
                self.assertEqual(cache.refresh(lambda: 'updated'), 'updated')
                image.unlink()

    def test_unknown_namespace_keeps_image_invalidation(self):
        cache = self.cache('Slides')
        cache.refresh(lambda: [])
        (self.folder / 'new.png').write_bytes(b'figure')
        self.assertEqual(cache.refresh(lambda: ['new.png']), ['new.png'])

    def test_plain_slide_snapshots_reopen_without_scientific_imports(self):
        # A fresh interpreter must browse a plain PNG catalog without importing
        # the numerical stack merely to check whether it is a DRR snapshot.
        code = textwrap.dedent('''
            import sys
            from pathlib import Path
            from core.source_catalog_cache import SourceCatalogCache
            folder, cache_root = sys.argv[1:]
            rows = [{'path': 'plot.png', 'relative_path': 'PL/plot.png',
                     'workflow': 'PL', 'modified_time': 1.0, 'plot_kind': 'other'}]
            for payload in (rows, [], {'plots': rows}):
                cache = SourceCatalogCache(folder, 'Slides', Path(cache_root))
                assert cache.refresh(lambda: payload, force=True) == payload
                restarted = SourceCatalogCache(folder, 'Slides', Path(cache_root))
                assert restarted.read() == payload
                assert restarted.refresh(lambda: 'unnecessary rebuild') == payload
            assert 'core.drr_sources' not in sys.modules
            assert 'scipy' not in sys.modules
            assert 'numpy' not in sys.modules
        ''')
        result = subprocess.run(
            [sys.executable, '-S', '-c', code, str(self.folder), str(self.cache_root)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
