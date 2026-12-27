"""The Megasweep page and its file lists during a running measurement. Every name and value is made up."""
from collections import Counter
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib

from tests.test_quick_megasweep_gate_maps import write_scan

ROOT = Path(__file__).resolve().parents[1]


class MegasweepRefreshTests(unittest.TestCase):
    def run_part(self, part):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder,
                               XDG_CONFIG_HOME=folder, XDG_CACHE_HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_refresh", folder, part],
                                    cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_log_messages_and_colors_leave_the_plot_alone(self):
        self.run_part("page")

    def test_the_scan_list_changes_only_for_a_new_scan(self):
        self.run_part("list")

    def test_the_reference_list_takes_new_files_without_a_busy_state(self):
        self.run_part("references")


def main(temp, part):
    import time
    from PySide6.QtCore import QMetaObject, QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from core import megasweep_catalog
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.figure_canvas import QuickFigureCanvas
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    started = time.monotonic()

    def report(step):
        print(f"{time.monotonic() - started:7.1f} s  {step}", flush=True)
    counts = Counter()

    def counted(owner, name):
        original = getattr(owner, name)

        def wrapper(*args, **kwargs):
            counts[name] += 1
            return original(*args, **kwargs)
        setattr(owner, name, wrapper)
    counted(MegasweepBridge, "_load")
    counted(MegasweepBridge, "_render")
    counted(QuickFigureCanvas, "draw")
    counted(megasweep_catalog, "scan")

    root = (temp / "data" / "YZ900").resolve()
    tables = write_scan(root)
    scans = root / "megasweep"
    name = "YZ900~tg-8to+7x6_bg-8to+7x7~{}.csv"
    for index in range(30):
        shutil.copy(tables["PIXIS"], scans / name.format(f"old{index:02d}"))
    bridge = QuickApplicationBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat))
    register_plot_surface()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"appBridge": bridge})
    engine.load(QUrl.fromLocalFile(str(ROOT / "ui_qt/quick/qml/Application.qml")))
    window = engine.rootObjects()[0]
    window.setWidth(1300)
    window.setHeight(850)

    def spin(seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            app.processEvents()
            time.sleep(.004)

    def wait(done, label, state=lambda: ""):
        until = time.monotonic() + 40
        while not done():
            assert time.monotonic() < until, (label, state())
            app.processEvents()
            time.sleep(.004)
        report(label)

    def find(name):
        def walk(item):
            if item.objectName() == name:
                return item
            return next(filter(None, map(walk, item.childItems())), None)
        return walk(window.contentItem()) or window.findChild(QObject, name)

    bridge.selectWorkflow("megasweep")
    page, catalog = bridge.workflowBridge, bridge.sourceCatalogBridge
    if part == "references":
        page.setParameter("mode", "Reflection")
    bridge.setSourcePath(str(root))
    page.selectFiles([str(tables["PIXIS"])])
    wait(lambda: not page.snapshot["busy"] and not page._timer.isActive(), "analysis")
    spin(.5)

    def drawn():
        return {name: counts[name] for name in ("_load", "_render", "draw")}

    def layout():
        """The height of the plot, and of everything around it that can take room from it."""
        found = {}

        def walk(item, path):
            for index, child in enumerate(item.childItems()):
                name = child.objectName() or f"{child.metaObject().className().split('_QML')[0]}{index}"
                if child.isVisible() and child.height() and len(path) < 3:
                    found["/".join((*path, name))] = (round(child.y()), round(child.height()))
                    walk(child, (*path, name))
        walk(find("quick_megasweep_workspace"), ())
        for name in ("app_bottom_panel", "megasweep_coordinate_limits_bar", "megasweep_color_limits_bar", "megasweep_summary",
                     "megasweep_status", "megasweep_progress", "megasweep_cancel"):
            item = find(name)
            found[name] = item is not None and item.isVisible() and round(item.height())
        return found

    def stays(action, label):
        """The plot keeps its height from the action until its result is drawn."""
        surface = find("megasweep_plot_surface")
        height, before = surface.height(), layout()
        action()
        until, seen = time.monotonic() + .3, []
        while time.monotonic() < until or page.snapshot["busy"] or page._timer.isActive():
            app.processEvents()
            if surface.height() != height and surface.height() not in [entry[0] for entry in seen]:
                now = layout()
                seen.append((surface.height(), page.snapshot["status"],
                             {name: (before.get(name), now.get(name)) for name in {**before, **now} if before.get(name) != now.get(name)}))
            time.sleep(.002)
        assert not page.snapshot["error"], page.snapshot["error"]
        assert not seen, (label, dict(plot=height, window=(window.width(), window.height())), seen)
        report(label)

    if part == "page":
        surface = find("megasweep_plot_surface")
        page._canvas.figure.axes[0].set_xlim(-3, 3)
        page._canvas.draw_idle()
        spin(.3)
        axes, height = page._canvas.figure.axes[0], surface.height()
        changes = []
        page.snapshotChanged.connect(lambda: changes.append("page"))
        counts.clear()
        for shown in (False, True):
            if shown:
                bridge.invoke("toggle-log")
                spin(.5)
                counts.clear()
                height = surface.height()
            path = find("app_source_path")
            path.setProperty("text", "half a pa")
            for index in range(25):
                bridge._message(f"Saved result {index} " + "of a group with a long name " * (index % 9))
                spin(.02)
                assert surface.height() == height, (surface.height(), height)
            assert not any(drawn().values()) and not changes, (counts, changes)
            assert path.property("text") == "half a pa"
        # The log keeps the lines being read in place. Its end follows new lines.
        body = next(item for item in window.findChildren(QObject, "app_panel_text") if item.isVisible())
        view = body.parentItem()
        while "Flickable" not in view.metaObject().className():
            view = view.parentItem()

        def end():
            return view.property("contentHeight") - view.height()

        def at_end():
            return end() > 100 and abs(view.property("contentY") - end()) < 2
        wait(at_end, "end of the log", lambda: (view.property("contentY"), end()))
        # A new line never shows the start of the log, not even for a moment.
        for index in range(5):
            bridge._message(f"another line {index}")
            assert at_end(), (view.property("contentY"), end())
            spin(.02)
        view.setProperty("contentY", 40.)
        bridge._message("one more line")
        spin(.1)
        assert view.property("contentY") == 40.
        assert body.property("text").endswith("one more line")
        # A log at its limit loses its first lines.
        view.setProperty("contentY", end())
        for index in range(320):
            bridge._message(f"line {index}")
        wait(lambda: at_end() and body.property("text").count("\n") == 299 and body.property("text").endswith("line 319"),
             "end of a full log", lambda: (view.property("contentY"), end(), body.property("text").count("\n")))
        # The same colors draw nothing, and others keep the zoom.
        counts.clear()
        page.setPalette(dict(page._palette))
        spin(.1)
        assert not any(drawn().values()), counts
        page.setPalette({"inset": "#101820", "text": "#f0f0f0"})
        spin(.2)
        assert drawn() == {"_load": 0, "_render": 0, "draw": 1}, counts
        assert page._canvas.figure.axes[0] is axes and axes.get_xlim() == (-3, 3)
        # A calculation does not move the plot either. On a slow computer the page is drawn in the meantime.
        from core.megasweep import workflow
        analyze = workflow.analyze

        def slowly(*args, **kwargs):
            time.sleep(.25)
            return analyze(*args, **kwargs)
        workflow.analyze = slowly
        for width in (1300, 1000, 860):
            window.setWidth(width)
            page.setParameter("view", "intensity")
            wait(lambda: page._current(), f"map at width {width}")
            spin(.3)
            stays(lambda: page.invoke("update"), f"update of a map at width {width}")
            page.setParameter("view", "slice")
            wait(lambda: page._current(), f"cut at width {width}")
            page.setParameter("cut_type", "x")
            page.setParameter("cut_value", -5.)
            wait(lambda: page._current(), f"cut at BG at width {width}")
            spin(.3)
            for step in range(3):
                stays(lambda: page.invoke("slice-next"), f"step {step} of a cut at width {width}")
        # The number and the picture of a cut agree, also when changes otherwise wait for Update.
        page.setParameter("auto_update", False)
        page.setParameter("cut_value", -8.)
        wait(lambda: page._current(), "typed value without Auto Update")
        assert page._result["data"]["c_value_used"] == -8.
        page.setParameter("cut_type", "y")
        wait(lambda: page._current(), "fixed axis without Auto Update")
        assert page._result["data"]["c_value_used"] == page.snapshot["values"]["cut_value"]
        page.setParameter("epsilon", .2)
        spin(.5)
        assert not page._current()

    if part == "list":
        # On Windows a watched folder tells of new and removed files only, and an open file is listed with its former size.
        catalog._watcher.directoryChanged.disconnect()
        names = {}

        def windows(path):
            now = sorted(os.listdir(path))
            if names.get(path) != now:
                names[path] = now
                catalog._directory_changed(path)
        catalog._watcher.directoryChanged.connect(windows)
        open_files, scandir = {}, megasweep_catalog.source_paths

        def listed(*args, stats=None, **kwargs):
            for path in scandir(*args, stats=stats, **kwargs):
                if stats is not None and path.name in open_files:
                    stats[path] = open_files[path.name] = open_files[path.name] or stats[path]
                yield path
        megasweep_catalog.source_paths = listed
        resets, inserted, changed, messages = [], [], [], []
        # A chosen cut stays as it is, whatever the folder does.
        page.setParameter("view", "slice")
        page.setParameter("cut_type", "x")
        page.setParameter("cut_value", 4.)
        wait(lambda: not page.snapshot["busy"] and not page._timer.isActive(), "cut")
        values = page.snapshot["values"]

        def opened():
            page.invoke("select-files")
            wait(lambda: not catalog._busy and not catalog._watch_probe_running
                 and not catalog._watch_timer.isActive(), "list")
            spin(.2)
        opened()
        view = find("source_catalog_files")
        view.setProperty("contentY", 400.)
        spin(.2)
        catalog.filesModel.modelReset.connect(lambda: resets.append(1))
        catalog.filesModel.rowsInserted.connect(lambda parent, first, last: inserted.append(last - first + 1))
        catalog.snapshotChanged.connect(lambda: changed.append(catalog.snapshot["status"]))
        bridge._source_catalog.statusMessage.connect(messages.append)
        counts.clear()
        catalog._watch_settle_ms = 500

        def seen():
            return resets, inserted, changed, messages

        def settle(action, times, pause=.45):
            for _ in range(times):
                action()
                spin(pause)
                assert not catalog.snapshot["busy"]
            spin(1.2)
        settle(lambda: (root / "Initial Data" / "REF" / f"YZ900_point_{time.monotonic_ns()}.csv").write_text(
            "Vbg,730,731\n0,1,2\n", encoding="utf-8"), 4)
        with tables["PIXIS"].open("a", encoding="utf-8") as stream:
            line = tables["PIXIS"].read_text(encoding="utf-8").splitlines()[-1]
            settle(lambda: (stream.write(line + "\n"), stream.flush()), 4)
        assert not any(seen()) and not counts["scan"], (seen(), counts)
        # A single sweep is looked at once, and nothing on the screen changes.
        (scans / "YZ900_single_sweep.csv").write_text(
            "Vbg_set,Vtg_set,730,731\n" + "".join(f"{i},0,1,2\n" for i in range(9)), encoding="utf-8")
        spin(2)
        assert counts["scan"] == 1 and not any(seen()), (seen(), counts)
        # A new scan is one new row.
        top, rows = view.property("contentY"), [row["id"] for row in catalog.filesModel.rows]
        shutil.copy(tables["PIXIS"], scans / name.format("new"))
        wait(lambda: inserted, "new scan")
        spin(1.)
        assert (len(resets), inserted, len(changed), messages) == (0, [1], 1, []), seen()
        assert [row["id"] for row in catalog.filesModel.rows if row["name"] != name.format("new")] == rows
        shift = view.property("contentY") - top
        assert abs(shift) < 1 or shift > 40, shift  # The rows on the screen stay there.
        # Another one has only just begun. It joins the list as soon as its points show a map.
        lines = tables["PIXIS"].read_text(encoding="utf-8").splitlines(keepends=True)
        open_files["YZ900_running.csv"] = None
        with (scans / "YZ900_running.csv").open("w", encoding="utf-8") as stream:
            for line in lines[:4]:
                stream.write(line)
            stream.flush()
            spin(1.5)
            assert inserted == [1], inserted
            for line in lines[4:16]:
                stream.write(line)
                stream.flush()
                spin(.3)

            def state():
                path = scans / "YZ900_running.csv"
                return dict(inserted=inserted, counts=dict(counts), rows=[(row["name"], row["kind"], row["size"]) for row in catalog._undecided()],
                            size=path.stat().st_size, signature=[row for row in catalog._watch_signature or () if "running" in row[0]],
                            busy=catalog._busy, probe=catalog._watch_probe_running, timer=catalog._watch_timer.isActive(),
                            growth=catalog._growth_timer.isActive(), directories=len(catalog._watcher.directories()))
            wait(lambda: inserted == [1, 1], "running scan, still open", state)
        del open_files["YZ900_running.csv"]
        assert not resets and not messages
        # All tables are listed on request, also those that came in the meantime.
        catalog.setParameter("megasweepType", "All")
        wait(lambda: sum(row["name"].startswith("YZ900_point_") for row in catalog.filesModel.rows) == 4, "all tables")
        catalog.setParameter("megasweepType", "Optical")
        spin(1.)
        # The closed list leaves the disk alone, and the next opening shows the newest scan first.
        QMetaObject.invokeMethod(find("quick_source_catalog"), "reject")
        spin(.2)
        counts.clear()
        shutil.copy(tables["PIXIS"], scans / name.format("latest"))
        os.utime(scans / name.format("latest"), (time.time() + 60,) * 2)
        spin(1.)
        assert not counts["scan"] and not catalog._watcher.directories()
        opened()
        assert catalog.filesModel.rows[0]["name"] == name.format("latest")
        assert page.snapshot["values"] == values
        assert not any(drawn().values()), counts

    if part == "references":
        page.setParameter("background_role", "n")
        page.invoke("choose-background")
        references = page.backgroundSelectionBridge

        def idle():
            return not references._busy and not references.snapshot["busy"] and not references._watch_timer.isActive()
        wait(idle, "references")
        count = references.filesModel.rowCount()
        assert count, references.snapshot
        page.snapshotChanged.connect(lambda: counts.update(["page"]))
        busy, resets = [], []
        references.snapshotChanged.connect(lambda: busy.append(references.snapshot["busy"]))
        references.filesModel.modelReset.connect(lambda: resets.append(1))
        counts.clear()
        for index in range(3):
            shutil.copy(tables["PIXIS"], scans / name.format(f"other{index}"))
            spin(.6)
        spin(1.)
        assert references.filesModel.rowCount() == count and not any(busy) and not resets, (busy, resets)
        reference = next((root / "Initial Data" / "REF").glob("*Nback*PIXIS.csv"))
        shutil.copy(reference, reference.with_name(reference.name.replace("Nback", "Nback2")))
        wait(lambda: references.filesModel.rowCount() == count + 1, "new reference")
        wait(idle, "references")
        assert not any(busy), busy
        assert not any(drawn().values()) and not counts["page"], counts
        page.restBackgroundList()
        assert not references._watcher.directories()

    engine.deleteLater()
    app.processEvents()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
