"""New sample to published report in the real Quick shell, with isolated settings and a temporary NAS."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class QuickAutomaticReportTests(unittest.TestCase):
    def test_native_flow(self):
        with TemporaryDirectory() as folder:
            folder = str(Path(folder).resolve())  # macOS and Windows runners name it differently.
            env = dict(os.environ, LOCALAPPDATA=folder, HOME=folder, QT_QPA_PLATFORM="offscreen",
                       QT_QUICK_BACKEND="software", QT_QUICK_CONTROLS_STYLE="Basic",
                       MPLCONFIGDIR=folder, PYTHONIOENCODING="utf-8")
            proc = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_automatic_report", folder],
                                  env=env, capture_output=True, timeout=150)
            self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr).decode("utf-8", "replace"))


def exercise(temp):
    import socket
    import time
    from threading import Thread
    from unittest.mock import patch
    import numpy as np
    from PySide6.QtCore import QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from core.report import automatic, watch as watcher
    from core.report.library import ReportLibrary
    from tests.quick_drr_helpers import apply_self_background
    from tests.test_report_automatic import AutomaticReportTests
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface
    from ui_qt.quick.report_links import configuration_path

    app = QGuiApplication([])
    register_plot_surface()
    data, share = temp / "data", temp / "NAS" / "_dptk_reports"
    share.mkdir(parents=True)
    config = configuration_path()
    assert config.is_relative_to(temp)
    library = ReportLibrary(config)
    automatic.set_folders(library, data=[data])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        cfg = dict(library.config(), port=sock.getsockname()[1])
    config.write_text(json.dumps(cfg), encoding="utf-8")

    def sample(name, days=0):
        ref = data / name / "Initial Data" / "REF"
        ref.mkdir(parents=True)
        for detector, waves in (("760nmc_0.08sx25_TGonly_PIXIS", np.linspace(740., 780., 41)),
                                ("1100nmc_0.5sx4_TGonly_Andor_InGaAs", np.linspace(1080., 1120., 41))):
            gates = np.linspace(-2., 2., 9)
            signal = 130 + 15*gates[:, None] + 4*np.linspace(-1., 1., 41)[None, :]**2
            path = ref / f"{name}_p1_1.67KREF_{detector}.csv"
            np.savetxt(path, np.column_stack((np.zeros(9), gates, np.zeros(9), signal)), delimiter=",",
                       header="Vbg,Vtg,Vbias," + ",".join(map(str, waves)), comments="", encoding="utf-8")
            os.utime(path, (time.time() - days*86400,)*2)
        AutomaticReportTests.acquired(data / name, days)
        return data / name

    fresh, old, third = sample("YZ900"), sample("YZ300", 30), sample("YZ901")
    settings = QSettings(str(temp / "settings.ini"), QSettings.IniFormat)
    b = QuickApplicationBridge(settings=settings)
    with patch("ui_qt.quick.application_bridge.QuickApplicationBridge._deckcraft_start"):
        b.startServices()
    engine = QQmlApplicationEngine()
    messages = []
    engine.warnings.connect(lambda warnings: messages.extend(w.toString() for w in warnings))
    engine.setInitialProperties({"appBridge": b})
    engine.load(QUrl.fromLocalFile(str(Path("ui_qt/quick/qml/Application.qml").resolve())))
    assert engine.rootObjects(), messages
    window = engine.rootObjects()[0]
    window.setWidth(1400)
    note = window.findChild(QObject, "app_sample_report_note")
    action = window.findChild(QObject, "app_sample_report_action")

    def wait(check, limit=12):
        until = time.monotonic() + limit
        while time.monotonic() < until:
            app.processEvents()
            if check():
                return
            time.sleep(.01)
        raise AssertionError((b._status, b.snapshot.get("reportNote"), b._log[-6:]))

    def save(root, index=0):
        """An ordinary manual save, exactly as with the Save button."""
        source = sorted((root / "Initial Data" / "REF").glob("*.csv"))[index]
        b.selectFiles([QUrl.fromLocalFile(str(source))])
        wait(lambda: not b._busy)
        apply_self_background(b, wait)
        b.invoke("export")
        wait(lambda: not b._busy)

    def publish():
        """The background publisher, without its waiting times."""
        marker = config.with_name(watcher.MARKER_NAME)
        marker.write_text("a"*32, encoding="utf-8")
        with patch.object(watcher, "_POLL_SECONDS", 0), patch.object(automatic, "_RETRY_SECONDS", 0):
            thread = Thread(target=watcher.watch, args=(config, "a"*32))
            thread.start()
            wait(lambda: (share / "YZ900" / "report.json").exists())
            b._report_bridge.samples._notes.clear()

            def shown():
                b._report_bridge.samples._refresh()
                b._report_bridge.samples._notes.clear()
                return b.snapshot["reportNote"].startswith("Report published")
            try:
                wait(shown)
            finally:
                marker.unlink()
                thread.join()

    b.selectWorkflow("drr")
    b.setSourcePath(str(fresh))
    wait(lambda: "No complete DR/R result" in b.snapshot["reportNote"])
    assert not library.reports() and not (fresh / "Reports").exists()
    save(fresh)
    wait(lambda: b.snapshot["reportLinked"])
    rid, = library.reports()
    assert b.snapshot["reportNote"].startswith("Report on this PC · NAS reports folder not set"), b.snapshot["reportNote"]
    b.setNasReportsFolder(QUrl.fromLocalFile(str(share)))
    wait(lambda: b.snapshot["reportNote"] == "Waiting for NAS")
    publish()
    save(fresh, 1)
    catalog = fresh / "Reports" / "YZ900" / "YZ900 Report.assets" / "catalog.json"
    wait(lambda: {f["acquisition"]["detector"] for f in json.loads(catalog.read_bytes())["figures"]}
         == {"PIXIS", "Andor InGaAs"})
    wait(lambda: note.property("visible") and note.property("text") == b.snapshot["reportNote"])

    # An older sample only offers the button.
    b.setSourcePath(str(old))
    save(old)
    wait(lambda: "in 7 days" in b.snapshot["reportNote"])
    assert list(library.reports()) == [rid]
    wait(lambda: action.property("visible") and action.property("text") == "Create report")
    b.createSampleReport()
    wait(lambda: len(library.reports()) == 2 and b.snapshot["reportLinked"])
    b.unlinkSampleReport()
    wait(lambda: list(library.reports()) == [rid] and "unlinked" in b.snapshot["reportNote"])
    save(old, 1)
    wait(lambda: "unlinked" in b.snapshot["reportNote"])
    assert list(library.reports()) == [rid]

    # Off is remembered and creates nothing.
    assert b.automaticReports
    b.setAutomaticReports(False)
    b.setSourcePath(str(third))
    save(third)
    for _ in range(20):
        app.processEvents()
        time.sleep(.01)
    assert list(library.reports()) == [rid] and "are off" in b.snapshot["reportNote"], b.snapshot["reportNote"]
    settings.sync()
    assert not QuickApplicationBridge(settings=QSettings(str(temp / "settings.ini"), QSettings.IniFormat)).automaticReports
    b.setAutomaticReports(True)
    wait(lambda: len(library.reports()) == 2 and b.snapshot["reportLinked"])
    assert not messages, messages
    window.close()
    engine.deleteLater()
    app.processEvents()
    b.close()


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve())
