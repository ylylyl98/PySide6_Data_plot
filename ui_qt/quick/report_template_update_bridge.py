"""Qt Quick lifecycle for signed NAS report template updates."""
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Property, QTimer, Signal, Slot

from core.report.template_update import (
    CheckResult, PACKAGE_VERSION, UNCONFIRMED, handoff_directories, sync_templates,
)


class ReportTemplateUpdateBridge(QObject):
    changed = Signal()
    _completed = Signal(object)

    def __init__(self, *, settings, check=sync_templates, parent=None):
        super().__init__(parent)
        self._directories = handoff_directories(settings.value("reports/handoff_directory", "", type=str))
        self._check = check
        self._result = CheckResult("idle")
        self._closed = self._busy = self._open = self._automatic_scheduled = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-template-check")
        self._startup = QTimer(self)
        self._startup.setSingleShot(True)
        self._startup.timeout.connect(self._begin)
        self._periodic = QTimer(self)
        self._periodic.setInterval(30 * 60 * 1000)
        self._periodic.timeout.connect(self._begin)
        self._completed.connect(self._finish)

    @Property("QVariantMap", notify=changed)
    def snapshot(self):
        return dict(open=self._open, status=self._result.status, localVersion=PACKAGE_VERSION,
                    packageVersion=self._result.package_version, websiteVersion=self._result.website_version,
                    uiVersion=self._result.ui_version, changes=list(self._result.changes))

    def schedule_automatic(self, delay_ms=1500):
        if not self._automatic_scheduled and not self._closed:
            self._automatic_scheduled = True
            self._periodic.start()
            if not self._busy:
                self._startup.start(delay_ms)

    @Slot()
    def check(self):
        if self._closed:
            return
        self._open = True
        if self._busy:
            self.changed.emit()
        else:
            self._begin()

    @Slot()
    def _begin(self):
        if self._closed or self._busy:
            return
        self._startup.stop()
        self._busy = True
        self._result = CheckResult("checking")
        self._executor.submit(self._check, self._directories).add_done_callback(self._deliver)
        self.changed.emit()

    def _deliver(self, future):
        try:
            result = future.result()
        except Exception:
            result = CheckResult(UNCONFIRMED)
        if not self._closed:
            self._completed.emit(result)

    @Slot(object)
    def _finish(self, result):
        if self._closed:
            return
        self._busy = False
        self._result = result
        self._open = self._open or result.status == "update_available"
        self.changed.emit()

    @Slot()
    def dismiss(self):
        if self._open:
            self._open = False
            self.changed.emit()

    def close(self):
        self._closed = True
        self._startup.stop()
        self._periodic.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
