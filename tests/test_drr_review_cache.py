"""Isolated worker-cache checks with synthetic quick-review CSVs."""
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.load_cancellation import LoadCancellation, LoadCancelled, load_scope
from ui_qt.quick.drr_background_workflow import BackgroundDraft, prepare_application
from ui_qt.quick.drr_review_cache import DrrReviewCache
from ui_qt.quick.drr_workflow import DrrRequest, background_context, load_drr


class ReviewCacheTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        environment = patch.dict(os.environ, {key: str(self.root / key) for key in (
            'MPLCONFIGDIR', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'LOCALAPPDATA')})
        environment.start()
        self.addCleanup(environment.stop)
        from core import processing_run
        from core.raw_spectrum_cache import RawSpectrumCache
        cache = patch.object(processing_run, '_RAW_SPECTRUM_CACHE', RawSpectrumCache(max_bytes=0))
        cache.start()
        self.addCleanup(cache.stop)
        self.cache = DrrReviewCache()
        self.background = self.csv('sample_BNbackground_001.csv', reference=True)
        self.request = DrrRequest((str(self.csv('sample_1.csv')),),
            experiment_folder=str(self.root), background_mode='external',
            backgrounds=(self.background.relative_to(self.root).as_posix(),), background_frame='all')

    def csv(self, name, *, reference=False):
        path = self.root / 'Initial Data' / 'REF' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        header = ['Vbg', 'Vtg', *(str(n) for n in range(640, 681))]
        lines = [','.join(header)]
        for row in range(7):
            gate = 0 if reference else row
            lines.append(','.join(map(str, [gate, gate, *(100 + gate + j % 5 for j in range(41))])))
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def load(self, request, kind='bn'):
        draft = BackgroundDraft(kind=kind, files=request.backgrounds, which=request.background_frame)
        prepared = prepare_application(background_context(request), draft)
        product = load_drr(replace(request, background_recipe=prepared.recipe), prepared_background=prepared)
        self.cache.put(request, product)
        return product

    def test_hit_keeps_recipe_and_arrays_but_refreshes_history(self):
        product = self.load(self.request)
        history = {'exact': {'changed': True}}
        with patch('core.drr_display_settings.find_candidates', return_value=history) as lookup:
            hit = self.cache.get(self.request)
        lookup.assert_called_once_with(str(self.root), self.request.files, restore_files=True, restore_centers=True)
        self.assertIs(hit.history_candidates, history)
        self.assertIsNot(product.history_candidates, history)
        self.assertIs(hit.request.background_recipe, product.request.background_recipe)
        self.assertIs(hit.second, product.second)
        self.assertEqual(hit.input_signatures, product.input_signatures)
        for change in (dict(y_axis='TG'), dict(window=9), dict(polyorder=3), dict(raw_derivative=1),
                       dict(second_derivative=('mixed', 5)), dict(background_frame='last'),
                       dict(backgrounds=('other.csv',)), dict(background_mode='self-last'),
                       dict(experiment_folder=str(self.root.parent)), dict(restore_files=False)):
            self.assertIsNone(self.cache.get(replace(self.request, **change)))
        self.assertIsNone(self.cache.get(product.request))

    def test_changed_bytes_in_measurement_or_reference_even_with_restored_mtime(self):
        for path in (self.background, Path(self.request.files[0])):
            self.load(self.request)
            before = path.stat()
            original = path.read_bytes()
            path.write_bytes(original.replace(b',100,', b',200,', 1))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertNotEqual(original, path.read_bytes())
            self.assertIsNone(self.cache.get(self.request))
        self.load(self.request)
        self.background.unlink()
        self.assertIsNone(self.cache.get(self.request))

    def test_lru_two_distinct_groups_and_single_current_variant(self):
        first = self.request
        second, third = (replace(first, files=(str(self.csv(name)),)) for name in ('b.csv', 'c.csv'))
        self.load(first)
        self.load(second)
        self.assertIsNotNone(self.cache.get(first))
        self.load(third)
        self.assertIsNone(self.cache.get(second))
        local = replace(first, backgrounds=(), background_mode='self-last', background_frame='last')
        self.load(local, 'self')
        self.assertIsNone(self.cache.get(first))
        self.assertIsNotNone(self.cache.get(local))
        self.assertIsNotNone(self.cache.get(third))
        self.cache.clear()
        self.assertIsNone(self.cache.get(third))

    def test_mismatched_role_clear_during_read_and_cancellation(self):
        product = self.load(self.request)
        self.cache.clear()
        recipe = product.request.background_recipe
        wrong = replace(recipe, draft=replace(recipe.draft, kind='n'))
        self.cache.put(self.request, replace(product, request=replace(product.request, background_recipe=wrong)))
        self.assertIsNone(self.cache.get(self.request))
        self.cache.put(self.request, product)
        with patch('core.drr_display_settings.find_candidates', side_effect=lambda *a, **kw: self.cache.clear()):
            self.assertIsNone(self.cache.get(self.request))
        self.cache.put(self.request, product)
        with patch('core.drr_display_settings.find_candidates', side_effect=lambda *a, **kw: self.background.unlink()):
            self.assertIsNone(self.cache.get(self.request))
        cancel = LoadCancellation()
        with load_scope(cancel):
            cancel.cancel()
            with self.assertRaises(LoadCancelled):
                self.cache.get(self.request)
            with self.assertRaises(LoadCancelled):
                self.cache.put(self.request, product)
