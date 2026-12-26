"""Complete native SHG workflow state; no QWidget owner or Qt backend imports."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from math import isfinite
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QObject, Property, QSettings, QTimer, QUrl, Signal, Slot


def _path(value, folder=""):
    url = value if isinstance(value, QUrl) else QUrl(str(value))
    path = Path(url.toLocalFile() if url.isLocalFile() else str(value)).expanduser()
    return (Path(folder) / path if folder and not path.is_absolute() else path).resolve()


_NUMBERS = {
    "peakCenter": (0., 5000., .1, 4), "halfRange": (.0001, 5000., .1, 4),
    "sidebandGap": (0., 5000., .1, 4), "sidebandWidth": (.0001, 5000., .1, 4),
    "sigmaClip": (1., 10., .5, 1), "cosmicThreshold": (3., 30., .5, 1),
    "cosmicWindow": (3, 51, 2, 0), "cosmicMaxWidth": (1, 15, 1, 0),
    "angleScale": (-1e6, 1e6, .1, 6), "angleOffset": (-1e6, 1e6, 1., 6),
    "angleCursor": (-1e9, 1e9, 1., 6), "fitMin": (-1e9, 1e9, 1., 6),
    "fitMax": (-1e9, 1e9, 1., 6), "phaseBranch": (-3, 3, 1, 0),
}
_CHOICES = {
    "mode": ("single", "compare"), "historyFilter": ("all", "new", "processed", "unknown"),
    "backgroundMethod": ("local_linear", "local_quadratic", "external", "none"),
    "angleWrap": ("none", "180", "360"), "spectrumView": ("raw_cleaned", "raw", "cleaned"),
    "comparisonView": ("raw", "normalized"),
    "spectrumPanel": ("raw", "corrected"),
    "angleView": ("cartesian", "polar"),
    "windowMode": ("automatic", "manual"),
    "scaleMode": ("automatic", "1", "2", "custom"),
}
_WINDOW = "peakCenter", "halfRange", "sidebandGap", "sidebandWidth"
_EDGES = "left_min_nm", "left_max_nm", "gate_min_nm", "gate_max_nm", "right_min_nm", "right_max_nm"
_GRAB_PIXELS = 7
_DISPLAY = {"angleCursor", "spectrumView", "comparisonView", "showTable", "spectrumPanel", "angleView"}
_EXPORT_OPTIONS = {"exportCsv", "exportCleaned"}
_SOURCE_LABELS = {"single": "SHG measurement", "reference": "Reference A", "sample": "Sample B",
                  "background": "External background", "backgroundA": "Reference background",
                  "backgroundB": "Sample background"}


class ShgBridge(QObject):
    snapshotChanged = Signal()
    plotBackendChanged = Signal()
    statusMessage = Signal(str)
    logMessage = Signal(str)
    sourceDialogRequested = Signal(str, bool)
    operationCompleted = Signal(str, float)
    exportCompleted = Signal(str, object)
    _completed = Signal(int, str, object, str, float)

    def __init__(self, *, settings: QSettings, parent=None):
        super().__init__(parent)
        from core.shg_settings import ShgSettings
        center, half_range, gap, width = ShgSettings().integration_controls()
        self.settings = settings
        self._closed = self._busy = self._catalog_busy = False
        self._folder = self._error = self._operation = ""
        self._status = "Select an SHG angle-sweep CSV or a reference/sample pair."
        self._values = dict(mode="single", historyFilter="all", autoCenter=True, peakCenter=center, halfRange=half_range,
            sidebandGap=gap, sidebandWidth=width, backgroundMethod="local_linear", sigmaClip=3.,
            cosmicEnabled=True, cosmicThreshold=8., cosmicWindow=7, cosmicMaxWidth=3,
            spectrumView="raw_cleaned", comparisonView="raw", angleScale=1., angleOffset=0.,
            angleWrap="none", includeFailed=False, angleCursor=0., fitEnabled=True,
            fitAll=True, fitMin=0., fitMax=360., windowMode="automatic", scaleMode="automatic", protectPeak=True, fitWeights=True, fitIncludeExcluded=False, phaseBranch=0,
            showTable=False, spectrumPanel="raw", angleView="cartesian", exportCsv=False, exportCleaned=False)
        self._sources, self._catalog, self._result_paths = {}, [], []
        # A window whose sides differ: its six edges and the background sides in use. None: the four numbers say it all.
        self._edges = self._drag = None
        self._source_picker = None
        self._products = self._requested = None
        self._summary_products = None
        self._summaries = ("", "")
        self._acquisition_descriptions = ()
        self._rows_products = None
        self._rows_cache = ()
        self._sequence = self._catalog_sequence = 0
        self._cancellation = self._catalog_cancel = None
        self._catalog_request = None
        self._pending = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dptk-shg")
        self._canvas = self._navigation = self._angle_axis = None
        self._cursor_artists = {}
        self._cursor_plot_key = self._cursor_background = self._cursor_background_bounds = None
        self._single_curve = self._rendered_products = None
        self._fit_background = self._fit_background_bounds = None
        self._fit_background_viewport = None
        self._plot_tool = ""
        self._palette = dict(inset="#ffffff", text="#172b4d", muted="#52647e", border="#c3cedd")
        self._publish_timer = QTimer(self)
        self._publish_timer.setSingleShot(True)
        self._publish_timer.timeout.connect(self.snapshotChanged)
        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.timeout.connect(self._load)
        self._plot_timer = QTimer(self)
        self._plot_timer.setSingleShot(True)
        self._plot_timer.timeout.connect(self._render)
        self._completed.connect(self._finish)

    @Property(QObject, notify=plotBackendChanged)
    def plotBackend(self):
        return self._canvas.backend if self._canvas is not None else None

    @Property(QObject, constant=True)
    def sourcePicker(self):
        if self._source_picker is None:
            from ui_qt.quick.shg_source_picker import ShgSourcePicker
            self._source_picker = ShgSourcePicker(self)
        return self._source_picker

    def openSourcePicker(self, purpose):
        if purpose == "sources":
            purpose = "pair" if self._values["mode"] == "compare" else "single"
        if purpose not in _SOURCE_LABELS and purpose != "pair":
            return False
        title = "Choose SHG reference A and sample B" if purpose == "pair" else "Choose " + _SOURCE_LABELS[purpose]
        self.sourcePicker.open_role(purpose, title)
        if self._folder:
            self._refresh_catalog()
        return True

    def _current(self):
        return self._products is not None and self._products.request == self._requested

    @Property("QVariantMap", notify=snapshotChanged)
    def snapshot(self):
        return dict(self._view_state(include_hidden_rows=True), catalog=[dict(item) for item in self._catalog])

    @Property("QVariantMap", notify=snapshotChanged)
    def viewState(self):
        return self._view_state()

    def _view_state(self, *, include_hidden_rows=False):
        current = self._current()
        products = self._products if current else None
        inspection_visible = current and not self._error
        if self._summary_products is not products:
            self._summary_products = products
            self._summaries = self._summary(products), self._fit_summary(products)
            self._acquisition_descriptions = self._describe_acquisitions(products)
            self._rows_products, self._rows_cache = None, ()
        results_folder = Path(self._result_paths[0]).parent if self._result_paths else None
        results_label = ""
        if results_folder is not None:
            try:
                results_label = results_folder.relative_to(self._folder).as_posix()
            except ValueError:
                results_label = results_folder.name
        return dict(workflow="shg", title="SHG", status=self._status, error=self._error,
            busy=self._busy, catalogBusy=self._catalog_busy, progress=-1 if self._busy else 0,
            mode=self._values["mode"], sourcePath=self._folder, sources=dict(self._sources),
            parameterGroups=self._parameter_groups(),
            inspectionVisible=inspection_visible, sideBySide=False, canExport=current and not self._busy and not self._error,
            resultPaths=list(self._result_paths), plotTool=self._plot_tool, showTable=self._values["showTable"],
            resultsFolder=str(results_folder) if results_folder is not None else "", resultsFolderLabel=results_label,
            compactInspection=self._compact_inspection(), spectrumPanel=self._values["spectrumPanel"],
            angleView=self._values["angleView"],
            angleCursor=self._values["angleCursor"], fitMessage=self._fit_problem(products),
            summary=self._summaries[0], fitSummary=self._summaries[1],
            rows=self._rows(products) if include_hidden_rows or (self._values["showTable"] and inspection_visible) else [],
            workspaceMessage=self._error or ("Processing SHG spectra…" if self._busy else
                "Select a measured-angle SHG sweep. Compare mode requires distinct reference A and sample B files."))

    def _publish(self):
        if not self._closed and not self._publish_timer.isActive():
            self._publish_timer.start(0)

    def _message(self, text, *, error=False):
        self._status = str(text)
        self._error = self._status if error else ""
        self.statusMessage.emit(self._status)
        self.logMessage.emit(self._status)
        self._publish()

    @Slot("QVariantMap")
    def setPalette(self, colors):
        palette = dict(self._palette, **dict(colors))
        if palette == self._palette:
            return
        self._palette = palette
        self._schedule_plot()

    def _export_locked(self):
        if self._busy and self._operation == "export":
            self.statusMessage.emit("Wait for the SHG export to finish, or cancel it before changing the analysis.")
            return True
        return False

    @Slot(str)
    def setExperimentFolder(self, value):
        if self._closed or not str(value).strip() or self._export_locked():
            return
        folder = _path(value)
        if folder.name.casefold() == "motion_sweep":
            folder = folder.parent  # Results belong to the sample, not beside its raw data.
        if not folder.is_dir():
            self._message("SHG experiment folder does not exist.", error=True)
            return
        if str(folder) != self._folder:
            self._invalidate(clear=True)
            if self._source_picker is not None:
                self._source_picker.invoke("cancel")
            self._folder, self._sources, self._catalog = str(folder), {}, []
            self._message("Select an SHG CSV in this experiment folder.")
        self._refresh_catalog()

    def _refresh_catalog(self, *, force=False):
        if not self._folder or self._closed:
            return
        from core.file_ops import source_directory_stamp
        from core.load_cancellation import LoadCancellation
        from ui_qt.quick.shg_workflow import catalog_shg
        folder, extra = self._folder, tuple(self._sources.values())
        stamp = source_directory_stamp(folder, "motion_sweep")
        request = (folder, extra, stamp)
        if self._catalog_busy and stamp is not None and request == self._catalog_request and not force:
            return
        self._catalog_request = request
        if self._catalog_cancel is not None:
            self._catalog_cancel.cancel()
        self._catalog_cancel = cancellation = LoadCancellation()
        self._catalog_sequence += 1
        self._catalog_busy = True
        if self._source_picker is not None:
            self._source_picker.update_inventory()
        self._start(self._catalog_sequence, "catalog", lambda: catalog_shg(folder, extra, cancellation))
        self._publish()

    def _start(self, sequence, kind, operation):
        started = perf_counter()
        future = self._executor.submit(operation)
        self._pending[(kind, sequence)] = future
        def done(task):
            try:
                payload, error = task.result(), ""
            except Exception as exception:
                payload, error = None, str(exception) or type(exception).__name__
            if not self._closed:
                self._completed.emit(sequence, kind, payload, error, (perf_counter() - started) * 1000)
        future.add_done_callback(done)

    @Slot(int, str, object, str, float)
    def _finish(self, sequence, kind, payload, error, elapsed):
        self._pending.pop((kind, sequence), None)
        if self._closed or sequence != (self._catalog_sequence if kind == "catalog" else self._sequence):
            return
        if kind == "catalog":
            self._catalog_busy = False
            if error:
                self.logMessage.emit("SHG catalog: " + error)
            else:
                self._catalog = payload
            if self._source_picker is not None:
                self._source_picker.update_inventory(error)
            self._publish()
            return
        self._busy, self._operation = False, ""
        if error:
            self._message(error, error=True)
            return
        if kind == "load":
            self._products = payload
            self._requested = payload.request
            self._values["peakCenter"] = payload.request.settings.peak_center_nm
            if payload.request.settings.automatic_window:
                self._take_window(payload.request.settings)
            if payload.request.settings.automatic_multiplier:
                self._values["angleScale"] = payload.request.settings.angle_scale
            self._result_paths = []
            self._message(f"Processed {sum(len(item.integrated_area) for item in payload.results)} SHG acquisitions in {elapsed / 1000:.3f} s."
                          + (" " + payload.fit_message if payload.fit_message else ""))
            self._schedule_plot()
        else:
            self._result_paths = [str(path) for path in payload.values()]
            self.exportCompleted.emit(self._export_root, list(self._result_paths))
            self._message(f"SHG export completed: {len(payload)} files in {elapsed / 1000:.3f} s.")
            self._refresh_catalog(force=True)
        self.operationCompleted.emit(kind, elapsed)

    def _invalidate(self, *, clear=False):
        self._load_timer.stop()
        self._sequence += 1
        if self._cancellation is not None:
            self._cancellation.cancel()
        self._requested = None
        self._busy, self._operation = False, ""
        self._result_paths = []
        if clear:
            self._products = None
        self._publish()

    def _request(self):
        value = self._values
        roles = ("reference", "sample") if value["mode"] == "compare" else ("single",)
        if any(not self._sources.get(role) for role in roles):
            return None
        from core.shg_settings import ShgSettings, ShgFitSettings
        from ui_qt.quick.shg_workflow import ShgRequest
        if len(roles) == 2 and self._sources["reference"] == self._sources["sample"]:
            raise ValueError("Reference A and sample B must be different SHG files.")
        if value["backgroundMethod"] == "external":
            roles += ("backgroundA", "backgroundB") if len(roles) == 2 else ("background",)
            if any(not self._sources.get(role) for role in roles):
                raise ValueError("Choose an external background for each SHG measurement, or select a local background method.")
        automatic = value["windowMode"] == "automatic"
        if automatic:  # The worker finds it. Nothing of an earlier window may matter.
            center, half, gap, width = ShgSettings().integration_controls()
        else:
            center, half, gap, width = (value[key] for key in _WINDOW)
        edges = dict(gate_min_nm=center - half, gate_max_nm=center + half,
            left_min_nm=center - half - gap - width, left_max_nm=center - half - gap,
            right_min_nm=center + half + gap, right_max_nm=center + half + gap + width)
        if self._edges is not None and not automatic:
            edges = dict(self._edges)
        settings = ShgSettings(peak_center_nm=center, **edges,
            background_method=value["backgroundMethod"], sigma_clip=value["sigmaClip"],
            remove_cosmic_rays=value["cosmicEnabled"], cosmic_threshold_mad=value["cosmicThreshold"],
            cosmic_window_points=value["cosmicWindow"], cosmic_max_width_points=value["cosmicMaxWidth"],
            protect_peak=value["protectPeak"], automatic_window=automatic, automatic_multiplier=value["scaleMode"] == "automatic",
            angle_scale=1. if value["scaleMode"] == "automatic" else value["angleScale"], angle_offset_deg=value["angleOffset"],
            angle_wrap_deg=None if value["angleWrap"] == "none" else float(value["angleWrap"]),
            include_failed_rows=value["includeFailed"], automatic_center=value["autoCenter"] and not automatic)
        if not value["fitAll"] and value["fitMin"] > value["fitMax"]:
            raise ValueError("The SHG fit minimum angle must not exceed its maximum.")
        fit = ShgFitSettings(enabled=value["fitEnabled"], angle_min_deg=None if value["fitAll"] else value["fitMin"],
            angle_max_deg=None if value["fitAll"] else value["fitMax"],
            use_uncertainty_weights=value["fitWeights"], include_excluded_rows=value["fitIncludeExcluded"], phase_branch=value["phaseBranch"])
        return ShgRequest(self._folder, value["mode"], tuple((role, self._sources[role]) for role in roles),
                          settings, fit)

    def _queue_load(self, *, immediately=False):
        self._invalidate()
        try:
            self._requested = self._request()
        except ValueError as error:
            self._message(str(error), error=True)
            return
        self._error = ""
        if self._requested is not None:
            self._busy, self._operation = True, "load"
            self._status = "Processing SHG spectra…"
            self._load_timer.start(0 if immediately else 160)
        else:
            self._status = "Select an SHG CSV." if self._values["mode"] == "single" else "Select reference A and sample B."
        self._publish()

    def _load(self):
        from core.load_cancellation import LoadCancellation
        from ui_qt.quick.shg_workflow import load_shg
        if self._closed or self._requested is None:
            return
        self._cancellation = cancellation = LoadCancellation()
        request, previous = self._requested, self._products
        self._start(self._sequence, "load", lambda: load_shg(request, cancellation, previous))

    @Slot(str, "QVariantList")
    def openFiles(self, kind, urls):
        if self._closed or self._export_locked() or not urls:
            return
        if kind.startswith("shg-picker:"):
            if self._source_picker is not None:
                self._source_picker.accept_browse(kind, urls)
            return
        paths = [str(_path(url, self._folder)) for url in urls]
        if kind == "settings":
            self._import_settings(paths[0])
            return
        if kind == "sources":
            kind = "reference" if self._values["mode"] == "compare" else "single"
        if kind not in _SOURCE_LABELS:
            self._message("Unknown SHG source role: " + kind, error=True)
            return
        if any(not Path(path).is_file() or Path(path).suffix.lower() != ".csv" for path in paths):
            self._message("Select an existing wide SHG CSV file.", error=True)
            return
        if not self._folder:
            parent = Path(paths[0]).parent
            self._folder = str(parent.parent if parent.name.casefold() == "motion_sweep" else parent)
        self._sources[kind] = paths[0]
        if kind == "reference" and len(paths) > 1:
            self._sources["sample"] = paths[1]
        self._refresh_catalog()
        self._queue_load(immediately=True)

    @Slot(str, "QVariant")
    def setParameter(self, key, value):
        if self._closed or self._export_locked():
            return
        if key.startswith("source."):
            role = key.partition(".")[2]
            if role not in _SOURCE_LABELS:
                return
            if str(value):
                self._sources[role] = str(_path(value, self._folder))
            else:
                self._sources.pop(role, None)
            self._queue_load()
            return
        if key not in self._values:
            return
        try:
            normalized = self._normalize(key, value)
        except (ValueError, TypeError) as error:
            self._message(str(error), error=True)
            return
        manual_center = key == "peakCenter" and self._values["autoCenter"]
        if self._values[key] == normalized and not manual_center:
            return
        if key in _WINDOW:  # What a person sets stays. The four numbers describe an even window.
            self._values["windowMode"] = "manual"
            if manual_center or key != "peakCenter":
                self._values["autoCenter"] = self._values["autoCenter"] and key != "peakCenter" and self._edges is None
            self._edges = None
        elif key == "windowMode":
            self._values["autoCenter"] = False
        elif key == "autoCenter":
            self._values["windowMode"], self._edges = "manual", None
        elif key == "angleScale":
            self._values["scaleMode"] = {1.: "1", 2.: "2"}.get(normalized, "custom")
        elif key == "scaleMode" and normalized in ("1", "2"):
            self._values["angleScale"] = float(normalized)
        elif key in ("fitMin", "fitMax"):
            self._values["fitAll"] = False
        self._values[key] = normalized
        if key == "cosmicWindow":
            self._values["cosmicMaxWidth"] = min(self._values["cosmicMaxWidth"], normalized - 1)
        if key == "historyFilter" or key in _EXPORT_OPTIONS:
            self._publish()
        elif key in _DISPLAY:
            if key == "showTable":
                self._publish()
            else:
                self._schedule_plot()
        else:
            self._queue_load()

    def _normalize(self, key, value, *, values=None):
        if key in _NUMBERS:
            lower, upper, _, decimals = _NUMBERS[key]
            number = float(value)
            if not isfinite(number) or not lower <= number <= upper:
                raise ValueError(f"{key} must be finite and between {lower:g} and {upper:g}.")
            if decimals == 0:
                number = int(round(number))
            if key == "cosmicWindow" and number % 2 == 0:
                number += 1
            if key == "cosmicMaxWidth":
                number = min(number, (values or self._values)["cosmicWindow"] - 1)
            return number
        if key in _CHOICES:
            if str(value) not in _CHOICES[key]:
                raise ValueError("Invalid SHG option: " + key)
            return str(value)
        if isinstance(self._values[key], bool):
            if not isinstance(value, (bool, int)):
                raise ValueError("Invalid SHG checkbox value: " + key)
            return bool(value)
        return value

    @Slot(str)
    def invoke(self, action):
        if self._closed:
            return
        if action == "cancel":
            self._invalidate()
            self._message("SHG operation cancelled. Reload to continue.")
        elif action == "select-files" and not self._export_locked():
            self.sourceDialogRequested.emit("sources", self._values["mode"] == "compare")
        elif action.startswith("choose-"):
            role = action.removeprefix("choose-")
            if (role in _SOURCE_LABELS or role == "settings") and not self._export_locked():
                self.sourceDialogRequested.emit(role, False)
        elif action.startswith("clear-"):
            if not self._export_locked():
                role = action.removeprefix("clear-")
                if role == "files":
                    self._sources.clear()
                else:
                    self._sources.pop(role, None)
                self._queue_load()
        elif action == "swap-sources" and not self._export_locked():
            for first, second in (("reference", "sample"), ("backgroundA", "backgroundB")):
                pair = self._sources.pop(first, None), self._sources.pop(second, None)
                self._sources.update({role: path for role, path in zip((second, first), pair) if path})
            self._queue_load(immediately=True)
        elif action in {"refresh", "refresh-catalog"}:
            self._refresh_catalog(force=True)
        elif action in {"reload", "update"} and not self._export_locked():
            self._queue_load(immediately=True)
        elif action == "export":
            self._export()
        elif action in {"open-results-folder", "copy-results-folder"} and self._result_paths:
            from PySide6.QtGui import QDesktopServices, QGuiApplication
            folder = Path(self._result_paths[0]).parent
            if action == "copy-results-folder":
                QGuiApplication.clipboard().setText(str(folder))
            elif not folder.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self.statusMessage.emit("The exported SHG folder could not be opened: " + str(folder))
        elif action in {"home", "back", "forward", "pan", "zoom"} and self._navigation is not None:
            getattr(self._navigation, action)()
            self._plot_tool = str(self._navigation.mode.name).lower() if self._navigation.mode else ""
            self._publish()
        elif action in {"previous-angle", "next-angle"} and self._current():
            import numpy as np
            angles = np.unique(self._products.results[0].measured_angle_deg)
            angles = angles[np.isfinite(angles)]
            if len(angles):
                index = int(np.argmin(np.abs(angles - self._values["angleCursor"]))) + (1 if action == "next-angle" else -1)
                self.setParameter("angleCursor", float(angles[min(len(angles) - 1, max(0, index))]))
        elif action == "toggle-table":
            self.setParameter("showTable", not self._values["showTable"])

    def _export(self):
        if not self.snapshot["canExport"]:
            self.statusMessage.emit("Process the current SHG selection successfully before exporting.")
            return
        from core.load_cancellation import LoadCancellation
        from ui_qt.quick.shg_workflow import export_shg
        self._sequence += 1
        self._cancellation = cancellation = LoadCancellation()
        products = self._products
        include_csv, include_cleaned = self._values["exportCsv"], self._values["exportCleaned"]
        self._export_root = products.request.folder
        normalized = products.request.mode == "compare" and self._values["comparisonView"] == "normalized"
        self._busy, self._operation = True, "export"
        self._message("Saving SHG plots, workbook and settings…")
        self._start(self._sequence, "export", lambda: export_shg(products, cancellation,
            include_csv=include_csv, include_cleaned=include_cleaned, normalized=normalized))

    def _saved_settings(self, payload):
        if not isinstance(payload, dict) or str(payload.get("workflow", "")).casefold() != "shg":
            raise ValueError("Select an SHG export settings JSON.")
        settings = payload.get("processing_settings", payload.get("settings"))
        if not isinstance(settings, dict):
            raise ValueError("The SHG JSON has no processing settings.")
        translated = {
            "autoCenter": settings.get("automatic_center", False),
            "peakCenter": settings["peak_center_nm"],
            "halfRange": .5 * (float(settings["gate_max_nm"]) - float(settings["gate_min_nm"])),
            "sidebandGap": float(settings["gate_min_nm"]) - float(settings["left_max_nm"]),
            "sidebandWidth": float(settings["left_max_nm"]) - float(settings["left_min_nm"]),
        }
        mapping = dict(background_method="backgroundMethod", sigma_clip="sigmaClip", remove_cosmic_rays="cosmicEnabled",
            cosmic_threshold_mad="cosmicThreshold", cosmic_window_points="cosmicWindow", cosmic_max_width_points="cosmicMaxWidth",
            protect_peak="protectPeak", angle_scale="angleScale", angle_offset_deg="angleOffset", include_failed_rows="includeFailed")
        translated.update({target: settings[source] for source, target in mapping.items() if source in settings})
        # Files saved before these choices existed keep their window, multiplier and spike removal.
        translated.setdefault("protectPeak", False)
        translated["windowMode"] = "automatic" if settings.get("automatic_window") else "manual"
        scale = float(settings.get("angle_scale", 1.))
        translated["scaleMode"] = ("automatic" if settings.get("automatic_multiplier") else {1.: "1", 2.: "2"}.get(scale, "custom"))
        translated["angleWrap"] = str(int(settings["angle_wrap_deg"])) if settings.get("angle_wrap_deg") else "none"
        twist = payload.get("twist_fit") or {}
        fits = payload.get("angular_fits") or {}
        if not isinstance(twist, dict) or not isinstance(fits, dict):
            raise ValueError("The SHG JSON has invalid fitting results.")
        fit = payload.get("angular_fit") or twist.get("reference_fit") or next(
            (item for item in fits.values() if isinstance(item, dict) and item), {})
        if not isinstance(fit, dict):
            raise ValueError("The SHG JSON has invalid fitting results.")
        fit_settings = payload.get("fit_settings", fit.get("settings", {}))
        if not isinstance(fit_settings, dict):
            raise ValueError("The SHG JSON has invalid fitting settings.")
        fit_map = dict(enabled="fitEnabled", angle_min_deg="fitMin", angle_max_deg="fitMax",
            use_uncertainty_weights="fitWeights", include_excluded_rows="fitIncludeExcluded", phase_branch="phaseBranch")
        translated["fitEnabled"] = bool(fit)
        translated.update({target: fit_settings[source] for source, target in fit_map.items() if fit_settings.get(source) is not None})
        translated["fitAll"] = "angle_min_deg" in fit_settings and fit_settings["angle_min_deg"] is None and fit_settings.get("angle_max_deg") is None
        if "phase_branch" in twist:
            translated["phaseBranch"] = twist["phase_branch"]
        context = dict(self._values, **translated)
        context["cosmicWindow"] = self._normalize("cosmicWindow", context["cosmicWindow"])
        translated = {key: self._normalize(key, value, values=context) for key, value in translated.items()}
        if translated.get("fitMin", self._values["fitMin"]) > translated.get("fitMax", self._values["fitMax"]):
            raise ValueError("The saved SHG fit angle range is invalid.")
        return translated

    def _take_window(self, settings):
        """Show a window with the four numbers. Keep its edges if those cannot describe it."""
        center, half, gap, width = settings.integration_controls()
        self._values.update(peakCenter=center, halfRange=half, sidebandGap=gap, sidebandWidth=width)
        even = (abs(settings.right_min_nm - settings.gate_max_nm - gap) < 1e-6
                and abs(settings.right_max_nm - settings.right_min_nm - width) < 1e-6
                and abs((settings.gate_min_nm + settings.gate_max_nm) / 2 - center) < 1e-6)
        self._edges = None if even and settings.background_sides == "both" else dict(
            {name: getattr(settings, name) for name in _EDGES}, background_sides=settings.background_sides)

    def _saved_edges(self, payload):
        """The edges of a saved window that is not even. Older files hold none."""
        from core.shg_settings import ShgSettings
        settings = payload.get("processing_settings", payload.get("settings"))
        if settings.get("automatic_window") or "background_sides" not in settings:
            return
        edges = {name: float(settings[name]) for name in _EDGES}
        self._take_window(ShgSettings(peak_center_nm=float(settings["peak_center_nm"]), background_sides=str(settings["background_sides"]), **edges))

    def _import_settings(self, name):
        import json
        try:
            payload = json.loads(Path(name).read_text(encoding="utf-8"))
            values = self._saved_settings(payload)
            self._edges = None
            self._values.update(values)
            self._saved_edges(payload)
            self._values["cosmicMaxWidth"] = min(self._values["cosmicMaxWidth"], self._values["cosmicWindow"] - 1)
            self._queue_load(immediately=True)
            self.logMessage.emit("Loaded SHG processing and fitting settings from " + str(name))
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._message("Could not load SHG settings: " + str(error), error=True)

    def open_report_figure(self, root, sources, payload, display):
        if self._closed or self._export_locked():
            raise ValueError("Wait for the SHG export to finish.")
        try:
            values = dict(self._saved_settings(payload), **display)
        except (TypeError, KeyError, AttributeError, OverflowError) as error:
            raise ValueError("The original SHG processing settings are incomplete.") from error
        self._invalidate(clear=True)
        if self._source_picker is not None:
            self._source_picker.invoke("cancel")
        self._folder, self._sources, self._catalog = str(root), dict(sources), []
        self._edges = None
        self._values.update(values)
        self._saved_edges(payload)
        self._values["cosmicMaxWidth"] = min(self._values["cosmicMaxWidth"], self._values["cosmicWindow"] - 1)
        self._refresh_catalog()
        self._queue_load(immediately=True)

    def _schedule_plot(self):
        if not self._closed and self._current() and not self._plot_timer.isActive():
            self._plot_timer.start(0)
        self._publish()

    def _compact_inspection(self):
        return self._canvas is not None and self._canvas.get_width_height()[0] < 620

    def _resized(self, event):
        self._cursor_background = None
        self._fit_background = None
        if not self._closed and self._current():
            self._plot_timer.start(40)

    def _render(self):
        if self._closed or not self._current():
            return
        try:
            polar = self._values["angleView"] == "polar"
            single_cartesian = not polar and len(self._products.results) == 1
            source_key = id(self._products.results[0]) if single_cartesian else id(self._products)
            plot_key = (source_key, self._compact_inspection(), self._values["spectrumPanel"],
                        self._values["comparisonView"], polar, tuple(sorted(self._palette.items())))
            if self._canvas is not None and plot_key == self._cursor_plot_key:
                if single_cartesian:
                    if self._rendered_products is not self._products:
                        self._update_single_fit()
                    self._update_cursor()
                self._publish()
                return
            import numpy as np
            from core.shg_plot import angle_axis_label, format_angular_axes, plot_shg_curve, plot_shg_polar
            from matplotlib.figure import Figure
            from matplotlib.backend_bases import NavigationToolbar2
            from ui_qt.quick.plot_surface import QuickFigureCanvas
            if self._canvas is None:
                figure = Figure(figsize=(9, 6), dpi=100, layout="constrained")
                figure.set_constrained_layout_pads(w_pad=.05, h_pad=.035, hspace=.03, wspace=.04)
                self._canvas = QuickFigureCanvas(figure)
                self._navigation = NavigationToolbar2(self._canvas)
                self._canvas.mpl_connect("button_press_event", self._plot_clicked)
                self._canvas.mpl_connect("motion_notify_event", self._plot_moved)
                self._canvas.mpl_connect("button_release_event", self._plot_released)
                self._canvas.mpl_connect("resize_event", self._resized)
                self._canvas.mpl_connect("draw_event", self._cursor_drawn)
                self.plotBackendChanged.emit()
            figure = self._canvas.figure
            self._cursor_background = None
            self._fit_background = None
            self._cursor_artists = {}
            self._single_curve = self._drag = None
            figure.clear()
            figure.set_facecolor(self._palette["inset"])
            normalized = len(self._products.results) == 2 and self._values["comparisonView"] == "normalized"
            self._angle_axis = None
            if polar:
                polar_axis = figure.add_subplot(projection="polar")
                plot_shg_polar(polar_axis, self._products.results, self._products.fits,
                               self._angular_title(), normalized=normalized)
            elif single_cartesian:
                grid = figure.add_gridspec(3, 2, height_ratios=(1., .9, .32))
                compact = self._compact_inspection()
                raw = figure.add_subplot(grid[0, :] if compact else grid[0, 0]) if not compact or self._values["spectrumPanel"] == "raw" else None
                corrected = figure.add_subplot(grid[0, :] if compact else grid[0, 1]) if not compact or self._values["spectrumPanel"] == "corrected" else None
                angle = figure.add_subplot(grid[1, :])
                residual = figure.add_subplot(grid[2, :], sharex=angle)
                result = self._products.results[0]
                finite = np.isfinite(result.measured_angle_deg)
                index = int(np.argmin(np.where(finite, np.abs(result.measured_angle_deg - self._values["angleCursor"]), np.inf)))
                wave, settings = result.data.wavelength_nm, result.settings
                view = self._values["spectrumView"]
                if raw is not None:
                    raw_line, = raw.plot(wave, result.data.spectra[index], color="#8392a5", lw=1., label="Raw", visible=view != "cleaned")
                    cleaned_line, = raw.plot(wave, result.cleaned_spectra[index], color="#2878b5", lw=1.2, label="Cleaned", visible=view != "raw")
                    mask = result.cosmic_ray_mask[index]
                    cosmic = raw.scatter(wave[mask], result.data.spectra[index, mask], color="#d95f02", marker="x", s=24, label="Cosmic ray", visible=bool(np.any(mask)) and view != "cleaned")
                    baseline, = raw.plot(wave, result.baseline[index], color="#d95f02", lw=1.2, label="Background")
                    raw.set_title(f"{result.measured_angle_deg[index]:g}° · source row {result.data.source_rows[index]}", fontsize=10)
                    raw.set_ylabel("Counts")
                    self._cursor_artists.update(raw=raw, raw_line=raw_line, cleaned_line=cleaned_line,
                                                cosmic=cosmic, baseline=baseline)
                    self._cursor_legend()
                    raw.relim(visible_only=True)
                    raw.autoscale_view()
                if corrected is not None:
                    corrected_line, = corrected.plot(wave, result.corrected[index], color="#2878b5", lw=1.2)
                    corrected.axhline(0, color=self._palette["muted"], lw=.7)
                    corrected.set_title(f"Area {result.integrated_area[index]:.6g} counts·nm", fontsize=10)
                    corrected.set_ylabel("Corrected\ncounts")
                    self._cursor_artists.update(corrected=corrected, corrected_line=corrected_line)
                for axis in (raw, corrected):
                    if axis is None:
                        continue
                    spans = self._cursor_artists.setdefault("spans", [])
                    if result.sideband_usage is not None:
                        for name in ("left", "right") if settings.background_sides == "both" else (settings.background_sides,):
                            edges = name + "_min_nm", name + "_max_nm"
                            spans.append((axis, edges, axis.axvspan(*(getattr(settings, x) for x in edges), color="#2878b5", alpha=.10)))
                    edges = "gate_min_nm", "gate_max_nm"
                    spans.append((axis, edges, axis.axvspan(*(getattr(settings, x) for x in edges), color="#d95f02", alpha=.12)))
                    margin = max(.5, (settings.right_max_nm - settings.left_min_nm) * .03)
                    axis.set_xlim(settings.left_min_nm - margin, settings.right_max_nm + margin)
                    axis.set_xlabel("Wavelength (nm)")
                    axis.set_animated(True)
                self._single_curve = plot_shg_curve(angle, residual, result, self._products.fits[0], "#2878b5", "SHG")
                angle.set_animated(True)
                residual.set_animated(True)
                marker = angle.scatter([result.measured_angle_deg[index]], [result.integrated_area[index]], color="#d95f02", s=35, zorder=8, animated=True)
                self._cursor_artists["marker"] = marker
            else:
                grid = figure.add_gridspec(2, 1, height_ratios=(1., .32))
                angle = figure.add_subplot(grid[0])
                residual = figure.add_subplot(grid[1], sharex=angle)
                for result, fit, color, label in zip(self._products.results, self._products.fits,
                        ("#2878b5", "#c43c39"), ("Reference A", "Sample B")):
                    plot_shg_curve(angle, residual, result, fit, color, label, normalized)
            if not polar:
                self._angle_axis = angle
                format_angular_axes(angle, residual, self._angular_title(), normalized=normalized,
                                    guide_color=self._palette["muted"], angle_label=angle_axis_label(self._products.results[0].settings))
            for axis in figure.axes:
                axis.set_facecolor(self._palette["inset"])
                axis.tick_params(colors=self._palette["text"], labelsize=8)
                axis.xaxis.label.set_color(self._palette["text"])
                axis.yaxis.label.set_color(self._palette["text"])
                axis.title.set_color(self._palette["text"])
                for spine in axis.spines.values():
                    spine.set_color(self._palette["border"])
                axis.grid(alpha=.15)
                legend = axis.get_legend()
                if legend is not None:
                    legend.get_frame().set_facecolor(self._palette["inset"])
                    legend.get_frame().set_edgecolor(self._palette["border"])
                    for label in legend.get_texts():
                        label.set_color(self._palette["text"])
            self._navigation.update()
            self._plot_tool = str(self._navigation.mode.name).lower() if self._navigation.mode else ""
            for axis in figure.axes:
                axis.set_navigate_mode(self._navigation.mode.name if self._navigation.mode else None)
            self._canvas.draw_idle()
            self._cursor_plot_key = plot_key
            self._rendered_products = self._products
            self._publish()
        except Exception as error:
            self._message("SHG plot failed: " + str(error), error=True)

    def _cursor_legend(self):
        artists = self._cursor_artists
        raw = artists.get("raw")
        if raw is None:
            return
        handles = [artists[key] for key in ("raw_line", "cleaned_line", "cosmic", "baseline")
                   if artists[key].get_visible()]
        key = tuple(id(artist) for artist in handles)
        if key == artists.get("legend_key"):
            return
        artists["legend_key"] = key
        legend = raw.legend(handles=handles, fontsize=7, loc="best")
        legend.get_frame().set_facecolor(self._palette["inset"])
        legend.get_frame().set_edgecolor(self._palette["border"])
        for label in legend.get_texts():
            label.set_color(self._palette["text"])

    def _draw_cursor(self):
        from core.typography import apply_figure_font, matplotlib_font_context
        with matplotlib_font_context():
            for key in ("raw", "corrected"):
                axis = self._cursor_artists.get(key)
                if axis is not None:
                    apply_figure_font(axis)
                    self._canvas.figure.draw_artist(axis)
            marker = self._cursor_artists.get("marker")
            if marker is not None:
                self._angle_axis.draw_artist(marker)

    def _cursor_drawn(self, event):
        if not self._cursor_artists or event.canvas.is_saving():
            return
        if self._single_curve is not None:
            self._fit_background = self._canvas.copy_from_bbox(self._canvas.figure.bbox)
            self._fit_background_bounds = self._canvas.figure.bbox.bounds
            self._fit_background_viewport = self._fit_viewport()
            self._draw_single_fit()
        self._cursor_background = self._canvas.copy_from_bbox(self._canvas.figure.bbox)
        self._cursor_background_bounds = self._canvas.figure.bbox.bounds
        self._draw_cursor()

    def _draw_single_fit(self):
        from core.typography import apply_figure_font, matplotlib_font_context
        curve = self._single_curve
        with matplotlib_font_context():
            apply_figure_font(curve["axis"])
            apply_figure_font(curve["residual_axis"])
            self._canvas.figure.draw_artist(curve["axis"])
            self._canvas.figure.draw_artist(curve["residual_axis"])

    def _fit_viewport(self):
        axis = self._single_curve["axis"]
        return (axis.get_xlim(), axis.get_ylim(), axis.get_position().bounds)

    def _update_cursor(self):
        """Reuse the spectra and selected-angle marker, retaining plot zoom."""
        import numpy as np
        result, artists = self._products.results[0], self._cursor_artists
        finite = np.isfinite(result.measured_angle_deg)
        index = int(np.argmin(np.where(finite, abs(result.measured_angle_deg - self._values["angleCursor"]), np.inf)))
        raw, corrected = artists.get("raw"), artists.get("corrected")
        if raw is not None:
            view = self._values["spectrumView"]
            artists["raw_line"].set_ydata(result.data.spectra[index])
            artists["raw_line"].set_visible(view != "cleaned")
            artists["cleaned_line"].set_ydata(result.cleaned_spectra[index])
            artists["cleaned_line"].set_visible(view != "raw")
            artists["baseline"].set_ydata(result.baseline[index])
            mask = result.cosmic_ray_mask[index]
            artists["cosmic"].set_offsets(np.column_stack((result.data.wavelength_nm[mask], result.data.spectra[index, mask])))
            artists["cosmic"].set_visible(bool(np.any(mask)) and view != "cleaned")
            raw.set_title(f"{result.measured_angle_deg[index]:g}° · source row {result.data.source_rows[index]}", fontsize=10)
            self._cursor_legend()
            raw.relim(visible_only=True)
            raw.autoscale_view(scalex=False)
        if corrected is not None:
            artists["corrected_line"].set_ydata(result.corrected[index])
            corrected.set_title(f"Area {result.integrated_area[index]:.6g} counts·nm", fontsize=10)
            corrected.relim()
            corrected.autoscale_view(scalex=False)
        artists["marker"].set_offsets([[result.measured_angle_deg[index], result.integrated_area[index]]])
        self._blit_cursor()

    def _blit_cursor(self):
        if (self._cursor_background is not None and self._cursor_background_bounds == self._canvas.figure.bbox.bounds
                and not self._canvas.backend._timer.isActive()):
            from core.typography import try_render_lock
            with try_render_lock() as acquired:
                if acquired:
                    self._canvas.restore_region(self._cursor_background)
                    self._draw_cursor()
                    self._canvas.blit(self._canvas.figure.bbox)
                else:
                    self._canvas.draw_idle()
        else:
            self._canvas.draw_idle()


    def _angular_title(self):
        from core.shg_plot import angular_title
        products = self._products
        return angular_title(products.fits, products.twist, enabled=products.request.fit_settings.enabled,
                             message=products.fit_message, scale=products.scale, note=products.image_note)

    def _update_single_fit(self):
        """Replace a fit over the same processed spectra without replacing axes."""
        import numpy as np
        from core.shg_fit import evaluate_shg_angular_model
        curve = self._single_curve
        viewport_changed = self._fit_background_viewport != self._fit_viewport()
        visibility_changed = (curve["fit"] is None) != (self._products.fits[0] is None)
        result, fit = self._products.results[0], self._products.fits[0]
        angles = result.measured_angle_deg
        finite = np.isfinite(angles) & np.isfinite(result.integrated_area)
        dense, prediction, offsets = np.array([]), np.array([]), np.empty((0, 2))
        if fit is not None:
            dense = np.linspace(float(np.min(angles[finite])), float(np.max(angles[finite])), 721)
            prediction = evaluate_shg_angular_model(dense, fit.i0, fit.amplitude, fit.x_center_deg)
            offsets = np.column_stack((angles[fit.fit_mask], fit.residual[fit.fit_mask]))
        line = curve["fit_line"]
        line.set_data(dense, prediction)
        line.set_visible(fit is not None)
        line.set_label(curve["label"] + " fit" if fit is not None else "_nolegend_")
        curve["residual"].set_offsets(offsets)
        if (curve["fit"] is None) != (fit is None):
            legend = curve["axis"].legend(fontsize=8, loc="best")
            legend.get_frame().set_facecolor(self._palette["inset"])
            legend.get_frame().set_edgecolor(self._palette["border"])
            for text in legend.get_texts():
                text.set_color(self._palette["text"])
        axis = curve["axis"]
        title = self._angular_title()
        title_height_changed = axis.title.get_text().count("\n") != title.count("\n")
        axis.title.set_text(title)
        axis.relim(visible_only=True)
        # relim does not include scatter collections, including excluded rows.
        axis.update_datalim(np.column_stack((angles[finite], result.integrated_area[finite])))
        included = finite & result.included
        uncertainty = np.where(np.isfinite(result.area_uncertainty), result.area_uncertainty, 0.)
        for direction in (-1, 1):
            axis.update_datalim(np.column_stack((angles[included],
                (result.integrated_area + direction * uncertainty)[included])))
        axis.autoscale_view(scalex=False)
        residual_axis = curve["residual_axis"]
        residual_axis.relim()
        residual_axis.update_datalim(offsets)
        residual_axis.autoscale_view(scalex=False)
        curve["fit"] = fit
        self._rendered_products = self._products
        self._cursor_background = None
        if (visibility_changed or viewport_changed or title_height_changed
                or self._fit_background is None or self._fit_background_bounds != self._canvas.figure.bbox.bounds
                or self._canvas.backend._timer.isActive()):
            self._canvas.draw_idle()
            return
        from core.typography import try_render_lock
        with try_render_lock() as acquired:
            if not acquired:
                self._canvas.draw_idle()
                return
            # The clean full background retains static angular labels. The
            # second background includes the latest fit/residual for cursors.
            self._canvas.restore_region(self._fit_background)
            self._draw_single_fit()
            self._fit_background_viewport = self._fit_viewport()
            self._cursor_background = self._canvas.copy_from_bbox(self._canvas.figure.bbox)
            self._cursor_background_bounds = self._canvas.figure.bbox.bounds

    def _edge_at(self, event):
        """(edge, axis) of the window under the pointer in a spectrum, or None."""
        if event.inaxes is None or self._navigation.mode or not self._current():
            return None
        best = None
        for axis, edges, span in self._cursor_artists.get("spans", ()):
            if axis is event.inaxes:
                for edge, x in zip(edges, (span.get_x(), span.get_x() + span.get_width())):
                    distance = abs(axis.transData.transform((x, 0.))[0] - event.x)
                    if distance <= _GRAB_PIXELS and (best is None or distance < best[0]):
                        best = distance, edge, axis
        return best and best[1:]

    def _plot_moved(self, event):
        from matplotlib.backend_tools import Cursors
        if self._drag is None:
            near = self._edge_at(event) is not None
            if near or self._canvas is not None and getattr(self, "_near_edge", False):
                self._canvas.set_cursor(Cursors.RESIZE_HORIZONTAL if near else Cursors.POINTER)
            self._near_edge = near
            return
        edge, axis, edges = self._drag
        if event.x is None:
            return
        x = float(axis.transData.inverted().transform((event.x, 0.))[0])
        used = [name for name in _EDGES if name.startswith("gate") or edges["background_sides"] in ("both", name.split("_")[0])]
        place, wave = used.index(edge), self._products.results[0].data.wavelength_nm
        low = edges[used[place - 1]] if place else float(min(wave))
        high = edges[used[place + 1]] if place + 1 < len(used) else float(max(wave))
        margin = .5 if edge.startswith("gate") else .05
        if high - low <= 2 * margin:
            return
        edges[edge] = round(min(max(x, low + margin * (place > 0)), high - margin * (place + 1 < len(used))), 2)
        for _, names, span in self._cursor_artists.get("spans", ()):
            first, last = (edges[name] for name in names)
            span.set_x(first)
            span.set_width(last - first)
        self._blit_cursor()

    def _plot_released(self, event):
        if self._drag is None:
            return
        edges, self._drag = self._drag[2], None
        settings = self._products.request.settings if self._current() else None
        if settings is None or all(edges[name] == getattr(settings, name) for name in _EDGES) or self._export_locked():
            return
        from dataclasses import replace
        self._values.update(windowMode="manual", autoCenter=False)
        self._take_window(replace(settings, peak_center_nm=(edges["gate_min_nm"] + edges["gate_max_nm"]) / 2, **edges))
        self._queue_load(immediately=True)

    def _plot_clicked(self, event):
        grabbed = self._edge_at(event) if event.button == 1 and not self._busy else None
        if grabbed is not None:
            settings = self._products.results[0].settings
            self._drag = (*grabbed, {name: getattr(settings, name) for name in (*_EDGES, "background_sides")})
            return
        if self._angle_axis is not None and event.inaxes is self._angle_axis and event.xdata is not None and not self._navigation.mode and self._values["mode"] == "single":
            self.setParameter("angleCursor", float(event.xdata))

    @staticmethod
    def _fit_problem(products):
        """Why there is no angle, or why it is not to be trusted."""
        if products is None:
            return ""
        roles = ("Reference: ", "Sample: ") if len(products.analyses) == 2 else ("",)
        return products.fit_message or " ".join(role + x.warning for role, x in zip(roles, products.analyses) if x.warning)

    @staticmethod
    def _summary(products):
        if products is None:
            return ""
        output = []
        for found, note in zip(products.analyses, products.notes):
            result = found.result
            settings = result.settings
            output.append(f"{Path(result.data.source_file).name}: {len(result.integrated_area)} rows, "
                f"{sum(bool(item) for item in result.included)} included; "
                f"{len(result.data.wavelength_nm)} wavelengths; "
                f"integrated {settings.gate_min_nm:g}–{settings.gate_max_nm:g} nm; "
                f"{int(result.cosmic_pixels_removed.sum())} spike points replaced.")
            output.append(found.window.message if found.window is not None else result.center_description())
            if result.sideband_usage is not None:
                output.append(result.sideband_usage.describe())
            if found.multiplier is not None and found.multiplier.value is not None:
                output.append("Angle multiplier: " + found.multiplier.message)
            if note.excitation_nm:
                output.append(f"Excitation {note.excitation_nm:g} nm ({note.excitation_from}).")
            output.extend(note.notes)
        return "\n".join(output)

    @staticmethod
    def _fit_summary(products):
        if products is None or not products.analyses:
            return ""
        def one(found):
            fit, (high, low) = found.fit, found.intensity
            parts = [f"{found.lobes} lobes in one turn" if found.lobes else ""]
            if fit is not None:
                parts += [f"xc {fit.x_center_deg:.6g} ± {fit.x_center_uncertainty_deg:.3g}°"
                          + (f" (motor {found.motor_angle_deg:.5g}°)" if found.scale != 1. else "")
                          + (f", of which {fit.window_uncertainty_deg:.2g}° from the choice of window and background" if fit.window_uncertainty_deg else ""),
                          f"R² {fit.r_squared:.4f}"]
            else:
                parts.append("no angle")
            return " · ".join(filter(None, (*parts, f"area {low:.4g} to {high:.4g} counts·nm")))
        if len(products.analyses) == 2:
            from core.shg_plot import twist_angle_label
            heading = twist_angle_label(products.twist)
            if products.twist is not None:
                heading += ". The SHG pattern alone cannot tell which of the two is right."
            return "\n".join((heading, *(role + ": " + one(x) for role, x in zip(("Reference", "Sample"), products.analyses))))
        found = products.analyses[0]
        return one(found) + (f" · I0 {found.fit.i0:.6g} · A {found.fit.amplitude:.6g} · RMSE {found.fit.rmse:.5g} · n {found.fit.point_count}"
                             if found.fit is not None else "")

    @staticmethod
    def _describe_acquisitions(products):
        descriptions = []
        for result in products.results if products else ():
            wave = result.data.wavelength_nm
            descriptions.append(
                f"{result.data.source_file}\nMeasured angle column: {result.data.detected_columns.get('measured_angle', 'measured angle')}\n"
                f"Wavelength range: {float(wave.min()):g}–{float(wave.max()):g} nm\n"
                f"Cosmic-affected rows: {int((result.cosmic_pixels_removed > 0).sum())}; "
                f"excluded acquisitions: {int((~result.included).sum())}")
        return tuple(descriptions)

    def _rows(self, products):
        if products is None:
            self._rows_products = None
            self._rows_cache = ()
            return []
        if products is self._rows_products:
            return [dict(row) for row in self._rows_cache]
        output = []
        def number(value):
            return float(value) if isfinite(float(value)) else None
        for dataset, result in enumerate(products.results):
            fit = products.fits[dataset]
            for index in range(len(result.integrated_area)):
                output.append(dict(dataset="Reference A" if dataset == 0 and len(products.results) == 2 else "Sample B" if dataset else "SHG",
                    source=Path(result.data.source_file).name, sourceRow=int(result.data.source_rows[index]),
                    angle=number(result.measured_angle_deg[index]), area=number(result.integrated_area[index]),
                    uncertainty=number(result.area_uncertainty[index]), included=bool(result.included[index]),
                    fitIncluded=bool(fit.fit_mask[index]) if fit is not None else False,
                    cosmicPixels=int(result.cosmic_pixels_removed[index]), quality=str(result.quality_flags[index])))
        self._rows_products = products
        self._rows_cache = tuple(output)
        return [dict(row) for row in self._rows_cache]

    def _parameter_groups(self):
        value, editable = self._values, not (self._busy and self._operation == "export")
        def action(key, label, **extra):
            return dict(key=key, id=key, label=label, type="action", enabled=editable, **extra)
        def number(key, label, **extra):
            minimum, maximum, step, decimals = _NUMBERS[key]
            return dict(key=key, label=label, type="number", value=value[key], min=minimum, max=maximum,
                step=step, decimals=decimals, enabled=editable, **extra)
        def flag(key, label, **extra):
            return dict(key=key, label=label, type="flag", value=value[key], enabled=editable, **extra)
        def choice(key, label, options, **extra):
            return dict(key=key, label=label, type="choice", value=value[key],
                options=[dict(value=key, label=title) for key, title in options], enabled=editable, **extra)
        def source(role, label):
            current = self._sources.get(role, "")
            return dict(key="source." + role, type="summary", label=label,
                        value=Path(current).name if current else "Not selected", description=current)
        compare = value["mode"] == "compare"
        data = [dict(key="mode", label="Workflow", type="tabs", value=value["mode"], enabled=editable,
            options=[dict(value="single", label="Single file", objectName="shg_single"),
                     dict(value="compare", label="Compare / Twist", objectName="shg_compare",
                          description="Compare reference A and sample B / twist angle")])]
        for role in ("reference", "sample") if compare else ("single",):
            label = _SOURCE_LABELS[role]
            data.extend([source(role, label), action("choose-" + role, "Choose " + label + "…")])
        if compare:
            data.append(action("swap-sources", "Swap reference and sample",
                               description="The twist angle is that of the sample relative to the reference."))
        data.append(action("clear-files", "Clear"))
        backgrounds = [choice("backgroundMethod", "Background", [("local_linear", "Local linear"),
            ("local_quadratic", "Local quadratic"), ("external", "External + linear residual"), ("none", "None")])]
        if value["backgroundMethod"] == "external":
            for role in ("backgroundA", "backgroundB") if compare else ("background",):
                label = _SOURCE_LABELS[role]
                backgrounds.extend([source(role, label), action("choose-" + role, "Choose " + label + "…"), action("clear-" + role, "Clear background")])
        groups = [dict(key="data", title="Data", pinned=True, fields=data),
            dict(key="integration", title="Peak integration", fields=[
                dict(key="windowMode", label="Window", type="tabs", value=value["windowMode"], enabled=editable, options=[
                    dict(value="automatic", label="Automatic", description="Find the peak and its background in every file"),
                    dict(value="manual", label="Manual", description="Keep this window for every file")]),
                *([dict(key="window-note", type="summary", value="Drag the edges in a spectrum, or edit a number. Both select Manual, "
                        "and the window then stays as it is.")] if value["windowMode"] == "automatic" else [
                    flag("autoCenter", "Use acquisition wavelength center")]),
                number("peakCenter", "Center (nm)", description="Editing the window selects manual mode."),
                number("halfRange", "± half-range (nm)"),
                number("sidebandGap", "Gap (nm)", pair="sidebands", pairLabel="Symmetric sidebands", shortLabel="Gap"),
                number("sidebandWidth", "Width (nm)", pair="sidebands", pairLabel="Symmetric sidebands", shortLabel="Width"), *backgrounds, number("sigmaClip", "Background sigma clip")]),
            dict(key="inspection", title="Display and angle cursor", fields=[
                choice("comparisonView", "Compare intensity", [("raw", "Raw area"), ("normalized", "Normalized")])] if compare else [
                choice("spectrumView", "Spectrum", [("raw_cleaned", "Raw + cleaned"), ("raw", "Raw"), ("cleaned", "Cosmic-cleaned")]),
                number("angleCursor", "Angle (°)"), action("previous-angle", "Previous"), action("next-angle", "Next")]),
            dict(key="cosmic", title="Cosmic-ray removal", advanced=True, fields=[flag("cosmicEnabled", "Remove narrow positive spikes"),
                number("cosmicThreshold", "MAD threshold"), number("cosmicWindow", "Window (points)"),
                flag("protectPeak", "Never cut the SHG peak", description="Compare spikes inside the window with the peak shape of all angles."),
                {**number("cosmicMaxWidth", "Maximum width (points)"), "max": min(15, value["cosmicWindow"] - 1)}]),
            dict(key="angles", title="Angle calibration and failed rows", advanced=True, fields=[number("angleScale", "Motor-angle multiplier"),
                number("angleOffset", "Offset (°)"), choice("angleWrap", "Wrap", [("none", "None"), ("180", "0–180°"), ("360", "0–360°")]),
                flag("includeFailed", "Include failed motion / acquisition rows")]),
            dict(key="fit", title="Angular fit / twist", fields=[flag("fitEnabled", "Fit I0 + A cos²[2(θ−xc)]"),
                choice("scaleMode", "Half-wave plate", [("automatic", "Automatic"), ("1", "×1: behind the sample, 4 lobes"),
                    ("2", "×2: before the sample, 8 lobes"), ("custom", "Other multiplier")]),
                flag("fitAll", "Use all angles"),
                *([] if value["fitAll"] else [
                    number("fitMin", "Minimum (°)", pair="fit", pairLabel="Fit angle range", shortLabel="Minimum"),
                    number("fitMax", "Maximum (°)", pair="fit", pairLabel="Fit angle range", shortLabel="Maximum")]),
                flag("fitWeights", "Use area-uncertainty weights"), flag("fitIncludeExcluded", "Include excluded rows in fit"),
                *([{**number("phaseBranch", "90° phase branch"), "enabled": editable}] if compare else [])]),
            dict(key="export", title="Export", fields=[
                dict(key="export-note", type="summary", value="Save Cartesian and polar PNGs, the XLSX workbook and analysis settings."),
                flag("exportCsv", "CSV copies", description="Also save each workbook sheet as a CSV file for plain-text analysis."),
                flag("exportCleaned", "Cosmic-cleaned spectra", description="Add full-wavelength spectra after cosmic-ray removal, before background subtraction. Raw and corrected spectra are always saved.")]),
            dict(key="history", title="History and settings", advanced=True, fields=[
                dict(key="history-note", type="summary", value="Saved export history indicates prior source roles; it does not verify current processing settings."),
                action("choose-settings", "Load SHG settings JSON…")])]
        if self._current():
            details = [dict(key="acquisition-details." + str(index), type="summary", value=value)
                       for index, value in enumerate(self._acquisition_descriptions)]
            groups.append(dict(key="acquisition-details", title="Acquisition details", advanced=True, fields=details))
        return groups

    @Slot()
    def close(self):
        if self._source_picker is not None:
            self._source_picker.close()
        if self._closed:
            return
        self._closed = True
        self._sequence += 1
        self._catalog_sequence += 1
        for timer in (self._load_timer, self._plot_timer, self._publish_timer):
            timer.stop()
        for cancellation in (self._cancellation, self._catalog_cancel):
            if cancellation is not None:
                cancellation.cancel()
        for task in self._pending.values():
            task.cancel()
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._pending.clear()
        if self._canvas is not None:
            self._canvas.close()


__all__ = ["ShgBridge"]
