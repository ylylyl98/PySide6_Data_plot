"""Independent, native Quick Peak Analysis state and lifecycle.

Scientific work and workspace IO use captured background requests. GUI state,
Agg figures and Qt list models are owned by the QGuiApplication thread only.
"""
from __future__ import annotations


from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from math import isfinite
from pathlib import Path
from threading import Event
from time import perf_counter

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, Property, QSettings, QTimer, QUrl, Qt, Signal, Slot

from ui_qt.quick.peak_analysis_plot import PeakAnalysisPlotMixin


def _path(value):
    url = value if isinstance(value, QUrl) else QUrl(str(value))
    return Path(url.toLocalFile() if url.isLocalFile() else str(value)).expanduser().resolve()


def quick_colors(mode="light"):
    from ui_qt.quick.appearance import quick_colors as semantic_colors
    colors = semantic_colors(mode)
    return {**colors, "inset": colors["canvas"]}


class _EntryModel(QAbstractListModel):
    EntryRole = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def roleNames(self):
        return {self.EntryRole: b"entry"}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and 0 <= index.row() < len(self.rows) and role == self.EntryRole:
            return self.rows[index.row()]
        return None

    def replace(self, rows):
        if not rows and not self.rows:
            return
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


_NUMBERS = {
    "x_min": (-1e12, 1e12, .001, 5), "x_max": (-1e12, 1e12, .001, 5),
    "y_min": (-1e12, 1e12, .1, 5), "y_max": (-1e12, 1e12, .1, 5),
    "candidate_floor": (0., 1., .005, 4), "smoothing_window": (5, 501, 2, 0),
    "min_snr": (0., 1000., .5, 1), "prominence": (0., 1., .01, 4),
    "min_width_mev": (0., 1000., .1, 4), "min_distance_mev": (0., 1000., .1, 4),
    "neighbor_support": (0, 5, 1, 0), "neighbor_tolerance_mev": (0., 1000., .1, 3),
    "max_width_mev": (0., 1000., .1, 3), "max_per_row": (0, 10000, 1, 0),
    "max_shift_mev": (.01, 1000., .1, 3), "noise_sigma": (1., 20., .5, 3), "max_gap": (0, 10, 1, 0),
}


class PeakAnalysisBridge(PeakAnalysisPlotMixin, QObject):
    snapshotChanged = Signal()
    plotBackendChanged = Signal()
    cursorChanged = Signal()
    colorsChanged = Signal()
    statusMessage = Signal(str)
    logMessage = Signal(str)
    dialogRequested = Signal(str, str)
    closeReady = Signal()
    operationCompleted = Signal(str, float)
    _completed = Signal(int, str, object, str, str, float)
    _progressed = Signal(int, int)

    def __init__(self, *, settings: QSettings, session_path, reply_server="", parent=None):
        super().__init__(parent)
        self.settings = settings
        self.session_path = _path(session_path)
        self.reply_server = str(reply_server)
        self.datasets = {}
        self.active_key = None
        # None means a workspace was opened directly, so all entries are current.
        self._current_source_keys = None
        self._show_history = False
        self._closed = self._closing = self._close_ready = self._restart_requested = False
        self._busy, self._operation, self._status = False, "", "Open a plotted dataset from the main app, or add a saved workspace."
        self._error = self._last_error = ""
        self._progress = 0
        self._generation = 0
        self._cancel_event = Event()
        self._future = None
        self._queue = deque()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-peak-analysis")
        self._controls_page = "find"
        self._next_controls_page = None
        self._pick_seed = self._show_results = self._show_details = False
        self._selected_branch = ""
        self._result_paths = []
        self._results_model, self._branches_model = _EntryModel(self), _EntryModel(self)
        from ui_qt.quick.appearance import QuickAppearance
        self._appearance = QuickAppearance(settings, self)
        self._colors = {**self._appearance.colors, "inset": self._appearance.colors["canvas"]}
        self._appearance.changed.connect(self._appearance_changed)
        self._publish_timer = QTimer(self)
        self._publish_timer.setSingleShot(True)
        self._publish_timer.timeout.connect(self.snapshotChanged)
        self._plot_timer = QTimer(self)
        self._plot_timer.setSingleShot(True)
        self._plot_timer.timeout.connect(self._render)
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.timeout.connect(self._select_plot_row)
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.timeout.connect(lambda: self._analyze("filter"))
        self._view_timer = QTimer(self)
        self._view_timer.setSingleShot(True)
        self._view_timer.timeout.connect(self._apply_view_range)
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setSingleShot(True)
        self._cursor_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._cursor_timer.timeout.connect(self._cursor_flush)
        self._plot_init()
        self._completed.connect(self._finish)
        self._progressed.connect(self._set_progress)

    @property
    def dataset(self):
        return self.datasets.get(self.active_key)

    def _save_folder(self):
        if self.dataset is None:
            return self.session_path.parent
        from core.peak_output_names import output_folder
        return output_folder(self.dataset, self.session_path.parent)

    @staticmethod
    def _write_history(datasets, active, session):
        from core.peak_workspace import save_workspace
        root = next((item['history_root'] for item in datasets if item.get('history_root')), None)
        if root:
            from core.peak_file_history import save_histories
            return save_histories(datasets, root, active_key=active)
        return save_workspace(session, datasets, active)

    @Property(QObject, notify=plotBackendChanged)
    def plotBackend(self):
        return self._canvas.backend if self._canvas is not None else None

    @Property(QObject, constant=True)
    def resultsModel(self):
        return self._results_model

    @Property(QObject, constant=True)
    def branchesModel(self):
        return self._branches_model

    @Property("QVariantMap", notify=colorsChanged)
    def colors(self):
        return dict(self._colors)

    @Property("QVariantMap", notify=cursorChanged)
    def cursor(self):
        return dict(self._cursor_state)

    @Property("QVariantMap", notify=snapshotChanged)
    def snapshot(self):
        dataset = self.dataset
        result = dataset.get("result") if dataset else None
        choices, products = self._dataset_choices()
        from core.peak_analysis_state import analysis_state
        workflow = analysis_state(dataset) if dataset else {}
        return dict(title="Peak Analysis", status=self._status, error=self._error, busy=self._busy,
            progress=self._progress, operation=self._operation, hasDataset=dataset is not None,
            datasetCount=len(self.datasets), datasetChoices=choices, activeKey=self.active_key or "", products=products,
            showHistory=self._show_history, historyCount=(sum(key not in self._current_source_keys for key in self.datasets)
                if self._current_source_keys is not None else 0),
            datasetName=dataset["name"] if dataset else "", kind=dataset["kind"] if dataset else "", channel=dataset["channel"] if dataset else "",
            row=dataset.get("row", 0) if dataset else 0, rowMaximum=len(dataset["cube"].gate) - 1 if dataset else 0,
            scanLabel=dataset["cube"].gate_label if dataset else "Scan coordinate",
            scanValue=float(dataset["cube"].gate[dataset["row"]]) if dataset else 0.,
            controlsPage=self._controls_page, selectedBranch=self._selected_branch, pickSeed=self._pick_seed,
            workflow=workflow, showWholeBranches=bool(dataset and dataset.get('show_whole_branches')),
            analysisScope=dataset.get("analysis_scope", "map") if dataset else "spectrum",
            showOverlay=dataset.get("show_overlay", True) if dataset else True,
            showRejected=dataset.get("show_rejected", False) if dataset else False,
            markerSize=dataset.get("marker_size", 4) if dataset else 4,
            mapHeightPercent=dataset.get("map_height_percent", self._default_map_share()) if dataset else 69,
            filtersPending=bool(dataset and dataset.get("filters_pending")),
            autoFilters=bool(dataset and dataset.get("auto_filters")),
            canFilter=bool(dataset and dataset.get("candidates")) and not self._busy,
            showResidual=dataset.get("show_residual", False) if dataset else False,
            overlayPosition=dataset.get("overlay_position", "detected") if dataset else "detected",
            showResults=self._show_results, showDetails=self._show_details, taskDetails=self._last_error or "No task errors.",
            resultCount=len(result.get("points", ())) if result else 0, resultMethod=result.get("method", "") if result else "",
            canAnalyze=dataset is not None and not self._busy,
            canTrack=bool(dataset and dataset["branches"]) and not self._busy,
            canFit=bool(workflow.get('can_fit')) and not self._busy,
            canExport=bool(workflow.get('can_export')) and not self._busy and not self._filter_timer.isActive(),
            canApplyOverlay=bool(workflow.get('can_export')) and not self._busy and not self._filter_timer.isActive(),
            plotTool=self._plot_tool, parameterGroups=self._parameter_groups(), cacheStatus=self._cache_status(),
            closeReady=self._close_ready, closing=self._closing, restartRequested=self._restart_requested,
            sessionPath=str(self.session_path), sessionFolderUrl=QUrl.fromLocalFile(str(self.session_path.parent)).toString(),
            resultPaths=list(self._result_paths), saveFolder=str(self._save_folder()))

    def _publish(self):
        if not self._closed and not self._publish_timer.isActive():
            self._publish_timer.start(0)

    def _message(self, text, *, error=False):
        self._status, self._error = str(text), str(text) if error else ""
        self.statusMessage.emit(self._status)
        self.logMessage.emit(self._status)
        self._publish()

    @Slot("QVariantMap")
    def setPalette(self, colors):
        self._colors.update(dict(colors))
        self.colorsChanged.emit()
        self._schedule_plot()

    def _appearance_changed(self):
        self.setPalette({**self._appearance.colors, "inset": self._appearance.colors["canvas"]})

    def _dataset_choices(self):
        groups = {}
        for dataset in self.datasets.values():
            historical = self._current_source_keys is not None and dataset["key"] not in self._current_source_keys
            if historical and not self._show_history:
                continue
            group = (("DRR", dataset["source"], dataset.get("group_id", "legacy"))
                if dataset["kind"] == "DRR" and dataset["channel"] in {"raw", "second"} else ("single", dataset["key"]))
            groups.setdefault(group, []).append(dataset["key"])
        choices, current, counts = [], [], {}
        for keys in groups.values():
            first = self.datasets[keys[0]]
            label = first.get("source_name", first["name"])
            if first["kind"] == "DRR":
                label = label.replace(" · raw · ", " · ").replace(" · second · ", " · ")
            if self._current_source_keys is not None and all(key not in self._current_source_keys for key in keys):
                label += " (previous)"
            counts[label] = counts.get(label, 0) + 1
            suffix = f" ({counts[label]})" if counts[label] > 1 else ""
            choices.append(dict(key=keys[0], label=label + suffix, active=self.active_key in keys, keys=list(keys)))
            if self.active_key in keys:
                current = keys
        products = []
        if self.dataset and self.dataset["kind"] == "DRR" and self.dataset["channel"] in {"raw", "second"}:
            for channel, label in (("raw", "ΔR/R"), ("second", "2nd derivative")):
                target = next((self.datasets[key] for key in current if self.datasets[key]["channel"] == channel), None)
                products.append(dict(channel=channel, label=target.get("product_label", label) if target else label,
                    available=target is not None, active=self.dataset["channel"] == channel))
        return choices, products

    def addDatasets(self, datasets, *, replace_existing=False):
        if self._closed:
            return
        if self._busy:
            self._queue.append(("workspace-datasets" if replace_existing else "datasets", datasets))
            return
        from core.peak_workspace import validate_result
        for dataset in datasets:
            validate_result(dataset, dataset.get("result"))
            if dataset["kind"] == "DRR":
                for previous in self.datasets.values():
                    if previous["key"] != dataset["key"] and previous["kind"] == "DRR" and previous["source"] == dataset["source"] and previous["channel"] == dataset["channel"] and previous.get("group_id", "legacy") == dataset.get("group_id", "legacy"):
                        previous["group_id"] = "previous:" + previous["key"]
            if dataset["key"] in self.datasets and not replace_existing:
                previous = self.datasets[dataset["key"]]
                if dataset["kind"] in {"DRR", "PL"} and "auto_filters" not in previous:
                    previous["auto_filters"] = bool(dataset.get("auto_filters")) and not previous.get("custom_filters", False)
                changed_row = previous.get("row", 0) != dataset.get("row", previous.get("row", 0))
                previous.update(view=dataset.get("view"), reply_server=dataset.get("reply_server", self.reply_server), row=dataset.get("row", previous.get("row", 0)))
                reset_results = changed_row and previous.get("analysis_scope") == "spectrum"
                migrate_drr = dataset["kind"] == "DRR" and previous.get("analysis_workflow_version", 0) < 2
                migrate_pl = (dataset["kind"] == "PL" and previous.get("analysis_workflow_version", 0) < 3
                              and previous.get("analysis_scope", "spectrum") == "spectrum")
                if (migrate_drr or migrate_pl) and not previous.get("analysis_scope_explicit"):
                    new_scope = dataset.get("analysis_scope", "map")
                    reset_results |= previous.get("analysis_scope", "map") != new_scope
                    previous["analysis_scope"] = new_scope
                    previous["scope"] = dataset.get("scope", previous.get("scope", 2))
                    if "custom_range" in dataset:
                        previous["custom_range"] = deepcopy(dataset["custom_range"])
                    for field in ("x_min", "x_max", "y_min", "y_max"):
                        if field in dataset["settings"]:
                            reset_results |= previous["settings"].get(field) != dataset["settings"][field]
                            previous["settings"][field] = dataset["settings"][field]
                    if dataset.get("analysis_scope_explicit"):
                        previous["analysis_scope_explicit"] = True
                    previous["analysis_workflow_version"] = 3
                if reset_results:
                    for field in ("candidates", "result"):
                        previous[field] = None
                    previous.update(branches=[], branch_catalog=[], manual_seeds=False,
                        candidate_assignments={}, segment_assignments={}, overlay_position="detected")
                for field in ("group_id", "source_name", "product_label", "source_processing", "source_export", "processed_path", "processed_path_inferred", "processed_path_hint", "history_root"):
                    if field in dataset:
                        previous[field] = dataset[field]
            else:
                if replace_existing and dataset["key"] in self.datasets:
                    dataset["reply_server"] = self.datasets[dataset["key"]].get("reply_server", self.reply_server)
                self.datasets[dataset["key"]] = dataset
            self.active_key = dataset["key"]
        self._select_dataset()
        self._message("Ready. Choose a range and filter preset, then analyze.")

    def _select_dataset(self):
        dataset = self.dataset
        if dataset is None:
            return
        dataset.setdefault("row", 0)
        dataset["row"] = max(0, min(int(dataset["row"]), len(dataset["cube"].gate) - 1))
        self._pick_seed = False
        if dataset['kind'] != 'PL' and self._controls_page not in {'find', 'branches'}:
            self._controls_page = 'find'
        self._selected_branch = self._selected_branch if any(branch["id"] == self._selected_branch for branch in dataset["branches"]) else next((branch["id"] for branch in dataset["branches"]), "")
        self._update_models()
        self._schedule_plot()
        self._publish()

    def _update_models(self):
        dataset = self.dataset
        if dataset is None:
            self._results_model.replace([])
            self._branches_model.replace([])
            return
        from core.peak_plotting import branch_color
        # Hidden QML lists need no per-point dictionaries or model resets.
        self._branches_model.replace([{**branch, "displayColor": branch_color(branch)} for branch in dataset["branches"]]
            if self._controls_page == "branches" else [])
        if self._show_results:
            names = {branch["id"]: branch["name"] for branch in dataset["branches"]}
            points = (dataset.get("result") or {}).get("points", [])
            self._results_model.replace([{**point, "branch": names.get(point["branch_id"], point["branch_id"])} for point in points])
        else:
            self._results_model.replace([])

    def _start(self, kind, operation, *, dataset_key=None):
        if self._closed or self._busy:
            return False
        self._filter_timer.stop()
        self._generation += 1
        token = self._generation
        self._cancel_event = cancellation = Event()
        self._busy, self._operation, self._progress = True, kind, 0
        self._refresh_peak_selection()
        started = perf_counter()
        def run():
            def progress(value):
                if not self._closed:
                    self._progressed.emit(token, int(value))
            return operation(cancellation.is_set, progress)
        future = self._future = self._executor.submit(run)
        def done(task):
            import traceback
            try:
                payload, error, details = task.result(), "", ""
            except Exception as exception:
                payload, error, details = None, str(exception) or type(exception).__name__, traceback.format_exc()
            if not self._closed:
                self._completed.emit(token, kind, (dataset_key, payload), error, details, (perf_counter() - started) * 1000)
        future.add_done_callback(done)
        self._publish()
        return True

    @Slot(int, int)
    def _set_progress(self, token, value):
        if token == self._generation and self._busy:
            self._progress = max(0, min(100, value))
            self._publish()

    @Slot(int, str, object, str, str, float)
    def _finish(self, token, kind, payload, error, details, elapsed):
        if self._closed or token != self._generation:
            return
        self._busy, self._operation, self._future = False, "", None
        key, result = payload
        cancelled = self._cancel_event.is_set()
        if cancelled or error:
            self._next_controls_page = None
        if not cancelled and not error and kind == 'initial-snapshot':
            history, result, history_error, per_file = result
            if per_file:
                self.datasets.clear()
                self.active_key = None
                self._result_paths = []
            if history:
                self.addDatasets(history[0], replace_existing=True)
            if history_error:
                self.logMessage.emit(history_error)
            kind = 'snapshot'
        if cancelled:
            self._message("Cancelled; previous results kept.")
        elif error:
            self._last_error = details
            if kind == "save-close":
                self._closing = False
                self._restart_requested = False
            self._message(error, error=True)
        elif kind in {"restore", "snapshot", "workspace"}:
            datasets, active = result
            for dataset in datasets:
                if kind == "snapshot":
                    dataset["reply_server"] = getattr(self, "_loading_reply", "") or self.reply_server
                    # Older main-app handoffs may still carry the former
                    # implicit single-spectrum default even in a new child.
                    if (dataset["kind"] == "PL" and dataset.get("analysis_workflow_version", 0) < 3
                            and not dataset.get("analysis_scope_explicit")
                            and dataset.get("analysis_scope", "spectrum") == "spectrum"):
                        cube = dataset["cube"]
                        dataset.update(analysis_scope="map", scope=0, analysis_workflow_version=3,
                            candidates=None, result=None, branches=[], branch_catalog=[], manual_seeds=False,
                            candidate_assignments={}, segment_assignments={}, overlay_position="detected")
                        dataset["settings"].update(x_min=float(cube.energy.min()), x_max=float(cube.energy.max()),
                                                   y_min=float(cube.gate.min()), y_max=float(cube.gate.max()))
            if kind == "snapshot":
                self._current_source_keys = {dataset["key"] for dataset in datasets}
                self._show_history = False
            else:
                self._current_source_keys = None
                self._show_history = False
            self.addDatasets(sorted(datasets, key=lambda dataset: dataset["key"] == active), replace_existing=kind in {"workspace", "restore"})
        elif kind in {"detect", "filter", "auto-filter", "track", "fit", "find-fit", "seed"} and key in self.datasets:
            target = self.datasets[key]
            for field in ("candidates", "result", "branches", "branch_catalog", "manual_seeds", "manual_peak_edits", "candidate_assignments", "segment_assignments", "overlay_position", "filters_pending", "detection_dirty"):
                if field in result:
                    target[field] = result[field]
            if kind in {"detect", "auto-filter", "find-fit"} and result.get("auto_filters"):
                target["settings"] = result["settings"]
                target["auto_filters"] = True
                target["auto_filter_summary"] = result.get("auto_filter_summary", "")
                target["custom_filters"] = False
            if kind in {"detect", "find-fit"}:
                target["show_overlay"] = True
            if self._next_controls_page and kind in {'detect', 'fit'}:
                self._controls_page = self._next_controls_page
                self._next_controls_page = None
                if kind == 'detect':
                    target['show_residual'] = False
            if target['kind'] == 'PL' and kind == 'fit':
                target['show_residual'] = True
            self._pick_seed = False
            if kind == 'seed' and target['kind'] == 'PL':
                target['show_overlay'] = True
                target.pop('_manual_peak_draft', None)
                edits = [edit for edit in target.get('manual_peak_edits', []) if edit['row'] == target['row'] and edit['action'] == 'set']
                if edits:
                    self._selected_branch = edits[-1]['branch_id']
            self._last_error = "\n".join((target.get("result") or {}).get("notices", []))
            self._update_models()
            self._schedule_plot()
            points = (target.get("result") or {}).get("points", [])
            text = (f"{sum(point['status'] == 'accepted' for point in points)} positions across {len(target['branches'])} branches."
                    if kind not in {"detect", "filter", "auto-filter", "seed"} else self._cache_status())
            if kind in {"fit", "find-fit"}:
                text += f" {sum(point.get('fit_status') == 'ok' for point in points)} valid fits."
            if not points:
                text = "No features found. Try Sensitive, widen the range, or adjust Custom filters."
            elif kind == "filter" and target["kind"] == "PL":
                text += " Click Find & Fit to update the fit."
            notices = (target.get("result") or {}).get("notices", [])
            if notices:
                text += " " + " ".join(notices)
            self._message(text or "Manual seed ready. Connect selected branches to track it.")
        elif kind == "export":
            self._result_paths = list(result)
            self._message(f"Saved {len(result)} analysis files: " + str(Path(result[0]).parent))
        elif kind == "overlay":
            self._message("Overlay sent to the matching main-app dataset.")
        elif kind == "save-copy":
            self._message("Workspace copy saved: " + str(result))
        elif kind == "save-figure":
            self._result_paths = list(result)
            self._message(f"Saved {len(result)} figure(s): " + str(Path(result[0]).parent))
        elif kind == "save-close":
            self._close_ready = True
            self.closeReady.emit()
        self.operationCompleted.emit(kind, elapsed)
        self._publish()
        if self._closing and not self._close_ready and (not error or cancelled):
            self._save_before_close()
        elif not self._busy and self._queue:
            QTimer.singleShot(0, self._drain)

    def _drain(self):
        if self._closed or self._closing or self._busy or not self._queue:
            return
        kind, value = self._queue.popleft()
        if kind in {"datasets", "workspace-datasets"}:
            self.addDatasets(value, replace_existing=kind == "workspace-datasets")
        else:
            self.loadSnapshot(*value)
        if not self._busy and self._queue:
            QTimer.singleShot(0, self._drain)

    @Slot()
    def restore(self):
        if self._closed:
            return
        from core.peak_workspace import load_workspace
        path = self.session_path
        if not path.is_file() and not (path.parent / 'peak-history-last.json').is_file():
            return
        def read(cancel, progress):
            from core.peak_file_history import load_last_histories
            previous = load_last_histories(path.parent)
            return previous if previous is not None else load_workspace(path)
        self._message("Restoring Peak Analysis workspace…")
        self._start("restore", read)

    def loadSnapshot(self, path, fresh=True, reply_server=""):
        if self._closed:
            return
        path = _path(path)
        if self._busy:
            self._queue.append(("load", (path, fresh, reply_server)))
            return
        from core.peak_workspace import load_workspace
        self._loading_reply = str(reply_server)
        if reply_server:
            self.reply_server = str(reply_server)
        if fresh:
            self._load_current_snapshot(path)
            return
        self._message("Loading numeric data snapshot…" if fresh else "Loading saved analysis workspace…")
        self._start("snapshot" if fresh else "workspace", lambda cancel, progress: load_workspace(path, fresh_snapshot=fresh))

    def loadInitialSnapshot(self, path, reply_server=''):
        """Restore saved choices and the handoff in one transaction/first plot."""
        if self._closed:
            return
        if self._busy or self.datasets:
            self.loadSnapshot(path, True, reply_server)
            return
        self._loading_reply = str(reply_server)
        if reply_server:
            self.reply_server = str(reply_server)
        self._load_current_snapshot(_path(path), initial=True)

    def _load_current_snapshot(self, incoming, *, initial=False):
        from core.peak_workspace import load_workspace
        from ui_qt.quick.peak_analysis_workflow import capture_request
        session = self.session_path
        previous = [capture_request(item) for item in self.datasets.values()]
        active = self.active_key
        def load(cancel, progress):
            fresh = load_workspace(incoming, fresh_snapshot=True)
            history, history_error = None, ''
            root = next((item['history_root'] for item in fresh[0] if item.get('history_root')), None)
            if root:
                from core.peak_file_history import load_histories, save_histories
                if previous:
                    save_histories(previous, root, active_key=active)
                saved, report = load_histories(fresh[0], root, legacy_path=session)
                history = saved, None
                history_error = str(report.get('warning', ''))
            elif initial and session.is_file():
                try:
                    history = load_workspace(session)
                except ValueError as error:
                    history_error = str(error)
            return history, fresh, history_error, bool(root)
        self._message('Loading current data and saved analysis choices…')
        self._start('initial-snapshot', load)

    @Slot(str, "QVariantList")
    def openFiles(self, kind, urls):
        if not urls:
            return
        path = _path(urls[0])
        if kind in {"workspace", "snapshot"}:
            self.loadSnapshot(path, kind == "snapshot")
        elif kind == "save-copy":
            self.saveWorkspace(str(path))
        elif kind == "save-figure":
            self.saveFigure(str(path))

    def _analyze(self, action):
        if self.dataset is None or self._busy or self._closing:
            return
        from ui_qt.quick.peak_analysis_workflow import analyze_dataset, capture_request
        self._filter_timer.stop()
        dataset = capture_request(self.dataset)
        self._message({"detect": "Finding features…", "find-fit": "Finding and fitting PL peaks…", "filter": "Filtering cached candidates…",
            "auto-filter": "Generating filters from the candidate data…",
            "track": "Connecting selected branches…", "fit": "Fitting selected PL branches…"}[action])
        self._start(action, lambda cancel, progress: analyze_dataset(dataset, action, cancelled=cancel, progress=progress), dataset_key=dataset["key"])

    def _start_seed(self, energy):
        from ui_qt.quick.peak_analysis_workflow import add_seed, capture_request
        dataset = capture_request(self.dataset)
        if dataset['kind'] == 'PL':
            from core.pl_manual_peaks import edit_pl_peak
            draft = dict(self._manual_peak_draft(self.dataset))
            self._start('seed', lambda cancel, progress: edit_pl_peak(dataset, dataset['row'], energy,
                width_mev=draft['width_mev'], move_limit_mev=draft['move_limit_mev'], fixed=draft['fixed']), dataset_key=dataset['key'])
            return
        self._start("seed", lambda cancel, progress: add_seed(dataset, dataset["row"], energy), dataset_key=dataset["key"])

    def _queue_filter(self):
        if self.dataset:
            self.dataset["auto_filters"] = False
            self.dataset["filters_pending"] = True
            self._refresh_peak_selection()
            if self.dataset['kind'] == 'PL':
                from core.peak_analysis_state import invalidate_fit
                invalidate_fit(self.dataset)
                self._schedule_plot()
            self._message("Filter settings changed. Click Apply filters." if self.dataset.get("candidates") else "Find candidates first, then Apply filters.")
        self._publish()

    def _clear_scope_results(self):
        """A new analysis target must not export or fit the previous target's seeds."""
        dataset = self.dataset
        self._filter_timer.stop()
        for key in ("candidates", "result"):
            dataset[key] = None
        dataset.update(branches=[], branch_catalog=[], manual_seeds=False,
            candidate_assignments={}, segment_assignments={}, overlay_position="detected")
        self._selected_branch = ""
        self._update_models()
        self._schedule_plot()
        self._message("Selection changed. Find peaks to start reviewing this range.")

    def _scope_settings(self, dataset):
        cube, scope = dataset["cube"], dataset.get("scope", 0)
        if scope == 2:
            return dataset.get("custom_range") or {key: dataset["settings"][key] for key in ("x_min", "x_max", "y_min", "y_max")}
        view = dataset.get("view") or {}
        xlim = view.get("xlim", (float(cube.energy.min()), float(cube.energy.max()))) if scope == 1 else (float(cube.energy.min()), float(cube.energy.max()))
        ylim = view.get("ylim", (float(cube.gate.min()), float(cube.gate.max()))) if scope == 1 else (float(cube.gate.min()), float(cube.gate.max()))
        return dict(x_min=min(xlim), x_max=max(xlim), y_min=min(ylim), y_max=max(ylim))

    def _apply_scope_settings(self):
        dataset = self.dataset
        if dataset is None:
            return
        bounds = self._scope_settings(dataset)
        if any(dataset["settings"][key] != value for key, value in bounds.items()):
            dataset["settings"].update(bounds)
            self._queue_filter()
        self._publish()

    @Slot(str, "QVariant")
    def setParameter(self, key, value):
        if self._closed:
            return
        if hasattr(value, "toVariant"):
            value = value.toVariant()
        dataset = self.dataset
        if self._busy and key not in {"showOverlay", "markerSize"}:
            return
        try:
            if key == "showHistory":
                self._show_history = bool(value)
                if not self._show_history and self._current_source_keys is not None and self.active_key not in self._current_source_keys:
                    self.active_key = next((item for item in reversed(self.datasets) if item in self._current_source_keys), None)
                    self._select_dataset()
                self._publish()
                return
            if key == "controlsPage":
                if value in {"find", "branches", "fit", "results"}:
                    self._controls_page = value
                    self._pick_seed = False
                    self._refresh_peak_selection()
                    if dataset and dataset['kind'] == 'PL' and value in {'find', 'branches', 'fit'}:
                        dataset['plot_view'] = 'spectra'
                        if value in {'find', 'branches'}:
                            dataset['show_residual'] = False
                        if self._canvas is not None and 'map_height_percent' not in dataset:
                            self._resize_plot()
                            self._canvas.draw_idle()
                        self._schedule_plot()
                    self._update_models()
                self._publish()
                return
            if key == "dataset":
                choices, _ = self._dataset_choices()
                group = next((choice for choice in choices if choice["key"] == value), None)
                if group:
                    channel = dataset["channel"] if dataset else "raw"
                    self.active_key = next((item for item in group["keys"] if self.datasets[item]["channel"] == channel), group["keys"][0])
                    self._select_dataset()
                return
            if dataset is None:
                return
            if key == "mapHeightPercent":
                if value == "auto":
                    dataset.pop("map_height_percent", None)
                else:
                    value = float(value)
                    if not isfinite(value):
                        raise ValueError("Map height must be finite.")
                    dataset["map_height_percent"] = max(20, min(80, round(value)))
                if self._canvas is not None:
                    self._resize_plot()
                    self._canvas.draw_idle()
                self._publish()
                return
            if key == "exportCurveScope":
                if value not in {"current", "all"}:
                    raise ValueError("Choose current or all analyzed spectra.")
                dataset["export_curve_scope"] = value
                self._update_models()
                self._publish()
                return
            if key == "analysisPlot":
                if value not in {"spectra", "trends"}:
                    raise ValueError("Choose spectra or fitted trends.")
                dataset['plot_view'] = value
                self._update_models()
                self._schedule_plot()
                self._publish()
                return
            if key == "analysisScope":
                if value not in {"spectrum", "map"}:
                    raise ValueError("Choose Current spectrum or Full map.")
                dataset["analysis_scope_explicit"] = True
                if value != dataset.get("analysis_scope", "map"):
                    dataset["analysis_scope"] = value
                    self._clear_scope_results()
                self._publish()
                return
            if key == "filterPreset":
                if value == "Auto from data":
                    if dataset.get("candidates"):
                        self.invoke("auto-filter")
                    else:
                        dataset["auto_filters"] = True
                        self._message("Find candidates will generate and apply filters from the data.")
                elif value == "All candidates" and dataset["kind"] == "DRR":
                    self.invoke("reset-filters")
                elif value == "Custom":
                    dataset["custom_filters"] = True
                    dataset["auto_filters"] = False
                elif value in {"Balanced", "Sensitive", "Strict"}:
                    self.invoke("preset:" + value)
                self._publish()
                return
            if key == "product":
                import numpy as np
                choices, _ = self._dataset_choices()
                group = next(choice for choice in choices if self.active_key in choice["keys"])
                target = next((self.datasets[item] for item in group["keys"] if self.datasets[item]["channel"] == value), None)
                if target is not None and target is not dataset:
                    old_row = target["row"]
                    target["row"] = int(np.argmin(abs(target["cube"].gate - dataset["cube"].gate[dataset["row"]])))
                    target["view"] = {**(target.get("view") or {}), **{key: item for key, item in (dataset.get("view") or {}).items() if key in {"xlim", "ylim"}}}
                    self.active_key = target["key"]
                    if old_row != target["row"] and target.get("analysis_scope") == "spectrum":
                        self._clear_scope_results()
                    self._select_dataset()
                return
            if key in {"row", "resultRow"}:
                if key == "resultRow":
                    value = (dataset.get("result") or {}).get("points", [])[int(value)]["row_index"]
                previous_row = dataset["row"]
                dataset["row"] = max(0, min(int(value), len(dataset["cube"].gate) - 1))
                if dataset.get("analysis_scope") == "spectrum" and previous_row != dataset["row"]:
                    self._clear_scope_results()
                self._row_timer.start(0)
            elif key.startswith("manual.") and dataset['kind'] == 'PL':
                field = key.partition('.')[2]
                draft = self._manual_peak_draft(dataset)
                if field == 'target':
                    self._selected_branch = str(value)
                    dataset.pop('_manual_peak_draft', None)
                    self._refresh_peak_selection()
                elif field == 'fixed':
                    draft[field] = bool(value)
                elif field in {'energy', 'width_mev', 'move_limit_mev'}:
                    numeric = float(value)
                    if not isfinite(numeric) or (field != 'energy' and numeric <= 0):
                        raise ValueError('Enter a finite position and positive width / movement range.')
                    draft[field] = numeric
                self._update_models()
            elif key == "selectedBranch":
                branch = next((branch for branch in dataset["branches"] if branch["id"] == str(value)), None)
                if branch is not None:
                    self._selected_branch = str(value)
                    if dataset['kind'] != 'PL' or not any(p.get('branch_id') == str(value) and p['row_index'] == dataset['row']
                            for p in (dataset.get('result') or {}).get('points', [])):
                        dataset["row"] = branch["seed_row"]
                    dataset.pop('_manual_peak_draft', None)
                    self._refresh_peak_selection()
                    self._row_timer.start(0)
            elif key.startswith("branch."):
                _, identity, field = key.split(".", 2)
                for group in (dataset["branches"], dataset.get("branch_catalog", []),
                        (dataset.get("result") or {}).get("branches", []), (dataset.get("result") or {}).get("branch_catalog", [])):
                    for branch in group:
                        if branch["id"] == identity:
                            if field == "name":
                                branch[field] = str(value).strip() or branch["name"]
                            elif field == "enabled":
                                branch[field] = bool(value)
                if field == "enabled":
                    if dataset.get("result"):
                        dataset["result"]["fits"] = []
                        for point in dataset["result"]["points"]:
                            for fitted_field in ("fit_status", "fit_center", "center_error_ev", "fwhm_mev", "fwhm_error_mev", "height", "height_error", "area", "area_error", "fit_area_full", "fit_area_full_error", "uncertainty_status", "rms"):
                                point.pop(fitted_field, None)
                    dataset["overlay_position"] = "detected"
                    if dataset['kind'] == 'PL':
                        from core.peak_analysis_state import invalidate_fit
                        invalidate_fit(dataset)
                    else:
                        self._queue_filter()
                self._update_models()
                self._schedule_plot()
            elif key == "markerSize":
                from core.peak_plotting import resize_overlay
                dataset["marker_size"] = max(1, min(64, int(value)))
                if self._heat is not None:
                    resize_overlay(self._heat, dataset["marker_size"])
                    self._canvas.draw_idle()
            elif key == 'showWholeBranches':
                dataset['show_whole_branches'] = bool(value)
                self._update_models()
            elif key in {"showOverlay", "showResidual", "showRejected", "pickSeed"}:
                if key == "pickSeed":
                    self._pick_seed = bool(value)
                else:
                    dataset[{"showOverlay": "show_overlay", "showResidual": "show_residual", "showRejected": "show_rejected"}[key]] = bool(value)
                    self._schedule_plot()
            elif key == "overlayPosition":
                if value not in {"detected", "fitted"} or value == "fitted" and dataset["kind"] != "PL":
                    raise ValueError("Fitted centers are available only for valid PL fits.")
                dataset["overlay_position"] = value
                self._schedule_plot()
            elif key == "scope":
                dataset["scope"] = max(0, min(2, int(value)))
                self._apply_scope_settings()
            elif key == 'pl_weak_features' and dataset['kind'] == 'PL':
                dataset['settings'][key] = bool(value)
                dataset['filters_pending'] = True
                dataset['detection_dirty'] = True
                self._refresh_peak_selection()
                from core.peak_analysis_state import invalidate_fit
                invalidate_fit(dataset)
                if value:
                    dataset['settings']['candidate_floor'] = 0.
                self._message('Detection settings changed. Click Find to rebuild candidates before applying filters.')
            elif key in {'remove_scatter', 'neighbor_adaptive'} and dataset['kind'] == 'DRR':
                dataset['settings'][key] = bool(value)
                dataset['custom_filters'] = True
                self._queue_filter()
            elif key in _NUMBERS or key in {"detection_method", "polarity", "model"}:
                settings = dataset["settings"]
                if key in _NUMBERS:
                    lower, upper, _, decimals = _NUMBERS[key]
                    value = float(value)
                    if not isfinite(value) or not lower <= value <= upper:
                        raise ValueError("Peak Analysis parameter is outside its allowed range.")
                    if decimals == 0:
                        value = int(round(value))
                    if key == "smoothing_window" and value % 2 == 0:
                        value += 1
                elif value not in {"detection_method": {"local", "sg"}, "polarity": {"both", "peaks", "dips"}, "model": {"Lorentzian", "Gaussian", "Asymmetric Lorentzian"}}[key]:
                    raise ValueError("Unknown Peak Analysis option.")
                if key == "polarity" and dataset["kind"] == "PL":
                    value = "peaks"
                if settings.get(key) == value:
                    return
                settings[key] = value
                if key == 'model' and dataset['kind'] == 'PL':
                    from core.peak_analysis_state import invalidate_fit
                    invalidate_fit(dataset)
                    self._schedule_plot()
                    self._message('Peak shape changed. Fit the checked peaks again; detection and filters are unchanged.')
                    return
                if key in {"min_snr", "prominence", "min_width_mev", "min_distance_mev", "neighbor_support", "neighbor_tolerance_mev", "max_width_mev", "max_per_row"}:
                    dataset["custom_filters"] = True
                if key in {"x_min", "x_max", "y_min", "y_max"}:
                    dataset["scope"] = 2
                    dataset["custom_range"] = {field: settings[field] for field in ("x_min", "x_max", "y_min", "y_max")}
                if key not in {"detection_method", "smoothing_window", "candidate_floor"}:
                    self._queue_filter()
                else:
                    if dataset['kind'] == 'PL':
                        from core.peak_analysis_state import invalidate_fit
                        invalidate_fit(dataset)
                        dataset.update(detection_dirty=True, filters_pending=True)
                        self._refresh_peak_selection()
                        self._schedule_plot()
                    self._message("Detection settings changed. Find all peaks to rebuild; existing cached measurements remain unchanged.")
        except (ValueError, TypeError, KeyError, IndexError, StopIteration) as error:
            self._message(str(error), error=True)
        self._publish()

    @Slot(str)
    def invoke(self, action):
        if self._closed:
            return
        if action == "cancel":
            if not self._closing:
                self._cancel_event.set()
            return
        if action == "close":
            self.requestClose()
            return
        if action == "restart":
            self._restart_requested = True
            self.requestClose()
            return
        if self._busy:
            return
        dataset = self.dataset
        if action in {'workflow-find', 'workflow-fit'} and dataset:
            self._next_controls_page = 'branches' if action == 'workflow-find' else 'results'
            action = 'detect' if action == 'workflow-find' else 'fit'
        if action in {"detect", "filter", "auto-filter", "track", "fit", "find-fit"}:
            self._analyze(action)
        elif action.startswith("preset:") and dataset:
            from core.peak_profiles import filter_presets
            name = action.partition(":")[2]
            presets = filter_presets(dataset["cube"], dataset["kind"], dataset["channel"], dataset.get("product_label", ""))
            if name in presets:
                dataset["settings"].update(presets[name])
                dataset["custom_filters"] = False
                self._queue_filter()
        elif action == "reset-filters" and dataset:
            dataset["custom_filters"] = False
            dataset["settings"].update(prominence=0., min_width_mev=0., min_distance_mev=0., min_snr=0.,
                neighbor_support=0, max_width_mev=0., max_per_row=0, remove_scatter=False, neighbor_adaptive=False)
            if dataset["kind"] == "PL":
                dataset["scope"] = 0
                dataset["settings"]["polarity"] = "peaks"
            self._apply_scope_settings()
            self._queue_filter()
        elif action in {'manual-add', 'manual-move', 'manual-exclude', 'manual-restore'} and dataset and dataset['kind'] == 'PL':
            from core.pl_manual_peaks import edit_pl_peak, exclude_pl_peak, restore_pl_peak_edits
            from ui_qt.quick.peak_analysis_workflow import capture_request
            captured, row = capture_request(dataset), dataset['row']
            draft, branch = dict(self._manual_peak_draft(dataset)), self._selected_branch
            def edit(cancel, progress):
                if action == 'manual-exclude':
                    return exclude_pl_peak(captured, row, branch)
                if action == 'manual-restore':
                    return restore_pl_peak_edits(captured, row)
                return edit_pl_peak(captured, row, draft['energy'],
                    branch_id=branch if action == 'manual-move' else None,
                    width_mev=draft['width_mev'], move_limit_mev=draft['move_limit_mev'], fixed=draft['fixed'])
            self._start('seed', edit, dataset_key=dataset['key'])
        elif action == "exclude-branch" and self._selected_branch:
            self.setParameter("branch." + self._selected_branch + ".enabled", False)
        elif action in {"pick-seed", "manual-pick"}:
            self._pick_seed = not self._pick_seed
        elif action in {"results", "close-results"}:
            self._show_results = action == "results"
            self._update_models()
        elif action in {"task-details", "close-details"}:
            self._show_details = action == "task-details"
        elif action in {"save-results", "save-data"}:
            self._save_results()
        elif action == 'save-figure-auto' and dataset:
            from core.peak_output_names import output_stem
            destination = self._save_folder() / (output_stem(dataset) + '_figure.png')
            self.saveFigure(str(destination), automatic=True)
        elif action == 'open-save-folder' and dataset:
            from PySide6.QtGui import QDesktopServices
            folder = self._save_folder()
            try:
                folder.mkdir(parents=True, exist_ok=True)
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                    self._message('Could not open save folder: ' + str(folder), error=True)
            except OSError as error:
                self._message(str(error), error=True)
        elif action in {"open-workspace", "save-copy", "export-dialog", "save-figure"}:
            if action == "save-figure" and not self._figure_save_ready():
                return
            destination = self.session_path if action == 'save-copy' else self._save_folder()
            self.dialogRequested.emit(action, QUrl.fromLocalFile(str(destination)).toString())
        elif action == "apply-overlay" and self.snapshot['canApplyOverlay']:
            from ui_qt.quick.peak_analysis_workflow import capture_request, send_overlay
            captured = capture_request(dataset)
            session, reply = self.session_path, dataset.get("reply_server", self.reply_server)
            self._message("Sending overlay to the matching main-app data…")
            self._start("overlay", lambda cancel, progress: send_overlay(captured, session, reply, cancelled=cancel, progress=progress))
        elif action in {"home", "back", "forward", "pan", "zoom"} and self._navigation is not None:
            getattr(self._navigation, action)()
            self._plot_tool = str(self._navigation.mode.name).lower() if self._navigation.mode else ""
        self._publish()

    @Slot(str)
    def exportTo(self, folder):
        if self._closed or not self.snapshot['canExport']:
            return
        from ui_qt.quick.peak_analysis_workflow import capture_request, export_analysis, refresh_source_export
        dataset, destination = capture_request(self.dataset), _path(folder)
        self._message("Saving Excel results, source plot overlay and analysis JSON…")
        session = self.session_path
        self._start("export", lambda cancel, progress: export_analysis(destination,
            refresh_source_export(dataset, session, cancelled=cancel), cancelled=cancel, progress=progress))

    def _save_results(self):
        if self._closed or not self.snapshot['canExport']:
            return
        from ui_qt.quick.peak_analysis_workflow import capture_request, export_analysis, refresh_source_export
        dataset, destination = capture_request(self.dataset), self._save_folder()
        datasets, active, session = [capture_request(item) for item in self.datasets.values()], self.active_key, self.session_path
        def write(cancel, progress):
            destination.mkdir(parents=True, exist_ok=True)
            self._write_history(datasets, active, session)
            current = refresh_source_export(dataset, session, cancelled=cancel)
            return export_analysis(destination, current, cancelled=cancel, progress=progress)
        self._message('Saving Excel results, source plot overlay and analysis JSON…')
        self._start('export', write)

    @Slot(str)
    def saveWorkspace(self, path):
        if self._closed or self._busy:
            return
        from core.peak_workspace import save_workspace
        from ui_qt.quick.peak_analysis_workflow import capture_request
        destination = _path(path)
        datasets, active = [capture_request(item) for item in self.datasets.values()], self.active_key
        def write(cancel, progress):
            save_workspace(destination, datasets, active)
            return str(destination)
        self._message("Saving workspace copy…")
        self._start("save-copy", write)

    def _figure_save_ready(self):
        if self.dataset is None:
            return False
        if self.dataset.get("detection_dirty"):
            self._message("Detection settings changed. Find peaks before saving the figure.", error=True)
            return False
        if self.dataset.get("filters_pending") or self._filter_timer.isActive():
            self._message("Apply filters before saving the figure.", error=True)
            return False
        return True

    @Slot(str)
    def saveFigure(self, path, *, automatic=False):
        if self._closed or self._busy or self.dataset is None:
            return
        if not self._figure_save_ready():
            return
        from ui_qt.quick.peak_analysis_workflow import capture_request
        dataset, destination = capture_request(self.dataset), _path(path)
        def write(cancel, progress):
            from core.peak_figure_export import export_source_figures
            from ui_qt.quick.peak_analysis_workflow import refresh_source_export
            current = refresh_source_export(dataset, self.session_path, cancelled=cancel)
            return export_source_figures(destination, current, cancelled=cancel)
        self._start("save-figure", write)

    @Slot()
    def requestClose(self):
        if self._closed or self._close_ready:
            return
        self._closing = True
        self._filter_timer.stop()
        self._view_timer.stop()
        self._queue.clear()
        if self._busy:
            self._cancel_event.set()
        else:
            self._save_before_close()
        self._publish()

    def _save_before_close(self):
        if self._busy or self._close_ready:
            return
        if not self.datasets:
            self._close_ready = True
            self.closeReady.emit()
            return
        from ui_qt.quick.peak_analysis_workflow import capture_request
        datasets, active, path = [capture_request(item) for item in self.datasets.values()], self.active_key, self.session_path
        self._message("Saving analysis history before closing…")
        self._start("save-close", lambda cancel, progress: self._write_history(datasets, active, path))

    def _cache_status(self):
        dataset = self.dataset
        if dataset is None or not dataset.get("candidates"):
            return "No candidates yet."
        from core.peak_candidates import detection_settings
        pool, result = dataset["candidates"], dataset.get("result") or {}
        config = pool["settings"]
        method = "Local extrema" if config["detection_method"] == "local" else f"SG ({config['smoothing_window']} samples) + extrema"
        rows = len(pool["detected_rows"]) if "detected_rows" in pool else pool["rows"]
        text = f"{len(result.get('points', [])):,} kept / {len(pool['points']):,} candidates · {rows} spectra\nCached: {method}"
        if not pool.get("quality"):
            text += "\nLegacy cache: choose a preset to add noise evidence."
        if detection_settings(dataset["settings"]) != config:
            text += ("\nPL detection mode changed. Find again before filtering." if dataset['kind'] == 'PL'
                     and bool(dataset['settings'].get('pl_weak_features')) != bool(config.get('pl_weak_features'))
                     else "\nDetection changed. Find all peaks to rebuild; filters use the existing cache.")
        if dataset["settings"]["prominence"] < config["candidate_floor"]:
            text += "\nBelow cached floor: lower Candidate floor and find again for weaker features."
        if dataset.get("filters_pending"):
            text += "\nFind again to apply the detection change." if dataset.get('detection_dirty') else "\nFilter changes not applied. Click Apply filters."
        return text

    @staticmethod
    def _filter_preview_summary(dataset):
        from core.peak_filter_preview import preview_summary
        text = preview_summary(dataset.get('result'))
        if dataset.get('filters_pending'):
            text = 'Preview shows the last applied filters. Click Apply filters to update.\n' + text
        return text

    @staticmethod
    def _scatter_summary(dataset):
        from core.peak_filter_preview import scatter_summary
        text = scatter_summary(dataset.get('result'))
        if text and dataset.get('filters_pending'):
            text = 'Last applied result; draft changes pending. ' + text
        return text

    def _manual_peak_draft(self, dataset):
        context = (dataset['row'], self._selected_branch)
        draft = dataset.get('_manual_peak_draft')
        if not draft or tuple(draft.get('context', ())) != context:
            point = next((p for p in (dataset.get('result') or {}).get('points', [])
                if p['row_index'] == dataset['row'] and p.get('branch_id') == self._selected_branch), {})
            energy = float(point.get('energy', dataset['cube'].energy[len(dataset['cube'].energy)//2]))
            draft = dict(context=context, energy=energy, width_mev=float(point.get('width_mev') or 5.),
                move_limit_mev=max(.001, (point.get('fit_center_max', energy+.003)-energy)*1000),
                fixed=bool(point.get('fit_center_fixed', False)))
            dataset['_manual_peak_draft'] = draft
        return draft

    def _parameter_groups(self):
        legacy = self._legacy_parameter_groups()
        if self.dataset and self.dataset['kind'] == 'PL':
            from ui_qt.quick.peak_analysis_pages import pl_parameter_groups
            return pl_parameter_groups(self, legacy, self._legacy_parameter_groups(page='find'))
        return legacy

    def _legacy_parameter_groups(self, page=None):
        dataset = self.dataset
        if dataset is None:
            return []
        from core.peak_profiles import filter_presets, profile_name, recommended_detection_method
        values, editable = dataset["settings"], not self._busy
        presets = filter_presets(dataset["cube"], dataset["kind"], dataset["channel"], dataset.get("product_label", ""))
        derivative = recommended_detection_method(dataset["kind"], dataset["channel"], dataset.get("product_label", "")) == "local"
        def number(key, label, **extra):
            minimum, maximum, step, decimals = _NUMBERS[key]
            return dict(key=key, type="number", label=label, value=values[key], min=minimum, max=maximum,
                step=step, decimals=decimals, enabled=editable, **extra)
        def action(key, label, enabled=editable, **extra):
            return dict(key=key, type="action", label=label, enabled=enabled, **extra)
        def choice(key, label, value, options, **extra):
            return dict(key=key, type="choice", label=label, value=value,
                options=[dict(value=item, label=title) for item, title in options], enabled=editable, **extra)
        if (page or self._controls_page) == "branches":
            manual = not dataset.get("candidates") or dataset.get("manual_seeds")
            pl = dataset['kind'] == 'PL'
            manual_groups = []
            if pl:
                draft = self._manual_peak_draft(dataset)
                points = [p for p in (dataset.get('result') or {}).get('points', [])
                    if p['row_index'] == dataset['row'] and p.get('branch_id')]
                names = {b['id']: b['name'] for b in dataset['branches']}
                selected = any(p['branch_id'] == self._selected_branch for p in points)
                def manual_number(key, label, minimum, maximum, step, decimals):
                    return dict(key='manual.'+key, type='number', label=label, value=draft[key],
                        min=minimum, max=maximum, step=step, decimals=decimals, enabled=editable)
                manual_groups = [dict(key='manual-peaks', title='Edit current spectrum', fields=[
                    dict(key='manual-row', type='summary', value=f"{dataset['cube'].gate_label}: {dataset['cube'].gate[dataset['row']]:.6g}. These edits affect this spectrum only."),
                    choice('manual.target', 'Selected peak', self._selected_branch if selected else '',
                        [('', 'Select a peak')] + [(p['branch_id'], f"{names.get(p['branch_id'], 'Peak')} · {p['energy']:.6f} eV") for p in points]),
                    manual_number('energy', 'Initial position (eV)', float(dataset['cube'].energy.min()), float(dataset['cube'].energy.max()), .0001, 6),
                    action('manual-pick', 'Cancel picking' if self._pick_seed else 'Add by clicking spectrum'),
                    action('manual-add', 'Add peak at position'),
                    action('manual-move', 'Update selected peak', enabled=editable and selected),
                    action('manual-exclude', 'Exclude selected peak here', enabled=editable and selected),
                    dict(key='manual-note', type='summary', value='Exclusions survive Find and filtering. Refit after editing.')]),
                    dict(key='manual-constraints', title='Peak constraints / reset', advanced=True, fields=[
                    manual_number('width_mev', 'Initial width (meV)', .001, 1000., .1, 3),
                    manual_number('move_limit_mev', 'Allowed movement ± (meV)', .001, 1000., .1, 3),
                    dict(key='manual.fixed', type='flag', label='Fix center at this position', value=draft['fixed'], enabled=editable),
                    action('manual-restore', 'Reset edits in this spectrum', enabled=editable and any(e['row'] == dataset['row'] for e in dataset.get('manual_peak_edits', []))),
                    dict(key='manual-constraint-note', type='summary', value='Position is an initial guess unless fixed. Click Update selected peak to apply these constraints. Check the residual before trusting overlapping peaks.')])]
            return [*manual_groups, dict(key="branch-actions", title="Whole branches", advanced=pl, fields=[
                action("track", "Connect selected branches", enabled=editable and bool(dataset["branches"]), primary=True, visible=not pl),
                action("pick-seed", "Pick seed on spectrum", visible=not pl), action("exclude-branch", "Exclude selected whole branch"),
                dict(key="branch-guidance", type="summary", value="Check branches to include them; edit names above. Names, IDs and colors survive reversible filter splits. Ambiguous matches remain separate points.")]),
                dict(key="fit", title="Fit (optional)", fields=[
                    choice("model", "Model", values["model"], [("Lorentzian", "Lorentzian"), ("Gaussian", "Gaussian"), ("Asymmetric Lorentzian", "Asymmetric Lorentzian")]),
                    action("fit", "Fit selected PL branches", enabled=editable and dataset["kind"] == "PL" and bool(dataset["branches"]), visible=not pl),
                    dict(key="showResidual", type="flag", label="Show residual", value=dataset.get("show_residual", False), enabled=editable and dataset["kind"] == "PL"),
                    choice("overlayPosition", "Overlay positions", dataset.get("overlay_position", "detected"),
                        [("detected", "Detected positions"), ("fitted", "Valid fitted centers")], visible=dataset["kind"] == "PL")]),
                dict(key="branch-settings", title="Branch settings", advanced=True, fields=[number("max_shift_mev", "Maximum step (meV)"),
                    {**number("noise_sigma", "Noise multiplier"), "enabled": editable and manual},
                    {**number("max_gap", "Maximum missing rows"), "enabled": editable and manual},
                    dict(key="manual-tracking-note", type="summary", value=("PL weak-feature association uses Maximum step and Maximum missing rows; predictions do not add measured points. Noise multiplier applies to manual seeds."
                        if dataset['kind'] == 'PL' and values.get('pl_weak_features') else
                        "Noise multiplier and missing-row tolerance apply only to manual seed tracking. Cached candidate association uses Maximum step and breaks at missing rows."))])]
        method = "Local extrema: SciPy find_peaks, without smoothing. "
        if values.get("detection_method") == "sg":
            method = "SG order 2 smoothing, then SciPy find_peaks. No extra derivative. "
        method += "Recommended: Local extrema for supplied derivatives." if derivative else "Recommended: SG + extrema for intensity or ΔR/R."
        processing = ""
        if derivative:
            info = dataset.get("source_processing") or {}
            if info.get("method") == "Gaussian" and info.get("derivative") == 2:
                processing = (f"Input: Gaussian 2nd derivative · σ {info['sigma_mev']:g} meV "
                              f"(≈ {info['sigma_points']:.2f} pts). Adjust D2E in the main DRR page and import the updated product.")
            elif info.get("method") == "Weighted Savitzky–Golay" and info.get("derivative") == 2:
                processing = (f"Input: Weighted SG 2nd derivative · {info['window_samples']} points "
                              f"· order {info['polyorder']}. Adjust D2E in the main DRR page and import the updated product.")
            elif info.get("method") == "Savitzky–Golay" and info.get("derivative") in (1, 2):
                processing = f"Input: SG {'2nd' if info['derivative'] == 2 else '1st'} derivative · {info['window_samples']} samples · order {info['polyorder']}. Adjust derivative generation in the main DRR page and import the updated product."
            elif info.get("method") == "Savitzky–Golay" and info.get("derivative") == "mixed":
                processing = f"Input: SG mixed derivative · energy {info['window_samples']} samples · scan {info['scan_window_samples']} samples · order {info['polyorder']}. Adjust derivative generation in the main DRR page and import the updated product."
            else:
                processing = "Input: derivative · processing settings unavailable. Do not assume the supplied product is unsmoothed."
        bounds = []
        for axis, label in (("x", "X (eV)"), ("y", dataset["cube"].gate_label)):
            for suffix, title in (("min", "Minimum"), ("max", "Maximum")):
                bounds.append(number(axis + "_" + suffix, title, pair=axis + "-range", pairLabel=label, shortLabel=title))
        matching = next((name for name, preset in presets.items() if all(abs(float(values.get(key, 0)) - value) <= 1e-8 for key, value in preset.items())), "Custom")
        step = float((dataset["cube"].energy[-1] - dataset["cube"].energy[0]) * 1000 / (len(dataset["cube"].energy) - 1))
        custom = not dataset.get('auto_filters', False) and (dataset.get("custom_filters", False) or matching == "Custom")
        spectrum = dataset.get("analysis_scope", "map") == "spectrum"
        pl = dataset["kind"] == "PL"
        if not pl:
            loose_keys = ("min_snr", "prominence", "min_width_mev", "min_distance_mev",
                "neighbor_support", "max_width_mev", "max_per_row", "remove_scatter")
            if all(values.get(key, 0) == 0 for key in loose_keys):
                matching = "All candidates"
            return [dict(key="find-candidates", title="1 Find candidates", fields=[
                    choice("analysisScope", "Spectra", dataset.get("analysis_scope", "map"),
                        [("map", "All spectra in dataset"), ("spectrum", "Current spectrum")]),
                    dict(key="candidate-explanation", type="summary", value="Find detects peaks and dips, then applies automatic or current filters for preview. Filtering keeps all candidates available."),
                    action("detect", "Find candidates", enabled=editable, primary=True,
                        description="Detect peaks and dips, then apply automatic or current filters for preview.")]),
                dict(key="detection-settings", title="Detection settings", advanced=True, fields=[
                    choice("detection_method", "Smoothing", values["detection_method"],
                        [("local", "Off"), ("sg", "Extra SG" if derivative else "Savitzky–Golay")]),
                    number("smoothing_window", "SG window (samples)", visible=values["detection_method"] == "sg"),
                    number("candidate_floor", "Candidate floor", description="0 keeps weak extrema. Changing detection settings requires Find candidates again.")]),
                dict(key="filters", title="2 Filter results", fields=[
                    choice("polarity", "Keep", values["polarity"],
                        [("both", "Both"), ("peaks", "Peaks only"), ("dips", "Dips only")]),
                    choice("scope", "Keep range", dataset.get("scope", 0),
                        [(0, "Full range"), (1, "Follow plot view"), (2, "Custom range")]),
                    *[{**bound, "visible": dataset.get('scope', 0) == 2 and (not spectrum or bound['key'].startswith('x_'))} for bound in bounds],
                    choice("filterPreset", "Filters", "Auto from data" if dataset.get("auto_filters") else "Custom" if dataset.get("custom_filters") else matching,
                        [(name, name) for name in ("Auto from data", "All candidates", *presets, "Custom")]),
                    action("auto-filter", "Suggest filters", enabled=editable and bool(dataset.get("candidates")),
                        description="Generate and apply new filters for this range. Replaces manual filter values."),
                    dict(key="showRejected", type="flag", label="Preview excluded points", value=dataset.get("show_rejected", False), enabled=editable and bool(dataset.get('result')))]),
                dict(key="filter-settings", title="Adjust filters", advanced=True, fields=[
                    dict(key='remove_scatter', type='flag', label='Remove isolated clusters',
                        value=bool(values.get('remove_scatter')), enabled=editable, visible=not spectrum),
                    number("min_snr", "Min SNR"),
                    number("prominence", "Min prominence"),
                    number("min_width_mev", "Min width (meV)"),
                    number("min_distance_mev", "Min spacing (meV)"),
                    number("max_width_mev", "Max width (0 = off)"),
                    number("max_per_row", "Max features per row (0 = off)"),
                    number("neighbor_support", "Neighbor support (of 5)", visible=not spectrum),
                    number("neighbor_tolerance_mev", "Base neighbor drift (meV / row)", visible=not spectrum),
                    dict(key='neighbor_adaptive', type='flag', label='Adapt matching to peak width',
                        value=bool(values.get('neighbor_adaptive')), enabled=editable, visible=not spectrum,
                        description='Allows broad peaks up to twice the base drift when both spectra agree on an unambiguous nearest match. Apply filters to update.'),
                    action("reset-filters", "Clear quality filters")]),
                dict(key="details", title="Details", advanced=True, fields=[
                    dict(key='scatter-status', type='summary', value=self._scatter_summary(dataset),
                        visible=bool(dataset.get('result'))),
                    dict(key="filter-note", type="summary", value=(
                        dataset.get("auto_filter_summary") or "Find automatically generates and applies filters from the data."
                        if dataset.get("auto_filters") else "Manual filters. Edit under Adjust filters, then click Apply filters. Suggest filters replaces manual values.")),
                    dict(key="exclusion-summary", type="summary", value=self._filter_preview_summary(dataset),
                        visible=bool(dataset.get('show_rejected') and dataset.get('result'))),
                    dict(key="cache-details", type="summary", value=self._cache_status()),
                    dict(key="method-note", type="summary", value=method),
                    dict(key="input-processing", type="summary", value=processing, visible=derivative),
                    choice("exportCurveScope", "Export curves", dataset.get("export_curve_scope", "current"),
                        [("current", "Current spectrum"), ("all", "All analyzed spectra")]),
                    action("results", "View all results", visible=bool(dataset.get("result")))])]
        summary = []
        fit = next((item for item in (dataset.get('result') or {}).get('fits', [])
                    if item['row_index'] == dataset['row']), None)
        if fit and fit.get('fit_quality'):
            quality = fit['fit_quality']
            summary.append('Current fit: ' + str(quality['status']))
            summary.append(f"Model comparison excluded {quality['excluded_count']} automatic component(s).")
            summary.append('Map: cyan circles = detected; orange crosses = unconfirmed detections; lines = valid fitted centers.')
        for point in (dataset.get("result") or {}).get("points", [])[:6]:
            center = point.get("fit_center") if point.get("fit_status") == "ok" else point["energy"]
            width = point.get("fwhm_mev")
            label = 'Shoulder candidate' if point.get('candidate_origin') == 'curvature' else point['polarity'].title()
            text = f"{label} · {center:.6g} eV"
            if point.get("fit_status") == "ok" and point.get("center_error_ev") is not None:
                text += f" ± {point['center_error_ev']:.2g} eV"
            if point.get("fit_status") == "ok" and width is not None:
                text += f" · FWHM {width:.4g} meV"
                if point.get("fwhm_error_mev") is not None:
                    text += f" ± {point['fwhm_error_mev']:.2g} meV"
            elif point.get("fit_status"):
                text += " · " + point["fit_status"]
            summary.append(text)
        return [dict(key="find", title="Analyze", fields=[
                choice("analysisScope", "Analyze", dataset.get("analysis_scope", "map"),
                    [("map", "All spectra in dataset"), ("spectrum", "Current spectrum")]),
                dict(key="target-note", type="summary", value=(
                    "Current spectrum · " + f"{float(dataset['cube'].gate[dataset['row']]):.6g} " + dataset['cube'].gate_unit
                    if spectrum else f"{sum(values['y_min'] <= y <= values['y_max'] for y in dataset['cube'].gate)} / {len(dataset['cube'].gate)} spectra in range · selected dataset only")),
                choice("scope", "Range", dataset.get("scope", 0), [(0, "Full range"), (1, "Follow plot view"), (2, "Custom / captured view")]),
                *[bound for bound in bounds if not spectrum or bound["key"].startswith("x_")],
                choice("polarity", "Feature", values["polarity"], [("both", "Both"), ("peaks", "Peaks"), ("dips", "Dips")], visible=not pl),
                choice("filterPreset", "Filter", "Auto from data" if dataset.get('auto_filters') else "Custom" if custom else matching,
                    [(name, name) for name in ("Auto from data", *presets, "Custom")]),
                action("auto-filter", "Suggest filters", enabled=editable and bool(dataset.get('candidates')),
                    description="Compare noise and continuity filters using cached candidates; replaces manual thresholds."),
                number("min_snr", "Min SNR", visible=custom, description="Prominence / estimated noise; 0 disables this filter."),
                number("prominence", "Min prominence", visible=custom, description="Fraction of the spectrum range."),
                number("min_width_mev", "Min width (meV)", visible=custom, description="Width at half prominence, separate from fitted FWHM."),
                action("preset:Balanced", "Reset to Balanced", visible=custom),
                dict(key="showResidual", type="flag", label="Show residual", value=dataset.get("show_residual", False), enabled=editable, visible=pl),
                dict(key="result-summary", type="summary", value="\n".join(summary), visible=bool(summary)),
                action("results", "View all results", visible=bool(dataset.get("result")))]),
            dict(key="advanced", title="Advanced", advanced=True, fields=[
                choice("detection_method", "Smoothing", values["detection_method"], [("local", "Off"), ("sg", "Extra SG" if derivative else "Savitzky–Golay")]),
                {**number("smoothing_window", "SG window (samples)"), "visible": values["detection_method"] == "sg",
                    "description": f"Approximate span: {(values['smoothing_window'] - 1) * step:.4g} meV. Smoothing is for detection only."},
                dict(key="method-note", type="summary", value=method),
                dict(key='pl_weak_features', type='flag', label='Recover weak PL features',
                    value=bool(values.get('pl_weak_features', False)), enabled=editable,
                    description='Local noise, separate branch tracking and provisional multiscale shoulders (orange diamonds). Rebuild candidates after changing. Shoulder contrast is not measured prominence.'),
                dict(key='pl-filter-summary', type='summary', value=dataset.get('auto_filter_summary', ''),
                    visible=bool(dataset.get('auto_filter_summary'))),
                dict(key="input-processing", type="summary", value=processing, visible=derivative),
                number("min_distance_mev", "Min spacing (meV)"),
                number("max_width_mev", "Max width (0 = off)"), number("max_per_row", "Max features per row (0 = off)"),
                number("neighbor_support", "Neighbor support (of 5)", visible=not spectrum),
                number("neighbor_tolerance_mev", "Neighbor drift (meV / row)", visible=not spectrum),
                number("candidate_floor", "Candidate floor", description="Lower this and find again to include weaker features omitted from the cache."),
                choice("model", "Fit model", values["model"], [("Lorentzian", "Lorentzian"), ("Gaussian", "Gaussian"), ("Asymmetric Lorentzian", "Asymmetric Lorentzian")], visible=pl),
                dict(key="showRejected", type="flag", label="Show rejected candidates", value=dataset.get("show_rejected", False), enabled=editable),
                choice("overlayPosition", "Overlay positions", dataset.get("overlay_position", "detected"),
                    [("detected", "Detected positions"), ("fitted", "Valid fitted centers")], visible=pl),
                choice("exportCurveScope", "Export curves", dataset.get("export_curve_scope", "current"),
                    [("current", "Current spectrum"), ("all", "All analyzed spectra")]),
                choice("analysisPlot", "Analysis plot", dataset.get("plot_view", "spectra"),
                    [("spectra", "Spectra"), ("trends", "Fit center / FWHM ± SE")], visible=pl),
                dict(key="cache-status", type="summary", value=self._cache_status()),
                action("reset-filters", "Clear all filters")])]

    @Slot()
    def close(self):
        if self._closed:
            return
        self._closed = True
        self._appearance.close()
        self._cancel_event.set()
        for timer in (self._publish_timer, self._plot_timer, self._row_timer, self._filter_timer, self._view_timer, self._cursor_timer):
            timer.stop()
        self._executor.shutdown(wait=True, cancel_futures=True)
        if self.datasets and not self._close_ready:
            self._write_history(list(self.datasets.values()), self.active_key, self.session_path)
        if self._canvas is not None:
            self._canvas.close()
        self.settings.sync()


from ui_qt.quick.peak_analysis_launcher import QuickPeakAnalysisLauncher

__all__ = ["PeakAnalysisBridge", "QuickPeakAnalysisLauncher", "quick_colors"]
