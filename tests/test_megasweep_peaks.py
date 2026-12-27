"""Likely peaks of made-up gate scans, how they are followed and the range that is recommended for each."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

from core.megasweep import peaks
from core.megasweep.megasweep_analysis import compute_rc_at_energy_map, compute_rc_peak_to_peak_map

ENERGY = np.linspace(1.70, 1.95, 500)
BG, TG = (axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 30), np.linspace(-6, 6, 24), indexing="ij"))


def line(center, width, phase):
    """A resonance: a peak at phase 0, a dip at pi, one after the other at pi/2."""
    return (np.exp(1j * phase) * 1j / ((ENERGY - center) / width + 1j)).real


def scan(features, noise=.001, ripple=0., tilt=0., seed=1):
    """``features`` give center, strength, width and phase at each point."""
    clean = tilt * (ENERGY - 1.8) / .1 + ripple * np.sin(2 * np.pi * ENERGY / .08)
    spectra = np.tile(clean, (BG.size, 1))
    for center, strength, width, phase in features:
        for i in range(BG.size):
            spectra[i] += np.broadcast_to(strength, BG.shape)[i] * line(np.broadcast_to(center, BG.shape)[i], width, phase)
    return spectra + np.random.default_rng(seed).normal(0, noise, spectra.shape)


def follow(spectra, x=BG, y=TG, **more):
    return peaks.track_peaks(ENERGY, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)),
                             background=np.full(ENERGY.size, 1000.), **more)


def track_near(result, center):
    """The track of a feature with this center at each point."""
    off = [np.nanmedian(np.abs(track - center)) for track in result.energies]
    assert off and min(off) < .0035, off  # The high point of a line with a dip beside it is not its center.
    return int(np.argmin(off))


def dense_scan(noise=.0006):
    """Many points at each doping: a strong peak and a weak narrow one, on channels of 0.4 meV."""
    energy = np.linspace(1.70, 1.95, 625)
    x, y = (axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 60), np.linspace(-6, 6, 50), indexing="ij"))
    weak, strong = 1.85 + .0006 * (y - x), 1.775 + .0005 * (x + y)
    resonance = lambda center, width, phase: (np.exp(1j * phase) * 1j / ((energy - center[:, None]) / width + 1j)).real
    spectra = .012 * resonance(weak, .0016, np.pi / 2) + .25 * (1 + .03 * (x + y))[:, None] * resonance(strong, .004, .7)
    return energy, spectra + np.random.default_rng(5).normal(0, noise, spectra.shape), x, y, weak, strong


def top_and_dip(top, dip, dense):
    """A top at 1.85 eV with a dip 11 meV above it, beside a strong peak. The strengths can depend on the doping, -1 to 1."""
    x, y, energy = (*(axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 60), np.linspace(-6, 6, 50), indexing="ij")),
                    np.linspace(1.70, 1.95, 625)) if dense else (BG, TG, ENERGY)
    doping, center = (x + y) / 12, 1.85 + .0004 * (y - x)
    bump = lambda strength, place, width: np.reshape(strength, (-1, 1)) * np.exp(-.5 * ((energy - place[:, None]) / width) ** 2)
    spectra = bump(.3 + .1 * doping, 1.76 + .002 * doping, .004) + bump(top(doping), center, .0035) - bump(dip(doping), center + .011, .0035)
    spectra += np.random.default_rng(3).normal(0, .0006, spectra.shape)
    found = peaks.track_peaks(energy, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)), background=np.full(energy.size, 1000.))
    return found, center, (energy, spectra)


class SideTests(unittest.TestCase):
    """A top and the dip beside it are one peak. It is marked where the spectrum leaves its background more."""

    def test_what_stands_out_more_is_marked_in_the_whole_scan(self):
        same = lambda value: lambda doping: np.full(doping.shape, value)
        cases = {"small top, deep dip": (same(.01), same(.03), True), "large top, shallow dip": (same(.03), same(.01), False),
                 "from top to dip": (lambda d: .022 - .012 * d, lambda d: .03 + .02 * d, True),
                 "from dip to top": (lambda d: .03 + .02 * d, lambda d: .022 - .012 * d, False)}
        for dense in (False, True):
            for name, (top, dip, expected) in cases.items():
                with self.subTest(name=name, dense=dense):
                    found, center, (energy, spectra) = top_and_dip(top, dip, dense)
                    place = center + .011 * expected
                    i = track_near(found, place)
                    self.assertEqual(found.dip[i], expected)
                    # One side for every point. The other one is 11 meV away.
                    self.assertLess(np.nanmax(abs(found.energies[i] - place)), .002)
                    self.assertGreater(np.isfinite(found.energies[i]).mean(), .95)
                    mark = next(m for m in peaks.marks(None, scan=found) if m["peak"] == i)
                    self.assertEqual(mark["dip"], expected)
                    if "from" not in name:
                        frame = 100
                        first = min(peaks.marks(found.finder, spectra[frame]), key=lambda m: abs(m["energy"] - place[frame]))
                        self.assertEqual(first["dip"], expected, "The mark moves when the search ends")
                        self.assertLess(abs(first["energy"] - place[frame]), .002)

    def test_clear_points_count_more_than_many_weak_ones(self):
        clear = lambda doping: abs(doping) < .08  # The dip is much larger here. Elsewhere the top is larger.
        top = lambda doping: np.where(clear(doping), .010, .012)
        for dense in (False, True):
            for weak in (.004, .006, .0065, .007):  # Another reference changes the weak points a little.
                with self.subTest(dense=dense, weak=weak):
                    found, center, _ = top_and_dip(top, lambda doping: np.where(clear(doping), .045, weak), dense)
                    self.assertTrue(found.dip[track_near(found, center + .011)])

    def test_the_weights_have_a_limit(self):
        config = peaks.PeakConfig()
        above, below = np.full(100, .012), np.full(100, .008)
        above[:2], below[:2] = .01, 5.  # Single points do not decide.
        self.assertFalse(peaks._leaves_more(above, np.minimum(below, .05), True, config))
        above[:20], below[:20] = .01, .035
        self.assertTrue(peaks._leaves_more(above, below, False, config))
        self.assertTrue(peaks._leaves_more(np.full(9, np.nan), np.full(9, np.nan), True, config))

    def test_a_valley_that_changes_sides_leaves_the_mark_on_the_top(self):
        for dense in (False, True):
            x, y, energy = (*(axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 60), np.linspace(-6, 6, 50), indexing="ij")),
                            np.linspace(1.70, 1.95, 625)) if dense else (BG, TG, ENERGY)
            doping, center = (x + y) / 12, 1.82 + .0003 * (y - x)
            beside = center + np.where(doping > .2, -.0095, .0095)  # The other side from this doping on, 19 meV away.
            bump = lambda strength, place, width: np.reshape(strength, (-1, 1)) * np.exp(-.5 * ((energy - place[:, None]) / width) ** 2)
            for sign in (1, -1):
                with self.subTest(dense=dense, sign=sign):
                    # What changes sides is even the stronger one.
                    spectra = sign * (bump(.05 + .02 * doping, center, .003) - bump(.08 + .02 * doping, beside, .003))
                    spectra += np.random.default_rng(2).normal(0, .0006, spectra.shape)
                    found = peaks.track_peaks(energy, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)), background=np.full(energy.size, 1000.))
                    i = track_near(found, center)
                    self.assertEqual(found.dip[i], sign < 0)
                    there = np.isfinite(found.energies[i])
                    self.assertGreater(there.mean(), .6)
                    self.assertLess(np.nanpercentile(abs(found.energies[i] - center), 99), .002)
                    # The other energy is the real one, on both sides.
                    self.assertLess(np.nanpercentile(abs(found.sides[int(sign > 0), i] - beside), 99), .002)

    def test_the_gap_before_the_next_strong_peak_is_no_dip(self):
        doping = (BG + TG) / 12
        for apart in (.025, .035, .05):
            for sign in (1, -1):
                with self.subTest(apart=apart, sign=sign):
                    shape = lambda center, width: np.exp(-.5 * ((ENERGY - center) / width) ** 2)
                    spectra = np.outer(1 + .2 * doping, .4 * shape(1.79, .006)) + np.outer(1 + .4 * doping, sign * .08 * shape(1.79 + apart, .004))
                    found = follow(spectra + np.random.default_rng(1).normal(0, .001, spectra.shape))
                    for place, dip in ((1.79, False), (1.79 + apart, sign < 0)):
                        self.assertEqual(found.dip[track_near(found, np.full(BG.shape, place))], dip)

    def test_alike_sides_stay_with_the_sharper_one(self):
        config, some = peaks.PeakConfig(), np.ones(9)
        for before in (False, True):
            self.assertEqual(peaks._leaves_more(some, 1.15 * some, before, config), before)
            self.assertEqual(peaks._leaves_more(1.15 * some, some, before, config), before)
            self.assertTrue(peaks._leaves_more(some, 1.3 * some, before, config))
            self.assertFalse(peaks._leaves_more(1.3 * some, some, before, config))
            self.assertEqual(peaks._leaves_more(np.nan * some, some, before, config), before)
        same = lambda value: lambda doping: np.full(doping.shape, value)
        for dense in (False, True):
            found, center, _ = top_and_dip(same(.02), same(.0215), dense)
            i = int(np.argmin([min(np.nanmedian(abs(e - center)), np.nanmedian(abs(e - center - .011))) for e in found.energies]))
            self.assertLess(np.nanmax(abs(found.energies[i] - center - .011 * found.dip[i])), .002)

    def test_the_other_side_can_be_asked_for(self):
        same = lambda value: lambda doping: np.full(doping.shape, value)
        for dense in (False, True):
            found, center, _ = top_and_dip(same(.01), same(.03), dense)
            i = track_near(found, center + .011)
            for dip in (False, True):
                side = peaks.on_side(found, dip)
                self.assertLess(np.nanmax(abs(side.energies[i] - center - .011 * dip)), .002)
                self.assertIs(side.contrast, found.contrast)
                chosen = peaks.recommend_range(side, i)
                self.assertTrue(chosen.low < np.nanmin(side.energies[i]) and np.nanmax(side.energies[i]) < chosen.high)
                mark = next(m["energy"] for m in peaks.marks(None, scan=side) if m["peak"] == i)
                self.assertEqual(peaks.nearest_peak(found, mark), i)


class DenseTests(unittest.TestCase):
    """Weak peaks beside a strong one in a scan with many points at each doping. Doping and field go from -1 to 1."""
    energy = np.linspace(1.70, 1.95, 625)
    x, y = (axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 60), np.linspace(-6, 6, 50), indexing="ij"))
    doping, field = (x + y) / 12, (y - x) / 12

    def pair(self, center, width=.0016, phase=np.pi / 2):
        return (np.exp(1j * phase) * 1j / ((self.energy - np.broadcast_to(center, self.x.shape)[:, None]) / width + 1j)).real

    def search(self, weak, background=None):
        strong = .25 * (1 + .3 * self.doping)[:, None] * self.pair(1.75 + .005 * self.doping, .004, .7)
        spectra = strong + weak + np.random.default_rng(5).normal(0, .0006, strong.shape)
        return peaks.track_peaks(self.energy, spectra, self.x, self.y, grouping=peaks.gate_grouping(self.x, self.y, (1, 1), (-1, 1)),
                                 background=np.full(self.energy.size, 1000.) if background is None else background)

    def only_weak(self, found):
        """The one peak beside the strong one, and where it was found."""
        self.assertEqual(len(found.energies), 2, [np.nanmedian(row) for row in found.energies])
        i = int(np.argmax(np.nanmedian(found.energies, axis=1)))
        self.assertEqual(len(peaks.marks(None, scan=found)), 2)
        return i, np.isfinite(found.energies[i])

    def assertFollows(self, found, i, there, center):
        off = (found.energies[i] - center)[there]
        self.assertLess(np.percentile(abs(off - np.median(off)), 99), .0005)
        self.assertLess(abs(np.median(off)), .002)  # The top and the dip are on both sides of the center.

    def test_a_weak_peak_that_moves_far_along_the_field(self):
        for travel, coverage in ((.04, .97), (.08, .85)):  # Over the whole map.
            with self.subTest(travel=travel):
                center = 1.86 + travel / 2 * self.field
                i, there = self.only_weak(found := self.search(.012 * self.pair(center)))
                self.assertFollows(found, i, there, center)
                self.assertGreater(there.mean(), coverage)
                self.assertGreater(np.ptp(found.energies[i, there]), .7 * travel)

    def test_a_sudden_jump_with_doping_stays_one_peak(self):
        center = np.where(self.doping > .2, 1.862, 1.845) + .001 * self.field
        i, there = self.only_weak(found := self.search(.012 * self.pair(center)))
        self.assertFollows(found, i, there, center)
        for side in (self.doping > .2, self.doping <= .2):
            self.assertGreater(there[side].mean(), .95)

    def test_a_peak_of_a_small_region_leaves_the_rest_empty(self):
        region = (abs(self.doping - .3) < .12) & (abs(self.field) < .5)
        center = 1.86 + .004 * self.field
        i, there = self.only_weak(found := self.search(np.where(region, .015, 0.)[:, None] * self.pair(center)))
        self.assertFollows(found, i, there, center)
        self.assertGreater(there[region].mean(), .9)
        self.assertLess(there[~region].mean(), .02)

    def test_a_top_and_a_dip_far_apart_are_one_peak(self):
        center = 1.85 + .002 * self.field
        weak = .05 * (1 + .5 * self.doping)[:, None] * (self.pair(center, .006, 0) - self.pair(center + .034, .006, 0))
        i, there = self.only_weak(found := self.search(weak))
        self.assertGreater(there.mean(), .97)
        for places, expected in ((found.high, center), (found.low, center + .034)):
            self.assertLess(np.percentile(abs(places[i] - expected)[there], 99), .001)

    def constant(self, curve):
        """The same curve in every spectrum."""
        return np.tile(curve, (self.x.size, 1))

    def test_a_wide_peak_that_never_changes_is_marked_as_doubtful(self):
        wide = .03 * np.exp(-.5 * ((self.energy - 1.85) / .005) ** 2) - .02 * np.exp(-.5 * ((self.energy - 1.865) / .005) ** 2)
        i, there = self.only_weak(found := self.search(self.constant(wide)))
        self.assertGreater(there.mean(), .85)
        self.assertLess(np.nanpercentile(abs(found.energies[i] - 1.85), 99), .001)
        self.assertEqual([mark["certain"] for mark in peaks.marks(None, scan=found)], [True, False])
        chosen = peaks.recommend_range(found, i)
        self.assertTrue(1.80 < chosen.low < 1.848 and 1.852 < chosen.high < 1.90, chosen)

    def test_ripples_and_the_background_are_not_marked(self):
        dent = np.exp(-.5 * ((self.energy - 1.85) / .004) ** 2)
        ripple = .015 * np.sin(2 * np.pi * (self.energy - 1.70) / .028)
        for name, curve, background in (("ripple", ripple, None), ("background", .05 * dent - .02 * np.roll(dent, 35), 1000 * (1 - .05 * dent))):
            with self.subTest(name=name):
                found = self.search(self.constant(curve), background)
                self.assertEqual([round(np.nanmedian(row), 2) for row in found.energies], [1.75])

    def test_the_search_needs_a_few_times_the_room_of_the_spectra(self):
        import tracemalloc
        tracemalloc.start()
        try:
            spectra = .012 * self.pair(1.86 + .02 * self.field) + np.random.default_rng(5).normal(0, .0006, (self.x.size, self.energy.size))
            tracemalloc.reset_peak()
            start, _ = tracemalloc.get_traced_memory()
            peaks.track_peaks(self.energy, spectra, self.x, self.y, grouping=peaks.gate_grouping(self.x, self.y, (1, 1), (-1, 1)))
            self.assertLess(tracemalloc.get_traced_memory()[1] - start, 6 * spectra.nbytes)
        finally:
            tracemalloc.stop()


class PeakTests(unittest.TestCase):
    def test_places_in_a_dense_scan_lie_between_the_channels(self):
        energy, spectra, x, y, weak, strong = dense_scan()
        found = peaks.track_peaks(energy, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)), background=np.full(energy.size, 1000.))
        self.assertEqual(sorted(found.direct), [False, True])
        for direct, center in ((True, strong), (False, weak)):
            with self.subTest(direct=direct):
                i = list(found.direct).index(direct)
                there = np.isfinite(found.energies[i])
                self.assertGreater(there.mean(), .5)
                scatter = [np.std((places[i] - center)[there]) for places in (found.energies, found.channels[0])]
                self.assertLess(scatter[0], .75 * scatter[1])
                self.assertGreater(np.unique(found.energies[i, there]).size, 20 * np.unique(found.channels[0, i, there]).size)
                # Nothing else depends on the finer place.
                self.assertLessEqual(np.nanmax(abs(found.energies[i] - found.channels[0, i])), .5001 * (energy[1] - energy[0]))
                from dataclasses import replace
                whole = replace(found, energies=found.channels[0], high=found.channels[1], low=found.channels[2], channels=None)
                self.assertEqual(peaks.recommend_range(found, i), peaks.recommend_range(whole, i))

    def test_spectra_without_values_do_not_hide_a_peak(self):
        energy, spectra, x, y, _, _ = dense_scan()
        spectra[::40] = np.nan
        found = peaks.track_peaks(energy, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)), background=np.full(energy.size, 1000.))
        self.assertEqual(sorted(found.direct), [False, True])
        self.assertTrue(np.isnan(found.energies[:, ::40]).all())

    def test_one_peak_has_a_largest_span_and_step(self):
        config, doping = peaks.PeakConfig(), np.arange(40)
        self.assertTrue(peaks._bounded(1.8 + .0014 * doping, doping, config))
        self.assertFalse(peaks._bounded(1.8 + .0016 * doping, doping, config), "Farther than one peak goes")
        self.assertFalse(peaks._bounded(1.8 + .026 * (doping > 20), doping, config), "Farther than one peak jumps")
        self.assertTrue(peaks._bounded(1.8 + .024 * (doping > 20), doping, config))

    def test_marks_follow_the_peak_of_the_shown_spectrum(self):
        moving = 1.845 + .0012 * (BG + TG)
        there = BG + TG > -6
        result = follow(scan([(moving, .03 * there, .004, 0), (1.79, .4, .006, .5)]))
        track = track_near(result, np.where(there, moving, np.nan))
        fixed = next(m["energy"] for m in peaks.marks(None, scan=result) if m["peak"] == track)
        for frame in (0, 200, 600):
            with self.subTest(frame=frame):
                found = peaks.marks(None, scan=result, frame=frame)
                self.assertEqual(sorted(m["peak"] for m in found), list(range(len(result.energies))))
                mark = next(m for m in found if m["peak"] == track)
                self.assertEqual(mark["here"], bool(there[frame]))
                if there[frame]: self.assertLess(abs(mark["energy"] - moving[frame]), .001)
                else: self.assertEqual(mark["energy"], fixed)

    def test_moving_weak_peak_beside_a_strong_one(self):
        moving = 1.845 + .0012 * (BG + TG)
        for phase in (0, np.pi, np.pi / 2):
            with self.subTest(phase=phase):
                spectra = scan([(moving, .03, .004, phase), (1.79, .4, .006, .5)], ripple=.01, tilt=.05)
                result = follow(spectra)
                track = track_near(result, moving)
                self.assertTrue(result.certain[track])
                self.assertGreater(np.isfinite(result.energies[track]).mean(), .95)
                off = result.energies[track] - moving
                self.assertLess(np.nanpercentile(np.abs(off - np.nanmedian(off)), 95), .0008)
                self.assertLess(abs(np.nanmedian(off)), .0035 if phase == np.pi / 2 else .0003)
                chosen = peaks.recommend_range(result, track)
                reach = .004 if phase == np.pi / 2 else .002
                self.assertLess(chosen.low, np.percentile(moving, 4) - reach)
                self.assertGreater(chosen.high, np.percentile(moving, 96) + reach)
                self.assertGreater(chosen.low, 1.79 + .012, "The strong neighbour is in the range")
                self.assertLess(chosen.high, moving.max() + .02)
                self.assertEqual(chosen.mixed_fraction, 0)

    def test_nothing_is_marked_without_peaks(self):
        for spectra in (scan([], ripple=.02, tilt=.2), scan([]), np.zeros((BG.size, ENERGY.size))):
            self.assertEqual(peaks.marks(None, scan=follow(spectra)), [])

    def test_a_peak_of_a_part_of_the_map_leaves_the_rest_empty(self):
        strength = np.where(np.abs(BG + TG) < 1.5, .03, 0.)
        result = follow(scan([(1.85, strength, .004, np.pi / 2), (1.77, .2, .006, 0)], ripple=.01))
        track = track_near(result, 1.85)
        found = np.isfinite(result.energies[track])
        self.assertGreater(found[strength > 0].mean(), .85)
        self.assertLess(found[strength == 0].mean(), .01)
        chosen = peaks.recommend_range(result, track)
        self.assertTrue(1.838 < chosen.low < 1.847 and 1.853 < chosen.high < 1.862, chosen)

    def test_missing_points_and_lost_spectra(self):
        moving = 1.83 + .001 * (BG - TG)
        spectra = scan([(moving, .05, .004, 0)])
        keep = np.random.default_rng(3).random(BG.size) > .15
        spectra[::17] = np.nan
        spectra[5, 100] = np.nan
        spectra[6, 200:202] += 3  # A cosmic ray.
        result = follow(spectra[keep], BG[keep], TG[keep])
        track = track_near(result, moving[keep])
        lost = ~np.isfinite(spectra[keep]).any(axis=1)
        self.assertTrue(np.isnan(result.energies[track][lost]).all())
        self.assertGreater(np.isfinite(result.energies[track][~lost]).mean(), .97)
        self.assertLess(np.nanmax(np.abs(result.energies[track] - moving[keep])), .002)

    def test_a_sudden_jump_is_one_peak_with_one_mark(self):
        doping = BG + TG
        center = np.where((doping > -1.) & (doping < .6), 1.852, np.where(doping > 5, 1.829, 1.84)) + .0001 * (TG - BG)
        spectra = scan([(center, .03, .0025, np.pi / 2), (1.79, .3 + .1 * np.tanh(BG), .006, 0)], ripple=.01)
        result = follow(spectra)
        moved = track_near(result, center + .0025)
        self.assertEqual(sum(np.nanmedian(row) > 1.81 for row in result.energies), 1)
        found = np.isfinite(result.energies[moved])
        self.assertGreater(found.mean(), .85)
        error = np.abs(result.energies[moved] - center)[found]
        self.assertLess(np.percentile(error, 95), .004)
        chosen = peaks.recommend_range(result, moved)
        self.assertTrue(1.80 < chosen.low < 1.829 and 1.852 < chosen.high < 1.86, chosen)
        marks = peaks.marks(None, scan=result)
        self.assertEqual([round(m["energy"], 2) for m in marks][0], 1.79)
        self.assertEqual(len(marks), 2, marks)
        self.assertTrue(all(m["certain"] for m in marks))
        self.assertEqual(marks[1]["energy"], result.energies[moved, np.nanargmax(result.contrast[moved])])

    def test_wide_strong_peaks_get_a_mark_each(self):
        strength = .3 + .1 * np.tanh(BG)
        result = follow(scan([(1.76 + .0003 * BG, strength, .010, 0), (1.86, strength[::-1], .012, 0)]))
        self.assertEqual([round(m["energy"], 2) for m in peaks.marks(None, scan=result) if m["certain"]], [1.76, 1.86])

    def test_the_height_of_strong_and_weak_peaks(self):
        strong = .3 + .1 * np.tanh(BG)
        clean = scan([(1.76, strong, .010, 0), (1.86, .03, .003, np.pi / 2)], noise=0, tilt=.3)
        result = follow(clean + np.random.default_rng(1).normal(0, .001, clean.shape))
        big, small = track_near(result, 1.76), track_near(result, 1.86)
        self.assertEqual((bool(result.direct[big]), bool(result.direct[small])), (True, False))
        frame = 300
        read = lambda place: np.interp(place, ENERGY, clean[frame])
        self.assertAlmostEqual(result.contrast[big, frame], read(result.high[big, frame]) - read(result.low[big, frame]), delta=.004)
        # Without the wide background that the strong line and the tilt make there.
        flat = follow(scan([(1.76, .3, .010, 0), (1.86, .03, .003, np.pi / 2)]))
        self.assertAlmostEqual(np.nanmedian(result.contrast[small]), np.nanmedian(flat.contrast[track_near(flat, 1.86)]), delta=.001)
        self.assertGreater(np.nanmin(result.contrast), 0)

    def test_a_side_outside_the_spectrum_has_no_height(self):
        energy = np.linspace(1.8, 1.9, 201)
        spectra = np.tile(.02 * np.exp(-((energy - 1.85) / .004) ** 2), (3, 1))
        height = lambda *places, direct=False: peaks.peak_height(energy, spectra, spectra, *map(np.array, places), direct)
        found = height([1.85, 1.805, 1.84], [1.842, 1.812, 1.85])
        np.testing.assert_array_equal(np.isfinite(found), [True, False, False])
        self.assertAlmostEqual(height([1.85] * 3, [1.842] * 3, direct=True)[0], .02 * (1 - np.exp(-4)), delta=1e-4)

    def test_places_are_finer_than_the_channels(self):
        moving = 1.85 + .0001 * (BG + TG)
        result = follow(scan([(moving, .3 + .02 * np.tanh(BG), .008, 0)], noise=.0005))
        track = track_near(result, moving)
        self.assertLess(np.nanstd(result.energies[track] - moving), .25 * (ENERGY[1] - ENERGY[0]))

    def test_only_neighbours_without_a_known_direction(self):
        result = peaks.track_peaks(ENERGY, scan([(1.84 + .0012 * (BG + TG), .05, .004, 0)]), BG, TG)
        self.assertGreater(np.isfinite(result.energies[track_near(result, 1.84 + .0012 * (BG + TG))]).mean(), .9)

    def test_a_feature_of_the_background_is_uncertain(self):
        spectra = scan([(1.85, .05 + .02 * np.tanh(BG), .004, 0)])
        for background, certain in ((np.full(ENERGY.size, 1000.), True), (1000 * (1 - .1 * line(1.85, .004, 0)), False),
                                    (np.where(ENERGY > 1.83, 5., 1000.), False)):
            result = peaks.track_peaks(ENERGY, spectra, BG, TG, background=background)
            self.assertEqual(bool(result.certain[track_near(result, 1.85)]), certain)

    def test_settings_scan_order_and_cancel(self):
        spectra = scan([(1.85, .05, .004, 0)])
        repeated = np.r_[BG[:200], BG[:200]], np.r_[TG[:200], TG[:200]]
        result = follow(spectra[:400], *repeated)
        self.assertGreater(np.isfinite(result.energies[track_near(result, 1.85)]).mean(), .95)
        self.assertIsNone(peaks.track_peaks(ENERGY[:5], spectra[:, :5], BG, TG))
        with self.assertRaises(InterruptedError):
            follow(spectra, cancelled=lambda: True)

    def test_existing_maps_keep_their_values(self):
        spectra = scan([(1.85, .05, .004, 0)])
        window = (ENERGY >= 1.84) & (ENERGY <= 1.86)
        np.testing.assert_array_equal(compute_rc_peak_to_peak_map(spectra, ENERGY, 1.84, 1.86),
                                      spectra[:, window].max(axis=1) - spectra[:, window].min(axis=1))
        np.testing.assert_allclose(compute_rc_at_energy_map(spectra, ENERGY, 1.8451), [np.interp(1.8451, ENERGY, row) for row in spectra],
                                   rtol=1e-9)


NAMES = ("Vbg_axis_a_set", "Vtg_axis_b_set")


class FollowedMapTests(unittest.TestCase):
    """The maps of one peak, through the same functions as the page and the saved files."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.center = 1.845 + .0012 * (BG + TG)  # By more than its width, so it is not a strong peak in one place.
        self.strength = np.where(BG - TG > 9, 0, .05)
        contrast = scan([(self.center, self.strength, .003, 0), (1.79, .3 + .1 * np.tanh(BG), .006, 0)])
        self.background = self.folder / "YZ900_Nback.csv"
        wave = [f"{w:.6f}" for w in 1239.841984 / ENERGY]
        self.background.write_text("\n".join((",".join(wave), ",".join(["1000"] * ENERGY.size))) + "\n", encoding="utf-8")
        self.data = dict(mode="Reflection", source_path=str(self.folder / "YZ900.csv"), Intensity=1000 * (1 + contrast), energy=ENERGY,
                         wavelength=np.array(wave, float), x_data=BG, y_data=TG, x_name=NAMES[0], y_name=NAMES[1], top_gate_axis="y",
                         axis_space="gate")
        from core.megasweep.peak_maps import scan_peaks
        found = scan_peaks(self.data, np.full(ENERGY.size, 1000.), dict(ratio=1., convention="TG+rBG", peak_groups="doping"))
        self.mark = next(m["energy"] for m in peaks.marks(None, scan=found) if m["energy"] > 1.81)

    def map(self, **values):
        from core.megasweep.workflow import analyze
        return analyze(self.data, dict(dict(energy_min=1.82, energy_max=1.87), **values), [str(self.background)])

    def test_both_maps_follow_the_same_peak(self):
        both = self.map(view="rc_both", p2p_mode="peak", rc_feature="track", track_energy=self.mark)
        height, place = both["data"]["z_flat"], both["second"]["data"]["z_flat"]
        index = both["data"]["idx_flat"]
        there = self.strength[index] > 0
        np.testing.assert_array_equal(np.isfinite(height), np.isfinite(place))
        self.assertGreater(np.isfinite(place)[there].mean(), .9)
        self.assertLess(np.isfinite(place)[~there].mean(), .05)
        self.assertLess(np.nanpercentile(np.abs(place - self.center[index]), 95), .001)
        self.assertEqual((both["export_label"], both["second"]["export_label"]),
                         ("rc_p2p_tracked_1.82-1.87eV", "rc_position_tracked_1.82-1.87eV"))
        self.assertIn("Tracked RC peak-to-peak 1.82–1.87 eV", both["title"])
        self.assertEqual(len(self.data["_peak_scans"]), 1)
        self.assertEqual((both["signal_label"], both["second"]["signal_label"]),
                         ("Tracked RC peak-to-peak (linear baseline)", "Tracked RC peak position (eV)"))
        self.assertIn("eV · linear baseline", both["title"])
        strong = self.map(view="rc_p2p", p2p_mode="peak", track_energy=1.79, energy_min=1.77, energy_max=1.81)
        self.assertEqual((strong["signal_label"], strong["diagnostics"]["tracked_p2p"]), ("Tracked RC peak-to-peak", "direct"))
        self.assertNotIn("baseline", strong["title"])
        # Outside the range is empty, never the edge of the range.
        lower = self.map(view="rc_peak", rc_feature="track", track_energy=self.mark, energy_max=1.846)["data"]["z_flat"]
        self.assertTrue(np.isnan(lower[self.center[index] > 1.847]).all())
        self.assertGreater(np.isfinite(lower[there & (self.center[index] < 1.845)]).mean(), .9)

    def test_peak_and_dip_say_which_side_of_the_followed_peak_is_shown(self):
        from core.megasweep.workflow import export_result
        from core.report.gate_maps import fields
        own = dict(view="rc_both", p2p_mode="peak", track_energy=self.mark)
        maps = {feature: self.map(rc_feature=feature, **own) for feature in ("track", "peak", "dip")}
        place = {feature: result["second"]["data"]["z_flat"] for feature, result in maps.items()}
        for feature in ("peak", "dip"):
            np.testing.assert_array_equal(maps[feature]["data"]["z_flat"], maps["track"]["data"]["z_flat"], "Peak-to-peak has changed")
            self.assertEqual(maps[feature]["title"], maps["track"]["title"])
        self.assertGreater(np.nanmedian(abs(place["peak"] - place["dip"])), .001)
        automatic = maps["track"]["second"]["diagnostics"]["tracked_side"]
        np.testing.assert_array_equal(place["track"], place[automatic])
        self.assertIn("Tracked RC dip position 1.82–1.87 eV", maps["dip"]["second"]["title"])
        self.assertIn("Tracked RC peak position 1.82–1.87 eV", maps["peak"]["second"]["title"])
        self.assertEqual(maps["dip"]["second"]["signal_label"], "Tracked RC dip position (eV)")
        self.assertEqual(maps["dip"]["second"]["export_label"], "rc_position_tracked_dip_1.82-1.87eV")
        # Without a chosen peak both maps still show the same one, and alone Peak and Dip look into each spectrum.
        free = self.map(rc_feature="dip", view="rc_both", p2p_mode="peak")["second"]
        np.testing.assert_array_equal(free["data"]["z_flat"], place["dip"])
        self.assertAlmostEqual(free["parameters"]["track_energy"], self.mark)
        self.assertEqual(self.map(rc_feature="dip", view="rc_peak")["signal_label"], "RC peak position (eV)")
        paths = export_result(maps["dip"]["second"], self.folder / "out")
        files = {Path(p).suffix: Path(p) for p in (paths.values() if isinstance(paths, dict) else paths)}
        payload = json.loads(files[".json"].read_text(encoding="utf8"))
        self.assertEqual((payload["parameters"]["rc_feature"], payload["parameters"]["track_energy"]), ("dip", self.mark))
        saved = fields(files[".png"], payload)
        self.assertEqual((saved["map_method"], saved["map_feature"]), ("tracked_peak", "dip"))
        self.assertEqual(len(files), 3, "One picture for each save")
        # Both energies are in both files, whichever is shown.
        with_peak = export_result(maps["peak"]["second"], self.folder / "out")
        tables = {"dip": pd.read_csv(files[".csv"]), "peak": pd.read_csv(with_peak[0])}
        found = self.data["_peak_scans"][-1][1]
        i = peaks.nearest_peak(found, self.mark)
        for feature, table in tables.items():
            self.assertEqual(list(table.columns)[2:], [f"Tracked RC {feature} position (eV)", "peak_energy_ev", "dip_energy_ev", "shown"])
            self.assertEqual(set(table["shown"]), {feature})
            shown = table.iloc[:, 2].notna()
            np.testing.assert_array_equal(table.iloc[:, 2][shown], table[f"{feature}_energy_ev"][shown])
            for column, places in zip(("peak_energy_ev", "dip_energy_ev"), found.sides[:, i]):
                np.testing.assert_allclose(table[column], places[np.lexsort((TG, BG))])

    def test_a_range_without_a_peak_is_an_empty_map(self):
        from core.megasweep.workflow import export_result
        empty = self.map(view="rc_p2p", p2p_mode="peak", energy_min=1.90, energy_max=1.92)
        self.assertTrue(np.isnan(empty["data"]["z_flat"]).all())
        self.assertEqual(len(export_result(empty, self.folder / "out")), 3)
        from core.megasweep.figure_text import empty_note
        self.assertEqual(empty_note(empty), "No peak was found in this range")

    def test_another_peak_never_stands_in_for_the_chosen_one(self):
        from core.megasweep.figure_text import empty_note
        # The strong peak is in this range, the chosen one is not.
        for chosen in (self.mark, 1.90):
            both = self.map(view="rc_both", p2p_mode="peak", rc_feature="track", track_energy=chosen, energy_min=1.77, energy_max=1.81)
            for part in (both, both["second"]):
                self.assertTrue(np.isnan(part["data"]["z_flat"]).all())
                self.assertEqual(empty_note(part), "The chosen peak was not found in this range")
        self.assertEqual(empty_note(self.map(view="rc_p2p", p2p_mode="peak", track_energy=self.mark)), "")
        self.assertEqual(empty_note(self.map(view="rc_p2p")), "")

    def test_the_height_follows_the_scale_of_the_reference(self):
        one, two = (self.map(view="rc_p2p", p2p_mode="peak", track_energy=self.mark, background_scale=s)["data"]["z_flat"] for s in (1., 2.))
        np.testing.assert_allclose(two, one / 2)

    def test_saved_files_state_the_method(self):
        from core.megasweep.workflow import export_result
        from core.report.gate_maps import fields
        out = self.folder / "out"
        fixed = self.map(view="rc_p2p", rc_feature="auto")
        spectra, window = self.data["Intensity"] / 1000 - 1, (ENERGY >= 1.82) & (ENERGY <= 1.87)
        np.testing.assert_allclose(np.sort(fixed["data"]["z_flat"]), np.sort(np.ptp(spectra[:, window], axis=1)))
        first = export_result(fixed, out)
        recipe = json.loads(Path(first[2]).read_text(encoding="utf-8"))["parameters"]
        self.assertFalse({"p2p_mode", "track_energy", "peak_groups"} & set(recipe), "A map in a fixed range changed its record")
        self.assertEqual(export_result(self.map(view="rc_p2p", rc_feature="track", track_energy=self.mark), out), first)
        saved = {}
        for name, values in (("p2p", dict(view="rc_p2p", p2p_mode="peak")), ("place", dict(view="rc_peak", rc_feature="track")),
                             ("auto", dict(view="rc_peak", rc_feature="auto"))):
            png = Path(export_result(self.map(track_energy=self.mark, **values), out)[1])
            saved[name] = fields(png, json.loads(png.with_suffix(".json").read_text(encoding="utf-8")))
        self.assertEqual([saved[n].get("map_baseline") for n in ("p2p", "place", "auto")], ["linear", None, None])
        self.assertEqual({name: (f["map_method"], f.get("peak_energy_ev"), f["energy_range_ev"]) for name, f in saved.items()},
                         {"p2p": ("tracked_peak", self.mark, [1.82, 1.87]), "place": ("tracked_peak", self.mark, [1.82, 1.87]),
                          "auto": ("auto", None, [1.82, 1.87])})
        self.assertEqual(fields(Path(first[1]), json.loads(Path(first[2]).read_text(encoding="utf-8")))["map_method"], "fixed_range")
        self.assertFalse([p.name for p in out.iterdir() if "_00" in p.name])

    def test_directions_in_which_a_peak_can_jump(self):
        from core.megasweep.peak_maps import grouping
        values = dict(ratio=.5, convention="TG+rBG", peak_groups="doping")
        gates = grouping(self.data, values)
        np.testing.assert_allclose(gates.jump, TG + .5 * BG)
        self.assertIsNone(grouping(self.data, dict(values, peak_groups="adjacent")))
        for names, jump in ((("Doping", "Vbias"), BG), (("Vbias", "Doping"), TG)):
            np.testing.assert_allclose(grouping(dict(self.data, x_name=names[0], y_name=names[1]), values).jump, jump)
        self.assertIsNone(grouping(dict(self.data, x_name="a", y_name="b"), values))


if __name__ == "__main__":
    unittest.main()
