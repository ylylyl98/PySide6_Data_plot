"""Map, cut and spectrum of a PL scan on one page, and the one export button. Every name and value is made up."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BG = [-6., -4., -1.5, 0., 2., 5.]
TG = [-5., -2., 0., 1., 3.5]
ENERGY = np.linspace(1.6, 1.8, 90)


def write_scan(path, reflection=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow(["Vbg_set", "Vtg_set", *(f"{w:.5f}" for w in 1239.841984 / ENERGY)])
        for number, (bg, tg) in enumerate((b, t) for b in BG for t in TG):
            line = np.exp(-((ENERGY - 1.68 - .002 * bg) / .006) ** 2)
            rows.writerow([bg, tg, *np.round(1000 * (1 + .2 * line) if reflection else 600 + (200 + 40 * number) * line, 3)])
    return path


class PlPageTests(unittest.TestCase):
    def test_map_cut_and_spectrum_together(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_pl_page", folder], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_movie_settings(self):
        from core.megasweep.spectral_movie import MovieOptions
        for cmap in ("", "RdBu_r", "RdBu", "jet", "turbo"): MovieOptions(cmap=cmap).validate()
        with self.assertRaises(ValueError): MovieOptions(cmap="no such map").validate()

    def test_logarithmic_colors(self):
        from matplotlib.colors import LogNorm
        from core.megasweep.megasweep_analysis import color_norm
        from core.megasweep.workflow import log_colors
        norm = color_norm(-3., 2000., True)
        self.assertIsInstance(norm, LogNorm)
        self.assertEqual((norm.vmin, norm.vmax), (2., 2000.))
        self.assertEqual(norm(np.array([-50., 0., .01, 2000.])).tolist(), [None, None, 0., 1.])   # Not positive: grey.
        self.assertTrue(np.ma.getmaskarray(norm(np.ma.masked_invalid([np.nan, 5.])))[0])
        self.assertNotIsInstance(color_norm(-3., -1., True), LogNorm)
        cut = dict(mode="PL", kind="slice")
        self.assertTrue(log_colors(cut, dict(color_log=True)))
        self.assertFalse(log_colors(cut, dict(color_log=True, derivative="second_derivative")))
        self.assertFalse(log_colors(dict(cut, mode="Reflection"), dict(color_log=True)))
        self.assertFalse(log_colors(dict(mode="PL", kind="map"), dict(color_log=True, view="peak")))


def main(temp):
    import time
    from matplotlib.backend_bases import MouseButton, MouseEvent
    from matplotlib.colors import LogNorm
    from PySide6.QtCore import QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table = write_scan(root / "megasweep" / "YZ900~pl~633nm_1uW~pa_PIXIS.csv")
    other = write_scan(root / "megasweep" / "YZ900~pl~633nm_1uW~pb_PIXIS.csv")
    contrast = write_scan(root / "megasweep" / "YZ900~ref~pa_PIXIS.csv", reflection=True)
    reference = root / "YZ900_Nback.csv"
    with reference.open("w", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerows([[f"{w:.5f}" for w in 1239.841984 / ENERGY], [1000.] * len(ENERGY)])
    bridge = QuickApplicationBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat))
    register_plot_surface()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"appBridge": bridge})
    engine.load(QUrl.fromLocalFile(str(ROOT / "ui_qt/quick/qml/Application.qml")))
    window = engine.rootObjects()[0]
    window.setWidth(1500); window.setHeight(850)

    def settle():
        until = time.monotonic() + 60
        while page.snapshot["busy"] or page._timer.isActive() or page._pending:
            assert time.monotonic() < until, page.snapshot["status"]
            app.processEvents()
            time.sleep(.003)
        for _ in range(15): app.processEvents()
        assert not page.snapshot["error"], page.snapshot["error"]

    def find(name):
        def walk(item):
            if item.objectName() == name: return item
            return next(filter(None, map(walk, item.childItems())), None)
        return walk(window.contentItem())

    def click(ax, x, y):
        px, py = ax.transData.transform((x, y))
        for kind in ("button_press_event", "button_release_event"):
            page._canvas.callbacks.process(kind, MouseEvent(kind, page._canvas, px, py, MouseButton.LEFT))
        settle()

    def shown():
        """Fixed value, the point of the spectrum and that its line is the measured one."""
        data = page._result["_spectrum"]
        assert np.array_equal(page._point["line"].get_ydata(), data["raw"])
        assert np.array_equal(data["raw"], data["dataset"]["Intensity"][data["frame"]] - page._result["_dark"].background)
        row, = (page._result["data"]["frames"] == data["frame"]).nonzero()[0]
        assert np.array_equal(data["raw"], page._result["data"]["spectra"][row]), "Cut and spectrum show the same counts"
        assert " ".join(page._point["ax"].get_ylabel().split()) == page._result["signal_label"] == "PL counts, background subtracted"
        assert page.snapshot["referencePoint"]["scanX"] == data["x"] and page.snapshot["referencePoint"]["scanY"] == data["y"]
        assert np.allclose(page._cut_map._dots[0].get_xydata(), [data["x"], data["y"]]) or page.snapshot["values"]["transformed"]
        return page.snapshot["values"]["cut_value"], data["x"], data["y"]

    def press(name):
        button = find(name)
        assert button.isVisible() and button.isEnabled(), name
        button.metaObject().invokeMethod(button, "click")
        settle()

    def saved(name):
        paths = []
        page.exportCompleted.connect(receive := lambda _, found: paths.extend(map(Path, found)))
        if name == "export": page.invoke(name); settle()
        else: press(name)
        page.exportCompleted.disconnect(receive)
        return paths

    bridge.selectWorkflow("megasweep")
    page = bridge.workflowBridge
    page.setParameter("mode", "PL")
    bridge.setSourcePath(str(root))
    page.selectFiles([str(table)])
    settle()

    # A PL scan opens with everything, in its own colors. Nothing is chosen in a list first.
    assert page.snapshot["values"]["view"] == "slice" and page.snapshot["pointBeside"]
    assert page._cut_map is not None and len(page._cut_curves) == 1 and page._point["ax"].get_visible()
    assert find("app_parameter_view") is None and find("megasweep_map_quantity").isVisible()
    assert find("megasweep_select_files").property("text") == "Open scan…"
    assert page._map_axes().collections[0].get_cmap().name == "turbo"
    assert "resistance" not in str(page.snapshot["parameterGroups"]), "Quantities that this scan lacks are not offered"
    assert find("app_parameter_energy_min") is not None

    # A click on the map brings the nearest measured cut and point, a click on the cut another point of it.
    page._canvas.draw()
    click(page._cut_map.axes[0], 1.7, 3.1)
    assert shown() == (2., 2., 3.5), shown()
    drawn = page._result
    click(page._cut_map.axes[0], 2.2, -4.)
    assert shown() == (2., 2., -5.) and page._result is drawn, "The same cut is not calculated again"
    click(page._canvas.figure.axes[0], 1.7, .2)
    assert shown() == (2., 2., 0.) and page._result is drawn
    heights = page._point["ax"].get_ylim()
    page._map_axes().set_xlim(1.75, 1.79)
    assert page._point["ax"].get_xlim() == (1.75, 1.79) and page._point["ax"].get_ylim()[1] < heights[1], "The spectrum follows the energies of the cut"

    # Steps keep the other coordinate. A typed place goes to the nearest measured one.
    draws = page._canvas.draw_count
    page.invoke("slice-next"); settle()
    assert shown() == (5., 5., 0.)
    assert page._canvas.draw_count == draws + 1, "A step draws the page once"
    page.setParameter("cut_value", -3.7); settle()
    assert shown() == (-4., -4., 0.)
    page.setReferenceCoordinate("x", -1.); settle()
    assert shown() == (-1.5, -1.5, 0.)
    page.setReferenceCoordinate("y", 9.); settle()
    assert shown() == (-1.5, -1.5, 3.5)
    # The other axis and the other coordinates go on from this point.
    page.setParameter("cut_type", "y"); settle()
    page.setReferenceCoordinate("y", 3.5); settle()
    assert shown() == (3.5, -1.5, 3.5)
    page.setParameter("ratio", 1.); settle()
    page.setCoordinates(True); settle()
    assert shown()[1:] == (-1.5, 3.5) and np.isclose(shown()[0], 5.), shown()
    # The fields of the point have the names and the numbers of the map: D = TG + BG and E = TG - BG.
    point = page.snapshot["referencePoint"]
    assert (point["xName"], point["yName"], point["xText"], point["yText"]) == ("Doping", "E-field", "2", "5"), point
    page.setReferenceCoordinate("x", 5.6); settle()
    assert shown()[1:] == (2., 3.5), shown()
    page.setReferenceCoordinate("y", 5.); settle()
    assert shown()[1:] == (0., 5.) or np.isclose(shown()[2] - shown()[1], 5.), shown()
    page.setReferenceCoordinate("x", 2.); settle()
    assert shown()[1:] == (-1.5, 3.5), shown()
    page.setCoordinates(False); settle()

    # The page of the spectra goes on with this point, and the cut goes on with the one chosen there.
    page.invoke("reflection-preview"); settle()
    assert (page._reflection_preview["x"], page._reflection_preview["y"]) == (-1.5, 3.5)
    page.setReferenceCoordinate("y", -2.); page.setReferenceCoordinate("x", 5.)
    page.invoke("show-spectral-cut"); settle()
    assert shown()[1:] == (5., -2.), shown()

    # A typed range keeps the page. The map beside the cut then shows both quantities.
    page.setParameter("energy_max", 1.72); page.setParameter("energy_min", 1.64); settle()
    assert page.snapshot["values"]["view"] == "slice" and len(page._cut_map.axes) == 2 and shown()[1:] == (5., -2.)
    # Counts can have logarithmic colors, energies cannot.
    page.setParameter("color_log", True); settle()
    maps = [ax.collections[0].norm for ax in page._cut_map.axes]
    assert isinstance(maps[0], LogNorm) and not isinstance(maps[1], LogNorm) and isinstance(page._map_axes().collections[0].norm, LogNorm)
    assert find("megasweep_log_color_auto").isVisible()

    # Saving keeps the shown cut and its maps, each as its own page would save it.
    page.setParameter("derivative", "second_derivative"); settle()
    assert page.snapshot["values"]["cmap"] == "RdBu_r"
    page.setParameter("derivative", "spectrum"); settle()
    together = saved("export")
    assert sorted(path.name for path in together if path.suffix == ".png") == [
        "fixed_TG_-2.000V_PL.png", "peak_energy_1.64-1.72eV.png", "pl_intensity_1.64-1.72eV.png"], together
    recipes = {path.stem: json.loads(path.read_text(encoding="utf-8"))["parameters"] for path in together if path.suffix == ".json"}
    assert recipes["fixed_TG_-2.000V_PL"]["color_log"] is True and "color_log" not in recipes["peak_energy_1.64-1.72eV"]
    press("megasweep_return_to_map")
    alone = saved("export")
    assert set(alone) < set(together), "The page of the map saves the same files again"

    # One button at one place exports every cut with pictures, tables and movies, from each page.
    place = find("megasweep_export_batch").x(), find("megasweep_export_batch").parentItem().x()
    first = saved("megasweep_export_batch")
    folders = {path.parent for path in first}
    assert {folder.name for folder in folders} == {"fixed_BG_PL", "fixed_TG_PL"}, folders
    for folder, count in zip(sorted(folders), (len(BG), len(TG))):
        assert len(list(folder.glob("*.png"))) == count == len(list(folder.glob("*.csv"))) - 1 and len(list(folder.glob("*.mp4"))) == 1
    before = {path: path.stat().st_mtime_ns for folder in folders for path in folder.iterdir()}
    for name in ("megasweep_reflection_preview", "megasweep_spectral_cut"):
        press(name)
        assert (find("megasweep_export_batch").x(), find("megasweep_export_batch").parentItem().x()) == place
        assert set(saved("megasweep_export_batch")) == set(first), name
        assert page.snapshot["reflectionPreviewVisible"] == (name == "megasweep_reflection_preview")
    assert before == {path: path.stat().st_mtime_ns for folder in folders for path in folder.iterdir()}
    assert find("megasweep_export_video") is None and window.findChild(QObject, "megasweep_movie_dialog") is None

    # The page is kept with the scan. An earlier session opens with map, cut and spectrum, too.
    page.setParameter("view", "intensity"); settle()
    page.selectFiles([str(other)]); settle()
    assert page.snapshot["values"]["view"] == "slice"
    page.selectFiles([str(table)]); settle()
    assert page.snapshot["values"]["view"] == "intensity" and page.snapshot["values"]["cmap"] == "turbo"

    # A session of an earlier version keeps its counts until Update.
    from core.megasweep_store import load_session, save_session
    kept = load_session(page._session_directory, str(other), "PL")["values"]
    assert kept.pop("pl_background") == "dark_spectrum"
    save_session(page._session_directory, str(other), "PL", kept, [])
    page.selectFiles([str(other)]); settle()
    measured = page._result["_spectrum"]["dataset"]["Intensity"][page._result["data"]["frames"]]
    assert np.array_equal(page._result["data"]["spectra"], measured) and page._result["signal_label"] == "PL Intensity (a.u.)"
    old = next(path for path in saved("export") if path.suffix == ".json" and path.name.startswith("fixed"))
    page.invoke("update"); settle()
    assert shown() and not np.array_equal(page._result["data"]["spectra"], measured)
    page.selectFiles([str(table)]); settle()
    page.selectFiles([str(other)]); settle()
    assert page._result["signal_label"] == "PL counts, background subtracted"
    recipe = json.loads(old.read_text(encoding="utf-8"))
    assert "pl_background" not in recipe["parameters"]
    assert page._reopened_state(root, recipe, str(other), [])[1]["values"]["pl_background"] == "", "A reopened figure keeps its counts, too"
    page.selectFiles([str(table)]); settle()

    # Reflection keeps its own pages and colors, with the same button at the same place.
    page.setParameter("mode", "Reflection")
    page.selectFiles([str(contrast)])
    page.openFiles("background", [str(reference)])
    settle()
    assert page.snapshot["reflectionPreviewVisible"] and find("megasweep_export_batch").isEnabled()
    assert {path.parent.name for path in saved("megasweep_export_batch")} == {"fixed_BG_DRR_bg", "fixed_TG_DRR_bg"}
    press("megasweep_spectral_cut")
    assert page.snapshot["pointBeside"] and page._map_axes().collections[0].get_cmap().name == "RdBu_r"
    assert not find("megasweep_log_color_auto").isVisible()
    engine.deleteLater()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
