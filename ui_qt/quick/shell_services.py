"""Recent-folder and local-drop behavior shared by the native workbench."""
from pathlib import Path
from threading import Thread
from time import monotonic

from PySide6.QtCore import QTimer, QUrl, Qt, Slot

_RESTORE_WAIT = .15     # A local folder answers at once. Never wait longer for a share.
_RESTORE_RETRY_MS = 30000


def _folder_available(folder):
    try:
        return Path(folder).is_dir()
    except (OSError, ValueError):
        return False


class ShellServicesMixin:
    def _shell_init(self):
        recent = self.settings.value("data/recent_folders", []) or []
        self._recent_folders = [str(value) for value in ([recent] if isinstance(recent, str) else recent)][:8]
        self._remembered_folder = ""
        self._child_folders = {}
        self._restored_view = ""     # folder shown because it was used last, not chosen now
        self._folder_chosen = False  # the user picked a folder in this session
        self.sourceFolderProbed.connect(self._source_folder_probed, Qt.ConnectionType.QueuedConnection)

    def _remember_folder(self, folder):
        """Keep the folder last chosen on any page and, separately, the one last used in DR/R."""
        if not folder:
            return
        if self._workflow == "drr":
            self._remember_drr_folder(folder)
        if folder != self._restored_view:
            self._folder_chosen = True
        if self._workflow != "drr":
            self._auto_consider(folder)
        if folder == self._remembered_folder:
            return
        path = Path(folder)
        if not path.is_dir():
            return
        self._remembered_folder = str(path)
        self._recent_folders = [str(path), *[value for value in self._recent_folders
                                           if value.casefold() != str(path).casefold()]][:8]
        self.settings.setValue("data/last_folder", str(path))
        self.settings.setValue("data/last_parent_folder", str(path.parent))
        self.settings.setValue("data/recent_folders", self._recent_folders)

    def _remember_drr_folder(self, folder):
        if folder != self.settings.value("drr/last_folder", ""):
            self.settings.setValue("drr/last_folder", folder)
        self._auto_follow(folder)

    def _remember_child_folder(self, key, folder):
        """Opening a page shows its earlier folder. Only a change there is a new choice."""
        known = self._child_folders.get(key)
        self._child_folders[key] = folder
        if known is not None and folder != known:
            self._remember_folder(folder)

    @Slot()
    def restoreSourceFolder(self):
        """Called after the first native frame, only for a persistent session."""
        view = str(self.settings.value("data/last_folder", "") or "")
        sample = str(self.settings.value("drr/last_folder", "") or "") or view
        self._restore_targets = view, sample
        if sample:
            self._auto_restoring(sample)
        probes = [self._probe_source_folder(folder) for folder in dict.fromkeys((view, sample)) if folder]
        deadline = monotonic() + _RESTORE_WAIT
        for folder, thread, result in probes:
            thread.join(max(0., deadline - monotonic()))
            if result == [True]:
                self._source_folder_probed(folder, True)

    def _probe_source_folder(self, folder):
        """An unreachable share can block for a minute, so never ask on the GUI thread."""
        result = []

        def probe():
            available = _folder_available(folder)
            result.append(available)
            if not self._closed:
                try:
                    self.sourceFolderProbed.emit(folder, available)
                except RuntimeError:
                    pass  # The window closed while the share was answering.
        # A daemon thread cannot delay closing the application either.
        thread = Thread(target=probe, name="dptk-restore-folder", daemon=True)
        thread.start()
        return folder, thread, result

    def _source_folder_probed(self, folder, available):
        if self._closed:
            return
        view, sample = self._restore_targets
        if available and folder == view and folder != sample:
            self._auto_consider(folder)
        if available and folder == view and not self._folder:
            self._restored_view = str(Path(folder).resolve())
            if self._workflow in {"slides", "report", "tools"}:
                self._folder = self._restored_view  # Keep what these pages show.
            else:
                self.setSourcePath(folder)
        if folder != sample:
            return
        if available:
            self._auto_restored_folder(folder, drr=bool(self.settings.value("drr/last_folder", "")))
        elif not self._auto_folder:
            self._auto_restore_failed(folder)
            if self._auto_enabled:
                QTimer.singleShot(_RESTORE_RETRY_MS, self, lambda: self._retry_source_folder(folder))

    def _retry_source_folder(self, folder):
        if not self._closed and not self._auto_folder:
            self._probe_source_folder(folder)

    @Slot("QVariantList", result=bool)
    def dropSources(self, urls):
        if self._closed or self.snapshot["busy"]:
            self._message("Wait for the current operation before dropping sources.")
            return False
        paths = []
        for value in urls:
            url = value if isinstance(value, QUrl) else QUrl(str(value))
            if url.isLocalFile():
                path = Path(url.toLocalFile()).resolve()
                if path.is_dir() or path.is_file() and path.suffix.lower() in {".csv", ".xlsx", ".dat"}:
                    paths.append(path)
        paths = list(dict.fromkeys(paths))
        folders = [path for path in paths if path.is_dir()]
        files = [path for path in paths if path.is_file()]
        if len(folders) > 1 or folders and files or len({path.parent for path in files}) > 1:
            self._message("Drop one folder or measurement files from the same folder.")
            return False
        if folders:
            self.selectSourcePath(str(folders[0]))
            return True
        if not files:
            self._message("Drop local CSV, XLSX or DAT measurements, or one folder.")
            return False
        if self._workflow in {"tools", "slides", "report"}:
            self.setSourcePath(str(files[0].parent))
            return True
        self.setSourcePath(str(files[0].parent))
        if self._workflow == "pl" and len(files) > 1:
            self._pl_open_catalog()
            self._message("Choose one of the dropped PL measurements in the source catalog.")
        else:
            self.selectFiles([QUrl.fromLocalFile(str(path)) for path in files])
        return True
