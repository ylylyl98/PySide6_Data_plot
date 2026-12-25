"""The crash log must describe a crash and never cause one.

On Windows, faulthandler also reports COM errors that their caller handles. CPython 3.13.9
reads the stacks of running threads for that report and can fail in ``dump_frame``.

``python -m tests.test_crash_diagnostics`` runs everything. To see the earlier behavior on
Windows, run ``python -m tests.test_crash_diagnostics --all-threads``. It should end with
exit code 0xC0000005 on CPython 3.13.9 and is no part of the test suite.
"""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
ACCESS_VIOLATION = 0xC0000005
RAISED = 1500

START = "import faulthandler, run_qt\nrun_qt.enable_crash_diagnostics()\n"
HANDLED = f"""
import ctypes, threading, time
from ctypes import wintypes
if ALL_THREADS:
    faulthandler.enable(file=run_qt._diagnostic_stream, all_threads=True)

def work():
    while True:
        names = {{}}
        exec(compile("def step(n):\\n return n and step(n - 1)\\nstep(30)", "busy.py", "exec"), names)

for _ in range(8):
    threading.Thread(target=work, daemon=True).start()
throw = ctypes.WinDLL("kernel32").RaiseException
throw.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
throw.restype = None
for number in range({RAISED}):
    try:
        throw(0x80010108 if number % 2 else 0x80010012, 0, 0, None)
    except OSError:
        pass  # Handled, as COM handles a server that went away.
print("survived", flush=True)
"""


def child(code, folder):
    """Run DPTK's own crash diagnostics in a new process. Return the process and its log."""
    environment = dict(os.environ, LOCALAPPDATA=str(folder), PYTHONIOENCODING="utf-8")
    environment.pop("PYTHONFAULTHANDLER", None)
    process = subprocess.run([sys.executable, "-B", "-c", START + code], cwd=ROOT, env=environment,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    log, = (Path(folder) / "DPTK" / "logs").glob("app-*.log")
    return process, log.read_text(encoding="utf-8", errors="replace")


class CrashDiagnosticsTests(unittest.TestCase):
    def test_only_windows_leaves_out_the_other_threads(self):
        import logging
        import run_qt
        logger = logging.getLogger("dptk")
        handlers, level = list(logger.handlers), logger.level
        for platform, every in (("win32", False), ("darwin", True), ("linux", True)):
            with self.subTest(platform), TemporaryDirectory() as folder, \
                    patch.dict(os.environ, LOCALAPPDATA=folder), patch("sys.platform", platform), \
                    patch.object(run_qt, "_diagnostic_stream", None), \
                    patch.object(run_qt.faulthandler, "enable") as enable, \
                    patch("PySide6.QtCore.qInstallMessageHandler"):
                try:
                    run_qt.enable_crash_diagnostics()
                    enable.assert_called_once_with(file=run_qt._diagnostic_stream, all_threads=every)
                finally:
                    logger.handlers[:] = handlers
                    logger.setLevel(level)
                    run_qt._diagnostic_stream.close()
                log, = Path(folder).rglob("app-*.log")
                self.assertEqual("can be harmless" in log.read_text(encoding="utf-8"), not every)

    def test_a_real_crash_is_logged_with_the_stack_of_its_thread(self):
        with TemporaryDirectory() as folder:
            process, log = child("def crash_here():\n    faulthandler._read_null()\ncrash_here()", folder)
        self.assertTrue(process.returncode == ACCESS_VIOLATION if WINDOWS else process.returncode < 0,
                        (process.returncode, process.stderr))
        self.assertIn("access violation" if WINDOWS else "Fatal Python error", log)
        self.assertRegex(log, r"in crash_here\n")

    @unittest.skipUnless(WINDOWS, "Windows reports handled exceptions to faulthandler.")
    def test_handled_com_errors_do_not_end_the_process(self):
        with TemporaryDirectory() as folder:
            process, log = child("ALL_THREADS = False\n" + HANDLED, folder)
        self.assertEqual((process.returncode, process.stdout.strip()), (0, "survived"), process.stderr + log[-2000:])
        self.assertEqual(log.count("Windows fatal exception: code 0x8001"), RAISED)
        self.assertNotIn("access violation", log)
        self.assertNotIn("busy.py", log)  # Only the thread that raised is described.


def earlier_behavior():
    with TemporaryDirectory() as folder:
        process, log = child("ALL_THREADS = True\n" + HANDLED, folder)
    print("Python", sys.version.split()[0], "exit code", hex(process.returncode & 0xFFFFFFFF),
          process.stdout.strip(), "reports", log.count("Windows fatal exception: code 0x8001"))
    print(log[-300:])


if __name__ == "__main__":
    if "--all-threads" in sys.argv:
        earlier_behavior() if WINDOWS else print("This check needs Windows.")
    else:
        unittest.main()
