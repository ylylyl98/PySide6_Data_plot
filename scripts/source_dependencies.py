"""Install requirements the program can start without, after the source launcher opened it.

This is called by run_qt.py and not by the launcher. A launcher that has just updated the
checkout still runs its former code, but it always starts the new run_qt.py. A missing
package is therefore repaired at the first start of the new version.
"""
from __future__ import annotations

from datetime import datetime
import importlib
from importlib.util import find_spec
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
# Only checks the signature of new website layouts for local reports.
PACKAGES = ("cryptography",)
_TIMEOUT = 300


def _log_path():
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DPTK/logs/source-dependencies.log"


def _note(text):
    path = _log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")
    except OSError:
        pass


def _requirement(name, root):
    lines = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return next(line.strip() for line in lines if re.match(re.escape(name) + r"(?![\w.-])", line.strip(), re.I))


def _python():
    path = Path(sys.executable)
    console = path.with_name("python.exe")  # pythonw.exe has no output for the log.
    return str(console if path.name.casefold() == "pythonw.exe" and console.is_file() else path)


def install(names, notify, root=ROOT):
    """Install the listed packages alone. A failure is told once and never stops the program."""
    failed = _log_path().with_name("source-dependencies.failed")
    try:
        wanted = [_requirement(name, root) for name in names]
        result = subprocess.run(
            [_python(), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", *wanted],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=_TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        error = "" if result.returncode == 0 else (result.stderr or result.stdout).strip()[-2000:] or "pip failed"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    if not error:
        importlib.invalidate_caches()
        failed.unlink(missing_ok=True)
        _note(f"Installed {', '.join(wanted)}")
        return True
    _note(f"Could not install {', '.join(names)}. {error}")
    if not failed.exists():
        try:
            failed.touch()
        except OSError:
            pass
        notify(f"DPTK is running, but {', '.join(names)} could not be installed.\n\n"
               "Plots, automatic saving and reports work without it. Only new website layouts for local reports "
               "are not installed. DPTK tries again at each start.\n\n"
               f"To install it yourself, run in the DPTK folder:\n{_python()} -m pip install -r requirements.txt\n\n"
               f"Details: {_log_path()}")
    return False


def repair_in_background():
    """Return the running thread, or None if there is nothing to do."""
    launcher = sys.modules.get("scripts.source_launcher")
    if sys.platform != "win32" or launcher is None:
        return None  # Installed releases and development runs manage their own packages.
    names = [name for name in PACKAGES if find_spec(name) is None]
    if not names:
        return None
    thread = Thread(target=install, args=(names, lambda text: launcher.notify(text, error=True)),
                    name="dptk-dependencies", daemon=True)
    thread.start()
    return thread
