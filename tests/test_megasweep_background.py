"""The dark spectrum that is subtracted from PL scans. All counts are simulated."""
import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from core.megasweep import baseline, workflow
from core.megasweep.baseline import DARK, dark_spectrum


def simulate(spectra, channels, noise, level, pattern):
    """(counts without common emission, true background). The numbers of the agreed rule belong to this sequence."""
    rng = np.random.default_rng(272237)
    truth = level + rng.normal(0, pattern, channels)
    counts = truth + rng.normal(0, noise, (spectra, channels))
    height = rng.uniform(0, 50 * noise, spectra)
    height[:spectra // 5] = 0
    u = np.linspace(0, 1, channels)
    return np.rint(counts + height[:, None] * np.exp(-.5 * ((u - .52) / .035) ** 2)), truth, u


def dataset(counts, energy=None, **more):
    energy = np.linspace(1.4, 1.8, counts.shape[1]) if energy is None else energy
    side = int(round(len(counts) ** .5))
    x, y = np.divmod(np.arange(len(counts)), side)
    return dict(mode="PL", source_path="/demo/YZ900~demo.csv", Intensity=counts, energy=energy, wavelength=1240 / energy, x_name="Vbg_set", y_name="Vtg_set",
                x_data=x.astype(float), y_data=y.astype(float), axis_space="gate", top_gate_axis="y", **more)


class RuleTests(unittest.TestCase):
    def check(self, size, expected):
        counts, truth, u = simulate(*size)
        noise = size[2]
        for width, numbers in zip((None, .012, .12), expected):
            common = 0 if width is None else np.rint(10 * noise * np.exp(-.5 * ((u - .5) / width) ** 2))
            error = dark_spectrum(dataset(counts + common)).background - truth
            found = error.mean(), np.sqrt((error ** 2).mean()), error[abs(u - .5) < .01].mean()
            np.testing.assert_allclose(found, numbers, atol=.0051, err_msg=f"{size} {width}")

    def test_strong_fixed_pattern(self):
        self.check((10201, 512, 10.5, 1945, 40), ((-9.48, 11.59, -9.77), (-9.44, 13.99, 38.3), (-3.57, 7.61, -1.77)))

    def test_weak_fixed_pattern(self):
        self.check((5041, 1024, 4, 630, 1), ((-.39, .61, -.22), (-.35, 1.68, 8.72), (-.18, .54, .13)))

    def test_which_spectra_count(self):
        rng = np.random.default_rng(1)
        counts = 600 + rng.normal(0, 3, (900, 64)) + np.arange(900)[:, None]
        counts[:45, 7] += 40.
        counts[100, 5] = 1e6            # A cosmic ray neither ranks a spectrum nor enters the median.
        dark = dark_spectrum(dataset(counts))
        self.assertEqual((dark.used, dark.complete, dark.low_confidence), (45, 900, False))
        np.testing.assert_array_equal(dark.median, np.median(counts[:45], axis=0))
        self.assertEqual((dark_spectrum(dataset(counts[:100])).used, dark_spectrum(dataset(counts[:100])).note()), (20, ""))
        few = dark_spectrum(dataset(counts[:16]))
        self.assertEqual((few.used, few.about()["confidence"]), (16, "low"))
        gaps = counts.copy()
        gaps[:10, 3] = np.nan
        self.assertEqual(dark_spectrum(dataset(gaps)).complete, 890)
        np.testing.assert_array_equal(dark_spectrum(dataset(gaps)).median, np.median(np.sort(gaps[10:55], axis=0), axis=0))

    def test_no_background_says_why(self):
        counts = np.full((25, 40), 600.)
        for data, text in ((dataset(counts[:, :31]), "Only 31 channels"), (dataset(np.where(np.eye(25, 40), np.nan, counts)), "No spectrum is complete"),
                           (dataset(counts, mixed_conditions="exposure times"), "mixes exposure times")):
            result = workflow.analyze(data, dict(view="intensity", energy_min=1.5, energy_max=1.6, pl_background=DARK))
            self.assertIn(text, result["diagnostics"]["background"]["reason"])
            self.assertEqual(result["signal_label"], "Total PL (counts, background not subtracted)")
            self.assertEqual(np.nanmin(result["z"]) % 600, 0)


class ResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.counts = simulate(400, 200, 4, 630, 10)[0]

    def data(self):
        return dataset(self.counts)

    def test_every_result_shows_the_same_counts(self):
        data = self.data()
        p = dict(pl_background=DARK, energy_min=1.55, energy_max=1.65)
        dark = dark_spectrum(data)
        shown = self.counts - dark.background
        inside = (data["energy"] > 1.55) & (data["energy"] < 1.65)
        flat = workflow.analyze(data, dict(p, view="intensity"))
        np.testing.assert_allclose(flat["data"]["z_flat"], shown[:, inside].sum(axis=1))
        self.assertLess(np.nanmin(workflow.analyze(data, dict(p, view="intensity", energy_min=data["energy"].min() - 1, energy_max=np.sort(data["energy"])[12]))["z"]), 0)    # Kept.
        cut = workflow.analyze(data, dict(p, view="slice", cut_type="x", cut_value=3.))
        np.testing.assert_array_equal(cut["data"]["spectra"], shown[cut["data"]["frames"]])
        point = workflow.pl_preview(data, dict(p, view="intensity"), 7)
        np.testing.assert_array_equal(point["counts"][7], shown[7])
        subtracted = dict(self.data(), Intensity=shown)
        for view in (dict(view="peak"), dict(view="peak", peak_method="range")):
            np.testing.assert_array_equal(workflow.analyze(data, dict(p, **view))["z"], workflow.analyze(subtracted, dict(p, pl_background="", **view))["z"])
        full = workflow.full_spectrum_map(data, p)
        np.testing.assert_allclose(full["data"]["z_flat"], shown.sum(axis=1))   # Every channel, also the first and the last.
        self.assertIs(dark_spectrum(data), dark)

    def test_a_missing_channel_is_not_zero(self):
        data = self.data()
        data["Intensity"] = self.counts.copy()
        data["Intensity"][5, 100] = np.nan
        result = workflow.analyze(data, dict(pl_background=DARK, view="intensity", energy_min=1.5, energy_max=1.7))
        self.assertTrue(np.isnan(result["z"]).sum() == 1 == result["diagnostics"]["incomplete_points"])

    def test_earlier_results_and_a_typed_baseline_keep_their_numbers(self):
        data, p = self.data(), dict(view="intensity", energy_min=1.55, energy_max=1.65)
        inside = (data["energy"] > 1.55) & (data["energy"] < 1.65)
        old = workflow.analyze(data, p)
        level = np.median(np.percentile(self.counts[:, ~inside], 10, axis=1))
        np.testing.assert_allclose(old["data"]["z_flat"], self.counts[:, inside].sum(axis=1) - level * inside.sum())
        for key in (dict(), dict(pl_background=DARK)):
            typed = workflow.analyze(data, dict(p, auto_baseline=False, baseline=600., **key))
            np.testing.assert_allclose(typed["data"]["z_flat"], self.counts[:, inside].sum(axis=1) - 600 * inside.sum())
            self.assertNotIn("pl_background", typed["parameters"])
        cut = workflow.analyze(data, dict(view="slice", cut_type="x", cut_value=3.))
        self.assertTrue(np.array_equal(cut["data"]["spectra"], self.counts[cut["data"]["frames"]]) and "raw_spectra" not in cut["data"])

    def test_tables_keep_their_columns_and_add_the_subtracted_counts(self):
        from core.report.gate_maps import fields
        from core.spectral_header import parse_spectral_column_name
        data = self.data()
        rows = {}
        for method in ("", DARK):
            result = workflow.analyze(data, dict(pl_background=method, view="slice", cut_type="x", cut_value=3.))
            rows[method] = list(csv.reader(io.StringIO(workflow.slice_table(result["data"], result["description"]))))
        old, new = rows[""], rows[DARK]
        width = len(old[0])
        self.assertEqual([row[:width] for row in new], old)
        self.assertEqual({len(row) for row in new}, {width + 200})
        self.assertFalse([name for name in new[0][width:] if parse_spectral_column_name(name) is not None or not name.startswith("background_subtracted_")])
        np.testing.assert_allclose(np.array(new[1][width:], float), result["data"]["spectra"][0], rtol=1e-6)
        with TemporaryDirectory() as folder:
            for view in (dict(view="intensity", energy_min=1.55, energy_max=1.65), dict(view="slice", cut_type="x", cut_value=3.)):
                result = workflow.analyze(data, dict(pl_background=DARK, **view))
                paths = [Path(p) for p in workflow.export_result(result, folder)]
                record = json.loads(paths[2].read_text(encoding="utf-8"))
                stated = record["diagnostics"]["background"]
                self.assertEqual((stated["method"], stated["version"], stated["spectra_used"]), (DARK, 1, 20))
                self.assertEqual({k: v for k, v in fields(paths[1], record).items() if k.startswith("background_")},
                                 dict(background_method=DARK, background_version=1, background_spectra=20, background_floor=stated["floor_counts"], background_confidence="normal"))
                if view["view"] == "intensity":
                    table = list(csv.DictReader(paths[0].open(encoding="utf-8")))
                    self.assertEqual(list(table[0]), ["Vbg_set", "Vtg_set", "PL intensity", "raw_counts", "background_counts"])
                    for row in table[:9]:
                        self.assertAlmostEqual(float(row["raw_counts"]) - float(row["background_counts"]), float(row["PL intensity"]), places=6)
            background, = Path(folder).glob("pl_background_*.csv")     # One for both.
            saved = np.genfromtxt(background, delimiter=",", names=True)
            np.testing.assert_array_equal(saved["background_counts"], dark_spectrum(data).background)

    def test_reflection_knows_nothing_of_it(self):
        from ui_qt.quick.megasweep_bridge import effective_values
        from ui_qt.quick.megasweep_state import new_state
        self.assertNotIn("pl_background", effective_values(new_state("Reflection")["values"], {}))
        self.assertEqual(effective_values(new_state("PL")["values"], {})["pl_background"], DARK)

    def test_logarithmic_colors_show_what_is_not_positive_in_grey(self):
        from matplotlib.colors import to_rgba
        from core.megasweep.megasweep_analysis import LOG_NOT_POSITIVE, plot_line_cut_spectrogram, plot_map
        z = np.array([[-5., 0.], [1e-9, 100.]])
        cut = dict(energy=np.array([1.5, 1.6]), axis_values=np.array([0., 1.]), spectra=z, axis_label="BG (V)")
        for ax in (plot_line_cut_spectrogram(cut, cmap="turbo", log=True)[1], plot_map(*np.meshgrid([0., 1.], [0., 1.], indexing="ij"), z, cmap="turbo", log=True)[1]):
            mesh = ax.collections[0]
            mesh.update_scalarmappable()
            colors = mesh.get_facecolor().reshape(-1, 4)
            grey = np.isclose(colors, to_rgba(LOG_NOT_POSITIVE), atol=.01).all(axis=1)
            self.assertEqual(grey.tolist(), [True, True, False, False])


if __name__ == "__main__":
    unittest.main()
