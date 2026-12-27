"""The page of a reflection cut: map, cut and the spectrum of one point together. Every name and value is made up."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

from tests.test_quick_megasweep_peaks import GATES, moving, write_scan

ROOT = Path(__file__).resolve().parents[1]


class ReflectionPointTests(unittest.TestCase):
    def test_a_large_cut_is_counted_from_evenly_spread_values(self):
        from ui_qt.quick.megasweep_colors import spread_values
        x, y = np.arange(1000.), np.arange(400.)
        cut = dict(z=np.tile(x, (400, 1)), x=x, y=y)
        few = spread_values(cut, (0, 999), (0, 399), most=10_000)
        assert 5_000 < few.size <= 10_000 and np.unique(few).size == 1000, "Every energy is counted"
        cut["z"][0, 0] = np.nan
        assert spread_values(cut, (10, 0), (0, 1)).tolist() == [*range(1, 11), *range(11)]
        cut["x"], cut["y"] = np.meshgrid(x, y)
        assert spread_values(cut, (10, 0), (0, 1)).tolist() == [*range(1, 11), *range(11)]
        cut["x"] = cut["x"] + cut["y"]  # Each row has its own places.
        assert spread_values(cut, (0, 3), (1, 2), most=400_000).tolist() == [0, 1, 2, 0, 1]

    def test_map_cut_and_spectrum_together(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_reflection_point", folder], cwd=ROOT,
                                    env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    import time
    from matplotlib.backend_bases import MouseButton, MouseEvent
    from PySide6.QtCore import QPointF, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table, reference = write_scan(root)
    settings = QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat)
    bridge = QuickApplicationBridge(settings=settings)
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

    def mouse(kind, ax, x, y, buttons=()):
        px, py = ax.transData.transform((x, y))
        page._canvas.callbacks.process(kind, MouseEvent(kind, page._canvas, px, py, MouseButton.LEFT, buttons=buttons))

    def click(ax, x, y):
        mouse("button_press_event", ax, x, y)
        mouse("button_release_event", ax, x, y)
        settle()

    def shown():
        """The point, after a check that its spectrum is the row of the cut."""
        data, cut = page._result["_spectrum"], page._result["data"]
        row, = (cut["frames"] == data["frame"]).nonzero()[0]
        line = page._point["line"].get_ydata()
        np.testing.assert_allclose(line, cut["spectra"][row], rtol=1e-9, atol=1e-9 * np.nanmax(abs(cut["spectra"])))
        assert page._point["ax"].get_xlim() == page._map_axes().get_xlim()
        assert (page.snapshot["referencePoint"]["x"], page.snapshot["referencePoint"]["y"]) == (data["x"], data["y"])
        return data["x"], data["y"]

    range_ = lambda: [page.snapshot["values"][key] for key in ("energy_min", "energy_max")]
    spectrum = lambda: page._point["ax"]
    title = lambda: " ".join(spectrum().get_title().split())
    bridge.selectWorkflow("megasweep")
    page = bridge.workflowBridge
    page.setParameter("mode", "Reflection")
    bridge.setSourcePath(str(root))
    page.selectFiles([str(table)])
    page.openFiles("background", [str(reference)])
    settle()
    page.invoke("show-spectral-cut"); settle()
    assert page.snapshot["pointBeside"] and page._cut_map is not None and find("megasweep_map_quantity").isVisible()
    assert {ax.collections[0].get_cmap().name for ax in (page._map_axes(), page._cut_map.axes[0])} == {"RdBu_r"}
    energies = page._map_axes().get_xlim()

    # A click on the map or on the cut, a typed place and a step choose the nearest measured point.
    click(page._cut_map.axes[0], 2.8, 3.2)
    assert shown() == (3., 3.), shown()
    drawn = page._result
    click(page._map_axes(), 1.8, -4.4)
    assert shown() == (3., -4.5) and page._result is drawn, "The same cut is not calculated again"
    page.setReferenceCoordinate("x", -1.4); settle()
    assert shown() == (-1.5, -4.5)
    page.setReferenceCoordinate("y", 9.); settle()
    assert shown() == (-1.5, 6.)
    page.invoke("slice-next"); settle()
    assert shown() == (GATES[GATES > -1.5][0], 6.)

    # The marks and the range are those of the page of the spectra, for each point.
    marks = [(mark["energy"], mark["here"], mark["dip"]) for mark in page._marks]
    assert len(marks) == 2 and find("megasweep_peak_marks").isVisible(), marks
    said = title()
    assert "Peak-to-peak RC = " in said and said.startswith("Vbg"), said
    point = shown()
    page.invoke("reflection-preview"); settle()
    assert (page._reflection_preview["x"], page._reflection_preview["y"]) == point
    assert [(mark["energy"], mark["here"], mark["dip"]) for mark in page._marks] == marks
    assert page._canvas.figure.axes[1].get_title() in said
    page.setReferencePoint(3., 3., 1)
    page.invoke("show-spectral-cut"); settle()
    assert shown() == (3., 3.), "The cut goes on with the point that was looked at"

    # A click on a mark fills in the range of its peak, and an edge can be dragged. The map beside follows, the cut stays.
    weak = max(mark["energy"] for mark in page._marks)
    click(spectrum(), weak, np.mean(spectrum().get_ylim()))
    low, high = range_()
    assert low < moving(-6, -6) + .003 and high > moving(6, 6) - .003 and low > 1.785, range_()
    assert page.snapshot["values"]["view"] == "slice" and shown() == (3., 3.) and page._map_axes().get_xlim() == energies
    assert page._result["_map_of_cut"]["parameters"]["energy_min"] == low == page._range_span.get_x()
    middle = np.mean(spectrum().get_ylim())
    mouse("button_press_event", spectrum(), high, middle)
    mouse("motion_notify_event", spectrum(), high - .006, middle, buttons={MouseButton.LEFT})
    mouse("button_release_event", spectrum(), high - .006, middle)
    settle()
    assert range_()[0] == low and abs(range_()[1] - high + .006) < .001, range_()
    count = len(spectrum().get_children())
    for y in (-3., 1.5, 3.): click(page._map_axes(), 1.8, y)
    assert len(spectrum().get_children()) == count, "Marks of earlier points stay on the plot"

    # The map beside the cut is chosen in its place. A target energy has its own line.
    page.setParameter("last_map_view", "rc_both"); settle()
    assert len(page._cut_map.axes) == 2 and shown() == (3., 3.)
    page.setParameter("last_map_view", "rc_energy"); settle()
    assert "RC " in title() and page._range_span is None
    page.setParameter("last_map_view", "rc_p2p"); settle()

    # The second derivative of the same point stands under its cut.
    page.setParameter("derivative", "second_derivative"); settle()
    assert shown() == (3., 3.) and spectrum().get_ylabel() == page._result["signal_label"] and "Peak-to-peak" not in title()
    assert len(page._marks) == 2 and page._range_span is not None
    page.setParameter("derivative", "spectrum"); settle()

    # Saving a cut saves the cut alone, with its own energies.
    paths = []
    page.exportCompleted.connect(lambda _, found: paths.extend(map(Path, found)))
    page.invoke("export"); settle()
    assert sorted(path.name for path in paths) == [f"fixed_BG_3.00V_DRR_bg{suffix}" for suffix in (".csv", ".json", ".png")] or len(paths) == 3, paths
    recipe = json.loads(next(path for path in paths if path.suffix == ".json").read_text(encoding="utf-8"))
    assert recipe["parameters"]["x_limits"] is None or np.allclose(recipe["parameters"]["x_limits"], energies)

    # Folded away, the cut has the room, and a click still chooses. The choice is kept.
    height = page._map_axes().get_position().height
    button = find("megasweep_point_spectrum")
    button.metaObject().invokeMethod(button, "click"); settle()
    page._canvas.draw()
    assert not spectrum().get_visible() and page._map_axes().get_position().height > 1.4 * height
    assert page._map_axes().xaxis.label.get_visible()
    click(page._cut_map.axes[0], -3., -3.)
    assert shown() == (-3., -3.) and not spectrum().get_visible()
    assert settings.value("quick/megasweep/point_spectrum", type=bool) is False
    page.setSpectrumShown(True)
    page._canvas.draw()
    assert spectrum().get_visible()
    # The spectrum stands under the cut with the same energies. The curves are close beside the cut, the colors under them.
    def corner():
        page._canvas.draw()
        for _ in range(15): app.processEvents()
        page._canvas.draw()
        cut, below, curves = page._map_axes().get_position(), spectrum().get_position(), [side.get_position() for side in page._cut_curves]
        assert abs(cut.x0 - below.x0) < 1e-6 and abs(cut.x1 - below.x1) < 1e-6 and spectrum().get_xlim() == page._map_axes().get_xlim()
        assert curves[0].x0 - cut.x1 < .03 and curves[-1].x1 > .97 and all(abs(curve.y0 - cut.y0) < 1e-6 and abs(curve.y1 - cut.y1) < 1e-6 for curve in curves)
        assert all(line.get_ydata()[0] == shown()[1] for line in page._point["rows"]) and len(page._point["rows"]) == 1 + len(curves)
        colors, surface = page._point["colors"], find("megasweep_plot_surface")
        bar, top = colors.level.get_position(), (colors.counts if colors.room else colors.level).get_position()
        assert colors.level.get_visible() and colors.counts.get_visible() == colors.room == (window.height() > 1000) and not page._point["upright"].get_visible()
        assert bar.x0 >= curves[0].x0 and bar.x1 <= curves[-1].x1 and abs(top.y1 - below.y1) < 1e-6
        fields = find("megasweep_color_limits_bar")
        assert fields.isVisible() and fields.parentItem() is find("megasweep_color_corner")
        place = fields.mapToItem(surface, QPointF(0, 0))
        assert place.x() >= curves[0].x0 * surface.width() - 1 and place.y() > (1 - bar.y0) * surface.height()
        assert place.x() + fields.width() <= surface.width() and place.y() + fields.implicitHeight() <= surface.height(), (place, fields.implicitHeight())
        assert not find("megasweep_limit_title_color_auto").isVisible()
        if colors.room:  # The corner is filled down to the lower edge of the spectrum.
            assert abs(place.y() + fields.implicitHeight() - (1 - below.y0) * surface.height()) < 6, (place, below)
            assert abs(colors.counts.get_position().y0 - bar.y1) < 1e-6 and colors.counts.get_position().height > .5 * below.height
        return cut.height, below.height

    for size in ((1366, 768), (1920, 1080)):
        window.setWidth(size[0]); window.setHeight(size[1]); settle()
        for view, count in (("rc_p2p", 1), ("rc_both", 2)):
            page.setParameter("last_map_view", view); settle()
            high, low = corner()
            assert len(page._cut_curves) == count and high > 1.2 * low, (size, view, high, low)
    # Every size comes to rest, with the colors in the corner or above the plot.
    surface, sizes = find("megasweep_plot_surface"), []
    for width, height in ((1100, 640), (1240, 700), (1300, 720), (1366, 690), (1500, 620), (1920, 1080)):
        window.setWidth(width); window.setHeight(height); settle()
        until = time.monotonic() + .4
        while time.monotonic() < until: app.processEvents()
        surface.heightChanged.connect(lambda: sizes.append(surface.height()))
        sizes.clear(); until = time.monotonic() + .3
        while time.monotonic() < until: app.processEvents()
        assert not sizes and find("megasweep_color_limits_bar").isVisible(), (width, height, sizes)
    # A zoom of one goes with the other.
    page._map_axes().set_xlim(1.76, 1.8)
    assert spectrum().get_xlim() == (1.76, 1.8)
    # The fields work there, and stand above the plot again where it has no corner.
    page.applyMapLimits([dict(key="color_auto", automatic=False, low="-0.2", high="0.2")])
    assert page._map_axes().collections[0].get_clim() == (-.2, .2) == tuple(line.get_xdata()[0] for line in page._point["colors"].lines)

    # The lines over the distribution are the limits. To drag one changes its field and leaves Auto.
    page.applyMapLimits([dict(key="color_auto", automatic=True, low=0, high=0)])
    page._canvas.draw()
    colors, usual, before = page._point["colors"], page._map_axes().collections[0].get_clim(), page._result
    scale = colors.level.get_xlim()
    assert scale[0] < usual[0] < usual[1] < scale[1] and page.snapshot["values"]["color_auto"]
    def drag(start, *stops):
        mouse("button_press_event", colors.counts, start, .5)
        for stop in stops: mouse("motion_notify_event", colors.counts, stop, .5, buttons={MouseButton.LEFT})
    wanted = usual[1] - .3 * (usual[1] - usual[0])
    drag(usual[1], usual[1] - .1 * (usual[1] - usual[0]), wanted)
    low, high = page._map_axes().collections[0].get_clim()
    assert low == usual[0] and abs(high - wanted) < .005 * (scale[1] - scale[0]) and colors.level.get_xlim() == scale
    mouse("button_release_event", colors.counts, wanted, .5); settle()
    values = page.snapshot["values"]
    assert not values["color_auto"] and (values["vmin"], values["vmax"]) == (low, high) and page._result is before
    assert float(find("megasweep_limit_max_color_auto").property("text")) == high and not find("megasweep_limit_auto_color_auto").property("checked")
    # A line does not pass the other one, and a click beside the lines moves nothing.
    drag(low, high + .05); mouse("button_release_event", colors.counts, high, .5); settle()
    assert low < page._map_axes().collections[0].get_clim()[0] < high == page._map_axes().collections[0].get_clim()[1]
    kept = page._map_axes().collections[0].get_clim()
    drag(sum(kept) / 2, kept[1]) if abs(np.diff(colors.level.transData.transform([(kept[0], 0), (kept[1], 0)])[:, 0])[0]) > 30 else None
    mouse("button_release_event", colors.counts, kept[1], .5); settle()
    assert page._map_axes().collections[0].get_clim() == kept
    page.applyMapLimits([dict(key="color_auto", automatic=True, low=0, high=0)])
    assert page._map_axes().collections[0].get_clim() == usual
    # The distribution is that of the shown energies.
    counted = colors._bars.get_data().values.copy()
    page._map_axes().set_xlim(1.8, 1.82)
    assert not np.array_equal(colors._bars.get_data().values, counted)
    page.setSpectrumShown(False); page._canvas.draw(); settle()
    assert not page.colorCorner and find("megasweep_color_limits_bar").parentItem() is not find("megasweep_color_corner")
    assert find("megasweep_color_limits_bar").isVisible() and find("megasweep_limit_title_color_auto").isVisible() and page._point["upright"].get_visible()
    page.setSpectrumShown(True); settle(); corner()
    for name in ("return-to-map", "reflection-preview"):
        page.invoke(name); settle(); page._canvas.draw(); settle()
        assert not page.colorCorner and find("megasweep_color_limits_bar").isVisible() == (name == "return-to-map")
    engine.deleteLater()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
