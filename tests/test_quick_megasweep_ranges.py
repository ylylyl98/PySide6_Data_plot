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
        modes = "PL", "Reflection", "PL maps", "Reflection maps"
        with ThreadPoolExecutor(2) as threads:
            for mode, result in zip(modes, threads.map(run, modes)):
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

    def test_maps_of_earlier_sessions(self):
        from ui_qt.quick.megasweep_bridge import effective_values
        from ui_qt.quick.megasweep_state import change_view, forget_default_heights, has_whole_heights, new_state
        values = new_state("PL")["values"]
        values["_display_states"] = {"intensity/original": dict(y_auto=False, ymin=0., ymax=1., y_typed=""),   # Nobody chose these.
                                     "peak/original": dict(y_auto=False, ymin=-2., ymax=1., y_typed=""),
                                     "peak/transformed": dict(y_auto=False, ymin=0., ymax=1., y_typed="typed"),
                                     "intensity/transformed": dict(y_auto=True, ymin=0., ymax=1.)}
        forget_default_heights(values)
        for view, transformed, whole, low in (("intensity", False, True, None), ("peak", False, False, -2.), ("peak", True, False, 0.), ("intensity", True, False, None)):
            shown = dict(values, transformed=transformed, view="slice", _display_states=dict(values["_display_states"]))
            change_view(shown, view, new_state("PL")["values"])
            self.assertEqual(has_whole_heights(shown), whole)
            used = effective_values(shown, {})
            self.assertEqual(used["y_limits"], None if low is None else (low, 1.))
        # A scan without a cut falls back to its map while it is analyzed.
        used = effective_values(new_state("PL")["values"], {})
        change_view(used, "pl_both", new_state("PL")["values"])
        self.assertEqual(used["view"], "pl_both")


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
    mode, _, maps = mode.partition(" ")
    reflection = mode == "Reflection"
    files = {name: write_scan(temp / "YZ900" / "megasweep", name, energy, reflection=reflection, **more)
             for name, energy, more in (("PIXIS", PIXIS, {}), ("Andor_InGaAs", ANDOR, dict(dead=DEAD, falling=True)))}
    wide = write_scan(temp / "wide", "PIXIS", PIXIS, bg=np.linspace(-6., 6., 7), reflection=reflection)
    references = {}
    for name, path in files.items():   # The first spectrum as the reference.
        table = list(csv.reader(path.open(encoding="utf-8", newline="")))
        references[name] = temp / f"YZ900_pa_760nm_0.1sx20_Nback_{name}.csv"
        with references[name].open("w", encoding="utf-8", newline="") as stream: csv.writer(stream).writerows([table[0][2:], [v or "1000" for v in table[1][2:]]])

    pages = []   # As in the program, a page stays until the end. A dropped one may be deleted by a worker, which crashes Qt.

    def page_of(name):
        page = MegasweepBridge(settings=settings, session_directory=temp / name)
        pages.append(page)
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

    if maps:
        check_maps(page_of, open_scan, settle, export, limits, row, near, files["PIXIS"], wide, mode)
        return finish(app, pages)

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
    finish(app, pages)


def finish(app, pages):
    for page in pages: page.close()
    app.processEvents()


def check_maps(page_of, open_scan, settle, export, limits, row, near, path, wide, mode):
    """Every map is shown and saved with all its points: from the page of the cut or its own, and in both coordinates."""
    page = page_of("maps")
    open_scan(page, path)

    def saved(names, spaces=2):
        """The heights of the saved maps in the coordinates of the scan."""
        found, heights = set(), []
        for file in export(page, "export"):
            if file.suffix != ".json": continue
            record = json.loads(file.read_text(encoding="utf-8")); used = record["parameters"]
            if record["kind"] == "slice": continue
            table = list(csv.reader(file.with_suffix(".csv").open(encoding="utf-8")))[1:]
            values = np.unique([float(line[1]) for line in table])
            assert used["ymin"] < values[0] and values[-1] < used["ymax"], (file.name, used["ymin"], used["ymax"], values[[0, -1]])
            assert used["ymax"] - used["ymin"] < 1.5 * np.ptp(values), file.name
            found.add((used["view"], used["transformed"]))
            if not used["transformed"]: heights.append((used["ymin"], used["ymax"]))
        assert found == {(name, space) for name in names for space in (False, True)[:spaces]}, found
        return heights

    def shown(low, high):
        near(limits(page, "y"), (low, high)); near((row(page, "y")["low"], row(page, "y")["high"]), (low, high))
        assert row(page, "y")["automatic"] == (mode == "Reflection")

    change = lambda key, value: (page.setParameter(key, value), settle(page))
    change("ratio", .5); change("save_both_maps", True)
    if mode == "PL":
        change("energy_max", 1.6); change("energy_min", 1.4)
        near(saved(("intensity", "peak")), [(-2.5, 2.5)] * 2)   # Beside the cut, without having been shown alone.
    page.invoke("return-to-map"); settle(page)
    views = dict(intensity=["intensity"], peak=["peak"], pl_both=["intensity", "peak"]) if mode == "PL" else \
        dict(rc_p2p=["rc_p2p"], rc_energy=["rc_energy"], rc_peak=["rc_peak"], rc_both=["rc_p2p", "rc_peak"])
    for view, names in views.items():
        change("view", view); shown(-2.5, 2.5)
        change("cmap", "viridis")   # Other files than before.
        near(saved(names), [(-2.5, 2.5)] * len(names))
        page.setCoordinates(True); settle(page); whole = limits(page, "y"); shown(*whole)
        assert whole[1] - whole[0] > 3
        page.setCoordinates(False); settle(page); shown(-2.5, 2.5)
    # Typed heights stay with this map, also in its file, until Auto or another scan.
    assert not page.applyMapLimits([dict(key="y_auto", automatic=False, low="0", high="1")])
    change("cmap", "RdBu"); near(limits(page, "y"), (0, 1))
    records = [json.loads(file.read_text(encoding="utf-8"))["parameters"] for file in export(page, "export") if file.suffix == ".json"]
    near([(used["ymin"], used["ymax"]) for used in records if not used["transformed"]], [(0, 1)] * len(names))
    page._save(); again = page_of("maps")
    again.selectFiles([str(path)]); settle(again); near(limits(again, "y"), (0, 1))
    assert not page.applyMapLimits([dict(key="y_auto", automatic=True, low=0, high=0)]); near(limits(page, "y"), (-2.5, 2.5))
    assert not page.applyMapLimits([dict(row(page, "y"), automatic=False)]); near(limits(page, "y"), (-2.5, 2.5))
    assert not row(page, "y")["automatic"]
    if mode == "Reflection": return
    # A session of the version that kept its maps from 0 to 1 V.
    page._save()
    for file in page._session_directory.glob("*.json"):
        session = json.loads(file.read_text(encoding="utf-8")); values = session["values"]
        for display in (values, *values["_display_states"].values()): display.update(y_auto=False, ymin=0., ymax=1., y_typed="")
        file.write_text(json.dumps(session), encoding="utf-8")
    page = page_of("maps"); page.selectFiles([str(path)]); settle(page)
    shown(-2.5, 2.5); change("cmap", "magma"); near(saved(names), [(-2.5, 2.5)] * 2)
    # Another scan has its own heights.
    page.setCoordinates(True); settle(page); former = limits(page, "y")
    assert not page.applyMapLimits([dict(key="y_auto", automatic=False, low="0", high="1")])
    page.selectFiles([str(wide)]); settle(page); page.invoke("return-to-map"); settle(page); shown(-2.5, 2.5)
    change("ratio", .5); page.setCoordinates(True); settle(page); shown(*(now := limits(page, "y")))
    assert now[0] < former[0] - .5 and now[1] > former[1] + .5


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
