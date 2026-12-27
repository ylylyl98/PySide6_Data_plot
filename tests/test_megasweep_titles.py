"""Names in Megasweep figures as plain text, and titles that fit a small picture. Every name and value is made up."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from core.drr_reference_match import name_conditions
from core.megasweep import workflow
from core.megasweep.acquisition import plain_sample, sample_of, scan_conditions
from core.megasweep.figure_text import in_lines

SCAN = "$YZ900MEGASWEEP$~bg-6to6x9_tg-6to6x9~760nm_0.1sx20~p6~1.6K_PIXIS.csv"
REFERENCE = "YZ900_p6_760nm_0.1sx20_Nback_PIXIS.csv"


def write_scan(folder, x_name="BG_set"):
    gates = np.linspace(-6, 6, 9)
    bg, tg = (axis.ravel() for axis in np.meshgrid(gates, gates, indexing="ij"))
    energy = np.linspace(1.55, 1.75, 80)
    waves = [f"{w:.4f}" for w in 1239.841984 / energy]
    contrast = .2 * np.exp(-.5 * ((energy - 1.63 - .0015 * (bg + tg)[:, None]) / .006) ** 2)
    pd.DataFrame(np.c_[bg, tg, 20000 * (1 + contrast)], columns=[x_name, "TG_set", *waves]).to_csv(folder / SCAN, index=False)
    pd.DataFrame([np.full(80, 20000.)], columns=waves).to_csv(folder / REFERENCE, index=False)
    return folder / SCAN, folder / REFERENCE


def labelled(ax, fig):
    """The room that the name of a vertical axis leaves to the end of its axis and to the side of the picture."""
    box = ax.yaxis.label.get_window_extent(fig.canvas.get_renderer())
    return ax.bbox.height - box.height, min(box.x0, fig.bbox.width - box.x1)


def saved_texts(result, folder, parameters):
    """The title and the other texts of a saved picture, with the room around the title in inches."""
    found = {}

    def look(fig, ax, path, dpi, save=workflow._save_result_png):
        save(fig, ax, path, dpi)
        title, = fig.texts
        fig.set_dpi(dpi)
        box = title.get_window_extent(fig.canvas.get_renderer())
        width, height = fig.get_size_inches() * dpi
        found.update(title=title.get_text(), size=title.get_fontsize(), room=(box.x0, box.y0 - ax.bbox.y1, width - box.x1, height - box.y1),
                     labels=[(a.yaxis.label.get_text(), a.yaxis.label.get_fontsize(), *labelled(a, fig)) for a in fig.axes],
                     plain=not any(t.get_parse_math() for t in (title, *(x for a in fig.axes for x in (a.title, a.xaxis.label, a.yaxis.label)))))
    with patch.object(workflow, "_save_result_png", side_effect=look):
        found["paths"] = workflow.export_result(result, folder, parameters=parameters)
    return found


class TitleTests(unittest.TestCase):
    def test_the_sample_has_no_added_word(self):
        for name in ("$YZ900MEGASWEEP$", "YZ900MEGASWEEP", "yz900megasweep", "YZ900-Megasweep", "YZ900 MEGASWEEP", "YZ900"):
            self.assertEqual(plain_sample(name).upper(), "YZ900")
        self.assertEqual(plain_sample("DEMOMEGASWEEP"), "DEMO")
        self.assertEqual(plain_sample("MEGASWEEP"), "MEGASWEEP")
        self.assertEqual((scan_conditions(SCAN)["sample"], scan_conditions(SCAN)["point"]), ("YZ900", "p6"))
        self.assertEqual(sample_of(SCAN), sample_of(REFERENCE))
        self.assertEqual(name_conditions(SCAN)[0].sample, name_conditions(REFERENCE)[0].sample)
        self.assertIsNone(name_conditions("YZ900MEGASWEEPS_p6.csv")[0].sample)

    def test_the_light_and_the_time_are_no_point(self):
        for name, point, temperature in (("$YZ900$~bg-6to6x9_tg-6to6x9~$PL633nm2uw1s$~$6Kp2$_PIXIS.csv", "p2", "6 K"), ("YZ900~1.6Kpa~pl532nm5uW.csv", "pa", "1.6 K"),
                                         ("YZ900_1p6Kp12_PIXIS.csv", "p12", "1.6 K"), ("YZ900~pl633nm2uW1s.csv", "", ""), ("YZ900~power2uW~pl0.5sx20~6K.csv", "", "6 K"),
                                         ("YZ900_pump633nm_p4_4K.csv", "p4", "4 K"), ("YZ900_4KPL_p3.csv", "p3", "4 K"), ("YZ900~p6~p1p5uW.csv", "p6", "")):
            with self.subTest(name=name):
                found = scan_conditions(name)
                self.assertEqual((found["point"], found["temperature"]), (point, temperature))

    def test_lines_break_between_conditions(self):
        self.assertEqual(in_lines("YZ900 · p6 · RC at 1.6 eV · PIXIS · N background", 2), "YZ900 · p6 · RC at 1.6 eV\nPIXIS · N background")
        self.assertEqual(len(in_lines("one two three four", 2).splitlines()), 2)
        self.assertEqual(in_lines("A · B", 3), "A\nB")

    def test_small_pictures_hold_the_whole_title(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            scan, reference = write_scan(folder)
            data = workflow.load_dataset(scan, "Reflection")
            common = dict(energy_min=1.6, energy_max=1.68, background_role="n", auto_background_scale=False, cut_type="x", cut_value=0., ratio=.93)
            for name, lines, more in (("map", 2, dict(view="rc_p2p", transformed=True)), ("cut", 1, dict(view="slice")),
                                      ("long", 2, dict(view="slice", derivative="second_derivative", cut_type="doping", ratio=1.0, convention="rTG+BG")),
                                      ("large", 2, dict(view="rc_p2p", transformed=True, export_dpi=300))):
                with self.subTest(name=name):
                    parameters = dict(common, **more)
                    result = workflow.analyze(data, parameters, [reference])
                    self.assertTrue(result["title"].startswith("YZ900 · p6 · "), result["title"])
                    found = saved_texts(result, folder / name, parameters)
                    self.assertEqual(found["title"].replace("\n", " · "), result["title"])
                    self.assertEqual(len(found["title"].splitlines()), lines, found)
                    self.assertGreaterEqual(min(found["room"]), 0, found)
                    self.assertGreaterEqual(found["size"], 7)
                    self.assertTrue(found["plain"])
                    self.assertTrue(Path(found["paths"][1]).name.startswith("$YZ900MEGASWEEP$~"), "The file name changed")
            # However long a name is, nothing is cut off.
            result["title"] = "YZ900" + "-long" * 60
            self.assertGreaterEqual(min(saved_texts(result, folder / "longest", parameters)["room"]), 0)

    def test_long_names_of_a_color_scale_break(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            scan, reference = write_scan(folder)
            data = workflow.load_dataset(scan, "Reflection")
            parameters = dict(view="rc_p2p", energy_min=1.6, energy_max=1.68, background_role="n", auto_background_scale=False)
            result = workflow.analyze(data, parameters, [reference])
            for name, lines, factor in (("RC peak-to-peak", 1, 1), ("Tracked RC peak-to-peak (linear baseline)", 1, 1),
                                        ("Tracked RC peak-to-peak (linear baseline)", 1, -1.2345e-3),
                                        ("Tracked RC peak-to-peak with a longer name (linear baseline)", 2, 1), ("Long name of a quantity " * 6, 2, 1)):
                with self.subTest(name=name, factor=factor):
                    found = saved_texts(dict(result, signal_label=name.strip(), z=result["z"] * factor), folder / "out", parameters)["labels"][1]
                    self.assertEqual((found[0].replace("\n", " "), len(found[0].splitlines())), (name.strip(), lines))
                    self.assertGreaterEqual(min(found[2:]), 0, found)
                    if len(name) < 60: self.assertGreaterEqual(found[1], 7)

    def test_a_dollar_in_a_column_is_no_formula(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            scan, reference = write_scan(folder, x_name="$Bias$_set")
            data = workflow.load_dataset(scan, "Reflection")
            parameters = dict(view="rc_p2p", energy_min=1.6, energy_max=1.68, auto_background_scale=False)
            result = workflow.analyze(data, parameters, [reference])
            self.assertIn("$Bias$", result["x_label"] + result["y_label"])
            self.assertTrue(saved_texts(result, folder / "out", parameters)["plain"])


if __name__ == "__main__":
    unittest.main()
