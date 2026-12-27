"""A package that is not needed to start is added later and never prevents the start."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import source_dependencies as dependencies

ROOT = Path(__file__).resolve().parents[1]


class SourceDependencyTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="DPTK 中文 ")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        environment = patch.dict(os.environ, LOCALAPPDATA=str(self.base))
        environment.start()
        self.addCleanup(environment.stop)
        self.told = []

    def log(self):
        return (self.base / "DPTK/logs/source-dependencies.log").read_text(encoding="utf-8")

    def test_only_the_missing_requirement_is_installed(self):
        done = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(dependencies.subprocess, "run", return_value=done) as run:
            self.assertTrue(dependencies.install(["cryptography"], self.told.append))
        command, = run.call_args.args
        self.assertEqual((command[1:4], command[-1]), (["-m", "pip", "install"], "cryptography>=46,<48"))
        self.assertNotIn("-r", command)
        self.assertIn("Installed cryptography", self.log())
        self.assertEqual(self.told, [])

    def test_a_failure_is_told_once_and_tried_again(self):
        offline = SimpleNamespace(returncode=1, stdout="", stderr="No network")
        for result in (dict(return_value=offline), dict(side_effect=subprocess.TimeoutExpired("pip", 1)), dict(side_effect=OSError("denied"))):
            with patch.object(dependencies.subprocess, "run", **result):
                self.assertFalse(dependencies.install(["cryptography"], self.told.append))
        self.assertEqual(len(self.told), 1)
        self.assertIn("DPTK is running", self.told[0])
        self.assertIn("No network", self.log())
        self.assertEqual(self.log().count("Could not install"), 3)

    def test_nothing_happens_without_the_launcher_or_a_missing_package(self):
        launcher = SimpleNamespace(notify=lambda *a, **k: None)
        with patch.object(dependencies, "Thread") as thread, patch.object(sys, "platform", "win32"):
            with patch.dict(sys.modules):
                sys.modules.pop("scripts.source_launcher", None)
                with patch.object(dependencies, "find_spec", return_value=None):
                    self.assertIsNone(dependencies.repair_in_background())
                sys.modules["scripts.source_launcher"] = launcher
                self.assertIsNone(dependencies.repair_in_background())  # Installed here.
                thread.assert_not_called()
                with patch.object(dependencies, "find_spec", return_value=None):
                    self.assertIsNotNone(dependencies.repair_in_background())
        thread.return_value.start.assert_called_once_with()

    def test_the_program_and_its_reports_load_without_the_package(self):
        code = ("import sys; sys.modules['cryptography'] = None; from core.report import render, template_store, unified, nas, watch; "
                "from pathlib import Path; import tempfile; p = Path(tempfile.mkdtemp()); "
                "(p/'trust.json').write_text('{\"public_key\": \"YQ==\", \"fingerprint\": \"' + 'a'*64 + '\", \"handoff\": \"/x\"}', encoding='utf-8'); "
                "assert template_store.sync(p) == {'status': 'unconfirmed'}; assert not list(template_store.cached_templates(p))")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
