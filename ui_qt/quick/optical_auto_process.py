"""Save the PL maps of every completed measurement, unattended.

Workers look, load and export. The GUI thread only resolves the display, on a
detached state with the same preferences as the PL page. Status changes use
their own signal: nothing here redraws a page or reads its files again.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import logging
from pathlib import Path
from time import time

from PySide6.QtCore import QTimer, Qt

_INTERVAL_MS = 5000
_AXIS = "y_axis", "dat_choice", "dat_label", "dat_unit"
_RETRY_AFTER = 60, 300, 1800   # Seconds until a failed file is tried again. The last one repeats.
_BUSY = "Another DPTK window is saving this folder. Waiting for it."


def _axis(request):
    return {key: getattr(request, key) for key in _AXIS}


def load(folder, path, axis=None):
    """Load a file as the PL page opens it: with the locked Y axis, or the one it was saved with before."""
    from core.pl_display_settings import find_snapshot
    from ui_qt.quick.pl_workflow import PlRequest, load_pl_source
    context = axis or (find_snapshot(folder, path) or {}).get("axis_context") or {}
    request = replace(PlRequest(str(path), dat_choice="original"), **{k: context[k] for k in _AXIS if k in context})
    cube = load_pl_source(request)
    cube._quick_pl_display_snapshot = find_snapshot(folder, path, cube, request)
    return cube


def pl_params(settings, cube, *, width=1.):
    """Display of the Linear and Log maps exactly as the PL page opens this file. GUI thread only."""
    from core.plotting import HeatmapParams
    from ui_qt.quick.drr_auto_process import DetachedSettings
    from ui_qt.quick.pl_display_state import PlDisplayState
    display = PlDisplayState(settings=DetachedSettings(settings))
    try:
        display.sync_cube(cube, saved=cube._quick_pl_display_snapshot, axis_context=_axis(cube._quick_pl_request))
        params = {}
        for scale in ("linear", "log"):
            bank = display.banks[scale]
            base = HeatmapParams(title=cube.title, xlabel="Photon Energy (eV)", ylabel=cube.gate_label, cbar_label=cube.cbar_label,
                                 vmin=bank["vmin"], vmax=bank["vmax"], xlim=None, ylim=None, cmap="turbo", log_scale=scale == "log")
            params[scale] = replace(display.heatmap_params(base, scale), png_width_scale=width)
        return params, display.capture_state()
    finally:
        display.close()
        display.deleteLater()


def _look(folders, since, known, postponed, axis=None):
    """Check the samples in use. Returns their new states and the first file to save with its data."""
    from core.measurement_review import list_folder
    from core.optical_auto import Survey, survey
    from ui_qt.quick.drr_auto_process import _holds_samples
    states, seen = {}, set()
    for folder in folders:
        try:
            if not Path(folder).is_dir():
                continue
            listed = list_folder(folder)
            root = listed[0]
            if root in seen:
                continue
            seen.add(root)
            before = known.get(folder)
            if before is not None and before.token == listed and (before.recheck is None or time() < before.recheck):
                continue
            found = survey(folder, since=since, postponed=postponed, listed=listed)
        except (OSError, ValueError) as exc:
            # The next check looks again.
            states[folder] = Survey(Path(folder), skipped=((Path(folder).name, str(exc)),))
            continue
        if found.item is not None and _holds_samples(str(root), empty=False):
            found = replace(found, item=None, token=listed, skipped=((root.name, "This is a parent folder of several samples."),))
        states[folder] = found
        if found.item is not None:
            try:
                return states, found.item, load(root, found.item.path, axis), ""
            except Exception as exc:
                return states, found.item, None, str(exc) or type(exc).__name__
    return states, None, None, ""


def _save(item, cube, params, display):
    from core.optical_auto import Busy, Lease, save_pl
    from core.pl_display_settings import source_context, validate_snapshot
    from ui_qt.quick.pl_workflow import verify_signatures
    request = cube._quick_pl_request
    display = validate_snapshot({**display, **source_context(item.root, item.path, cube, request)})
    if display is None:
        raise ValueError("The PL display settings are invalid. Review the ranges on the PL page.")
    metadata = dict(native_pl_axis=_axis(request), pl_display=display)
    try:
        return save_pl(Lease(), item, cube, params, metadata, check=lambda: verify_signatures(cube._quick_pl_signatures))
    except Busy:
        return _BUSY


class OpticalAutoMixin:
    def _optical_init(self):
        if not self.settings.contains("pl/auto_save"):
            # On by default. What was measured before this moment is never saved unasked.
            self.settings.setValue("pl/auto_save", True)
            self.settings.setValue("pl/auto_save_since", time())
        self._optical_enabled = self.settings.value("pl/auto_save", True, type=bool)
        self._optical_executor = self._optical_job = None
        self._optical_states = {}      # folder -> its last Survey
        self._optical_postponed = {}   # (root, name) -> (stamp, time of the next attempt)
        self._optical_failed = {}      # (root, name) -> (stamp, reason, number of failures)
        self._optical_text = ""
        self._optical_logged = set()
        self._optical_shown = None
        self._optical_timer = QTimer(self)
        self._optical_timer.setInterval(_INTERVAL_MS)
        self._optical_timer.timeout.connect(self._optical_tick)
        self.opticalReady.connect(self._optical_finished, Qt.ConnectionType.QueuedConnection)
        if self._optical_enabled:
            self._optical_timer.start()

    def _optical_close(self):
        self._optical_timer.stop()
        if self._optical_job is not None:
            self._optical_job.cancel()
            self._optical_job = None
        if self._optical_executor is not None:
            self._optical_executor.shutdown(wait=False)

    def _optical_enable(self, enabled):
        if enabled == self._optical_enabled:
            return
        self._optical_enabled, self._optical_text = enabled, ""
        self._optical_states.clear()
        self.settings.setValue("pl/auto_save", enabled)
        if enabled:
            self.settings.setValue("pl/auto_save_since", time())
            self._optical_timer.start()
        else:
            self._optical_timer.stop()
            if self._optical_job is not None:
                self._optical_job.cancel()
                self._optical_job = None
        self._optical_show()

    def _optical_since(self):
        """When it was turned on. A missing or damaged value means now, never everything."""
        try:
            return float(self.settings.value("pl/auto_save_since"))
        except (TypeError, ValueError):
            now = time()
            self.settings.setValue("pl/auto_save_since", now)
            return now

    def _optical_folders(self):
        return tuple(dict.fromkeys(str(f) for f in (self._folder, self._auto_folder, self._auto_other) if f))

    def _optical_submit(self, stage, operation, subject=None):
        from core.load_cancellation import LoadCancellation, load_scope
        if self._optical_executor is None:
            self._optical_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-pl-auto")
        job = self._optical_job = LoadCancellation()
        job.subject = subject

        def run():
            with load_scope(job):
                return operation()

        def done(task):
            try:
                result, error = task.result(), ""
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__
            if not self._closed:
                self.opticalReady.emit(job, stage, result, error)
        self._optical_executor.submit(run).add_done_callback(done)

    def _optical_tick(self):
        if self._closed or not self._optical_enabled or self._optical_job is not None:
            return
        folders = self._optical_folders()
        self._optical_states = {f: s for f, s in self._optical_states.items() if f in folders}
        if folders:
            since, known, postponed = self._optical_since(), dict(self._optical_states), dict(self._optical_postponed)
            axis = self._pl_display.manual_axis_context
            self._optical_submit("look", lambda: _look(folders, since, known, postponed, axis))

    def _optical_finished(self, job, stage, result, error):
        if self._optical_job is not job:
            if stage == "save" and isinstance(result, dict):
                self._optical_report(job.subject.root, result)  # It was complete before the switch.
            return
        self._optical_job = None
        if stage == "look":
            if error:
                if error not in self._optical_logged:
                    self._optical_logged.add(error)
                    logging.getLogger("dptk").warning("PL Auto Save could not check the samples: %s", error)
                return
            states, item, cube, problem = result
            self._optical_states.update(states)
            if item is not None:
                if not problem:
                    try:
                        params, display = pl_params(self.settings, cube, width=self._png_export_width())
                    except (ValueError, IndexError, TypeError, KeyError) as exc:
                        problem = str(exc) or type(exc).__name__
                if problem:
                    self._optical_fail(item, problem)
                else:
                    self._optical_text = f"Saving {item.path.name}"
                    self._optical_submit("save", lambda: _save(item, cube, params, display), item)
        else:
            item = job.subject
            if result == _BUSY:
                self._optical_text = _BUSY
            elif error:
                self._optical_fail(item, error)
            else:
                self._optical_postponed.pop((str(item.root), item.name), None)
                self._optical_failed.pop((str(item.root), item.name), None)
                self._optical_text = f"Saved PL, Linear and Log: {item.path.name}" if result else ""
                if result:
                    self._optical_report(item.root, result)
                self._optical_tick()  # There may be more files.
        self._optical_show()

    def _optical_fail(self, item, reason):
        """Try this file again after a growing pause, or as soon as it changes."""
        key = str(item.root), item.name
        stamp, _, count = self._optical_failed.get(key, (None, "", 0))
        count = count if stamp == item.stamp else 0
        self._optical_text = ""
        self._optical_failed[key] = item.stamp, "Saving failed: " + reason, count + 1
        self._optical_postponed[key] = item.stamp, time() + _RETRY_AFTER[min(count, len(_RETRY_AFTER) - 1)]

    def _optical_report(self, root, paths):
        """Add them to the report of this sample. One that is created later collects them itself."""
        if self._report_bridge is None and self._report_links is None:
            return
        reports, root = self._reports(), str(root)
        if reports.target(root) is not None or reports._linking or reports.samples.busy(root):
            reports.outputs(root, "pl", list(paths.values()), unattended=True)

    def _optical_details(self):
        """Every PL file that was not saved with its reason, then those still being measured."""
        if not self._optical_states:
            return []  # At startup. The modules below are not loaded yet.
        from core.optical_auto import WAITING
        roots = {str(s.root) for s in self._optical_states.values()}
        rows = [(name, reason) for (root, name), (_, reason, _) in self._optical_failed.items() if root in roots]
        rows += [x for s in self._optical_states.values() for x in s.skipped]
        rows = list(dict.fromkeys(rows))
        return [dict(file=name, reason=reason, waiting=reason in WAITING)
                for name, reason in sorted(rows, key=lambda x: x[1] in WAITING)]

    def _optical_status(self):
        rows = self._optical_details()
        problems = [x for x in rows if not x["waiting"]]
        first = f"{Path(problems[0]['file']).name}: {problems[0]['reason']}" if problems else ""
        text = ("PL Auto Save is off. New PL maps are not saved." if not self._optical_enabled else self._optical_text or first
                or ("Checked. Nothing to save." if self._optical_states else "Waiting for a sample folder."))
        return dict(enabled=self._optical_enabled, text=text, skipped=len(problems) if self._optical_enabled else 0, first=first,
                    waiting=len(rows) - len(problems))

    def _optical_show(self):
        for row in self._optical_details():
            key = row["file"], row["reason"]
            if not row["waiting"] and key not in self._optical_logged:
                self._optical_logged.add(key)
                logging.getLogger("dptk").warning("PL Auto Save skipped %s. %s", *key)
        status = self._optical_status()
        if status != self._optical_shown:
            self._optical_shown = status
            self.opticalAutoChanged.emit()
