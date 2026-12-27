"""The axes of a cut: the energies of this table, and the heights of all cuts of the scan. Every name and value is made up."""
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

BG, TG = np.linspace(-3., 3., 7), np.linspace(-2., 2., 5)
NAME = "YZ900~bg-3to3x7_tg-2to2x5~{light}~pa_{detector}.csv"
PIXIS, ANDOR = np.linspace(1.35, 1.65, 120), np.linspace(1.26, 1.40, 64)
DEAD = 9   # channels of the second detector at its low energies, which hold nothing


def write_scan(folder, detector, energy, *, dead=0, zeros=0, falling=False, bg=BG, reflection=False):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / NAME.format(detector=detector, light="760nm_0.1sx20" if reflection else "633nm_0.5uW_0.1sx20")
    order = np.argsort(energy)[::1 if falling else -1]   # Falling wavelengths are rising energies.
    with path.open("w", newline="", encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow(["Vbg_set", "Vtg_set", *(f"{1240 / e:.6f}" for e in energy[order])])
        for b in bg:
            for t in TG:
                line = np.exp(-((energy - energy.mean() - .002 * b) / .01) ** 2)
                values = 1000 * (1 + .2 * line) if reflection else 600 + (300 + 20 * t) * line
                shown = [f"{v:.2f}" for v in values]
                shown[:dead], shown[dead:dead + zeros] = [""] * dead, ["0"] * zeros
                rows.writerow([b, t, *(shown[place] for place in order)])
    return path


def edges(energy):
    half = (energy[1] - energy[0]) / 2
    return energy[0] - half, energy[-1] + half


class RangeTests(unittest.TestCase):
    def test_pages(self):
        def run(mode):
            with TemporaryDirectory() as folder:
                environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", MPLCONFIGDIR=folder, LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
                return subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_ranges", folder, mode],
                                      cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace", timeout=180)
        with ThreadPoolExecutor(2) as threads:
            for mode, result in zip(("PL", "Reflection"), threads.map(run, ("PL", "Reflection"))):
                with self.subTest(mode): self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_channels_without_values(self):
        from core.megasweep.workflow import load_dataset, measured_channels, slice_range
        with TemporaryDirectory() as folder:
            data = load_dataset(write_scan(Path(folder), "Andor_InGaAs", ANDOR, dead=DEAD, zeros=3, falling=True), "PL", retain_tables=False)
            self.assertEqual(int(measured_channels(data).sum()), len(ANDOR) - DEAD - 3)
            np.testing.assert_allclose(slice_range(data, dict(view="slice", cut_type="x"))["x"], edges(ANDOR[DEAD + 3:]), atol=1e-6)
            data = load_dataset(write_scan(Path(folder), "Andor_InGaAs", ANDOR), "PL", retain_tables=False)
            self.assertTrue(measured_channels(data).all())

    def test_earlier_sessions(self):
        from ui_qt.quick.megasweep_state import forget_automatic_heights, has_whole_heights, new_state
        for typed in (False, True):
            values = dict(new_state("PL")["values"], cut_type="y", y_auto=not typed, ymin=-1., ymax=1.)
            values["_display_states"] = {"slice/transformed": dict(y_auto=True), "intensity/original": dict(y_auto=True)}
            forget_automatic_heights(values)
            self.assertEqual((values["y_auto"], has_whole_heights(values)), (False, not typed))
            self.assertEqual(values["_display_states"]["slice/transformed"], dict(y_auto=False, y_typed=""))
            self.assertEqual(values["_display_states"]["intensity/original"], dict(y_auto=True))


def drawn_heights(calls):
    """Record the heights with which each picture and each frame is drawn."""
    from core.megasweep import slice_picture, spectral_movie
    picture, frame = slice_picture.SlicePictures.png, spectral_movie.MovieFrameRenderer.render
    def png(self, result, p, clim, xlim, ylim):
        calls["png"].append(tuple(ylim)); return picture(self, result, p, clim, xlim, ylim)
    def render(self, cut, view, options):
        found = frame(self, cut, view, options); calls["mp4"].append(tuple(map(float, self.axes.get_ylim()))); return found
    slice_picture.SlicePictures.png, spectral_movie.MovieFrameRenderer.render = png, render


def main(temp, mode):
    import time
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    app = QGuiApplication([])
    settings = QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat)
    reflection = mode == "Reflection"
    files = {name: write_scan(temp / "YZ900" / "megasweep", name, energy, reflection=reflection, **more)
             for name, energy, more in (("PIXIS", PIXIS, {}), ("Andor_InGaAs", ANDOR, dict(dead=DEAD, falling=True)))}
    wide = write_scan(temp / "wide", "PIXIS", PIXIS, bg=np.linspace(-6., 6., 7), reflection=reflection)
    references = {}
    for name, path in files.items():   # The first spectrum as the reference.
        table = list(csv.reader(path.open(encoding="utf-8", newline="")))
        references[name] = temp / f"YZ900_pa_760nm_0.1sx20_Nback_{name}.csv"
        with references[name].open("w", encoding="utf-8", newline="") as stream: csv.writer(stream).writerows([table[0][2:], [v or "1000" for v in table[1][2:]]])

    def page_of(name):
        page = MegasweepBridge(settings=settings, session_directory=temp / name)
        page.setParameter("mode", mode)
        page.setExperimentFolder(str(temp / "YZ900"))
        return page

    def settle(page, check=True):
        until = time.monotonic() + 60
        while time.monotonic() < until:
            app.processEvents()
            if not page.snapshot["busy"] and not page._timer.isActive():
                assert not check or not page.snapshot["error"], page.snapshot["error"]
                return
            time.sleep(.003)
        raise AssertionError(page.snapshot["status"])

    def open_scan(page, path):
        page.selectFiles([str(path)]); settle(page, not reflection)
        if reflection:
            page.openFiles("background", [str(references["Andor_InGaAs" if "Andor" in path.name else "PIXIS"])]); settle(page)
            page.invoke("return-to-map"); settle(page); page.invoke("show-spectral-cut"); settle(page)
            page.setParameter("cut_type", "x"); settle(page)
        assert page.snapshot["values"]["view"] == "slice"

    def export(page, action):
        saved = []
        page.exportCompleted.connect(keep := lambda folder, paths: saved.append(paths))
        page.invoke(action); settle(page); page.exportCompleted.disconnect(keep)
        return [Path(path) for path in saved[-1]]

    axes = lambda page: page._canvas.figure.axes[0]
    limits = lambda page, name: tuple(sorted(map(float, getattr(axes(page), f"get_{name}lim")())))
    row = lambda page, name: next(row for row in page.mapLimits() if row["key"] == name + "_auto")
    near = lambda left, right: np.testing.assert_allclose(left, right, atol=2e-5)
    energies = {"PIXIS": edges(PIXIS), "Andor_InGaAs": edges(ANDOR[DEAD:])}

    # Each table has its own energies, whether it is opened first or after the one of the other detector.
    for order in (("PIXIS", "Andor_InGaAs", "PIXIS"), ("Andor_InGaAs",)):
        page = page_of("-".join(order))
        for name in order:
            open_scan(page, files[name])
            page._canvas.draw()
            expected, values = energies[name], page.snapshot["values"]
            assert row(page, "x")["automatic"]
            near(limits(page, "x"), expected); near((row(page, "x")["low"], row(page, "x")["high"]), expected)
            near(sorted(page._point["ax"].get_xlim()), expected)
            assert expected[0] <= values["energy_min"] < values["energy_max"] <= expected[1], (name, values["energy_min"], values["energy_max"])
            page.applyMapLimits([dict(key="x_auto", automatic=False, low=1.36, high=1.39)])
            page.applyMapLimits([dict(key="x_auto", automatic=True, low=1.36, high=1.39)])
            near(limits(page, "x"), expected)
            record = json.loads(next(path for path in export(page, "export") if path.suffix == ".json" and json.loads(path.read_text(encoding="utf-8"))["kind"] == "slice").read_text(encoding="utf-8"))
            near((record["parameters"]["xmin"], record["parameters"]["xmax"]), expected)

    page = page_of("heights")
    open_scan(page, files["PIXIS"])
    height = lambda: (limits(page, "y"), row(page, "y")["automatic"])
    is_whole = lambda low, high: (near(limits(page, "y"), (low, high)), near((page.snapshot["values"]["ymin"], page.snapshot["values"]["ymax"]), (low, high)))
    # Without Auto from the start, with the heights of every cut along this axis.
    assert not height()[1]; is_whole(-2.5, 2.5)
    page.setParameter("cut_type", "y"); settle(page); is_whole(-3.5, 3.5)
    page.setParameter("ratio", .5); settle(page); page.setCoordinates(True); settle(page)
    from core.megasweep.workflow import cell_span, slice_choices
    values = page._effective_values(); data = page._result["_spectrum"]["dataset"]
    own, choices = [], slice_choices(data, values)
    whole = limits(page, "y")
    for value in (choices[1], choices[len(choices) // 2], choices[-2]):
        page.setParameter("cut_value", value); settle(page)
        assert limits(page, "y") == whole and not height()[1], "Another cut has other heights"
        own.append(cell_span(page._result["data"]["axis_values"]))
        near(page._cut_curves[0].get_ylim(), whole)
    assert len({tuple(np.round(span, 6)) for span in own}) > 1 and whole[0] <= min(own)[0] and whole[1] >= max(high for _, high in own)
    # Auto gives each cut its own heights, and without it all have the same again.
    assert not page.applyMapLimits([dict(row(page, "y"), automatic=True)]); near(limits(page, "y"), own[-1])
    page.setParameter("cut_value", choices[1]); settle(page); near(limits(page, "y"), own[0])
    assert not page.applyMapLimits([dict(row(page, "y"), automatic=False)]); near(limits(page, "y"), whole)

    def series():
        found = {}
        for path in export(page, "export-batch"):
            if path.name == "settings.json":
                record = json.loads(path.read_text(encoding="utf-8")); found[record["parameters"]["cut_type"]] = record
        return found
    found = series()
    near(found["efield"]["view"]["ylim"], whole); near(found["efield"]["view"]["xlim"], energies["PIXIS"])
    assert not found["doping"]["parameters"]["y_auto"] and found["efield"]["movie"], found
    # Typed heights belong to this fixed axis.
    assert not page.applyMapLimits([dict(key="y_auto", automatic=False, low="-1", high="1.5")])
    page.setParameter("cut_value", choices[2]); settle(page); assert limits(page, "y") == (-1., 1.5)
    # Exported series always have the heights of all cuts, whatever the page shows: typed ones here, those of each cut below.
    drawn_heights(calls := dict(png=[], mp4=[]))
    export_folders = {path.parent for path in export(page, "export-batch")}
    for folder in export_folders: assert json.loads((folder / "settings.json").read_text(encoding="utf-8"))["status"] == "complete"
    assert not calls["png"] and not calls["mp4"], "The same series is made only once"
    page.setParameter("color_log" if mode == "PL" else "cmap", True if mode == "PL" else "RdBu"); settle(page)   # Another series.
    assert limits(page, "y") == (-1., 1.5)
    typed = series()
    check = lambda found_now: [near(found_now[axis]["view"]["ylim"], found[axis]["view"]["ylim"]) or near([found_now[axis]["parameters"][key] for key in ("ymin", "ymax")], found[axis]["view"]["ylim"]) for axis in ("efield", "doping")]
    check(typed)
    ranges = {tuple(found[axis]["view"]["ylim"]) for axis in found}
    assert len(calls["png"]) > 10 and len(calls["mp4"]) > 10 and set(calls["png"]) == ranges, set(calls["png"])
    near(sorted(set(calls["mp4"])), sorted(ranges))
    page.setParameter("cut_type", "doping"); settle(page); near(limits(page, "y"), found["doping"]["view"]["ylim"])
    page.setParameter("cut_type", "efield"); settle(page); near(limits(page, "y"), whole)
    page.applyMapLimits([dict(row(page, "y"), automatic=True)])
    assert limits(page, "y") != whole
    check(series())
    record = next(record for path in export(page, "export") if path.suffix == ".json" for record in [json.loads(path.read_text(encoding="utf-8"))] if record["kind"] == "slice")
    near([record["parameters"][key] for key in ("ymin", "ymax")], whole)
    # The other coordinates and another scan begin with their own.
    page.setCoordinates(False); settle(page); is_whole(*((-3.5, 3.5) if page.snapshot["values"]["cut_type"] == "y" else (-2.5, 2.5)))
    open_scan(page, wide); page.setParameter("cut_type", "y"); settle(page); is_whole(-7., 7.)
    os._exit(0)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
