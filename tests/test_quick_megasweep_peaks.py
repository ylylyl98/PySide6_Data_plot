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
    with path.open("w", newline="") as stream:
        rows = csv.writer(stream)
        rows.writerow(["Vbg_axis_a_set", "Vtg_axis_b_set", "Vbg_set", "Vtg_set", *waves])
        for bg in GATES:
            for tg in GATES:
                rc = (.3 + .01 * bg) * line(1.775, .006, .4) + .03 * line(moving(bg, tg), .004, np.pi / 2) + noise.normal(0, .001, len(ENERGY))
                rows.writerow([bg, tg, bg, tg, *np.round(lamp * (1 + rc), 3)])
    reference = references / "YZ900_pa_760nm_0.1sx20_Nback_PIXIS.csv"
    with reference.open("w", newline="") as stream:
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
    import time
    from matplotlib.backend_bases import MouseButton, MouseEvent
    from PySide6.QtCore import QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from core.megasweep import peaks
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table, reference = write_scan(root)
    searches, original = [], peaks.track_peaks
    peaks.track_peaks = lambda *a, **k: searches.append(1) or original(*a, **k)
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
    near = lambda energy: [m for m in page._marks if abs(m["center"] - energy) < .003]
    weak, = near(moving(0, 0))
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

    # Another frame marks other places and keeps the range, and so do a new background and Update.
    page.setReferencePoint(6., 6., 1)
    assert near(moving(6, 6)) and not near(moving(0, 0)) and values() == (low, high, False)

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

    # The other quantity uses the same range.
    page.setParameter("view", "rc_peak")
    settle()
    assert values() == typed

    # A click before the search has ended takes effect when it has. A range typed meanwhile wins.
    page._show_marks = True
    if not page.snapshot["reflectionPreviewVisible"]:
        page.invoke("reflection-preview")
        settle()
    page.setReferencePoint(0., 0., 1)
    weak, = near(moving(0, 0))
    scan, page._peaks["scan"] = page._peaks["scan"], None
    click(weak["energy"])
    assert page._pending_mark and values() == typed
    page.setParameter("energy_min", typed[0] + .001)
    assert page._pending_mark is None
    page._peaks["scan"] = scan
    settle()
    assert values() == (typed[0] + .001, typed[1], False)

    page.setPeakMarks(False)
    assert not page._marks and not page._canvas.figure.axes[1].texts and not page.snapshot["peakMarks"]
    page.setPeakMarks(True)
    assert page._marks
    # Another scan or no usable spectra: nothing is left over.
    engine.deleteLater()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
