"""Local preference and detached Windows launcher for the report watcher."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from PySide6.QtCore import QObject, Property, Signal

from core.report.watch import DISABLED_NAME, MARKER_NAME


def _watch_command():
    if sys.platform != "win32":
        return None
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable)
        return (str(executable), "--watch-report-background"), executable.parent
    root = Path(__file__).resolve().parents[2]
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    if pythonw.is_file():
        return (str(pythonw), "-B", "-m", "core.report", "--watch"), root
    return None


def _launch(command, folder, session):
    environment = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1") if getattr(sys, "frozen", False) else None
    return subprocess.Popen([*command, session], cwd=folder, env=environment, close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)


class ReportBackground(QObject):
    """Track one launch per UI session while honoring a persistent local opt-out."""

    changed = Signal()

    def __init__(self, *, config_path=None, allowed=True, status=None, parent=None):
        super().__init__(parent)
        from ui_qt.quick.report_links import configuration_path
        self._config_path = Path(config_path) if config_path is not None else configuration_path()
        self._marker = self._config_path.with_name(MARKER_NAME)
        self._disabled = self._config_path.with_name(DISABLED_NAME)
        self._command = _watch_command() if allowed else None
        self._status = status
        self._session = ""
        self._process = None

    @Property(bool, constant=True)
    def supported(self):
        return self._command is not None

    @Property(bool, notify=changed)
    def enabled(self):
        return self.supported and not os.path.lexists(self._disabled)

    def _message(self, text):
        if self._status is not None:
            self._status(text)

    def setEnabled(self, enabled):
        if not self.supported:
            return False
        from core.report.project import write
        try:
            if enabled:
                self._disabled.unlink(missing_ok=True)
            else:
                self._disabled.parent.mkdir(parents=True, exist_ok=True)
                write(self._disabled, b"")
                self._marker.unlink(missing_ok=True)
                self._process = None
                self._session = ""
        except (OSError, ValueError) as error:
            self._message(f"Could not save the report background preference: {error}")
            return False
        finally:
            self.changed.emit()
        return self.start() if enabled else True

    def start(self):
        if not self.enabled:
            return False
        from core.report.project import write
        from ui_qt.quick.report_links import _read
        try:
            if self._config_path.is_symlink() or self._marker.is_symlink():
                raise ValueError("Report background settings must be local files.")
            config = _read(self._config_path)
            if not any(report["auto"] for report in config.get("reports", {}).values()):
                self._marker.unlink(missing_ok=True)
                self._process = None
                self._session = ""
                return False
            previous = self._marker.read_bytes() if self._marker.is_file() and self._marker.stat().st_size <= 64 else None
            if (self._process is not None and self._process.poll() is None
                    and previous == (self._session + "\n").encode()):
                return True
            session = uuid4().hex
            marker = (session + "\n").encode()
            write(self._marker, marker)
            try:
                self._process = _launch(*self._command, session)
            except OSError:
                if previous is None:
                    self._marker.unlink(missing_ok=True)
                else:
                    write(self._marker, previous)
                raise
            self._session = session
            return True
        except FileNotFoundError:
            if self._config_path.is_file():
                self._message("Could not start report updates in the background. Check the DPTK installation.")
            return False
        except (OSError, ValueError, RuntimeError) as error:
            self._message(f"Could not start report updates in the background: {error}")
            return False
