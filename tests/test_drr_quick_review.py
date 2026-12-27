from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.drr_quick_review import navigate_group, pending_backgrounds, recommend_backgrounds, review_inventory
from core.load_cancellation import LoadCancellation, LoadCancelled, load_scope


class QuickReviewTests(unittest.TestCase):
    prefix = 'YZ396_202611_p1_3.6KREF_690nmc_0p14sx20_'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / 'REF'
        self.folder.mkdir()
        self.log = self.root / 'sample.experiment.events.jsonl'

    def source(self, suffix, *, background=False, levels=(100, 100, 100), prefix=None,
               grid='680,690,700', stamp=1000):
        name = (prefix or self.prefix) + suffix + '.csv'
        path = self.folder / name
        rows = [f'{0 if background else i},0,{x},{x},{x}' for i, x in enumerate(levels)]
        path.write_text(f'Vbg,Vtg,{grid}\n' + '\n'.join(rows) + '\n', encoding='utf-8')
        os.utime(path, (stamp, stamp))
        return name

    def capture(self, name, minute, *, repeat=1, total=1, run='A', end='file_completed',
                finish=None, rows=3, exposure=140, accumulations=None):
        common = dict(file_id=f'{name}-{minute}', run_id=run, experiment_id=run,
                      output={'file': 'REF/' + name}, planned_points=3)
        start = dict(common, event='file_started', utc=f'2026-01-01T00:{minute:02d}:00Z',
                     context=dict(repetition=repeat, repetition_total=total, exposure_ms=exposure,
                                  accumulations=accumulations))
        with self.log.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(start) + '\n')
            if end:
                done = dict(common, event=end, csv_rows=rows, csv_closed=True,
                            finished_utc=f'2026-01-01T00:{finish or minute:02d}:00Z')
                stream.write(json.dumps(done) + '\n')

    def test_every_file_left_out_has_a_reason(self):
        from core.drr_quick_review import review_catalog
        names = {}
        for minute, (label, options) in enumerate(dict(done={}, rows=dict(rows=2), failed=dict(end="file_failed"),
                                                       repeat=dict(total=2)).items(), 1):
            names[label] = self.source("TGonly_" + label)
            self.capture(names[label], minute, **options)
        names["open"] = self.source("BGonly_open")
        self.capture(names["open"], 8)
        lines = self.log.read_text(encoding="utf-8").splitlines()
        lines[-1] = lines[-1].replace('"csv_closed": true', '"csv_closed": false')
        self.log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        names["unlisted"] = self.source("BGonly_unlisted")
        names["unknown"] = self.source("background_somewhere", background=True)
        self.capture(names["unknown"], 9)
        names["last"] = self.source("TGonly_last")
        self.capture(names["last"], 20)
        reasons = {Path(name).name: reason for name, reason in review_catalog(str(self.folder)).skipped}
        self.assertEqual(set(reasons), {names[k] for k in ("rows", "failed", "repeat", "open", "unlisted", "unknown")})
        for label, word in dict(rows="rows", failed="failed", repeat="Only 1 of 2 repeats", open="closed",
                                unlisted="Not listed", unknown="reads as a background").items():
            self.assertIn(word, reasons[names[label]], label)

    def test_complete_groups_and_midpoint_ranking_across_repeats(self):
        old = self.source('TGonly', stamp=9000)
        first = self.source('TG−1.2BG=0_rep01_001')
        second = self.source('TG−1.2BG=0_rep02')
        between = self.source('n_background_012', background=True)
        later = self.source('n_background_013', background=True)
        self.capture(old, 1)
        self.capture(first, 5, repeat=1, total=2, finish=9)
        self.capture(between, 10, finish=12)
        self.assertEqual(navigate_group(self.folder, (), 'latest'), (old,))
        self.capture(second, 14, repeat=2, total=2, finish=16)
        self.capture(later, 17)
        self.assertEqual(navigate_group(self.folder, (old,), 'next'), (first, second))
        self.assertEqual(navigate_group(self.folder, (second,), 'previous'), (old,))
        picks = recommend_backgrounds(self.folder, (first, second))
        self.assertEqual([p.source for p in picks], [between, later])
        self.assertIn('max gap 4.0 min', picks[0].summary)
        self.assertEqual(picks[0].kind, 'n')
        self.assertFalse(picks[0].needs_review)
        with self.assertRaises(ValueError):
            navigate_group(self.folder, (first,), 'next')

    def test_prefetch_only_after_logged_group_completion_and_never_skips_validation(self):
        from core.drr_quick_review import NoCompleteGroup
        warm = []
        first = self.source('TGonly_rep01')
        self.assertEqual(navigate_group(self.folder, (), 'latest', prefetch=warm.append), (first,))
        self.assertFalse(warm)
        self.capture(first, 1, total=2)
        with self.assertRaises(NoCompleteGroup):
            navigate_group(self.folder, (), 'latest', prefetch=warm.append)
        self.assertFalse(warm)
        second = self.source('TGonly_rep02', levels=(100, 101))
        self.capture(second, 2, total=2, repeat=2)
        with self.assertRaises(NoCompleteGroup):
            navigate_group(self.folder, (), 'latest', prefetch=warm.append)
        self.assertEqual(warm, [self.folder / first])

    def test_skip_active_failed_replaced_truncated_and_cross_run_groups(self):
        ok = self.source('good')
        self.capture(ok, 1)
        for minute, end in enumerate(('file_failed', 'file_stopped', None), 2):
            self.capture(self.source(f'bad{minute}'), minute, end=end)
        self.capture(self.source('short'), 6, rows=2)
        self.capture(self.source('first_rep01'), 7, total=2)
        self.capture(self.source('first_rep02'), 8, total=2, repeat=2, run='B')
        replaced = self.source('reused')
        self.capture(replaced, 9)
        self.capture(replaced, 10, run='B', end=None)
        self.capture(self.source('last_rep01'), 11, total=2)
        self.capture(self.source('last_rep02'), 12, total=2, repeat=2, end=None)
        self.assertEqual(navigate_group(self.folder, (), 'latest'), (ok,))
        with self.assertRaises(ValueError):
            recommend_backgrounds(self.folder, (replaced,))

    def test_repeated_condition_in_one_run_starts_a_new_group(self):
        first = tuple(self.source(f'scan_rep0{i}') for i in (1, 2))
        second = tuple(self.source(f'scan_rep0{i}_001') for i in (1, 2))
        for offset, group in ((0, first), (10, second)):
            for i, name in enumerate(group, 1):
                self.capture(name, i + offset, repeat=i, total=2)
        self.assertEqual(navigate_group(self.folder, first, 'next'), second)
        self.assertEqual(navigate_group(self.folder, second, 'previous'), first)

    def test_reject_incompatible_roles_gates_grid_conditions_and_groups(self):
        selected = self.source('TGonly')
        other = self.source('other', grid='680,690,701')
        self.source('n_background', background=False)
        self.source('pback_nback', background=True)
        self.source('BNbackground', grid='700,690,680', background=True)
        for old, new in (('YZ396', 'YZ397'), ('p1', 'p2'), ('3.6K', '4.6K'), ('x20', 'x10'),
                         ('REF', 'PL'), ('690nmc', '680nmc')):
            self.source('Pbackground', prefix=self.prefix.replace(old, new), background=True)
        self.assertEqual(recommend_backgrounds(self.folder, (selected,)), ())
        with self.assertRaisesRegex(ValueError, 'incompatible'):
            recommend_backgrounds(self.folder, (selected, other))

    def test_logged_settings_session_quality_and_cache_invalidation(self):
        selected = self.source('TGonly')
        stable = self.source('BNbackground', background=True)
        variable = self.source('P_background', background=True, levels=(100, 110, 120))
        different = self.source('Nback', background=True)
        self.capture(selected, 10)
        self.capture(stable, 1)
        self.capture(variable, 9)
        self.capture(different, 8, run='B')
        self.capture(self.source('n_background_5', background=True), 7, exposure=300)
        self.capture(self.source('n_background_6', background=True), 6, end='file_stopped')
        before = review_inventory(self.folder)
        picks = recommend_backgrounds(self.folder, (selected,))
        self.assertEqual([p.kind for p in picks], ['p', 'bn', 'n'])  # The nearest of the same run comes first.
        self.assertIn('drift', ' '.join(picks[0].warnings))
        self.assertTrue(picks[0].needs_review)
        self.assertIn('Different capture run', ' '.join(picks[2].warnings))
        self.source('P_background', background=True, stamp=2000)
        self.assertNotEqual(before, review_inventory(self.folder))
        self.assertEqual(recommend_backgrounds(self.folder, (selected,))[0].source, variable)

    def test_bn_point_label_does_not_establish_or_exclude_a_reference_spot(self):
        prefix = 'YZ301_px_9T_3.6KREF_700nmc_0.4sx10_RotIn30deg_'
        sample = self.source('TGonly', prefix=prefix)
        self.capture(sample, 25)
        same = self.source('BNbackground', prefix=prefix, background=True)
        other = self.source('BNbackground', prefix=prefix.replace('px', 'p3'), background=True)
        self.capture(same, 10)
        self.capture(other, 24)
        for minute, (label, text, changed) in enumerate((
                ('BNbackground', '30deg', '75deg'), ('BNbackground', '9T', '0T'),
                ('BNbackground', 'YZ301', 'YZ302'), ('Nback', 'px', 'p3'), ('Pback', 'px', 'p3')), 26):
            self.capture(self.source(label, prefix=prefix.replace(text, changed), background=True), minute)
        picks = recommend_backgrounds(self.folder, (sample,))
        self.assertEqual([x.source for x in picks], [other, same])
        self.assertTrue(all('point label ignored' in ' '.join(x.warnings) for x in picks))
        self.assertEqual(recommend_backgrounds(self.folder, (sample,), first_only=True)[0], picks[0])
        pending = prefix.replace('px', 'p5') + 'BNbackground.csv'
        self.capture(pending, 31, end=None)
        with patch('core.drr_quick_review.time.time', return_value=1767227460):
            self.assertEqual(pending_backgrounds(self.folder, (sample,)), (pending,))

    def test_bn_different_accumulations_are_a_fallback_only(self):
        from core.drr_quick_review import _quality
        prefix = 'YZ301_pxn1_9T_3.6KREF_700nmc_0.4sx5_RotIn30deg_'
        other = prefix.replace('pxn1', 'px').replace('x5_', 'x10_')
        sample = self.source('TGonly', prefix=prefix)
        fallback = self.source('BNbackground', prefix=other, background=True)
        self.capture(sample, 20, exposure=400, accumulations=5)
        self.capture(fallback, 21, exposure=400, accumulations=10)
        for i, (label, name, exposure) in enumerate((
                ('BNbackground', other.replace('0.4s', '0.2s'), 400),
                ('BNbackground', other.replace('30deg', '75deg'), 400),
                ('BNbackground_2', other, 200),
                ('Pback', other.replace('px_', 'pxn1_'), 400),
                ('Nback', other.replace('px_', 'pxn1_'), 400)), 22):
            self.capture(self.source(label, prefix=name, background=True), i,
                         exposure=exposure, accumulations=10)
        choice, = recommend_backgrounds(self.folder, (sample,))
        self.assertEqual(choice.source, fallback)
        self.assertIn('BN ×10, sample ×5', choice.summary)
        self.assertIn('accumulation', ' '.join(choice.warnings).lower())
        self.assertTrue(choice.needs_review)
        self.assertEqual(recommend_backgrounds(self.folder, (sample,), first_only=True), (choice,))

        exact = self.source('BNbackground', prefix=prefix, background=True)
        self.capture(exact, 1, run='older', exposure=400, accumulations=5)
        with patch('core.drr_quick_review._quality', wraps=_quality) as inspect:
            early, = recommend_backgrounds(self.folder, (sample,), first_only=True)
            self.assertEqual(inspect.call_count, 1)
        self.assertEqual(early.source, exact)
        self.assertEqual(recommend_backgrounds(self.folder, (sample,)), (early, choice))
        self.source('BNbackground', prefix=prefix, background=True, levels=(0, 0, 0), stamp=2000)
        self.assertEqual(recommend_backgrounds(self.folder, (sample,), first_only=True), (choice,))

    def test_bn_accumulations_in_filenames_or_log_and_pending(self):
        sample = self.source('TGonly')
        other = self.source('BNbackground', prefix=self.prefix.replace('x20', 'x10'), background=True)
        self.assertEqual(recommend_backgrounds(self.folder, (sample,))[0].source, other)
        self.capture(sample, 4, accumulations=20)
        pending = self.prefix.replace('x20', 'x10') + 'BNbackground_2.csv'
        self.capture(pending, 5, end=None, accumulations=10)
        with patch('core.drr_quick_review.time.time', return_value=1767225900):
            self.assertEqual(pending_backgrounds(self.folder, (sample,)), (pending,))
        self.assertFalse(recommend_backgrounds(self.folder, (sample,)))
        self.capture(other, 6, accumulations=10)
        self.assertEqual(recommend_backgrounds(self.folder, (sample,))[0].source, other)

    def test_bn_log_only_counts_require_matching_exposure_and_do_not_relax_measurements(self):
        prefix = self.prefix.replace('0p14sx20_', '')
        selected = self.source('TGonly', prefix=prefix)
        self.capture(selected, 10, accumulations=5)
        other = self.source('BGonly', prefix=prefix)
        self.capture(other, 11, accumulations=10)
        with self.assertRaisesRegex(ValueError, 'incompatible'):
            recommend_backgrounds(self.folder, (selected, other))
        eligible = self.source('BNbackground', prefix=prefix, background=True)
        self.capture(eligible, 20, accumulations=10)
        self.capture(self.source('BNbackground_002', prefix=prefix, background=True),
                     13, exposure=170, accumulations=10)
        self.capture(self.source('Nback', prefix=prefix, background=True), 12, accumulations=10)
        pick, = recommend_backgrounds(self.folder, (selected,))
        self.assertEqual(pick.source, eligible)
        self.assertIn('BN ×10, sample ×5', pick.summary)

    def test_first_preview_defers_only_provably_worse_candidates(self):
        from core.drr_quick_review import _quality
        selected = self.source('TGonly')
        self.capture(selected, 20)
        best = self.source('Nback_001', background=True, levels=(100, 110, 120))
        self.capture(best, 21)
        self.capture(self.source('Nback_002', background=True), 22)
        for i in range(3, 12):
            self.capture(self.source(f'Nback_{i:03}', background=True), i + 20)
        with patch('core.drr_quick_review._quality', wraps=_quality) as inspect:
            early = recommend_backgrounds(self.folder, (selected,), first_only=True)
            self.assertEqual(inspect.call_count, 1)
        self.assertEqual(early[0].source, best)
        self.assertEqual(early[0], recommend_backgrounds(self.folder, (selected,))[0])
        self.capture(self.source('Nback_015', background=True, levels=(100, 110, 120)), 19)
        tied = recommend_backgrounds(self.folder, (selected,), first_only=True)
        self.assertIn('Equal timing rank.', tied[0].warnings)
        self.assertEqual(tied[0], recommend_backgrounds(self.folder, (selected,))[0])
        self.capture(self.source('Pback', background=True), 42)
        self.assertEqual(recommend_backgrounds(self.folder, (selected,), first_only=True),
                         recommend_backgrounds(self.folder, (selected,)))

    def test_pending_before_csv_appears_and_stale_or_incompatible_starts(self):
        selected = self.source('TGonly')
        self.capture(selected, 2)
        self.capture(self.source('Nback', background=True), 3, end='file_stopped')
        self.capture(self.source('Pback', background=True, grid='680,690,702'), 4, run='B', end=None)
        self.capture(self.prefix + 'n_background_001.csv', 5, end=None)
        pending = self.prefix + 'n_background_002.csv'
        token = review_inventory(self.folder)
        self.capture(pending, 6, end=None)
        self.assertNotEqual(token, review_inventory(self.folder))
        with patch('core.drr_quick_review.time.time', return_value=1767225960):
            self.assertEqual(pending_backgrounds(self.folder, (selected,)), (pending,))
            self.assertEqual(recommend_backgrounds(self.folder, (selected,)), ())
        with patch('core.drr_quick_review.time.time', return_value=1767230000):
            self.assertEqual(pending_backgrounds(self.folder, (selected,)), ())

    def test_long_gap_requires_review_even_for_same_run(self):
        selected = self.source('TGonly')
        self.capture(selected, 2)
        self.capture(self.source('Nback', background=True), 4)
        self.log.write_text(self.log.read_text(encoding="utf-8").replace('T00:04', 'T01:04'), encoding="utf-8")
        pick, = recommend_backgrounds(self.folder, (selected,))
        self.assertTrue(pick.needs_review)
        self.assertIn('60 min', ' '.join(pick.warnings))

    def test_legacy_recent_files_parent_scope_inventory_and_cancellation(self):
        self.folder = self.root / 'experiment'
        self.folder.mkdir()
        self.log.write_text('unrelated', encoding='utf-8')
        older = self.source('complete')
        fresh = self.source('recent')
        self.source('n_background', background=True)
        os.utime(self.folder / fresh, None)
        with patch.object(Path, 'open', side_effect=AssertionError):
            self.assertTrue(review_inventory(self.folder)[0])
        self.assertEqual(navigate_group(self.folder, (), 'latest'), (older,))
        self.assertIn('mtime', recommend_backgrounds(self.folder, (older,))[0].summary)
        cancellation = LoadCancellation()
        with load_scope(cancellation):
            cancellation.cancel()
            with self.assertRaises(LoadCancelled):
                navigate_group(self.folder, (), 'latest')
            with self.assertRaises(LoadCancelled):
                recommend_backgrounds(self.folder, (older,))
