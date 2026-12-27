"""A click draws only the axes that changed. The page looks exactly as if all of it was drawn. Every name and value is made up."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


class PartialDrawTests(unittest.TestCase):
    def run_page(self, mode):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_partial_draw", folder, mode], cwd=ROOT,
                                    env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pl(self):
        self.run_page("PL")

    def test_reflection(self):
        self.run_page("Reflection")


def main(temp, mode):
    import time
    from matplotlib.backend_bases import MouseButton, MouseEvent
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from ui_qt.quick.megasweep_bridge import MegasweepBridge

    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    if mode == "PL":
        from tests.test_quick_megasweep_pl_page import write_scan
        table, references = write_scan(root / "megasweep" / "YZ900~pl~633nm_1uW~pa_PIXIS.csv"), []
    else:
        from tests.test_quick_megasweep_peaks import write_scan
        table, reference = write_scan(root)
        references = [str(reference)]
    page = MegasweepBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat), session_directory=temp / "sessions")
    if mode != "PL": page.setParameter("mode", mode)

    def settle():
        until, quiet = time.monotonic() + 60, 0
        while quiet < 5:
            assert time.monotonic() < until, page.snapshot["status"]
            app.processEvents()
            waiting = page.snapshot["busy"] or page._timer.isActive() or page._pending or page._canvas and page._canvas.backend._timer.isActive()
            quiet = 0 if waiting else quiet + 1
            time.sleep(.002)
        assert not page.snapshot["error"], page.snapshot["error"]
        assert not page._canvas.last_error, page._canvas.last_error

    def pixels():
        return np.asarray(page._canvas.buffer_rgba()).copy()

    def same(first, second, what):
        rows, columns = np.nonzero((first != second).any(axis=-1))
        assert not len(rows), f"{what}: {len(rows)} pixels differ, x {columns.min()}-{columns.max()}, y {rows.min()}-{rows.max()}"

    def check(what, partly=True, kept=True):
        """``partly``: some axes stay as they are. ``kept``: none is made anew."""
        page_axes, count, draws = list(page._canvas.figure.axes), page._canvas.parts.count, page._canvas.draw_count
        yield
        settle()
        figure, seen = page._canvas.figure, pixels()
        if kept: assert figure.axes == page_axes, what
        if partly: assert page._canvas.parts.count > count, what + ": the whole page was drawn"
        assert page._canvas.draw_count - draws <= 2, (what, page._canvas.draw_count - draws)
        engine = figure.get_layout_engine()
        figure.set_layout_engine("none")
        page._canvas.draw()
        figure.set_layout_engine(engine)
        same(seen, pixels(), what + ", the whole page in this layout")
        for _ in range(3): page._canvas.draw_idle(); settle()
        seen = pixels()
        page._drawn = None, None
        page._render()
        for _ in range(3): page._canvas.draw_idle(); settle()
        same(seen, pixels(), what + ", the page made anew")

    def act(what, action, **expected):
        steps = check(what, **expected)
        next(steps)
        action()
        next(steps, None)

    def click(ax, fx, fy):
        px, py = ax.transAxes.transform((fx, fy))
        for kind in ("button_press_event", "button_release_event"):
            page._canvas.callbacks.process(kind, MouseEvent(kind, page._canvas, px, py, MouseButton.LEFT))

    page._need_canvas()
    page.selectFiles([str(table)])
    if references: page._background_accepted("drr", references)
    page._canvas.set_logical_size(1450, 800)
    settle()
    if page._state["values"]["view"] != "slice": page.setParameter("view", "slice"); settle()
    page.setParameter("ratio", .8); settle()
    for _ in range(3): page._canvas.draw_idle(); settle()
    assert page._point is not None and page._point["colors"].room, "The page with all its parts"

    cut, maps = (lambda: page._canvas.figure.axes[0]), (lambda: page._cut_map.axes[0])
    for spot in ((.5, .2), (.5, .8), (.5, .45)): act(f"Point on the cut {spot}", lambda: click(cut(), *spot))
    for spot in ((.2, .3), (.8, .7)): act(f"Map {spot}", lambda: click(maps(), *spot), partly=False)
    for action in ("slice-previous", "slice-next"): act(action, lambda: page.invoke(action), partly=False)
    act("Map, the same cut", lambda: click(maps(), .8, .2))
    limits = page._canvas.figure.axes[0].collections[0].get_clim()
    page.setParameter("color_auto", False); settle()
    act("Typed limit", lambda: page.setParameter("vmax", .7 * limits[1]))
    act("Automatic colors", lambda: page.setParameter("color_auto", True))
    act("Limits of the colors", lambda: page.applyMapLimits([dict(key="color_auto", automatic=False, low=limits[0], high=.8 * limits[1])]))
    act("Color map", lambda: page.setParameter("cmap", "RdBu"))
    if mode == "PL":
        act("Logarithmic", lambda: page.setParameter("color_log", True), partly=False)
        act("Logarithmic, map", lambda: click(maps(), .3, .3), partly=False)
        act("Linear", lambda: page.setParameter("color_log", False), partly=False)
    act("Energies", lambda: page.applyMapLimits([dict(key="x_auto", automatic=False, low=1.65, high=1.71)]), partly=False)
    act("Energies, step", lambda: page.invoke("slice-previous"), partly=False)
    act("All energies", lambda: page.applyMapLimits([dict(key="x_auto", automatic=True, low=0, high=1)]), partly=False)
    act("Heights of each cut", lambda: page.applyMapLimits([dict(key="y_auto", automatic=True, low=0, high=1)]), partly=False)
    act("Other fixed axis", lambda: page.setParameter("cut_type", "y"), partly=False)
    act("Second derivative", lambda: page.setParameter("derivative", "second_derivative"), partly=False)
    act("Spectrum", lambda: page.setParameter("derivative", "spectrum"), partly=False)
    act("Doping and E-field", lambda: page.setCoordinates(True), partly=False)
    act("Doping, map", lambda: click(maps(), .5, .55), partly=False)
    act("Doping, step", lambda: page.invoke("slice-next"), partly=False)
    act("Gates", lambda: page.setCoordinates(False), partly=False)
    act("Range of the map", lambda: page.setParameter("energy_min", 1.66), partly=False, kept=mode != "PL")  # PL shows both maps then.
    act("Another range", lambda: page.setParameter("energy_max", 1.72), partly=False)
    act("Both maps", lambda: click(maps(), .3, .6), partly=False)
    act("No marks", lambda: page.setPeakMarks(False))
    act("Marks", lambda: page.setPeakMarks(True))
    page.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2])
