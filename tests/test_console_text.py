"""Messages reach every console, also one without superscripts."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ConsoleTextTests(unittest.TestCase):
    def test_a_character_without_a_code_is_escaped(self):
        for encoding, sign in (("cp1252", "×"), ("ascii", r"\xd7"), ("utf-8", "×")):
            environment = dict(os.environ, PYTHONIOENCODING=encoding, PYTHONUTF8="0")
            code = "import sys; from core.console import accept_any_text; accept_any_text(); [print('×10⁵', file=s) for s in (sys.stdout, sys.stderr)]"
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=environment, capture_output=True, timeout=60)
            expected = f"{sign}10" + ("⁵" if encoding == "utf-8" else r"\u2075")
            self.assertEqual(result.returncode, 0, result.stderr)
            for output in (result.stdout, result.stderr):
                self.assertEqual(output.decode(encoding).strip(), expected)

    def test_without_a_console(self):
        code = "import sys; sys.stdout = sys.stderr = None; from core.console import accept_any_text; accept_any_text()"
        self.assertEqual(subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, timeout=60).returncode, 0)

    def test_every_program_accepts_any_text(self):
        for name in ("run_qt.py", "run_quick.py", "run_drr_analysis_quick.py", "run_peak_analysis_quick.py", "run_mcd_organizer_quick.py",
                     "core/report/__main__.py", "scripts/check_megasweep_scan.py", "scripts/check_megasweep_integration.py"):
            self.assertIn("    accept_any_text()\n", (ROOT / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
