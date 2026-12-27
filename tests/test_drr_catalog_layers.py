import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from core.drr_sources import discover_drr_sources, refresh_drr_source_history, drr_source_paths

class DrrCatalogLayerTests(unittest.TestCase):
    def test_exact_source_inspection_skips_siblings_and_preserves_cache(self):
        from core.drr_sources import DrrSourceCache
        import core.drr_sources as sources
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / 'one.csv', root / 'two.csv']
            for path in paths:
                path.write_text('Vbg,700,701\n0,1,2\n1,2,3\n', encoding="utf-8")
            cache = DrrSourceCache(root / 'cache.json', load_on_init=False)
            full = discover_drr_sources(root, cache=cache, include_history=False)
            with patch.object(sources, 'drr_source_paths', side_effect=AssertionError('enumerated siblings')):
                one = discover_drr_sources(root, cache=cache, include_history=False, source_paths=(paths[0],))
            self.assertEqual([s.source for s in one], ['one.csv'])
            with patch.object(sources, 'inspect_csv_gate', side_effect=AssertionError('cache evicted')):
                self.assertEqual(discover_drr_sources(root, cache=cache, include_history=False), full)

    def test_ref_partition_keeps_legacy_initial_data_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);initial=root/'Initial Data';ref=initial/'REF'
            ref.mkdir(parents=True)
            old=initial/'old_REF.csv';new=ref/'new_REF.csv'
            for path in (old,new):path.write_text('Vbg,700,701\n0,1,2\n1,2,3\n', encoding="utf-8")
            self.assertEqual(set(drr_source_paths(root)), {old.resolve(), new.resolve()})
            self.assertEqual(len(discover_drr_sources(root,include_history=False)),2)

    def test_ref_partition_and_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pl = root / "Initial Data" / "PL"
            pl.mkdir(parents=True)
            (pl / "sample.csv").write_text("Vbg,700,701\n0,1,2\n", encoding="utf-8")
            legacy = root / "legacy.xlsx"
            legacy.touch()
            self.assertEqual(len(drr_source_paths(root)), 2)
            ref = pl.parent / "ref"
            ref.mkdir()
            (ref / "sample.csv").write_text("Vbg,700,701\n0,1,2\n", encoding="utf-8")
            self.assertEqual(set(drr_source_paths(root)), {legacy.resolve(), (ref / "sample.csv").resolve()})
            self.assertEqual(set(drr_source_paths(root, include_all=True)),
                             {legacy.resolve(), (ref / "sample.csv").resolve(), (pl / "sample.csv").resolve()})
            self.assertEqual(len(discover_drr_sources(root, include_all=True)), 3)

    def test_raw_inventory_reuses_metadata_from_path_discovery(self):
        from core.drr_catalog import drr_raw_inventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "iNITIAL dATA" / "rEf" / "nested" / "source.XLSX"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"matrix")
            expected = source.stat()
            original_stat = Path.stat

            def path_stat(path, *args, **kwargs):
                self.assertNotEqual(path, source, "already visited by directory enumeration")
                return original_stat(path, *args, **kwargs)

            with patch.object(Path, "stat", path_stat):
                stats = {}
                self.assertEqual(drr_source_paths(root, stats=stats), [source])
                self.assertEqual(stats[source].st_mtime_ns, expected.st_mtime_ns)
                self.assertEqual(drr_raw_inventory(root), [
                    [source.relative_to(root).as_posix(), expected.st_size, expected.st_mtime_ns],
                ])

    def test_inventory_accepts_file_symlinks_and_explicit_partition_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "experiment"
            initial = root / "Initial Data"
            initial.mkdir(parents=True)
            target = base / "partition"
            target.mkdir()
            (target / "raw.csv").touch()
            nested = base / "outside"
            nested.mkdir()
            (nested / "hidden.xlsx").write_bytes(b"reference")
            ref = initial / "REF"
            try:
                ref.symlink_to(target, target_is_directory=True)
                (target / "nested").symlink_to(nested, target_is_directory=True)
                (target / "linked.xlsx").symlink_to(nested / "hidden.xlsx")
            except (NotImplementedError, OSError) as error:
                self.skipTest(f"Filesystem symlinks unavailable: {error}")
            stats = {}
            self.assertEqual(drr_source_paths(root, stats=stats), [ref / "linked.xlsx", ref / "raw.csv"])
            self.assertEqual(stats[ref / "linked.xlsx"].st_size, len(b"reference"))
            self.assertEqual(drr_source_paths(root, include_all=True), [])

    def test_inventory_checks_cancellation_during_directory_traversal(self):
        from core.load_cancellation import LoadCancellation, LoadCancelled, load_scope
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Initial Data" / "REF").mkdir(parents=True)
            token = LoadCancellation()
            scandir = os.scandir

            def cancelling_scandir(path):
                token.cancel()
                return scandir(path)

            with load_scope(token), patch("core.drr_inventory.os.scandir", side_effect=cancelling_scandir):
                with self.assertRaises(LoadCancelled):
                    drr_source_paths(root)

    def test_history_add_change_remove_without_source_inspection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sample_back.csv"
            source.write_text("Vbg,700,701\n0,1,2\n1,2,3\n", encoding="utf-8")
            with patch("core.drr_sources._read_drr_metadata", side_effect=AssertionError("history read")):
                base = discover_drr_sources(root, include_history=False)
            self.assertEqual(base[0].classification, "background")
            history = root / "Processed Data" / "DRR"
            history.mkdir(parents=True)
            meta = history / "saved.metadata.json"
            meta.write_text(json.dumps({"operation": "DR/R", "sources": [
                {"source_path": "sample_back.csv", "role": "measurement"},
                {"source_path": "Initial Data/PL/external.csv", "role": "background"}
            ], "processing": {"baseline_selection": "External"}}), encoding="utf-8")
            with patch("core.drr_sources.inspect_csv_gate", side_effect=AssertionError("source read")):
                overlay = refresh_drr_source_history(root, base)
                self.assertTrue(overlay[0].processed)
                self.assertEqual(overlay[0].classification, "measurement")
                self.assertEqual(overlay[0].linked_backgrounds, ("Initial Data/PL/external.csv",))
                meta.write_text(json.dumps({"sources": [{"source_path": "sample_back.csv", "role": "background"}]}), encoding="utf-8")
                corrected = refresh_drr_source_history(root, overlay)
                self.assertFalse(corrected[0].processed)
                self.assertEqual(corrected[0].metadata_role, "background")
                meta.unlink()
                self.assertEqual(refresh_drr_source_history(root, overlay), base)

class DrrCatalogPersistenceTests(unittest.TestCase):
    def test_shared_spectral_grids_round_trip_and_keep_schema_one_readable(self):
        from core.drr_sources import DrrSourceCache

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "experiment"
            root.mkdir()
            for name in ("first.csv", "second.csv"):
                (root / name).write_text("Vbg,700,701\n0,1,2\n1,2,3\n", encoding="utf-8")
            path = base / "inspections.json"
            cache = DrrSourceCache(path)
            expected = discover_drr_sources(root, cache=cache)
            cache.save()
            record = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(record["spectral_grids"], [[700., 701.]])
            for entry in record["entries"].values():
                self.assertEqual(entry["metadata"]["spectral_grid"], 0)
            with patch("core.drr_sources.inspect_csv_gate", side_effect=AssertionError("cache not reused")):
                self.assertEqual(discover_drr_sources(root, cache=DrrSourceCache(path)), expected)
                record["schema_version"] = 1
                grid, = record.pop("spectral_grids")
                for entry in record["entries"].values():
                    entry["metadata"]["spectral_grid"] = grid
                path.write_text(json.dumps(record), encoding="utf-8")
                legacy_cache = DrrSourceCache(path)
                self.assertEqual(discover_drr_sources(root, cache=legacy_cache), expected)
                legacy_cache.save(only_dirty=True)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["spectral_grids"], [grid])

    def test_catalog_built_while_an_acquisition_appears_is_rebuilt_next_time(self):
        import core.drr_catalog as catalog
        from core.drr_sources import DrrSourceCache

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "experiment"
            root.mkdir()
            content = "Vbg,700,701\n0,1,2\n1,2,3\n"
            (root / "first.csv").write_text(content, encoding="utf-8")
            discover = catalog.discover_drr_sources

            def add_acquisition(*args, **kwargs):
                (root / "second.csv").write_text(content, encoding="utf-8")
                return discover(*args, **kwargs)

            options = {"cache_root": base / "catalog"}
            cache_path = base / "inspections.json"
            with patch.object(catalog, "discover_drr_sources", side_effect=add_acquisition):
                first = catalog.load_drr_catalog(root, DrrSourceCache(cache_path), **options)
            with patch.object(catalog, "discover_drr_sources", wraps=discover) as inspected:
                self.assertEqual(catalog.load_drr_catalog(root, DrrSourceCache(cache_path), **options), first)
                self.assertEqual(inspected.call_count, 1)

    def test_cold_inventory_precedes_inspection_and_never_certifies_grids(self):
        import core.drr_catalog as catalog
        from core.drr_sources import DrrSourceCache
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'experiment'
            root.mkdir()
            (root / 'measurement.csv').write_text('Vbg,700,701\n0,1,2\n1,2,3\n', encoding="utf-8")
            events = []
            def preview(sources):
                self.assertEqual(events, [])
                self.assertEqual(len(sources), 1)
                self.assertFalse(sources[0].grid_complete)
                self.assertEqual(sources[0].spectral_grid, ())
                events.append('preview')
            discover = catalog.discover_drr_sources
            def inspect(*args, **kwargs):
                self.assertEqual(events, ['preview'])
                events.append('inspect')
                return discover(*args, **kwargs)
            with patch.dict('os.environ', {'LOCALAPPDATA': str(Path(tmp) / 'cache')}), \
                    patch.object(catalog, 'discover_drr_sources', side_effect=inspect):
                sources = catalog.load_drr_catalog(root, DrrSourceCache(load_on_init=False),
                    publish_inventory=preview)
                self.assertTrue(sources[0].grid_complete)
                catalog.load_drr_catalog(root, DrrSourceCache(load_on_init=False),
                    publish_inventory=lambda _: self.fail('inventory on cache hit'))
            self.assertEqual(events, ['preview', 'inspect'])

    def test_all_data_and_ref_caches_are_isolated(self):
        import core.drr_catalog as catalog
        from core.drr_sources import DrrSourceCache
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "experiment"
            ref = root / "Initial Data" / "REF"
            pl = ref.parent / "PL"
            ref.mkdir(parents=True)
            pl.mkdir()
            content = "Vbg,700,701\n0,1,2\n1,2,3\n"
            (ref / "measurement.csv").write_text(content, encoding="utf-8")
            (pl / "measurement.csv").write_text(content, encoding="utf-8")
            inspection = DrrSourceCache(Path(tmp) / "inspection.json", load_on_init=False)
            with patch.dict("os.environ", {"LOCALAPPDATA": str(Path(tmp) / "cache")}):
                selected = catalog.load_drr_catalog(root, inspection)
                all_data = catalog.load_drr_catalog(root, inspection, include_all=True)
                self.assertEqual(len(selected), 1)
                self.assertEqual(len(all_data), 2)
                with patch.object(catalog, "discover_drr_sources", side_effect=AssertionError("rebuild")):
                    selected_preview, all_preview = [], []
                    self.assertEqual(catalog.load_drr_catalog(root, inspection, publish_cached=selected_preview.append), selected)
                    self.assertEqual(catalog.load_drr_catalog(root, inspection, include_all=True, publish_cached=all_preview.append), all_data)
                    self.assertEqual(selected_preview, [selected])
                    self.assertEqual(all_preview, [all_data])

    def test_new_ref_acquisition_invalidates_both_layers_but_pl_does_not(self):
        import core.drr_catalog as catalog
        from core.drr_sources import DrrSourceCache
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "experiment"
            ref = root / "Initial Data" / "REF"
            pl = ref.parent / "PL"
            ref.mkdir(parents=True)
            pl.mkdir()
            content = "Vbg,700,701\n0,1,2\n1,2,3\n"
            (ref / "measurement.csv").write_text(content, encoding="utf-8")
            inspection = DrrSourceCache(Path(tmp) / "inspection.json", load_on_init=False)
            with patch.dict("os.environ", {"LOCALAPPDATA": str(Path(tmp) / "cache")}):
                original = catalog.load_drr_catalog(root, inspection)
                with patch.object(catalog, "discover_drr_sources", wraps=catalog.discover_drr_sources) as discover:
                    (pl / "pl.csv").write_text(content, encoding="utf-8")
                    self.assertEqual(catalog.load_drr_catalog(root, inspection), original)
                    self.assertEqual(discover.call_count, 0)
                    (ref / "new.csv").write_text(content, encoding="utf-8")
                    refreshed = catalog.load_drr_catalog(root, inspection)
                    self.assertEqual(len(refreshed), 2)
                    self.assertEqual(discover.call_count, 1)
                    self.assertEqual(refreshed, discover_drr_sources(root))

    def test_save_only_refreshes_history_and_preserves_cached_preview(self):
        import core.drr_catalog as catalog
        from core.drr_sources import DrrSourceCache
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "experiment"
            root.mkdir()
            (root / "measurement.csv").write_text("Vbg,700,701\n0,1,2\n1,2,3\n", encoding="utf-8")
            inspection = DrrSourceCache(Path(tmp) / "inspection.json", load_on_init=False)
            with patch.dict("os.environ", {"LOCALAPPDATA": str(Path(tmp) / "cache")}):
                with patch.object(catalog, "discover_drr_sources", wraps=catalog.discover_drr_sources) as discover:
                    original = catalog.load_drr_catalog(root, inspection)
                    self.assertEqual(discover.call_count, 1)
                    history = root / "Processed Data" / "DRR"
                    history.mkdir(parents=True)
                    (history / "saved.dat").write_text("saved data", encoding="utf-8")
                    (history / "saved.png").write_bytes(b"image")
                    with patch.object(catalog, "refresh_drr_source_history", wraps=catalog.refresh_drr_source_history) as overlay:
                        preview = []
                        self.assertEqual(catalog.load_drr_catalog(root, inspection, publish_cached=preview.append), original)
                        self.assertEqual(preview, [original])
                        self.assertEqual(overlay.call_count, 0)
                        meta = history / "saved.metadata.json"
                        meta.write_text(json.dumps({"sources": [{"source_path": "measurement.csv", "role": "measurement"}]}), encoding="utf-8")
                        saved = catalog.load_drr_catalog(root, inspection)
                        self.assertTrue(saved[0].processed)
                        self.assertEqual(overlay.call_count, 1)
                        self.assertEqual(discover.call_count, 1)
                        meta.unlink()
                        self.assertEqual(catalog.load_drr_catalog(root, inspection), original)
                        self.assertEqual(discover.call_count, 1)
                    self.assertEqual(catalog.load_drr_catalog(root, inspection, force=True), original)
                    self.assertEqual(discover.call_count, 2)


if __name__ == "__main__":
    unittest.main()
