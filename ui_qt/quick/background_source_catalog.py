"""Metadata-only reference selection using the native measurement catalog UI."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

from PySide6.QtCore import Property, QTimer, Signal, Slot, QUrl

from ui_qt.quick.source_catalog import SourceCatalogBridge


_LABELS = {"bn": "BN", "p": "P", "n": "N", "pn": "P + N", "custom": "Custom"}


class BackgroundSourceCatalogBridge(SourceCatalogBridge):
    """Choose identities; application validation remains in the background worker."""

    # Reference rows carry header-derived state which is always rechecked.
    _trust_stored_list = False

    selectionCancelled = Signal()
    selectionEdited = Signal("QVariantList")
    _ranked = Signal(int, object)

    def __init__(self, *, settings, parent=None, inline=False, inventory_kind='drr'):
        super().__init__(settings=settings, parent=parent)
        if inventory_kind not in {'drr', 'megasweep'}:
            raise ValueError('Unsupported background inventory kind.')
        self._inventory_kind = inventory_kind
        self._inline_selection = bool(inline)
        self._editing_enabled = True
        self._source_kind = "bn"
        self._role = "background"
        self._multiple = True
        self._show_all_files = False
        self._selection_open = False
        self._selection_touched = False
        self._held_order = None
        self._selection_token = 0
        self._only_new = False
        self._include_backgrounds = True
        self._bn_header_cache = OrderedDict()
        self._bn_header_lock = Lock()
        self._hidden_bn = set()
        self._scans = ()
        self._fits, self._name_fits, self._shown_scans = {}, {}, ()
        self._rank_scope = self._rank_cancel = None
        self._rank_token = 0
        self._rank_waiting = Event()
        self._ranking = False  # the order can still change
        self._ranked.connect(self._apply_rank)
        # Reading whole references must not hold up the listing of new files.
        self._rank_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-reference-order")
        # A finished record does not change the CSV that waits for it.
        self._rank_again = QTimer(self, singleShot=True, interval=10_000)
        self._rank_again.timeout.connect(self._repeat_rank)

    def _set_scans(self, scans, root):
        """The scans that the list is sorted for."""
        scans = tuple(dict.fromkeys(self._local_path(value, root) for value in scans))
        if scans == self._scans:
            return
        self._stop_rank()
        self._scans, self._fits, self._name_fits = scans, {}, {}
        self._shown_scans = []
        from core.drr_reference_match import File
        for path in scans:
            try:
                modified = Path(path).stat().st_mtime
            except OSError:
                modified = None
            self._shown_scans.append(File(path, time=modified))

    def _stop_rank(self):
        if self._rank_cancel is not None:
            self._rank_cancel.cancel()
        self._rank_again.stop()
        self._rank_token += 1
        self._rank_scope = self._rank_cancel = None
        self._ranking = False

    def _fit(self, row):
        """How a file fits the scans: from its name at once, later also from its header and the logs."""
        from core.drr_reference_match import File, fit
        path, modified = row["id"], row.get("modified")
        checked = self._fits.get(path)
        if checked is not None and checked[0] == modified:
            return checked[1]
        known = self._name_fits.get(path)
        if known is None or known[0] != modified:
            label = self._label(path)
            known = self._name_fits[path] = modified, fit(File(path, label, time=modified), self._shown_scans,
                                                          complete=self._inventory_kind == 'drr')
        return known[1]

    @staticmethod
    def _label(path):
        from core.drr_reference_match import reference_kind
        return reference_kind(Path(path).name)

    def _order(self):
        held = self._held_order
        return held[1] if held is not None and held[0] is self._catalog else None

    def _described(self, row):
        if not self._scans:
            return row
        found = self._fit(row)
        return {**row, "mismatch": found.note, "missing": found.unknown}

    def _repeat_rank(self):
        self._rank_scope = None
        self._start_rank(quiet=True)

    def _start_rank(self, *, quiet=False):
        """Compare headers, logs and gates on the worker. The list is usable meanwhile."""
        if not (self._scans and self._selection_open and self._catalog_validated) or self._closed:
            return
        outside = tuple(path for path in self._selected if path not in self._lookup or not self._matches_kind(self._lookup[path]))
        scope = (self._scans, self._source_kind, self._role, self._show_all_files, outside)
        if self._rank_scope is not None and self._rank_scope[0] is self._catalog and self._rank_scope[1] == scope:
            return
        known = self._rechecks_quietly() and self._rank_scope is not None and self._rank_scope[1] == scope
        self._stop_rank()
        # A run that stopped without a final record would be read forever.
        self._rank_again.setInterval(min(self._rank_again.interval() * 2, 120_000) if quiet else 10_000)
        self._rank_scope = self._catalog, scope
        from core.load_cancellation import LoadCancellation, load_scope
        token, cancellation = self._rank_token, LoadCancellation()
        self._rank_cancel = cancellation
        self._ranking = not (quiet or known)
        folder, scans, complete = self._folder, self._scans, self._inventory_kind == 'drr'
        rows = [row for row in self._catalog["files"] if self._show_all_files or self._matches_kind(row)
                or row["id"] in self._selected]
        times = {**{path: self._lookup.get(path, {}).get("modified") for path in outside}, **{row["id"]: row["modified"] for row in rows}}
        files = [(path, self._label(path)) for path in times]
        checked = {path: value for path, value in self._fits.items() if path in times and value[0] == times[path]}
        waiting = self._rank_waiting = Event()

        def run():
            from core.drr_reference_match import rank
            try:
                with load_scope(cancellation):
                    for fits in rank(folder, files, scans, complete=complete, waiting=waiting):
                        if self._closed or cancellation.cancelled:
                            return
                        fits = {path: (times[path], value) for path, value in fits.items()}
                        # What was checked before stays as it is until the gates are read again.
                        self._ranked.emit(token, {**fits, **checked})
                    self._ranked.emit(token, fits)
            except Exception:
                pass  # The order by name and time stays.
            if not self._closed:
                self._ranked.emit(token, None)
        self._rank_executor.submit(run)
        self.snapshotChanged.emit()

    @Slot(int, object)
    def _apply_rank(self, token, fits):
        if self._closed or token != self._rank_token:
            return
        if fits is None:
            self._ranking = False
            if self._rank_waiting.is_set():
                self._rank_again.start()
            self.snapshotChanged.emit()
            return
        if any(self._fits.get(path) != value for path, value in fits.items()):
            if self._selection_touched and self._order() is None:
                # Never move a row under the pointer. Its note is still updated.
                rows = sorted(self._catalog["files"], key=lambda row: self._fit(row).key)
                self._held_order = self._catalog, {row["id"]: index for index, row in enumerate(rows)}
            self._fits = fits
            self._refresh_models()

    def _protect_measured_bn(self):
        return self._inventory_kind == 'drr' and self._source_kind == 'bn' and self._role == 'background'

    def _is_generated_bn(self, value, *, resolved_stat=None):
        """Inspect only the CSV header; cache by file identity, not filename."""
        path = Path(value)
        if any(part.casefold() == '.drr_bn_calibration' for part in path.parts):
            return True
        if path.suffix.casefold() != '.csv':
            return False
        try:
            # Inventory scans already resolved and stat'ed this file. Direct
            # selections and acceptance always obtain a fresh identity.
            if resolved_stat is None:
                path = path.resolve()
                resolved_stat = path.stat()
            identity = (str(path).casefold(), resolved_stat.st_size, resolved_stat.st_mtime_ns, resolved_stat.st_ctime_ns)
            with self._bn_header_lock:
                if identity in self._bn_header_cache:
                    self._bn_header_cache.move_to_end(identity)
                    return self._bn_header_cache[identity]
            with path.open('r', encoding='utf-8-sig', errors='replace') as stream:
                generated = 'BNCalibrationVersion' in stream.readline()
        except OSError:
            # An unreadable selection cannot be certified as measured BN.
            return True
        with self._bn_header_lock:
            self._bn_header_cache[identity] = generated
            self._bn_header_cache.move_to_end(identity)
            while len(self._bn_header_cache) > 4096:
                self._bn_header_cache.popitem(last=False)
        return generated

    def _reject_generated_bn(self, paths):
        if self._protect_measured_bn() and any(self._is_generated_bn(path) for path in paths):
            self._error = ('Choose an original measured BN file; calibrated BN belongs to its measurement. '
                           'Use Auto trend to generate or reuse its correction.')
            self._refresh_models()
            return True
        self._error = ''
        return False

    @Property("QVariantMap", notify=SourceCatalogBridge.snapshotChanged)
    def snapshot(self):
        state = SourceCatalogBridge.snapshot.fget(self)
        label = self._role if self._role in {"P", "N"} else _LABELS[self._source_kind]
        can_accept = bool(self._selected) if self._multiple else len(self._selected) == 1
        can_accept = can_accept or not self._selected and self._selection_touched
        busy = state["busy"] if self._rechecks_quietly() else self._busy
        hidden_selected = bool(self._hidden_bn)
        if hidden_selected:
            can_accept = False
        state.update(backgroundSelection=True, selectionTitle=f"Choose {label} references",
                     sourceKindLabel=label, acceptLabel="Use selected", showAllFiles=self._show_all_files,
                     multipleSelection=self._multiple,
                     inlineSelection=self._inline_selection,
                     busy=busy or self._ranking,
                     scanKey="\n".join(self._scans),
                     editEnabled=self._selection_open and self._editing_enabled,
                     selectionOpen=self._selection_open, selectionToken=self._selection_token,
                     canAccept=self._selection_open and self._editing_enabled and can_accept,
                     canAddGroup=False,
                     status=("Listing reference files…" if busy else
                         "A calibrated BN is hidden; choose an original measured BN." if hidden_selected else
                         f"{len(self._files.rows)} files · {len(self._selected)} chosen"))
        return state

    def open_selection(self, folder, kind, selected, *, role="background", multiple=False, scans=()):
        if kind not in _LABELS or role not in {"background", "P", "N"}:
            raise ValueError("Choose a supported background source kind and role.")
        root = Path(folder).resolve()
        reuse_catalog = self._can_reuse_catalog(root)
        self._stop_selection()
        self._selection_token += 1
        self._set_scans(scans, root)
        self._selection_open = True
        self._editing_enabled = True
        self._selection_touched = False
        self._held_order = None
        self._source_kind, self._role = kind, role
        self._multiple = bool(multiple) or role == "background"
        self._query, self._show_all_files, self._include_all = "", False, False
        self._selected_group, self._focused = "", ""
        selected = [self._input_path(value, root) for value in selected]
        if not self._multiple:
            selected = selected[-1:]
        if self._configure("drr", str(root), selected, False):
            self._resume_selection_catalog(reuse_catalog)

    def open_inline_selection(self, folder, kind, selected, *, scans=()):
        """Rebind the draft editor, reusing validated same-folder metadata."""
        if not self._inline_selection or kind not in _LABELS:
            raise ValueError("Choose a supported inline background source kind.")
        root = Path(folder).resolve()
        reuse_catalog = self._can_reuse_catalog(root)
        self._stop_selection()
        self._set_scans(scans, root)
        self._selection_open, self._editing_enabled = True, True
        self._selection_touched = False
        self._held_order = None
        self._source_kind, self._role = kind, "background"
        self._multiple = True
        self._query, self._show_all_files, self._include_all = "", False, False
        self._selected_group, self._focused = "", ""
        selected = [self._input_path(value, root) for value in selected]
        self._configure("drr", str(root), selected, False)
        self._resume_selection_catalog(reuse_catalog)

    def _can_reuse_catalog(self, root):
        # Older in-memory snapshots have no verified header marker. Re-scan
        # them rather than keeping a permanently empty filtered catalog.
        marked = (self._inventory_kind != 'drr' or
                  all('generatedBN' in row for row in self._catalog['files']))
        return self._folder == str(root) and self._catalog_validated and not self._include_all and marked

    def _resume_selection_catalog(self, reuse_catalog):
        self._watch_active = True
        if reuse_catalog:
            # The cancelled scan token belongs to the previous editor session.
            # A lightweight watch check should use the retained inventory.
            self._cancel = None
            self._sync_watches()
            self._check_on_open()
        else:
            self.refresh()

    def rebind_inline_selection(self, selected):
        """Reflect parent draft changes without reporting a user edit or scan."""
        if not self._inline_selection or not self._selection_open:
            return
        paths = list(dict.fromkeys(self._local_path(value, Path(self._folder)) for value in selected))
        if paths != self._selected:
            self._selected, self._explicit_selected = paths, set(paths)
            self._refresh_models()

    def portable_selection(self):
        """Both the folder and selected identities have already been resolved."""
        root = Path(self._folder)
        names = []
        for path in self._selected:
            try:
                names.append(Path(path).relative_to(root).as_posix())
            except ValueError:
                names.append(path)
        return tuple(dict.fromkeys(names))

    def set_edit_enabled(self, enabled):
        enabled = bool(enabled)
        if self._editing_enabled != enabled:
            self._editing_enabled = enabled
            if not enabled:
                self._selection_token += 1
            self.snapshotChanged.emit()

    @staticmethod
    def _input_path(value, root):
        url = value if isinstance(value, QUrl) else QUrl(str(value))
        path = Path(url.toLocalFile() if url.isLocalFile() else str(value))
        return path if path.is_absolute() else root / path

    @classmethod
    def _local_path(cls, value, root):
        return str(cls._input_path(value, root).resolve())

    def _source_paths(self, root, include_all, stats, plain_files):
        if self._inventory_kind == 'megasweep':
            from core.megasweep_catalog import source_paths
            return source_paths(root, stats=stats)
        from core.drr_inventory import drr_source_paths
        return drr_source_paths(root, include_all=include_all, stats=stats, plain_files=plain_files)

    def _scan_options(self):
        # Capture the kind on the GUI thread before the worker starts.
        kind = self._role.lower() if self._role in {"P", "N"} else self._source_kind
        return dict(preferred_kind=kind if not self._catalog["files"] else None)

    def _scan_inventory(self, folder, workflow, include_all, publish_initial, *, previous=None):
        entries = []
        signature = self._source_inventory(folder, workflow, include_all, entries=entries)
        return signature, dict(entries=entries, publish_initial=publish_initial)

    def _scan_catalog(self, folder, workflow, *, include_all=False, cancellation=None,
                      preferred_kind=None, publish_initial=None, entries=None, **options):
        from core.drr_inventory import detect_pn_role, is_measured_bn_name
        from core.load_cancellation import check_load_checkpoint, load_scope
        root = Path(folder).resolve()
        with load_scope(cancellation):
            if entries is None:
                entries = []
                self._source_inventory(root, workflow, include_all, entries=entries)
            rows, candidates = [], []
            resolved_parents = {}
            for path, stat, plain in entries:
                check_load_checkpoint()
                label = "BN" if is_measured_bn_name(path.name) else detect_pn_role(path.name) or "CSV"
                candidates.append((path, label, stat, plain))
            if preferred_kind and publish_initial:
                # Verify the newest matching references before unrelated CSVs.
                candidates.sort(key=lambda item: (not self._matches_label(preferred_kind, item[1]),
                                                  -item[2].st_mtime_ns, str(item[0]).casefold()))
            for path, label, stat, plain in candidates:
                check_load_checkpoint()
                if preferred_kind and publish_initial and rows and (
                        len(rows) >= 32 or not self._matches_label(preferred_kind, label)):
                    publish_initial(dict(files=list(rows), groups=[], sources=(), provisional=True))
                    publish_initial = None
                try:
                    if plain:
                        # The directory entry already has the on-disk filename.
                        # Resolve the parent once, including directory aliases.
                        parent = path.parent
                        if parent not in resolved_parents:
                            resolved_parents[parent] = parent.resolve()
                        identity = resolved_parents[parent] / path.name
                    else:
                        identity = path.resolve()
                except OSError:
                    continue
                try:
                    name = identity.relative_to(root).as_posix()
                except ValueError:
                    name = str(identity)
                modified = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                relative_parent = str(Path(name).parent).replace("\\", "/")
                rows.append(dict(id=str(identity), source=name,
                                 name=path.name, kind=label, status="", saved=False,
                                 generatedBN=self._is_generated_bn(identity, resolved_stat=stat) if self._inventory_kind == 'drr' else False,
                                 modified=stat.st_mtime, size=stat.st_size, processedAt="",
                                 background=label != "CSV",
                                 summary=f"{label} · {modified} · {relative_parent}",
                                 detail=f"File modified: {modified}\n{stat.st_size:,} bytes · Filename selection; validate when applying"))
            return dict(files=sorted(rows, key=lambda row: (-row["modified"], row["source"].casefold())),
                        groups=[], sources=())

    def _source_inventory(self, folder, workflow, include_all=False, *, entries=None):
        """Reference choices depend on CSV metadata, not saved DRR history."""
        from core.load_cancellation import check_load_cancelled
        root = Path(folder).resolve()
        rows, stats = [], {}
        plain_files = set() if entries is not None else None
        for path in self._source_paths(root, include_all, stats, plain_files):
            check_load_cancelled()
            if path.suffix.casefold() != ".csv":
                continue
            try:
                stat = stats.get(path) or path.stat()
            except OSError:
                continue
            if entries is not None:
                entries.append((path, stat, path in plain_files))
            rows.append([path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns])
        return sorted(rows)

    @staticmethod
    def _matches_label(kind, label):
        return kind == "custom" or label in ({"P", "N"} if kind == "pn" else {_LABELS[kind]})

    def _matches_kind(self, row):
        kind = self._role.lower() if self._role in {"P", "N"} else self._source_kind
        return self._matches_label(kind, row["kind"])

    def _refresh_models(self):
        # Filename hints only narrow the list. They never relabel the draft or
        # certify acquisition compatibility, gates, or an eligible background.
        if self._indexed_catalog is not self._catalog:
            self._indexed_catalog = self._catalog
            self._lookup = {row["id"]: row for row in self._catalog["files"]}
        terms = self._query.casefold().replace("−", "-").split()
        selected = set(self._selected)
        protect_bn = self._protect_measured_bn()
        # Snapshot bindings can run several times per click. Revalidate on
        # open/refresh, on new selections and at acceptance, never in a getter.
        self._hidden_bn = {path for path in selected if self._is_generated_bn(path)} if protect_bn else set()
        rows = []
        for row in self._catalog["files"]:
            # Old optimistic caches predate this marker; hide unknown entries
            # until the worker rechecks their headers, even when selected.
            if protect_bn and (row.get('generatedBN') is not False or row["id"] in self._hidden_bn):
                continue
            if not self._show_all_files and not self._matches_kind(row) and row["id"] not in selected:
                continue
            if terms:
                searchable = (row["source"] + " " + row["detail"]).casefold().replace("−", "-")
                if any(term not in searchable for term in terms):
                    continue
            rows.append(row)
        if self._scans:
            held = self._order()
            rows.sort(key=lambda row: self._fit(row).key if held is None else held[row["id"]])
        self._groups.replace([])
        self._show_files(map(self._described, rows))
        self._start_rank()

    def _chosen_paths(self):
        """Keep previous draft identities, but never show a managed BN as raw."""
        return (path for path in self._selected if path not in self._hidden_bn)

    def _selection_changed(self):
        # A nonmatching row is pinned only while selected. Such edits change
        # list membership, including replacement in a single-file P/N picker.
        changed = self._marked_paths.symmetric_difference(self._selected)
        if not self._show_all_files and any(
                path in self._lookup and not self._matches_kind(self._lookup[path]) for path in changed):
            self._refresh_models()
        else:
            self._hidden_bn.intersection_update(self._selected)
            self._refresh_selection()
            self._start_rank()  # A file from elsewhere is compared as well.
        self.selectionEdited.emit(list(self._selected))

    @Slot(str, "QVariant")
    def setParameter(self, key, value):
        if not self._selection_open:
            return
        if key == "showAllFiles":
            self._show_all_files, self._held_order = bool(value), None
            self._refresh_models()
        elif key in {"query", "focused", "includeAll"}:
            if key == "query":
                self._held_order = None  # The rows move anyway.
            super().setParameter(key, value)

    @Slot(str, bool)
    def selectFile(self, path, selected):
        if not self._selection_open or not self._editing_enabled:
            return
        path = self._local_path(path, Path(self._folder))
        if selected and self._reject_generated_bn((path,)):
            return
        self._selection_touched = True
        if selected:
            self._hidden_bn.discard(path)
            if not self._multiple:
                self._selected = [path]
                self._explicit_selected = {path}
            elif path not in self._selected:
                self._selected.append(path)
                self._explicit_selected.add(path)
            self._focused = path
        elif path in self._selected:
            self._selected.remove(path)
            self._explicit_selected.discard(path)
        self._selection_changed()

    @Slot("QVariantList")
    def addExternal(self, values):
        if not self._selection_open or not self._editing_enabled or not values:
            return False
        paths = [self._local_path(value, Path(self._folder)) for value in values]
        if self._reject_generated_bn(paths):
            return False
        self._hidden_bn.difference_update(paths)
        self._selected = list(dict.fromkeys([*self._selected, *paths])) if self._multiple else paths[-1:]
        self._explicit_selected = set(self._selected)
        self._focused, self._selection_touched = paths[-1], True
        self._selection_changed()
        return True

    def accept_external(self, token, values):
        if not self._selection_open or not self._editing_enabled or token != self._selection_token:
            return False
        return self.addExternal(values) is True

    def _stop_selection(self):
        self._selection_open = False
        self._selection_token += 1
        if self._cancel:
            self._cancel.cancel()
        self._generation += 1
        self._busy = False
        self._stop_watches()
        self._stop_rank()

    def _watch_refresh(self):
        if self._selection_open:
            super()._watch_refresh()

    @Slot()
    @Slot(bool)
    def refresh(self, force=False, *, quiet=False):
        # Reference rows show header-derived state, so a changed file is
        # always rechecked visibly here; ``quiet`` applies to measurements.
        if self._selection_open:
            super().refresh(force, quiet=quiet and self._rechecks_quietly())

    def _rechecks_quietly(self):
        return self._inventory_kind == 'megasweep'

    @Slot(str)
    def invoke(self, action):
        if not self._selection_open:
            return
        if not self._editing_enabled and action in {"browse", "clear", "accept"}:
            return
        if action == "browse":
            namespace = "inline-catalog" if self._inline_selection else "catalog"
            self.dialogRequested.emit(f"{namespace}:{self._selection_token}", self._multiple)
        elif action == "clear":
            self._selection_touched = True
            self._selected, self._explicit_selected = [], set()
            self._selection_changed()
        elif action == "accept":
            if self.snapshot["canAccept"] and not self._reject_generated_bn(self._selected):
                selected = list(self._selected)
                self._stop_selection()
                self.snapshotChanged.emit()
                self.selectionAccepted.emit("drr", selected)
        elif action == "cancel":
            self._stop_selection()
            self.snapshotChanged.emit()
            self.selectionCancelled.emit()
        elif action == "refresh":
            self.refresh()

    @Slot()
    def close(self):
        self._stop_selection()
        super().close()
        self._rank_executor.shutdown(wait=True, cancel_futures=True)


class MegasweepBackgroundSourceCatalogBridge(BackgroundSourceCatalogBridge):
    """Recursive Megasweep inventory with a separate optimistic display cache."""

    def __init__(self, *, settings, parent=None, inline=False):
        super().__init__(settings=settings, parent=parent, inline=inline, inventory_kind='megasweep')
