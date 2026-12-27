"""Peaks of a made-up PL scan: two that take turns with the gates, a weak one at a few points, and a cosmic ray."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import matplotlib
import numpy as np

from core.megasweep import baseline as pl_background, pl_peaks

ROOT = Path(__file__).resolve().parents[1]
GATES = np.round(np.linspace(-6, 6, 17), 3)
ENERGY = np.linspace(1.55, 1.80, 420)
BG, TG = (axis.ravel() for axis in np.meshgrid(GATES, GATES, indexing="ij"))
FIRST, SECOND, SHARE = 1.62 + .0004 * TG, 1.66 + .0003 * BG, 1 / (1 + np.exp(1.5 * BG))
RAY = 40, 300  # Spectrum and channel. No peak is there.


def counts(energy=ENERGY):
    line = lambda center, width: np.exp(-.5 * ((energy - np.asarray(center)[:, None]) / width) ** 2)
    clean = (600 + 3000 * SHARE[:, None] * line(FIRST, .004) + 3000 * (1 - SHARE)[:, None] * line(SECOND, .003)
             + 250 * (BG > 5)[:, None] * line(np.full(BG.size, 1.71), .003))
    found = np.random.default_rng(2).normal(clean, 4 + .2 * np.sqrt(clean))
    if energy is ENERGY: found[RAY] += 30000
    return found


def write_scan(root, light=""):
    folder = root / "megasweep"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"YZ900~bg-6to6x17_tg-6to6x17{light}~760nm_0.1sx20~pa_PIXIS.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow(["Vbg_axis_a_set", "Vtg_axis_b_set", *(f"{w:.5f}" for w in 1239.841984 / ENERGY)])
        measured = counts()
        dark = TG < -5  # Points without PL, as a real scan has. The background is taken from them.
        measured[dark] = np.random.default_rng(4).normal(600, 9, (dark.sum(), ENERGY.size))
        rows.writerows([bg, tg, *np.round(row, 2)] for bg, tg, row in zip(BG, TG, measured))
    return path


class PlPeakTests(unittest.TestCase):
    def test_marks_show_the_peaks_of_the_whole_scan(self):
        spectra = counts()
        highest, window = pl_peaks.highest_spectrum(ENERGY, spectra, 31, 3)
        for frame in (0, RAY[0], BG.size - 1):
            found = pl_peaks.marks(ENERGY, spectra, frame, highest, window, 3)
            self.assertEqual([round(m["energy"], 2) for m in found], [1.62, 1.66, 1.71], "A cosmic ray or a noise peak has a mark")
            there = [SHARE[frame] > .01, SHARE[frame] < .99, BG[frame] > 5]
            self.assertEqual([m["here"] for m in found], there)
            for mark, here, energy in zip(found, there, (FIRST[frame], SECOND[frame], 1.71)):
                if here: self.assertLess(abs(mark["energy"] - energy), .001)
        self.assertEqual(pl_peaks.marks(ENERGY, 600 + np.random.default_rng(1).normal(0, 5, spectra.shape), 0, None, 31, 3), [])

    def test_a_peak_that_moves_far_has_one_mark(self):
        center = np.linspace(1.62, 1.68, BG.size)
        clean = 600 + 3000 * np.exp(-.5 * ((ENERGY - center[:, None]) / .004) ** 2) * np.linspace(.4, 1, BG.size)[:, None]
        spectra = np.random.default_rng(3).normal(clean, 5)
        highest, window = pl_peaks.highest_spectrum(ENERGY, spectra, 31, 3)
        for frame in (0, 150, BG.size - 1):
            mark, = pl_peaks.marks(ENERGY, spectra, frame, highest, window, 3)
            self.assertTrue(mark["here"])
            self.assertLess(abs(mark["energy"] - center[frame]), .001)

    def test_a_dip_is_no_peak(self):
        spectra = 1200 - counts()[:, ::1].clip(0, 1100)
        highest, window = pl_peaks.highest_spectrum(ENERGY, spectra, 31, 3)
        found = pl_peaks.marks(ENERGY, spectra, 0, highest, window, 3)
        self.assertFalse([m for m in found if min(abs(m["energy"] - FIRST[0]), abs(m["energy"] - SECOND[0])) < .002])

    def test_each_range_finds_only_its_peak(self):
        spectra = counts()
        for low, high, center, there in ((1.60, 1.64, FIRST, SHARE), (1.645, 1.68, SECOND, 1 - SHARE), (1.70, 1.72, 1.71 + 0 * BG, (BG > 5) * .1)):
            with self.subTest(low=low):
                found, window = pl_peaks.peak_energy_map(ENERGY, spectra, low, high, 31, 3)
                self.assertTrue(np.isnan(found[there < .002]).all(), "A value without a peak")
                self.assertTrue(np.isfinite(found[there > .05]).all())
                self.assertLess(np.abs(found - center)[there > .05].max(), .0008)
                self.assertLess(np.abs(found - center)[there > .5].max(initial=0), .0003)  # Finer than a channel, .0006.
        self.assertTrue(np.isnan(pl_peaks.peak_energy_map(ENERGY, spectra, 1.626, 1.64, 31, 3)[0]).all(), "The flank of a peak outside")
        self.assertTrue(np.isnan(pl_peaks.peak_energy_map(ENERGY, spectra, ENERGY[RAY[1] - 9], ENERGY[RAY[1] + 9], 31, 3)[0][RAY[0]]))

    def test_results_that_are_kept_are_the_same(self):
        spectra, others, kept = counts(), counts(), {}
        rows = len(spectra)
        for frame, channel in ((0, 50), (1, 51), (rows // 2, 200), (rows - 1, 70)):
            spectra[frame, channel] += 40000
        spectra[3, 90] = np.nan
        with patch.object(pl_peaks, "_BLOCK", 7):
            for low, high in ((1.56, 1.6), (1.57, 1.62)):
                for made, again in zip(pl_peaks.peak_energy_map(ENERGY, spectra, low, high, 31, 3, kept=kept),
                                       pl_peaks.peak_energy_map(ENERGY, spectra, low, high, 31, 3)):
                    np.testing.assert_array_equal(made, again)
            for first, last in ((0, 1), (0, rows), (5, 9), (rows - 1, rows)):
                np.testing.assert_array_equal(pl_peaks.without_spikes(spectra, first, last, kept), pl_peaks.without_spikes(spectra, first, last))
            np.testing.assert_array_equal(pl_peaks.highest_spectrum(ENERGY, spectra, 31, 3, None, kept)[0], pl_peaks.highest_spectrum(ENERGY, spectra, 31, 3)[0])
            self.assertEqual(len(kept["rays"][1]), 3, "Two side by side in neighbouring frames are no rays")
            with patch.object(pl_peaks, "_search_spikes", side_effect=AssertionError("Searched again")):
                pl_peaks.peak_energy_map(ENERGY, spectra, 1.58, 1.61, 31, 3, kept=kept)
        scan = dict(mode="PL", Intensity=spectra)
        first = pl_background.pl_counts(scan, {}).kept
        self.assertIs(pl_background.pl_counts(scan, {}).kept, first)
        self.assertIsNot(pl_background.pl_counts(dict(scan, Intensity=others), {}).kept, first, "Other spectra of the same scan")

    def test_the_filter_is_no_wider_than_the_peaks(self):
        coarse = np.linspace(1.55, 1.80, 90)
        self.assertLess(pl_peaks.filter_window(coarse, counts(coarse), 31, 3), 9)
        self.assertEqual(pl_peaks.filter_window(ENERGY, counts(), 9, 3), 9)

    def test_saved_maps_state_the_range_and_old_ones_stay(self):
        from core.megasweep.megasweep_analysis import compute_peak_energy
        from core.megasweep.workflow import analyze, export_result, load_dataset
        from core.report.gate_maps import fields
        with TemporaryDirectory() as folder:
            data = load_dataset(write_scan(Path(folder) / "YZ900"), "PL")
            for low, high in ((1.60, 1.64), (1.645, 1.68)):
                both = analyze(data, dict(view="pl_both", energy_min=low, energy_max=high))
                for part in (both, both["second"]):
                    export_result(part, Path(folder) / "out")
            saved = {p.name.split("PIXIS_")[1]: p for p in (Path(folder) / "out").glob("*.png")}
            self.assertEqual(set(saved), {f"{kind}_{window}eV.png" for kind in ("pl_intensity", "peak_energy") for window in ("1.6-1.64", "1.645-1.68")})
            stated = {name: fields(png, json.loads(png.with_suffix(".json").read_text(encoding="utf-8"))) for name, png in saved.items()}
            self.assertEqual({(f["map_quantity"], f.get("map_method"), *f["energy_range_ev"]) for f in stated.values()},
                             {(q, m, *r) for q, m in (("intensity", None), ("peak", "local_maximum")) for r in ((1.6, 1.64), (1.645, 1.68))})
            title = json.loads(saved["pl_intensity_1.6-1.64eV.png"].with_suffix(".json").read_text(encoding="utf-8"))["title"]
            self.assertIn("Total PL, 1.6–1.64 eV", title)
            old = analyze(data, dict(view="peak"))
            np.testing.assert_array_equal(old["data"]["z_flat"], compute_peak_energy(data["Intensity"], data["energy"])[old["data"]["idx_flat"]])
            files = export_result(old, Path(folder) / "out")
            self.assertTrue(files[1].endswith("PIXIS_peak.png"))
            recipe = json.loads(Path(files[2]).read_text(encoding="utf-8"))
            self.assertNotIn("peak_method", recipe["parameters"])
            self.assertFalse({"energy_range_ev", "map_method"} & set(fields(Path(files[1]), recipe)))

    def test_a_scan_without_a_laser_and_with_a_background(self):
        from core.megasweep.acquisition import reflection_hint
        with TemporaryDirectory() as folder:
            root = Path(folder) / "YZ900"
            scan, green = write_scan(root), write_scan(root, "~532nm5uW")
            self.assertEqual(reflection_hint(scan), "")
            references = root / "Initial Data" / "REF"
            references.mkdir(parents=True)
            reference = references / "YZ900_pa_760nm_0.1sx20_Nback_PIXIS.csv"
            reference.write_text("\n".join(",".join(f"{v:.5f}" for v in row) for row in (1239.841984 / ENERGY, np.full(ENERGY.size, 900.))) + "\n", encoding="utf-8")
            self.assertIn(reference.name, reflection_hint(scan))
            self.assertEqual(reflection_hint(green), "")

    def test_page(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder,
                               XDG_CONFIG_HOME=folder, XDG_CACHE_HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_megasweep_pl", folder], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    import time
    from matplotlib.backend_bases import MouseButton, MouseEvent
    from PySide6.QtCore import QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table, other = write_scan(root), write_scan(root, "~532nm5uW")
    bridge = QuickApplicationBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat))
    register_plot_surface()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"appBridge": bridge})
    engine.load(QUrl.fromLocalFile(str(ROOT / "ui_qt/quick/qml/Application.qml")))
    window = engine.rootObjects()[0]
    window.setWidth(1300)
    window.setHeight(850)

    def settle():
        until = time.monotonic() + 40
        while page.snapshot["busy"] or page._timer.isActive() or page._pending:
            assert time.monotonic() < until, page.snapshot["status"]
            app.processEvents()
            time.sleep(.004)
        for _ in range(20):
            app.processEvents()
        assert not page.snapshot["error"], page.snapshot["error"]

    def find(name):
        def walk(item):
            if item.objectName() == name:
                return item
            return next(filter(None, map(walk, item.childItems())), None)
        return walk(window.contentItem()) or window.findChild(QObject, name)

    values = lambda *names: [page.snapshot["values"][name] for name in names]
    bridge.selectWorkflow("megasweep")
    page = bridge.workflowBridge
    page.setParameter("mode", "PL")
    bridge.setSourcePath(str(root))
    page.selectFiles([str(table)])
    settle()
    assert values("view", "last_map_view", "peak_method") == ["slice", "intensity", "spectrum"]
    before = values("energy_min", "energy_max")

    # The marks tell the energies. A click on one changes nothing.
    button = find("megasweep_reflection_preview")
    assert button.isVisible() and button.property("text") == "Spectra"
    page.invoke("reflection-preview")
    settle()
    assert [round(m["energy"], 2) for m in page._marks] == [1.62, 1.66, 1.71], page._marks
    ax = page._canvas.figure.axes[0]
    x, y = ax.transData.transform((page._marks[0]["energy"], 0))[0], ax.bbox.y0 + .5 * ax.bbox.height
    for kind in ("button_press_event", "button_release_event"):
        page._canvas.callbacks.process(kind, MouseEvent(kind, page._canvas, x, y, MouseButton.LEFT))
    settle()
    assert values("energy_min", "energy_max") == before and page.snapshot["reflectionPreviewVisible"]
    page.setReferencePoint(6., 6., 1)
    assert len(page._marks) == 3
    styles = [line.get_linestyle() for line in page._mark_artists[::2]]
    assert styles == ["-" if mark["here"] else "--" for mark in page._marks] and set(styles) == {"-", "--"}, styles
    page.setPeakMarks(False)
    assert not page._marks
    page.setPeakMarks(True)

    # A typed range shows both quantities, and stays on the page of the spectra until the map is chosen.
    page.setParameter("energy_max", 1.64)
    page.setParameter("energy_min", 1.60)
    settle()
    assert values("view", "last_map_view", "peak_method") == ["slice", "pl_both", "range"] and page.snapshot["reflectionPreviewVisible"]
    page.invoke("return-to-map")
    settle()
    place = page._result["second"]["data"]["z_flat"]
    assert "Total PL, 1.6–1.64 eV" in page._result["title"] and "Peak energy, 1.6–1.64 eV" in page._result["second"]["title"]
    assert np.isnan(place).any() and np.nanmin(place) > 1.60 and np.nanmax(place) < 1.64
    assert find("app_parameter_p2p_mode_peak") is None
    assert page.snapshot["coordinateButtons"] and find("megasweep_return_to_map").isVisible()
    page.invoke("export")
    settle()
    names = {Path(name).name for name in page.snapshot["resultPaths"]}
    assert {"pl_intensity_1.6-1.64eV.png", "peak_energy_1.6-1.64eV.png"} <= names, names
    page.setParameter("ratio", .93)
    settle()
    page.invoke("show-spectral-cut")
    settle()
    assert page._result["kind"] == "slice" and len(page._result["_curves"]) == 2
    page.invoke("return-to-map")
    settle()
    assert values("view") == ["pl_both"]

    # The next scan of the same sample and detector starts with this range, which can be changed as before.
    page.selectFiles([str(other)])
    settle()
    assert values("energy_min", "energy_max", "view", "last_map_view", "peak_method") == [1.60, 1.64, "slice", "pl_both", "range"]
    page.setParameter("energy_max", 1.65)
    settle()
    page.selectFiles([str(table)])
    settle()
    assert values("energy_min", "energy_max") == [1.60, 1.64], "The range of an opened scan changed"
    # An old session, without the way the peak is found, gives what it gave.
    page.setParameter("view", "peak")
    page._state["values"]["peak_method"] = "spectrum"
    page.invoke("update")
    settle()
    assert page._result["export_label"] == "peak" and np.isfinite(page._result["data"]["z_flat"]).all()
    engine.deleteLater()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
