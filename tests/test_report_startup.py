"""Report service startup in an isolated Quick shell with temporary local bindings."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class ReportStartupTests(unittest.TestCase):
    def test_serial_background_catch_up(self):
        with TemporaryDirectory() as folder:
            env = dict(os.environ, LOCALAPPDATA=folder, MPLCONFIGDIR=folder, QT_QPA_PLATFORM="offscreen",
                       QT_QUICK_BACKEND="software", PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-m", "tests.test_report_startup", folder],
                                    env=env, capture_output=True, timeout=40)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_html_name_is_local(self):
        from ui_qt.quick.report_bridge import report_html
        with TemporaryDirectory() as folder:
            info = dict(output=folder, device="YZ301")
            self.assertEqual(report_html(info), Path(folder) / "YZ301 Report.html")
            for name in (None, "", "../other.html", r"sub\other.html", "x.exe", "C:other.html", "//host/x.html"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    report_html(dict(info, legacy_html=name))


def exercise(temp):
    import json
    import socket
    import threading
    import time
    from unittest.mock import Mock, patch
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QDesktopServices, QGuiApplication
    from core.report.project import Report
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.report_links import configuration_path

    app = QGuiApplication([])
    config = configuration_path()
    assert config.is_relative_to(temp)
    config.parent.mkdir(exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    reports = {}
    for device in ("Missing", "Disabled", "Editing", "YZ301", "Other"):
        root = temp / device
        root.mkdir()
        report = Report(temp / "Reports" / device, device)
        report.publish()
        reports[report.id] = dict(root=str(root), device=device, title=device,
                                  output=str(report.folder), auto=device != "Disabled")
    missing, disabled, editing, selected, other = reports
    reports[selected]["legacy_html"] = "YZ301 DRR Report.html"
    legacy = Path(reports[selected]["output"]) / reports[selected]["legacy_html"]
    legacy.write_text("report", encoding="utf-8")
    cfg = dict(port=port, reports=reports, figures={})
    config.write_text(json.dumps(cfg), encoding="utf-8")

    b = QuickApplicationBridge(settings=QSettings(str(temp / "test.ini"), QSettings.IniFormat))
    b._ensure_update_bridge = Mock()
    b._ppt_start = b._deckcraft_start = Mock()
    prompts = []
    b.reportFolderRequested.connect(lambda *args: prompts.append(args))
    b.setSourcePath(reports[selected]["root"])
    bridge = b._reports()
    bridge.editing = (editing, "cmp", "figure")
    entered, release = threading.Event(), threading.Event()
    calls = []
    original = bridge.library.run

    def run(action, rid, payload, **kwargs):
        calls.append((action, rid, threading.get_ident()))
        if action != "startup":
            return original(action, rid, payload, **kwargs)
        assert payload == {}
        if rid == missing:
            entered.set()
            assert release.wait(5)
            raise FileNotFoundError("Offline folder")
        # Simulate a successful library transaction that enrolled a new token.
        if rid == selected:
            cfg["figures"]["a"*64] = {"kind":"cmp"}
            config.write_text(json.dumps(cfg), encoding="utf-8")
        return original("select", rid, {})

    def wait(predicate):
        end = time.monotonic()+10
        while not predicate():
            app.processEvents()
            if time.monotonic() >= end:
                raise AssertionError((calls, bridge.snapshot, b._log))
            time.sleep(.01)

    bridge.library.run = run
    try:
        b.startServices()
        b.startServices()
        assert entered.wait(2) and bridge.snapshot["scanning"] and not bridge.snapshot["busy"]
        bridge.show(reports[selected]["root"])
        release.set()
        wait(lambda: len(calls) >= 4 and bridge._scanning is None)
        assert [c[:2] for c in calls] == [("startup", missing), ("select", selected),
                                          ("startup", selected), ("startup", other)], calls
        assert bridge.snapshot["reportId"] == selected and bridge.editing == (editing, "cmp", "figure")
        assert not bridge.snapshot["error"] and not prompts
        assert any("Offline folder" in text for text in b._log)
        assert b"a"*64 in b._report_links.tokens
        # A background worker registers an export after the listener started.
        cfg["figures"]["b"*64] = {"kind":"power"}
        config.write_text(json.dumps(cfg), encoding="utf-8")
        assert b._report_links._allowed(b"b"*64)
        assert "b"*64 in b._report_links.workflows
        del cfg["figures"]["b"*64]
        config.write_text(json.dumps(cfg), encoding="utf-8")
        assert not b._report_links._allowed(b"b"*64)
        bridge.editing = None
        wait(lambda: not bridge.snapshot["scanning"])
        b.startServices()
        assert calls[-1][:2] == ("startup", editing)
        assert len(calls) == 5 and all(c[1] != disabled for c in calls)
        assert len({c[2] for c in calls}) == 1 and calls[0][2] != threading.get_ident()
        assert bridge.snapshot["reportId"] == selected
        with patch.object(QDesktopServices, "openUrl", return_value=True) as opened:
            b.openCurrentReport()
            bridge.act("open", {})
            assert [Path(c.args[0].toLocalFile()) for c in opened.call_args_list] == [legacy, legacy]
    finally:
        release.set()
        b.close()


if __name__ == "__main__":
    exercise(Path(sys.argv[1]))
