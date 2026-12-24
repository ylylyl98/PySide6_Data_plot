"""Create reports of new samples without a click, and say what became of them."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Qt, Signal

from core.report import automatic
from core.report.watch import DISABLED_NAME, STATUS_NAME

SETTING = "reports/auto_create"
_REFRESH_MS = 10000


class SampleReports(QObject):
    """Decides on the report worker thread. Off until the application starts its services."""

    _done = Signal(str, object, object)
    _changed = Signal(object)

    def __init__(self, reports):
        super().__init__(reports)
        self.reports = reports
        self.owner = reports.owner
        self.started = False
        self._folders = set()
        self._running = set()
        self._roots = {}
        self._reasons = {}
        self._notes = {}
        self._done.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._changed.connect(self._accept_change, Qt.ConnectionType.QueuedConnection)
        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self._refresh)

    @property
    def enabled(self):
        return str(self.owner.settings.value(SETTING, True)).casefold() in {"true", "1", "yes", "on"}

    def set_enabled(self, enabled):
        self.owner.settings.setValue(SETTING, bool(enabled))
        self.owner.settings.sync()
        self._reasons.clear()
        self._notes.clear()
        self._folders = set()
        self._follow()
        self.reports.snapshotChanged.emit()

    def start(self):
        if not self.started:
            self.started = True
            self.owner.snapshotChanged.connect(self._follow)
            self._timer.start()
            self._follow()

    def stop(self):
        self.started = False
        self._timer.stop()

    def _follow(self):
        """Look at each folder once when it is opened. Results saved later trigger a new look."""
        if not self.started:
            return
        # DR/R can save into its own last sample while another page shows a different folder.
        folders = {str(f) for f in (self.owner._folder, getattr(self.owner, "_auto_folder", "")) if f}
        before, self._folders = self._folders, folders
        for folder in sorted(folders - before):
            self.consider(folder)

    def busy(self, folder):
        return str(folder) in self._running

    def consider(self, folder, *, manual=False):
        """Return whether a decision about this folder is on its way."""
        folder = str(folder)
        if not self.started or not (manual or self.enabled) or self.reports.target(folder) is not None:
            return False
        if folder in self._running:
            return True
        self._running.add(folder)

        def work():
            try:
                self._roots[folder] = str(automatic.sample_root(folder))
                result, error = automatic.create(self.reports.library, folder, manual=manual), None
            except Exception as exc:
                result, error = None, exc
            if not self.reports._closed:
                self._done.emit(folder, result, error)
        self.reports._executor.submit(work)
        return True

    def _finished(self, folder, result, error):
        reports = self.reports
        if reports._closed:
            return
        self._running.discard(folder)
        self._notes.clear()
        if error is not None:
            reports._reports()
            known = isinstance(error, automatic.NotCreated)
            self._reasons[folder] = (error.code if known else "failed", str(error) or type(error).__name__)
            if not known:
                self.owner._child_log("report", f"The automatic report was not created: {error}")
        else:
            report, info, message = result
            self._reasons.pop(folder, None)
            reports._reports()
            self.owner._message(message)
            background = getattr(self.owner, "reportBackground", None)
            if background is not None:
                background.start()
            try:
                reports._links()
            except (OSError, ValueError) as exc:
                self.owner._child_log("report", f"HTML report links unavailable: {exc}")
        reports.release(folder)
        reports.snapshotChanged.emit()

    def create(self, folder):
        """One click: the user decides about an old or an unlinked sample."""
        if self.reports.target(folder) is None:
            return self.consider(folder, manual=True)
        return self._change(automatic.retry, folder)

    def unlink(self, folder):
        return self._change(automatic.unlink, folder)

    def set_nas_folder(self, folder):
        return self._change(lambda library, _: automatic.set_folders(library, nas=folder), "")

    def _change(self, action, folder):
        if not self.started:
            return False

        def work():
            try:
                action(self.reports.library, folder)
                error = None
            except Exception as exc:
                error = exc
            if not self.reports._closed:
                self._changed.emit(error)
        self.reports._executor.submit(work)
        return True

    def _accept_change(self, error):
        self._notes.clear()
        self._reasons.clear()
        self.reports._reports()
        self._folders = set()
        self._follow()  # An unlinked sample then says so and offers the button.
        if error is not None:
            self.owner._message(f"Report · {error}")
        else:
            background = getattr(self.owner, "reportBackground", None)
            if background is not None:
                background.start()
        self.reports.snapshotChanged.emit()

    def _refresh(self):
        before, self._notes = self._notes, {}
        if before:
            self.reports._reports()
        if any(self.describe(folder) != note for folder, note in before.items()):
            self.reports.snapshotChanged.emit()

    def describe(self, folder):
        """Short state for the status bar, from small local files. Never touches the share."""
        folder = str(folder or "")
        if not folder or not self.started:
            return dict(reportNote="", reportAction="")
        if folder not in self._notes:
            note, action = self._describe(folder)
            self._notes = {**self._notes, folder: dict(reportNote=note, reportAction=action)}
        return self._notes[folder]

    def _describe(self, folder):
        info = self.reports.target(folder) or self.reports.target(self._roots.get(folder))
        if info is not None:
            return self._published(info)
        if folder in self._running:
            return "Checking for a report…", ""
        code, reason = self._reasons.get(folder, ("", ""))
        if code in {"old", "unlinked"}:
            return f"No report · {reason}", "Create report"
        if code == "linked":
            return "", ""
        if reason:
            return f"No report · {reason}", ""
        return ("", "") if self.enabled or not automatic.sample_key(Path(folder).name) else ("No report · Automatic reports are off.", "Create report")

    def _published(self, info):
        from core.report.project import read_json
        library = self.reports.library
        rid = next((k for k, v in self.reports.registry.items() if v is info), "")
        try:
            cfg = library.config()
        except (OSError, ValueError):
            return "Report settings cannot be read.", ""
        info = cfg.get("reports", {}).get(rid, info)  # The background publisher may have enrolled it.
        record = automatic.record(cfg, info["root"])
        state = record.get("nas") if record.get("report_id") == rid else ""
        if state == automatic.HELD:
            return f"Not published · {record.get('reason', '')}", "Check NAS again"
        if not info["auto"]:
            return "Report updates are off.", ""
        if not info.get("nas"):
            if state != automatic.PENDING:
                return "Report on this PC only.", ""
            if not automatic.nas_folder(cfg):
                return "Report on this PC · NAS reports folder not set yet (File menu).", ""
        if library.path.with_name(DISABLED_NAME).exists():
            return "Not published · Background report updates are off in the File menu.", ""
        if not info.get("nas"):
            return "Waiting for NAS", ""
        try:
            status = read_json(library.path.with_name(STATUS_NAME))["reports"][rid]["nas"]
        except (OSError, ValueError, KeyError, TypeError):
            return "Waiting for NAS", ""
        if status.get("error") == "ForeignReport":
            return "Not published · NAS already has a report of this sample.", ""
        if status.get("last_success_utc") and not status.get("error") and not status.get("pending"):
            return f"Report published · revision {status.get('revision')}", ""
        if status.get("revision"):
            return f"Revision {status['revision']} published · newer results wait for NAS", ""
        return "Waiting for NAS", ""
