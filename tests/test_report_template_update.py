"""Exercise the local report update checker without accessing a network share."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from core.report import template_update


def _handoff(directory, package_version):
    directory.mkdir()
    archive = directory / f"DPTK-NAS-UI-v{package_version}.zip"
    with ZipFile(archive, "w") as package:
        package.writestr("README.txt", "Synthetic release")
    data = archive.read_bytes()
    manifest = dict(schema=1, package_version=package_version, website_version=36,
                    zip=archive.name, bytes=len(data), sha256=sha256(data).hexdigest(),
                    site_app_sha256="0" * 64, changes=["偏振对比", "<b>Literal notes</b>"])
    (directory / "latest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return archive


class ReportTemplateUpdateTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory(prefix="report-template-update-")))

    def test_local_script_and_fallback(self):
        archive = _handoff(self.folder / "local handoff", template_update.PACKAGE_VERSION + 1)
        before = archive.read_bytes()
        result = template_update.check_template_update((self.folder / "missing", archive.parent))
        self.assertEqual(result, template_update.CheckResult(
            "update_available", template_update.PACKAGE_VERSION + 1, 36, ("偏振对比", "<b>Literal notes</b>")))
        self.assertEqual(archive.read_bytes(), before)

        archive.write_bytes(b"x" * len(before))
        self.assertEqual(template_update.check_template_update((archive.parent,)).status, "invalid")
        archive.unlink()
        self.assertEqual(template_update.check_template_update((archive.parent,)).status, "unconfirmed")

        current = _handoff(self.folder / "current", template_update.PACKAGE_VERSION)
        current.unlink()
        self.assertEqual(template_update.check_template_update((current.parent,)).status, "up_to_date")

    def test_failed_responses_use_the_current_template(self):
        folder = self.folder / "local test directory"
        for response in (
            subprocess.TimeoutExpired("test-checker", 10),
            subprocess.CalledProcessError(1, "test-checker"),
            PermissionError("no executable"),
            "not json",
            '{"status":"update_available","package_version":12,"website_version":7,"changes":["x"]}',
            '{"status":"update_available","package_version":13,"website_version":true,"changes":["x"]}',
            '{"status":"up_to_date","package_version":12,"website_version":7}\n{}',
        ):
            with self.subTest(response=response):
                def run(args, **kwargs):
                    expected_script = Path(template_update.__file__).with_name("check_update.py").resolve()
                    self.assertIs(type(args), list)
                    self.assertEqual(Path(args[-3]).resolve(), expected_script)
                    self.assertEqual(args[-2:], [str(folder), str(template_update.PACKAGE_VERSION)])
                    self.assertFalse(kwargs.get("shell"))
                    self.assertTrue(0 < kwargs["timeout"] <= 10)
                    if isinstance(response, Exception):
                        raise response
                    return subprocess.CompletedProcess(args, 0, response, "")

                with patch.object(template_update.subprocess, "run", run):
                    self.assertEqual(template_update.check_template_update((folder,)).status, "unconfirmed")

    def test_quick_help_and_startup_use_the_background_checker(self):
        from PySide6.QtCore import QObject, QMetaObject, QSettings, QUrl, Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuick import QQuickTextDocument
        from PySide6.QtTest import QTest

        from ui_qt.quick.application_bridge import QuickApplicationBridge
        from ui_qt.quick.plot_surface import register_plot_surface
        from ui_qt.quick.report_template_update_bridge import ReportTemplateUpdateBridge

        app = QGuiApplication.instance() or QGuiApplication([])
        settings = QSettings(str(self.folder / "temp.ini"), QSettings.Format.IniFormat)
        settings.setValue("updates/check_automatically", False)
        settings.setValue("reports/handoff_directory", str(self.folder))
        self.enterContext(patch.object(QuickApplicationBridge, "_ppt_start"))
        self.enterContext(patch.object(QuickApplicationBridge, "_deckcraft_start"))
        self.enterContext(patch("ui_qt.quick.report_links.configuration_path",
                                return_value=self.folder / "absent.json"))

        entered, release = Event(), Event()
        started = []
        qml_notes = '<img src="literal.png"> & <b>Literal notes</b>'
        responses = iter((
            template_update.CheckResult("update_available", template_update.PACKAGE_VERSION + 1, 36, (qml_notes,)),
            template_update.CheckResult("up_to_date", template_update.PACKAGE_VERSION, 35),
            template_update.CheckResult("invalid"),
        ))

        def check(directories):
            started.append(directories)
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return next(responses)

        def wait(predicate):
            deadline = monotonic() + 5
            while monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                QTest.qWait(5)
            self.fail("Timed out waiting for template update UI")

        bridge = QuickApplicationBridge(settings=settings)
        updater = ReportTemplateUpdateBridge(settings=settings, check=check, parent=bridge)
        bridge._report_template_update_bridge = updater
        register_plot_surface()
        engine = QQmlApplicationEngine()
        engine.setInitialProperties({"appBridge": bridge})
        qml = Path(__file__).resolve().parents[1] / "ui_qt/quick/qml/Application.qml"
        engine.load(QUrl.fromLocalFile(str(qml)))
        try:
            self.assertTrue(engine.rootObjects())
            window = engine.rootObjects()[0]
            popup = window.findChild(QObject, "report_template_update_dialog")
            menu = window.findChild(QObject, "app_check_report_template_update")
            self.assertIsNotNone(popup)
            self.assertIsNotNone(menu)

            bridge.startServices()
            wait(entered.is_set)
            self.assertEqual(updater.snapshot["status"], "checking")
            self.assertFalse(popup.property("visible"))
            release.set()
            wait(lambda: popup.property("visible") and updater.snapshot["status"] == "update_available")
            self.assertEqual(updater.snapshot["packageVersion"], template_update.PACKAGE_VERSION + 1)
            self.assertEqual(updater.snapshot["websiteVersion"], 36)
            notes = popup.findChild(QObject, "report_template_update_changes")
            self.assertEqual(notes.property("text"), qml_notes)
            document = notes.property('textDocument')
            self.assertIsInstance(document, QQuickTextDocument)
            self.assertEqual(document.textDocument().toPlainText(), qml_notes)
            updater.dismiss()
            wait(lambda: not popup.property("visible"))

            self.assertTrue(QMetaObject.invokeMethod(menu, "triggered", Qt.ConnectionType.DirectConnection))
            wait(lambda: popup.property("visible") and updater.snapshot["status"] == "up_to_date")
            self.assertTrue(QMetaObject.invokeMethod(menu, "triggered", Qt.ConnectionType.DirectConnection))
            wait(lambda: popup.property("visible") and updater.snapshot["status"] == "invalid")
            self.assertEqual(started, [(str(self.folder),)] * 3)
        finally:
            release.set()
            bridge.close()
            if engine.rootObjects():
                engine.rootObjects()[0].close()
            del engine
