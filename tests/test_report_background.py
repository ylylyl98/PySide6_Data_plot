from __future__ import annotations

import json
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ui_qt.quick import report_background


class ReportBackgroundTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.config = self.folder / "report-links.json"
        self.marker = self.folder / "report-background.txt"
        self.disabled = self.folder / "report-background-disabled"
        self.command = ("pythonw.exe", "-B", "-m", "core.report", "--watch")
        self.command_patch = patch.object(report_background, "_watch_command", return_value=(self.command, self.folder))
        self.launch_patch = patch.object(report_background, "_launch")
        self.addCleanup(self.command_patch.stop)
        self.addCleanup(self.launch_patch.stop)
        self.command_patch.start()
        self.launch = self.launch_patch.start()
        self.launch.return_value.poll.return_value = None

    def add_report(self, *, auto):
        report = dict(auto=auto, root=str(self.folder / "Experiment"), output=str(self.folder / "Report"),
                      device="YZ98002", title="Test report")
        self.config.write_text(json.dumps(dict(port=31246, figures={}, reports={"one": report})), encoding="utf-8")

    def service(self, **kwargs):
        return report_background.ReportBackground(config_path=self.config, **kwargs)

    def test_start_only_for_a_registered_automatic_report(self):
        service = self.service()
        self.assertTrue(service.enabled)
        self.assertFalse(service.start())
        self.add_report(auto=False)
        self.assertFalse(service.start())
        self.launch.assert_not_called()
        self.assertFalse(self.marker.exists())
        self.add_report(auto=True)
        self.assertTrue(service.start())
        session = self.marker.read_text(encoding="utf-8").strip()
        self.assertRegex(session, r"^[0-9a-f]{32}$")
        self.launch.assert_called_once_with(self.command, self.folder, session)
        self.assertTrue(service.start())
        self.launch.assert_called_once()
        self.add_report(auto=False)
        self.assertFalse(service.start())
        self.assertFalse(self.marker.exists())

    def test_app_restart_replaces_the_watcher_session(self):
        self.add_report(auto=True)
        self.assertTrue(self.service().start())
        old = self.marker.read_text(encoding="utf-8")
        self.assertTrue(self.service().start())
        self.assertNotEqual(self.marker.read_text(encoding="utf-8"), old)
        self.assertEqual(self.launch.call_count, 2)

    def test_closing_the_window_tells_its_own_watcher(self):
        self.add_report(auto=True)
        closed = self.folder / "report-background-closed.txt"
        service = self.service()
        service.close()
        self.assertFalse(closed.exists())
        self.assertTrue(service.start())
        self.assertFalse(closed.exists())
        service.close()
        self.assertEqual(closed.read_bytes(), self.marker.read_bytes())
        self.assertTrue(self.service().start())
        self.assertNotEqual(closed.read_bytes(), self.marker.read_bytes())

    def test_unexpected_exit_rotates_session_and_backs_off_repeated_failures(self):
        self.add_report(auto=True)
        first, second, third, fourth = [Mock() for _ in range(4)]
        self.launch.side_effect = [first, second, third, fourth]
        with patch.object(report_background, "monotonic", return_value=0) as clock:
            service = self.service()
            self.assertTrue(service.start())
            sessions = [self.marker.read_text(encoding="utf-8")]
            for process, now in ((first, 5), (second, 10)):
                process.poll.return_value = 1
                clock.return_value = now
                service._check_process()
                sessions.append(self.marker.read_text(encoding="utf-8"))
            third.poll.return_value = 1
            clock.return_value = 15
            service._check_process()
            self.assertEqual(self.launch.call_count, 3)
            clock.return_value = 20
            service._check_process()
            sessions.append(self.marker.read_text(encoding="utf-8"))
            self.assertEqual(self.launch.call_count, 4)
            self.assertEqual(len(set(sessions)), 4)

    def test_recovery_honors_new_session_opt_out_and_window_close(self):
        self.add_report(auto=True)
        service = self.service()
        self.assertTrue(service.start())
        self.launch.return_value.poll.return_value = 1
        self.marker.write_text("b" * 32 + "\n", encoding="utf-8")
        service._check_process()
        self.assertFalse(service.start())
        self.assertEqual(self.marker.read_text(encoding="utf-8").strip(), "b" * 32)
        self.launch.assert_called_once()

        current = self.service()
        self.assertTrue(current.start())
        marker = self.marker.read_text(encoding="utf-8")
        self.disabled.touch()
        current._check_process()
        self.assertEqual(self.launch.call_count, 2)
        self.disabled.unlink()
        current.close()
        current._check_process()
        self.assertEqual(self.marker.read_text(encoding="utf-8"), marker)
        self.assertEqual(self.launch.call_count, 2)

    def test_clean_exit_is_not_restarted(self):
        self.add_report(auto=True)
        service = self.service()
        self.assertTrue(service.start())
        self.launch.return_value.poll.return_value = 0
        service._check_process()
        self.launch.assert_called_once()

    def test_opt_out_disables_even_after_restart_and_relink(self):
        self.add_report(auto=True)
        service = self.service()
        self.assertTrue(service.start())
        self.assertTrue(service.setEnabled(False))
        self.assertFalse(service.enabled)
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.disabled.is_file())
        self.assertFalse(self.service().start())
        self.launch.assert_called_once()
        self.assertTrue(service.setEnabled(True))
        self.assertFalse(self.disabled.exists())
        self.assertTrue(self.marker.is_file())
        self.assertEqual(self.launch.call_count, 2)

    def test_isolated_settings_do_not_read_or_change_background_state(self):
        self.add_report(auto=True)
        self.marker.write_text("existing\n", encoding="utf-8")
        service = self.service(allowed=False)
        self.assertFalse(service.supported)
        self.assertFalse(service.start())
        self.assertFalse(service.setEnabled(False))
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "existing\n")
        self.assertFalse(self.disabled.exists())
        self.launch.assert_not_called()

    def test_launch_failure_restores_the_previous_session(self):
        self.add_report(auto=True)
        self.marker.write_text("a" * 32 + "\n", encoding="utf-8")
        messages = []
        self.launch.side_effect = OSError("launch failed")
        self.assertFalse(self.service(status=messages.append).start())
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "a" * 32 + "\n")
        self.assertIn("launch failed", messages[0])

    def test_detached_launch_uses_null_handles_and_a_separate_process_group(self):
        arguments = [*self.command, "a" * 32]
        with (patch.object(subprocess, "Popen") as popen,
              patch.object(subprocess, "CREATE_NO_WINDOW", 1, create=True),
              patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 2, create=True),
              patch.object(sys, "frozen", False, create=True)):
            self.launch_patch.stop()
            report_background._launch(self.command, self.folder, "a" * 32)
        popen.assert_called_once_with(arguments, cwd=self.folder, env=None, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=3)

    def test_frozen_entry_point_dispatches_before_starting_dptk(self):
        entrypoint = Path(__file__).resolve().parents[1] / "run_qt.py"
        session = "a" * 32
        main = Mock(return_value=0)
        with (patch("core.report.__main__.main", main), patch("multiprocessing.freeze_support") as freeze,
              patch.object(sys, "argv", [str(entrypoint), "--watch-report-background", session])):
            with self.assertRaises(SystemExit) as exit_status:
                runpy.run_path(str(entrypoint), run_name="__main__")
        self.assertEqual(exit_status.exception.code, 0)
        freeze.assert_called_once()
        main.assert_called_once_with(["--watch", session])
