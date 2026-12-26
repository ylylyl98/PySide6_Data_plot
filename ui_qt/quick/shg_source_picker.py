"""Role-specific drafts for the shared measurement dialog, using the SHG history catalog."""
from __future__ import annotations

from datetime import datetime
from PySide6.QtCore import Property, Slot

from ui_qt.quick.source_catalog import SourceCatalogBridge


class ShgSourcePicker(SourceCatalogBridge):
    def __init__(self, owner):
        super().__init__(settings=owner.settings, parent=owner)
        self._workflow = "shg"
        self._owner = owner
        self._role = "single"
        self._title = ""
        self._session = 0
        self._inventory = None
        self.selectionAccepted.connect(owner.openFiles)
        self.dialogRequested.connect(owner.sourceDialogRequested)

    def open_role(self, role, title):
        self._role = role
        self._title = title
        self._session += 1
        self._dialog_open = True
        self._folder = self._owner._folder
        roles = ("reference", "sample") if role == "pair" else (role,)
        # In a pair the first chosen file is always the reference.
        self._selected = []
        for key in roles:
            path = self._owner._sources.get(key)
            if not path:
                break
            self._selected.append(path)
        self._focused = self._selected[-1] if self._selected else ""
        self._explicit_selected = set(self._selected)
        self._query = self._error = ""
        self._status_filter = self._owner._values["historyFilter"]
        self.update_inventory()

    def update_inventory(self, error=""):
        if not self._dialog_open:
            return
        self._busy = self._owner._catalog_busy
        self._error = error
        records = self._owner._catalog
        if self._inventory is not records:
            rows = []
            for item in records:
                path = item["path"]
                stamp = datetime.fromtimestamp(item["modified"]).strftime("%Y-%m-%d %H:%M")
                roles = ", ".join(item["roles"])
                rows.append(dict(id=path, source=path, name=item["name"], saved=False,
                                 kind=" · ".join(filter(None, (item.get("measured", ""), roles))) or "CSV", status=item["status"], processedAt=item["processedAt"],
                                 detail=f"{path}\nModified {stamp}" + (f" · {roles}" if roles else "")))
            self._catalog = dict(files=rows, groups=[], sources=())
            self._inventory = records
        self._refresh_models()

    def _selects_one_file(self):
        return self._role != "pair"

    @Property("QVariantMap", notify=SourceCatalogBridge.snapshotChanged)
    def snapshot(self):
        state = SourceCatalogBridge.snapshot.fget(self)
        pair = self._role == "pair"
        return dict(state, selectionTitle=self._title,
                    chosenRoleLabels=["Reference A", "Sample B"] if pair else [],
                    canAccept=self._dialog_open and len(self._selected) == (2 if pair else 1),
                    status="Choose two files in order: reference A first, then sample B." if pair else "")

    @Slot(str, "QVariant")
    def setParameter(self, key, value):
        if key == "statusFilter":
            self._owner.setParameter("historyFilter", value)
            self._status_filter = self._owner._values["historyFilter"]
            self._refresh_models()
        else:
            super().setParameter(key, value)

    def accept_browse(self, purpose, values):
        if self._dialog_open and purpose == f"shg-picker:{self._session}":
            self.addExternal(values)

    @Slot(str)
    def invoke(self, action):
        if not self._dialog_open:
            return
        if action == "refresh":
            self._owner._refresh_catalog(force=True)
        elif action == "browse":
            self.dialogRequested.emit(f"shg-picker:{self._session}", not self._selects_one_file())
        elif action == "accept":
            if self.snapshot["canAccept"]:
                self._dialog_open = False
                self.selectionAccepted.emit("reference" if self._role == "pair" else self._role,
                                            list(self._selected))
        else:
            super().invoke(action)
