"""The forms in which scans are written: empty columns, other axes, unfinished scans, pixel numbers. All values are made up."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

from core.megasweep import workflow

GATES = np.round(np.linspace(-6, 6, 25), 3)


def points(first=GATES, second=GATES):
    return [axis.ravel() for axis in np.meshgrid(first, second, indexing="ij")]


def write(folder, name, columns, *, waves=None, headers=None, energy=(1.60, 1.80), channels=200, kind="Reflection", keep=None, seed=4):
    """A scan and its reference. ``columns`` are what stands before the spectra, None for an empty column."""
    axes = [np.asarray(v) for v in columns.values() if v is not None][:2]
    if keep is not None: axes = [v[keep] for v in axes]
    energy = np.linspace(*energy, channels)
    waves = 1239.841984 / energy if waves is None else waves
    a, b = (v / np.abs(v).max() for v in axes)
    line = lambda center, width: np.exp(-.5 * ((energy - np.asarray(center)[:, None]) / width) ** 2)
    signal = .3 * (1.2 + .3 * a[:, None]) * line(1.66 + .002 * a, .004) + .1 * (1.2 + .5 * b[:, None]) * line(1.73 + .004 * b, .003)
    base = 20000 * (1 + .1 * np.sin(energy * 20))
    counts = base * (1 + signal) if kind == "Reflection" else 600 + 8000 * signal
    counts = counts + np.random.default_rng(seed).normal(0, 20 if kind == "Reflection" else 8, counts.shape)
    headers = headers or [f"{w:.4f}" for w in waves]
    table = {key: np.full(a.size, np.nan) if v is None else np.asarray(v)[slice(None) if keep is None else keep] for key, v in columns.items()}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    pd.concat([pd.DataFrame(table), pd.DataFrame(np.round(counts, 1), columns=headers)], axis=1).to_csv(path, index=False)
    if kind != "Reflection": return path, None
    reference = folder / "YZ900_pa_760nm_0.1sx20_Nback_PIXIS.csv"
    pd.DataFrame([np.round(base, 1)], columns=headers).to_csv(reference, index=False)
    return path, reference


def write_all(root):
    """One made-up scan of each form: {name: (scan, reference or None, mode)}."""
    bg, tg = points()
    found = {}
    for detector, prefix in (("PIXIS", ""), ("Andor_InGaAs", "nm_")):
        found[f"empty-{detector}"] = (*write(root / f"empty-{detector}", f"YZ900~bg-6to6x25_tg-6to6x25~760nm_0.1sx20~pa_{detector}.csv",
            dict(Doping_set=None, Efield_set=None, Vbias_set=None, Vbg_set=bg, Vtg_set=tg),
            headers=[f"{prefix}{w:.4f}" for w in 1239.841984 / np.linspace(1.6, 1.8, 200)]), "Reflection")
    doping, field = points()
    found["no-reference"] = (write(root / "no-reference", "YZ900~d-6to6x25_e-6to6x25~760nm_0.1sx20~pa_PIXIS.csv",
                                   {"Doping_axis_a_set": doping, "E-field_axis_b_set": field})[0], None, "Reflection")
    for name, order in (("doping-vbias", ("Doping_axis_a_set", "Vbias_axis_b_set")), ("vbias-doping", ("Vbias_axis_a_set", "Doping_axis_b_set"))):
        found[name] = (*write(root / name, f"YZ900~{name}~760nm_0.1sx20~pa_PIXIS.csv", dict(zip(order, (doping, field))), channels=1024), "Reflection")
    found["stopped"] = (*write(root / "stopped", "YZ900~stopped~760nm_0.1sx20~pa_PIXIS.csv", dict(Vbg_axis_a_set=bg, Vtg_axis_b_set=tg), keep=slice(143)), "Reflection")
    found["skipped-points"] = (*write(root / "skipped", "YZ900~skipped~760nm_0.1sx20~pa_PIXIS.csv", dict(Vbg_axis_a_set=bg, Vtg_axis_b_set=tg),
                                      keep=(np.abs(bg + tg) <= 7) & (np.arange(bg.size) % 17 != 3)), "Reflection")
    waves = 1239.841984 / np.linspace(1.6, 1.8, 200)  # Falling
    found["pl"] = (*write(root / "pl", "$YZ900 MEGASWEEP$~bg-6to6x25 tg-6to6x25~532nm5uW~760nm_0.1sx20~pa_PIXIS.csv",
                          dict(Vbg_axis_a_set=bg, Vtg_axis_b_set=tg), waves=waves, kind="PL"), "PL")
    found["pixels"] = (*write(root / "pixels", "YZ900~pixels~532nm5uW~pa_PIXIS.csv", dict(Vbg_axis_a_set=bg, Vtg_axis_b_set=tg),
                              channels=512, headers=[f"{i:.1f}" for i in range(511, -1, -1)], kind="PL"), "PL")
    return found


class FormatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.scans = write_all(Path(folder.name))

    def test_empty_columns_are_no_axes(self):
        for name in ("empty-PIXIS", "empty-Andor_InGaAs"):
            data = workflow.load_dataset(self.scans[name][0], "Reflection")
            self.assertEqual((data["x_name"], data["y_name"]), ("Vbg_set", "Vtg_set"))
            self.assertTrue(np.isfinite(data["x_data"]).all() and workflow.is_gate_scan(data))

    def test_each_form_gives_maps_and_slices(self):
        for name, (scan, reference, mode) in self.scans.items():
            if name in ("pixels", "no-reference"): continue
            with self.subTest(name=name):
                data = workflow.load_dataset(scan, mode)
                self.assertEqual(data["x_name"], {"doping-vbias": "Doping_axis_a_set", "vbias-doping": "Doping_axis_b_set"}.get(name, data["x_name"]))
                values = dict(energy_min=1.64, energy_max=1.68, background_role="n", auto_background_scale=False)
                views = ("pl_both",) if mode == "PL" else ("rc_both",)
                for more in [dict(view=v) for v in views] + [dict(view="rc_both", p2p_mode="peak", rc_feature="track")] * (mode != "PL"):
                    result = workflow.analyze(data, dict(values, **more), [reference] if reference else ())
                    self.assertGreater(np.isfinite(result["z"]).sum(), .5 * len(data["x_data"]), more)
                for cut in "xy":
                    choices = workflow.slice_choices(data, dict(values, view="slice", cut_type=cut))
                    result = workflow.analyze(data, dict(values, view="slice", cut_type=cut, cut_value=choices[len(choices) // 2]), [reference] if reference else ())
                    self.assertGreater(len(result["data"]["axis_values"]), 1)

    def test_pixel_numbers_are_no_wavelengths(self):
        with self.assertRaisesRegex(ValueError, "no wavelengths.*pixel numbers 0 to 511"):
            workflow.load_dataset(self.scans["pixels"][0], "PL")
        with self.assertRaisesRegex(ValueError, "No background"):
            workflow.analyze(workflow.load_dataset(self.scans["no-reference"][0], "Reflection"), dict(view="rc_p2p", energy_min=1.64, energy_max=1.68))


if __name__ == "__main__":
    unittest.main()
