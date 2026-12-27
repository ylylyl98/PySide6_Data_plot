"""Exercise the real Quick shell and report listener with isolated settings."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class QuickReportTests(unittest.TestCase):
    def test_native_report(self):
        with TemporaryDirectory() as folder:
            env = dict(os.environ, LOCALAPPDATA=folder, QT_QPA_PLATFORM="offscreen",
                       QT_QUICK_BACKEND="software", QT_QUICK_CONTROLS_STYLE="Basic",
                       MPLCONFIGDIR=folder, PYTHONIOENCODING="utf-8")
            proc = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_report", folder],
                                  env=env, capture_output=True, timeout=150)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


def exercise(temp):
    import json
    import socket
    import time
    from http.client import HTTPConnection
    import numpy as np
    from PIL import Image
    from PySide6.QtCore import QMetaObject, QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface
    from ui_qt.quick.report_links import configuration_path

    app = QGuiApplication([])
    register_plot_surface()
    root, output = temp / "YZ98001", temp / "Demo report"
    root.mkdir()
    output.mkdir()
    config = configuration_path()
    assert config.is_relative_to(temp)
    config.parent.mkdir(exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config.write_text(json.dumps(dict(port=port, figures={})), encoding="utf-8")
    b = QuickApplicationBridge(settings=QSettings(str(temp / "settings.ini"), QSettings.IniFormat))
    prompts = []
    b.reportFolderRequested.connect(lambda folder, start: prompts.append(folder))
    url = QUrl.fromLocalFile(str(root))
    b.setSourcePath(str(root))
    b.acceptFolder("drr", "source-folder", url)
    assert not prompts
    b.acceptFolder("pl", "source-folder", url)
    assert prompts == [str(root)]
    b.linkReportFolder(prompts[0], QUrl.fromLocalFile(str(output)))
    report = b._report_bridge

    def wait(check):
        until = time.monotonic() + 25
        while time.monotonic() < until:
            app.processEvents()
            if check():
                return
            time.sleep(.01)
        raise AssertionError((b._status, report.snapshot.get("status")))

    wait(lambda: not report.snapshot["busy"])
    assert report.snapshot["ready"] and not report.snapshot["error"], report.snapshot
    b.acceptFolder("pl", "source-folder", url)
    assert len(prompts) == 1
    assert b.snapshot["workflow"] == "pl" and b.snapshot["reportLinked"]
    assert (output / "YZ98001 Report.html").is_file()
    source = root / "YZ98001_pa_3.6KPL_660nmc_TGonly.csv"
    waves, gates = np.linspace(630., 690., 41), np.linspace(-2., 2., 9)
    signal = 130 + 15*gates[:, None] + 4*np.linspace(-1., 1., 41)[None, :]**2
    np.savetxt(source, np.column_stack((np.zeros(9), gates, np.zeros(9), signal)),
               delimiter=",", header="Vbg,Vtg,Vbias," + ",".join(map(str, waves)), comments="", encoding="utf-8")
    b.openFile(QUrl.fromLocalFile(str(source)))
    wait(lambda: not b._busy)
    assert b.snapshot["canExport"], b._status
    b.invoke("export")
    wait(lambda: not b._busy and not report.snapshot["busy"])
    assert len(report.snapshot["figures"]) == 2, (report.snapshot, b._log)
    links = json.loads(config.read_bytes())["figures"]
    assert len(links) == 2
    token = next(k for k, v in links.items() if v["png"].endswith("_log.png"))
    conn = HTTPConnection("127.0.0.1", port, timeout=4)
    conn.request("POST", "/open", token, {"Origin": "null", "Content-Type": "text/plain"})
    assert conn.getresponse().status == 202
    conn.close()
    wait(lambda: b._report_token == token and not b._busy)
    assert b._ppt_record.role == "log"
    assert b._pl_display.setNumber("axis.xmin", "1.86")
    b.invoke("export")
    wait(lambda: not b._busy)
    content = json.loads((output / "YZ98001 Report.assets/catalog.json").read_bytes())
    assert sorted(len(f["versions"]) for f in content["figures"]) == [1, 2], b._status
    assert len(list((root / "Processed Data/PL").glob("*.dat"))) == 1

    for key, folder in (("cmp", "Compare"), ("power", "Power Dependence"), ("mcd", "MCD"),
                        ("mcd_peak_shift", "MCD Peak Shift"), ("shg", "SHG"), ("megasweep", "Megasweep")):
        b.selectWorkflow(key)
        image = root / "Processed Data" / folder / "YZ98001_pa.png"
        image.parent.mkdir(exist_ok=True, parents=True)
        if key == "mcd_peak_shift":
            image = image.with_suffix(".csv")
            image.write_text("B_T,E_peak_eV\n1,1.620\n", encoding="utf-8")
            image.with_suffix(".metadata.json").write_text(json.dumps(dict(
                workflow=folder, output=image.name, source_descriptor=dict(filename="YZ98001_pa.csv"))), encoding="utf-8")
        else:
            Image.new("RGB", (12, 10), "navy").save(image)
        count = len(report.snapshot["figures"])
        b.workflowBridge.exportCompleted.emit(str(root), [str(image)])
        wait(lambda: not report.snapshot["busy"])
        assert len(report.snapshot["figures"]) == count + 1, (key, b._status, report.snapshot["status"])
    assert len(prompts) == 1

    # Follow an actual Peak Shift PNG from its native export, through the
    # HTML link listener and back to that exact selection on the same page.
    b.selectWorkflow("mcd_peak_shift")
    peak = b.workflowBridge
    source = root / "mcd" / "YZ98001_pa.csv"
    source.parent.mkdir(exist_ok=True)
    import csv
    energy = np.linspace(1.6, 1.8, 151)
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["B_T", "angle_deg", *list(1239.841984 / energy)])
        for field in np.r_[np.linspace(-1, 1, 9), np.linspace(.75, -1, 8)]:
            for angle, sign in ((90, -1), (0, 1)):
                values = 10000 + 1800*np.exp(-((energy-1.68-sign*.001*field)/.008)**2)
                writer.writerow([field, angle, *(values + 350*np.exp(-((energy-1.75)/.012)**2))])
    peak.setExperimentFolder(str(root))
    peak.openFiles("sources", [str(source)])
    wait(lambda: peak.snapshot["canExport"] and peak._peak_selected)
    peak.setParameter("resultMode", "Single peak shift")
    peak.setParameter("peakDisplay", "Absolute E")
    selection = peak._peak_selected
    count = len(report.snapshot["figures"])
    peak.invoke("export")
    wait(lambda: bool(peak._result_paths) and not report.snapshot["busy"])
    assert len(report.snapshot["figures"]) == count + 1, report.snapshot["status"]
    png = Path(peak._result_paths[2])
    binding = json.loads(config.read_bytes())["figures"]
    token = next(k for k,v in binding.items() if v["png"] == str(png))
    page = (output / "YZ98001 Report.html").read_text(encoding="utf-8")
    assert token in page and "tablePreview" not in page
    peak.setParameter("peakDisplay", "Delta E")
    b.selectWorkflow("pl")
    conn = HTTPConnection("127.0.0.1", port, timeout=4)
    conn.request("POST", "/open", token, {"Origin": "null", "Content-Type": "text/plain"})
    assert conn.getresponse().status == 202
    conn.close()
    wait(lambda: b.snapshot["workflow"] == "mcd_peak_shift" and report.editing and peak.snapshot["canExport"])
    assert peak._peak_selected == selection and peak._values["peakDisplay"] == "Absolute E"
    assert peak._values["peakPanel"] == "result" and peak._sheet == ""
    assert peak._source == str(source)

    b.selectWorkflow("report")
    wait(lambda: not report.snapshot["busy"])
    engine = QQmlApplicationEngine()
    messages = []
    engine.warnings.connect(lambda warnings: messages.extend(w.toString() for w in warnings))
    engine.setInitialProperties({"appBridge": b})
    engine.load(QUrl.fromLocalFile(str(Path("ui_qt/quick/qml/Application.qml").resolve())))
    assert engine.rootObjects(), messages
    window = engine.rootObjects()[0]
    wait(lambda: window.findChild(QObject, "quick_report_workspace") is not None)
    from unittest.mock import patch
    from core.report.nas import configure
    from core.report.watch import STATUS_NAME
    rid = report.snapshot["reportId"]
    target = temp / "NAS" / "YZ98001"
    assert not report.snapshot["nasLinked"]
    configure(config, rid, target)
    config.with_name(STATUS_NAME).write_text(json.dumps({"reports": {rid: {"nas": {
        "revision": 9, "last_success_utc": "2026-12-18T08:00:00+00:00"}}}}), encoding="utf-8")
    report.act("select", dict(id=rid))
    wait(lambda: not report.snapshot["busy"] and report.snapshot["nasLinked"])
    wait(lambda: "revision 9" in window.findChild(QObject, "report_nas_status").property("text"))
    with patch("ui_qt.quick.report_bridge.QDesktopServices.openUrl", return_value=True) as opened:
        report.act("open-nas", {})
        opened.assert_called_once_with(QUrl.fromLocalFile(str(target / "index.html")))
    from ui_qt.quick.report_bridge import nas_report_url
    custom = nas_report_url({"site_url": "https://example.org/reports/"}, "A #测%")
    assert bytes(custom.toEncoded()) == b"https://example.org/reports/#A%20%23%E6%B5%8B%25"
    toggle = window.findChild(QObject, "report_nas_html")
    assert toggle.property("checked")
    with patch("ui_qt.quick.report_background.ReportBackground.start") as start:
        report.act("nas-html", {"enabled": False})
        wait(lambda: not report.snapshot["busy"])
        start.assert_called_once()
    assert not report.snapshot["nasHtml"] and not toggle.property("checked")
    assert not report.library.reports()[rid]["nas"]["publish_html"]
    configure(config, rid, None)
    b.selectWorkflow("pl")
    wait(lambda: window.findChild(QObject, "app_open_report").property("text") == "Open report")
    assert not messages, messages
    second = temp / "Second device"
    second.mkdir()
    b.acceptFolder("pl", "source-folder", QUrl.fromLocalFile(str(second)))
    picker = window.findChild(QObject, "app_report_folder_dialog")
    wait(lambda: picker.property("visible"))
    assert Path(picker.property("experiment")) == second
    assert Path(picker.property("currentFolder").toLocalFile()) == output.parent
    QMetaObject.invokeMethod(picker, "reject")
    wait(lambda: not picker.property("visible"))
    assert not b.snapshot["reportLinked"] and b.snapshot["workflow"] == "pl"
    b.acceptFolder("pl", "source-folder", url)
    wait(lambda: b.snapshot["reportLinked"])
    assert len(prompts) == 2 and not picker.property("visible")
    window.close()
    engine.deleteLater()
    app.processEvents()
    b.close()


if __name__ == "__main__":
    exercise(Path(sys.argv[1]))
