"""What the background in use contradicts, for the page itself."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from PySide6.QtCore import QObject, Signal, Slot


class ReferenceCheck(QObject):
    """Compare the names at once, and the wavelengths in the file headers on a worker."""

    changed = Signal()
    _read = Signal(object, str)

    def __init__(self, parent=None, *, complete=True):
        super().__init__(parent)
        self._complete, self._key, self._note, self._closed, self._executor = complete, None, "", False, None
        self._checked, self._future = 0., None
        self._read.connect(self._apply)

    def note(self, folder, assignments):
        """The difference for ((scans, references), ...). Cheap when nothing changed."""
        key, now = (str(folder or ""), assignments), monotonic()
        if self._closed or key == self._key and now - self._checked < 5:
            return self._note
        if key == self._key and self._future is not None and not self._future.done():
            return self._note
        if key != self._key:
            from core.drr_reference_match import names_apart
            self._key, self._note = key, names_apart(assignments, complete=self._complete)
        self._checked = now  # The files can be replaced under the same names.
        if any(scans and references for scans, references in assignments):
            self._executor = self._executor or ThreadPoolExecutor(1, thread_name_prefix="dptk-reference-check")
            self._future = self._executor.submit(self._run, key)
        return self._note

    def _run(self, key):
        if self._closed or key != self._key:
            return
        from core.drr_reference_match import headers_apart
        try:
            note = headers_apart(*key, complete=self._complete)
        except Exception:
            return  # The comparison of the names stays.
        if not self._closed:
            self._read.emit(key, note)

    @Slot(object, str)
    def _apply(self, key, note):
        if not self._closed and key == self._key and note != self._note:
            self._note = note
            self.changed.emit()

    def close(self):
        self._closed = True
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)
