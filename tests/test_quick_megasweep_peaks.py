"""Peak marks on the reference spectra and the range that a click fills in. Every name and value is made up."""
import csv
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
GATES = np.round(np.linspace(-6, 6, 17), 3)
ENERGY = np.linspace(1.70, 1.93, 420)


def line(center, width, phase):
    return (np.exp(1j * phase) * 1j / ((ENERGY - center) / width + 1j)).real


def moving(bg, tg):
    return 1.84 + .0012 * (bg + tg)


def write_scan(root):
    """A strong peak in one place, and a weak one that moves with both gates."""
    folder, references = root / "megasweep", root / "Initial Data" / "REF"
    folder.mkdir(parents=True)
    references.mkdir(parents=True)
    waves = [f"{w:.5f}" for w in 1239.841984 / ENERGY]
    lamp, noise = 4000 * np.exp(-((ENERGY - 1.8) / .15) ** 2) + 500, np.random.default_rng(4)
    path = folder / "YZ900~bg-6to6x17_tg-6to6x17~760nm_0.1sx20~pa_PIXIS.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow(["Vbg_axis_a_set", "Vtg_axis_b_set", "Vbg_set", "Vtg_set", *waves])
        for bg in GATES:
            for tg in GATES:
                rc = (.3 + .01 * bg) * line(1.775, .006, .4) + .03 * line(moving(bg, tg), .004, np.pi / 2) + noise.normal(0, .001, len(ENERGY))
                rows.writerow([bg, tg, bg, tg, *np.round(lamp * (1 + rc), 3)])
    reference = references / "YZ900_pa_760nm_0.1sx20_Nback_PIXIS.csv"
    with reference.open("w", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerows([waves, np.round(lamp, 3)])
    return path, reference


class PeakPageTests(unittest.TestCase):
    def test_marks_click_drag_and_manual_range(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder,
                               XDG_CONFIG_HOME=folder, XDG_CACHE_HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_peaks", folder],
                                    cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    import threading
    import time
    from matplotlib.backend_bases import MouseButton, MouseEvent
    from PySide6.QtCore import QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from core.megasweep import peaks
    from core.megasweep.workflow import export_result
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table, reference = write_scan(root)
    searches, original = [], peaks.track_peaks
    peaks.track_peaks = lambda *a, **k: searches.append(threading.current_thread()) or original(*a, **k)
    bridge = QuickApplicationBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat))
    register_plot_surface()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"appBridge": bridge})
    engine.load(QUrl.fromLocalFile(str(ROOT / "ui_qt/quick/qml/Application.qml")))
    window = engine.rootObjects()[0]
    window.setWidth(1300)
    window.setHeight(850)

    def wait(done, label):
        until = time.monotonic() + 40
        while not done():
            assert time.monotonic() < until, (label, page.snapshot["status"], page.snapshot["error"])
            app.processEvents()
            time.sleep(.004)

    def settle():
        wait(lambda: not page.snapshot["busy"] and not page._timer.isActive() and not page._pending, "settle")
        for _ in range(20):
            app.processEvents()
        assert not page.snapshot["error"], page.snapshot["error"]

    def find(name):
        def walk(item):
            if item.objectName() == name:
                return item
            return next(filter(None, map(walk, item.childItems())), None)
        return walk(window.contentItem()) or window.findChild(QObject, name)

    def picture(name):
        folder = os.environ.get("DPTK_SCREENSHOTS")
        if folder:
            for _ in range(30):
                app.processEvents()
                time.sleep(.01)
            assert window.grabWindow().save(str(Path(folder) / name))

    def mouse(kind, energy, level=.5, buttons=()):
        ax = page._canvas.figure.axes[1]
        x = ax.transData.transform((energy, 0))[0]
        y = ax.bbox.y0 + level * ax.bbox.height
        page._canvas.callbacks.process(kind, MouseEvent(kind, page._canvas, x, y, MouseButton.LEFT, buttons=buttons))

    def click(energy):
        mouse("button_press_event", energy)
        mouse("button_release_event", energy)

    def values():
        found = page.snapshot["values"]
        return found["energy_min"], found["energy_max"], found["auto_energy_window"]

    bridge.selectWorkflow("megasweep")
    page = bridge.workflowBridge
    page.setParameter("mode", "Reflection")
    bridge.setSourcePath(str(root))
    page.selectFiles([str(table)])
    page.openFiles("background", [str(reference)])
    settle()
    page.setParameter("view", "rc_p2p")
    settle()
    automatic = values()
    assert automatic[2]

    page.invoke("reflection-preview")
    settle()
    assert page.snapshot["reflectionPreviewVisible"] and find("megasweep_peak_marks").isVisible()
    page.setReferencePoint(0., 0., 1)
    near = lambda energy: [m for m in page._marks if abs(m["energy"] - energy) < .003]
    weak_mark = lambda: [m for m in page._marks if m["energy"] > 1.80]
    weak, = weak_mark()
    strong, = near(1.775)
    assert weak["certain"] and strong["certain"] and len(page._marks) == 2, page._marks
    texts = [t.get_text() for t in page._canvas.figure.axes[1].texts]
    assert f"{weak['energy']:.3f} eV" in texts, texts
    assert values() == automatic, "Marks alone changed the range"
    picture("1-peak-marks.png")

    # A click fills in the range of this peak over the whole scan, and the spectra stay on the page.
    click(weak["energy"])
    settle()
    low, high, auto = values()
    assert not auto and low < moving(-6, -6) + .003 and high > moving(6, 6) - .003 and low > 1.785, values()
    assert page.snapshot["reflectionPreviewVisible"]
    span = page._range_span
    assert np.allclose((span.get_x(), span.get_x() + span.get_width()), (low, high))
    assert page._result["parameters"]["energy_min"] == low
    picture("2-range-after-click.png")

    # Another frame shows the same peaks where they are there and keeps the range, and so do a new background and Update.
    page.setReferencePoint(6., 6., 1)
    moved, = weak_mark()
    assert moved["peak"] == weak["peak"] and values() == (low, high, False)
    assert moved["energy"] == page._peaks["scan"].energies[weak["peak"], page._reflection_preview["frame"]]
    assert abs(moved["energy"] - weak["energy"] - .0144) < .002, (weak, moved)
    assert f"{moved['energy']:.3f} eV" in [t.get_text() for t in page._canvas.figure.axes[1].texts]
    assert near(1.775)[0]["peak"] == strong["peak"]

    # The heights follow the energies that are shown, in both parts. Home shows everything again.
    def shown():
        return [(np.array(ax.get_xlim()), np.array(ax.get_ylim())) for ax in page._canvas.figure.axes]

    def same(first, second):
        return all(np.allclose(a, b) for one, other in zip(first, second) for a, b in zip(one, other))

    def zoom(low, high, part=0):
        page.plotAction("zoom")
        ax = page._canvas.figure.axes[part]
        bottom, top = ax.bbox.y0 + .3 * ax.bbox.height, ax.bbox.y0 + .7 * ax.bbox.height
        points = [(ax.transData.transform((energy, 0))[0], y) for energy, y in ((low, bottom), (high, top))]
        for kind, (x, y) in zip(("button_press_event", "motion_notify_event", "button_release_event"), (points[0], points[1], points[1])):
            more = dict(buttons=(MouseButton.LEFT,)) if "motion" in kind else {}
            page._canvas.callbacks.process(kind, MouseEvent(kind, page._canvas, x, y, MouseButton.LEFT, **more))
        page.plotAction("zoom")

    def fits():
        """Each part has the heights of its own curves between the energies."""
        data = page._reflection_preview
        for (x, y), curves in zip(shown(), ((data["raw"], data["background"]), (data["rc"],))):
            inside = (data["energy"] >= x[0]) & (data["energy"] <= x[1])
            visible = np.concatenate([curve[inside] for curve in curves])
            assert y[0] < visible.min() and y[1] > visible.max() and np.ptp(visible) > .85 * np.ptp(y), (x, y)
    whole = shown()
    for part in (0, 1):  # Either part can be zoomed.
        zoom(1.82, 1.88, part)
        assert np.allclose(shown()[1][0], (1.82, 1.88), atol=.001) and np.ptp(shown()[1][1]) < .3 * np.ptp(whole[1][1]), shown()
        fits()
        page.plotAction("home")
        assert same(shown(), whole), (shown(), whole)
    zoom(1.82, 1.88)
    picture("2-zoomed-weak-peak.png")
    near_view = shown()
    # A click on a mark and another point keep the energies, and Home still shows everything.
    click(weak_mark()[0]["energy"])
    settle()
    assert same(shown(), near_view) and values() == (low, high, False)
    page.setReferencePoint(0., 0., 1)
    assert np.allclose(shown()[1][0], near_view[1][0])
    fits()
    page.setReferencePoint(6., 6., 1)
    page.plotAction("home")
    assert same(shown(), whole), (shown(), whole)
    page.plotAction("back")
    assert same(shown(), near_view)
    page.plotAction("home")
    click(weak_mark()[0]["energy"])
    settle()
    assert same(shown(), whole), "A click on a mark changed the energies"

    # Where the peak was not found, its line stays at the strongest place, light and dashed, and can be clicked.
    scan, frame = page._peaks["scan"], page._reflection_preview["frame"]
    kept, scan.energies[weak["peak"], frame] = scan.energies[weak["peak"], frame], np.nan
    page._draw_marks()
    away, = weak_mark()
    line, text = page._mark_artists[2 * page._marks.index(away):][:2]
    assert not away["here"] and away["energy"] == peaks.strongest(scan, weak["peak"])
    assert line.get_linestyle() == "--" and line.get_alpha() == text.get_alpha() < .5
    click(away["energy"])
    settle()
    assert values() == (low, high, False)
    scan.energies[weak["peak"], frame] = kept
    page._draw_marks()

    # There are two kinds of lines: a doubtful peak looks the same as one that was not found here, and can be clicked, too.
    styles = lambda: {(line.get_linestyle(), line.get_alpha()) for line in page._mark_artists[::2]}
    assert styles() == {("-", .9)}, styles()
    scan.certain[weak["peak"]] = False
    page._draw_marks()
    doubtful, = weak_mark()
    line = page._mark_artists[2 * page._marks.index(doubtful)]
    assert doubtful["here"] and (line.get_linestyle(), line.get_alpha()) == ("--", .35) and styles() == {("-", .9), ("--", .35)}
    click(strong["energy"])
    settle()
    assert values() != (low, high, False)
    click(doubtful["energy"])
    settle()
    assert values() == (low, high, False)
    scan.certain[weak["peak"]] = True
    page._draw_marks()

    def drag(start, stop):
        mouse("button_press_event", start)
        for energy in np.linspace(start, stop, 6)[1:]:
            mouse("motion_notify_event", energy, buttons=(MouseButton.LEFT,))
        mouse("button_release_event", stop)
        settle()
    drag(low, low + .004)
    changed = values()
    assert abs(changed[0] - low - .004) < 5e-4 and changed[1] == high, changed
    page.setReferencePoint(0., 0., 1)
    page.setParameter("energy_max", high - .001)
    settle()
    typed = changed[0], high - .001, False
    assert values() == typed
    before = len(searches)
    page.invoke("reflection-preview")
    settle()
    assert len(searches) == before == 1, "The same scan was searched twice"
    assert searches[0] is not threading.main_thread(), "The page waited for the search"
    page.setParameter("background_average", "first_frame")
    settle()
    page.invoke("return-to-map")
    settle()
    picture("3-map-after-range.png")
    page.invoke("reflection-preview")
    settle()
    page.setReferencePoint(3., 3., 1)
    page.invoke("update")
    settle()
    assert values() == typed, "A manual range was replaced"

    # The other quantity uses the same range and follows the chosen peak.
    page.setParameter("view", "rc_both")
    settle()
    assert values() == typed and page.snapshot["values"]["rc_feature"] == "track"
    page.invoke("return-to-map")
    settle()
    place = page._result["second"]["data"]["z_flat"]
    assert page._result["second"]["title"].count("Tracked RC peak position"), page._result["second"]["title"]
    assert np.nanmin(place) >= typed[0] and np.nanmax(place) <= typed[1] and .5 < np.isfinite(place).mean() < 1
    assert "Tracked" not in page._result["title"]
    button = lambda name: find("app_parameter_p2p_mode_" + name)
    assert button("range").property("checked") and not button("peak").property("checked")
    fixed = page._result["data"]["z_flat"].copy()
    button("peak").clicked.emit()
    settle()
    assert button("peak").property("checked") and "Tracked RC peak-to-peak" in page._result["title"], page._result["title"]
    assert np.array_equal(np.isfinite(page._result["data"]["z_flat"]), np.isfinite(page._result["second"]["data"]["z_flat"]))
    picture("3-tracked-maps.png")
    names = {Path(name).name for part in (page._result, page._result["second"]) for name in export_result(part, temp / "out")}
    window_text = "-".join(f"{edge:.6f}".rstrip("0") for edge in typed[:2])
    assert {f"{table.stem}_{kind}_{window_text}eV.csv" for kind in ("rc_p2p_tracked", "rc_position_tracked")} <= names, names
    button("range").clicked.emit()
    settle()
    assert np.array_equal(page._result["data"]["z_flat"], fixed)
    assert len(searches) == 1, "The page and the maps searched separately"

    # Every peak keeps its own range, also the changed one. A second click recommends it again.
    page.invoke("reflection-preview")
    settle()
    strong, = near(1.775)
    click(strong["energy"])
    settle()
    first = values()
    assert first[0] < 1.775 < first[1] < typed[0] + .02 and page.snapshot["values"]["track_energy"] == peaks.strongest(page._peaks["scan"], strong["peak"]), first
    weak, = weak_mark()
    click(weak["energy"])
    settle()
    assert values() == typed, (values(), typed)
    click(weak["energy"])
    settle()
    assert abs(values()[0] - low) < .002 and abs(values()[1] - high) < .002, values()
    page.setParameter("energy_min", typed[0])
    settle()
    typed = values()
    click(near(1.775)[0]["energy"])
    settle()
    assert values() == first

    # A click before the search has ended takes effect when it has. A range typed meanwhile wins.
    weak, = weak_mark()
    scan, page._peaks["scan"] = page._peaks["scan"], None
    click(weak["energy"])
    assert page._pending_mark and values() == first
    page.setParameter("energy_min", first[0] + .001)
    assert page._pending_mark is None
    page._peaks["scan"] = scan
    settle()
    assert values() == (first[0] + .001, first[1], False)

    # The ranges stay with the session of the scan. A typed range without a mark keeps the automatic position.
    from core.megasweep_store import load_session
    page._save()
    saved = load_session(page._session_directory, str(table), "Reflection")["values"]
    assert len(saved["peak_ranges"]) == 2 and saved["rc_feature"] == "track", saved
    assert "peak_ranges" not in page._effective_values()

    page.setPeakMarks(False)
    assert not page._marks and not page._canvas.figure.axes[1].texts and not page.snapshot["peakMarks"]
    page.setPeakMarks(True)
    assert page._marks
    # Peak and Dip in the RC feature say which side of the followed peak is marked. A click on a mark keeps this.
    weak, = weak_mark()
    click(weak["energy"])
    settle()
    page.setParameter("view", "rc_both")
    settle()
    chosen, places = page.snapshot["values"]["track_energy"], {}
    for feature, name in (("peak", "Peak"), ("dip", "Dip")):
        page.setParameter("rc_feature", feature)
        settle()
        assert page._marks and all(mark["dip"] == (feature == "dip") for mark in page._marks), page._marks
        ax = page._canvas.figure.axes[1]
        assert all(t.get_text().endswith(" dip") == (feature == "dip") for t in ax.texts), [t.get_text() for t in ax.texts]
        shown, = [t.get_text() for t in ax.get_legend().get_texts() if " at " in t.get_text()]
        assert shown.startswith(name + " at "), shown
        weak, = weak_mark()
        places[feature] = weak["energy"]
        click(weak["energy"])
        settle()
        assert page.snapshot["values"]["rc_feature"] == feature and page.snapshot["values"]["track_energy"] == chosen
        assert "sg_window" not in str([group for group in page.snapshot["parameterGroups"] if group["key"] == "peak_detection"])
    assert abs(places["peak"] - places["dip"]) > .0005, places
    page.setParameter("rc_feature", "track")
    settle()
    # A chosen peak that is not in the range is named as missing, on the spectra and on the map. No other one is shown.
    weak, = weak_mark()
    click(weak["energy"])
    settle()
    page.setParameter("view", "rc_both")
    page.setParameter("p2p_mode", "peak")
    page.setParameter("energy_min", 1.76)
    page.setParameter("energy_max", 1.79)
    settle()
    note = "The chosen peak was not found in this range"
    page.invoke("return-to-map")
    settle()
    assert page.snapshot["values"]["track_energy"] is not None and page.snapshot["status"] == note, page.snapshot["status"]
    for ax in page._pair_axes:
        assert [t.get_text().replace("\n", " ") for t in ax.texts] == [note]
    page.invoke("reflection-preview")
    settle()
    assert note in page._canvas.figure.axes[1].get_title(), page._canvas.figure.axes[1].get_title()
    # Without a clicked mark, Peak and Dip show the other side of the peak that the maps follow. Nothing is searched again.
    page.setParameter("energy_min", 1.82)
    page.setParameter("energy_max", 1.87)
    page.setParameter("track_energy", None)
    page.setParameter("rc_feature", "track")
    page.invoke("return-to-map")
    settle()
    before = len(searches)
    for feature in ("dip", "peak"):
        page.setParameter("rc_feature", feature)
        settle()
        assert f"Tracked RC {feature} position" in page._result["second"]["title"], page._result["second"]["title"]
    assert len(searches) == before
    # Another scan or no usable spectra: nothing is left over.
    engine.deleteLater()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
