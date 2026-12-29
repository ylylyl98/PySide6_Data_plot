"""Save the PL maps and the SHG angle images of every completed measurement, unattended.

Workers look, load and export. The GUI thread only resolves the display, on a
detached state with the same preferences as the PL page. SHG is processed and
exported by the functions and with the first settings of the SHG page. The slices and the
full-spectrum map of a PL scan are saved with the switch of PL. Status changes use
their own signal: nothing here redraws a page or reads its files again.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import logging
import os
from pathlib import Path
from time import time

from PySide6.QtCore import QTimer, Qt

_KINDS = dict(PL="PL maps", SHG="SHG angle sweeps")
_INTERVAL_MS = 5000
_AXIS = "y_axis", "dat_choice", "dat_label", "dat_unit"
_RETRY_AFTER = 60, 300, 1800   # Seconds until a failed file is tried again. The last one repeats.
_BUSY = "Another DPTK window is saving this folder. Waiting for it."


_SCANS = "scans"               # key of the two-dimensional PL scans beside the kinds
_SCANS_SINCE = "pl/auto_save_scans_since"
_RECENT_DAYS = 7               # Samples that were open before get only the scans of these days.


@dataclass(frozen=True)
class _ScanState:
    """A Survey of the scans. Its class is not used here, because a start must not load scientific modules."""
    root: Path
    token: object = None
    item: object = None
    skipped: tuple = ()
    recheck: float | None = None
    look: float = 0.              # when their list is taken again
    judged: frozenset = frozenset()


def _sample(folder):
    """The sample folder of a selection such as ``YZ900/megasweep``, which is where a page that opens a scan points.

    Results beside the scan would be in no report. By the names alone."""
    from core.report.automatic import sample_key
    path = Path(folder)
    for part in (path, *path.parents):
        if part.name.casefold() == "megasweep" and sample_key(part.parent.name):
            return str(part.parent)
    return str(folder)


def _on_this_pc(folder):
    """Another PC can be the one that measures on a share."""
    if str(folder).startswith(("\\\\", "//")):
        return False
    if os.name == "nt":
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(Path(folder).anchor) != 4   # DRIVE_REMOTE
    return True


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
    """Display of the Linear and Log maps as the PL page opens this file, always in turbo. GUI thread only."""
    from core.plotting import HeatmapParams
    from ui_qt.quick.drr_auto_process import DetachedSettings
    from ui_qt.quick.pl_display_state import PlDisplayState
    display = PlDisplayState(settings=DetachedSettings(settings))
    try:
        display.sync_cube(cube, saved=cube._quick_pl_display_snapshot, axis_context=_axis(cube._quick_pl_request))
        # Another colormap that was once chosen on the page, or saved with this file, is for looking at it there.
        display.values["cmap"] = "turbo"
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


def load_sweep(root, path):
    """Process one angle sweep as the SHG page does when it opens the file."""
    from core.load_cancellation import current_cancellation
    from core.shg_settings import ShgFitSettings, ShgSettings
    from ui_qt.quick.shg_workflow import ShgRequest, load_shg
    settings = ShgSettings(automatic_window=True, automatic_multiplier=True, protect_peak=True)
    return load_shg(ShgRequest(str(root), "single", (("single", str(path)),), settings, ShgFitSettings()), current_cancellation())


def _save_sweep(item, products):
    from core.load_cancellation import current_cancellation
    from core.optical_auto import Busy, Lease, save_shg
    from ui_qt.quick.shg_workflow import export_shg
    try:
        return save_shg(Lease(), item, lambda: export_shg(products, current_cancellation(), saved_by="Auto Save"))
    except Busy:
        return _BUSY


def _holds_other_samples(root, path):
    """Whether a CSV lies loose in a parent folder of samples. A file in a measurement folder always belongs to its sample."""
    from ui_qt.quick.drr_auto_process import _holds_samples
    return path.parent == root and _holds_samples(str(root), empty=False)


def _look(folders, since, known, postponed, axis=None, unfit=None, earlier=()):
    """Check the samples in use. Returns their new states and the first file to save with its data.

    Of the ``earlier`` ones, whose scans can end after another sample was opened, only the scans of the last days count."""
    from core.measurement_review import list_folder
    from core.optical_auto import Survey, survey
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
                found = before
            else:
                found = states[folder] = survey(folder, since={k: v for k, v in since.items() if k != _SCANS}, postponed=postponed, listed=listed)
            if found.item is None and _SCANS in since and (scans := _scans(found, folder, since[_SCANS], known, postponed, unfit)) is not None:
                states[folder, _SCANS] = scans
                if scans.item is not None:
                    return states, scans.item, None, ""
            if found is before:
                continue
        except (OSError, ValueError) as exc:
            # The next check looks again.
            states[folder] = Survey(Path(folder), skipped=((Path(folder).name, str(exc), ""),))
            continue
        if found.item is not None and _holds_other_samples(root, found.item.path):
            found = replace(found, item=None, token=listed, skipped=((root.name, "This is a parent folder of several samples.", ""),))
        states[folder] = found
        if found.item is not None:
            try:
                data = load_sweep(root, found.item.path) if found.item.kind == "SHG" else load(root, found.item.path, axis)
                return states, found.item, data, ""
            except Exception as exc:
                return states, found.item, None, str(exc) or type(exc).__name__
    for folder in earlier if _SCANS in since else ():
        try:
            root = Path(folder).resolve()
            if root in seen or not _on_this_pc(root) or not root.is_dir():
                continue
            seen.add(root)
            scans = _scans(Survey(root), folder, max(since[_SCANS], time() - _RECENT_DAYS * 86400), known, postponed, unfit)
        except (OSError, ValueError) as exc:
            states[folder, _SCANS] = _ScanState(Path(folder), skipped=((Path(folder).name, str(exc), "PL"),), look=time() + 60)
            continue
        if scans is not None:
            states[folder, _SCANS] = scans
            if scans.item is not None:
                return states, scans.item, None, ""
    return states, None, None, ""


def _scans(found, folder, since, known, postponed, unfit):
    """Look at the two-dimensional PL scans of a sample whose other files are all saved.

    Their list needs every folder of the sample, so it is not taken each time. Returns the state or None."""
    from core.megasweep.auto_export import LOOK_AGAIN, STAGING, clean, inventory, record_stamps, survey
    from core.optical_auto import Lease
    from core.report.automatic import sample_key
    from ui_qt.quick.drr_auto_process import _holds_samples
    before = known.get((folder, _SCANS))
    if before is not None and time() < before.look:
        return None
    root, begun = found.root, time()
    if not sample_key(root.name) and _holds_samples(str(root), empty=False):
        return _ScanState(root, token=(), look=begun + LOOK_AGAIN)
    listed = inventory(root, since)
    token = listed, record_stamps(root, listed)
    if before is not None and before.token == token and (before.recheck is None or begun < before.recheck):
        state = replace(before)
    else:
        seen, judged = survey(root, since=since, postponed=postponed, unfit=unfit, listed=listed)
        state = _ScanState(root, token if seen.token is not None else None, seen.item, seen.skipped, seen.recheck, judged=frozenset(judged))
    if state.item is None and root.joinpath(*STAGING).is_dir() and (lease := Lease()).hold(root, create=False):
        try: clean(root)   # The scan was saved by hand meanwhile, or is gone.
        finally: lease.release()
    # A slow drive is asked less often.
    return replace(state, look=0. if state.item else time() + max(LOOK_AGAIN, 20 * (time() - begun)))


def _save_scan(item, same_scale, ranges):
    from core.load_cancellation import current_cancellation
    from core.megasweep.auto_export import Unfit
    from core.optical_auto import Busy, Lease, save_scan
    from ui_qt.quick.megasweep_auto import run
    try:
        return save_scan(Lease(), item, lambda: run(item, same_scale=same_scale, ranges=ranges, cancellation=current_cancellation()))
    except Busy:
        return _BUSY
    except Unfit as exc:
        return exc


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
    """``PL`` and ``SHG`` have a switch each. They share one worker, one lock and one record per sample."""

    def _optical_init(self):
        self._optical_on = {}
        for kind in _KINDS:
            key = f"{kind.lower()}/auto_save"
            if not self.settings.contains(key):
                # On by default. What was measured before this moment is never saved unasked.
                self.settings.setValue(key, True)
                self.settings.setValue(key + "_since", time())
            self._optical_on[kind] = self.settings.value(key, True, type=bool)
        if not self.settings.contains(_SCANS_SINCE):
            self.settings.setValue(_SCANS_SINCE, time())   # Earlier versions saved no scans with this switch.
        self._optical_executor = self._optical_job = None
        self._optical_states = {}      # folder -> its last Survey
        self._optical_postponed = {}   # (root, name) -> (stamp, time of the next attempt)
        self._optical_failed = {}      # (root, name) -> (stamp, reason, number of failures, kind)
        self._optical_unfit = {}       # (root, name) -> (stamp, reason) of scans that turned out to have gaps
        self._optical_texts = dict.fromkeys(_KINDS, "")
        self._optical_logged = set()
        self._optical_shown = None
        self._optical_timer = QTimer(self)
        self._optical_timer.setInterval(_INTERVAL_MS)
        self._optical_timer.timeout.connect(self._optical_tick)
        self.opticalReady.connect(self._optical_finished, Qt.ConnectionType.QueuedConnection)
        if any(self._optical_on.values()):
            self._optical_timer.start()

    def _optical_close(self):
        self._optical_timer.stop()
        self._optical_cancel()
        if self._optical_executor is not None:
            self._optical_executor.shutdown(wait=False)

    def _optical_cancel(self):
        if self._optical_job is not None:
            self._optical_job.cancel()
            self._optical_job = None

    def _optical_enable(self, kind, enabled):
        if enabled == self._optical_on[kind]:
            return
        self._optical_on[kind], self._optical_texts[kind] = enabled, ""
        self._optical_states.clear()
        key = f"{kind.lower()}/auto_save"
        self.settings.setValue(key, enabled)
        if enabled:
            self.settings.setValue(key + "_since", time())
            if kind == "PL":
                self.settings.setValue(_SCANS_SINCE, time())
        job = self._optical_job
        if job is not None and (job.subject is None or job.subject.kind == kind):
            self._optical_cancel()  # A file of the other kind is saved to its end.
        if any(self._optical_on.values()):
            self._optical_timer.start()
        else:
            self._optical_timer.stop()
        self._optical_show()

    def _optical_since(self, kind, key=""):
        """When it was turned on. A missing or damaged value means now, never everything."""
        key = key or f"{kind.lower()}/auto_save_since"
        try:
            return float(self.settings.value(key))
        except (TypeError, ValueError):
            now = time()
            self.settings.setValue(key, now)
            return now

    def _optical_folders(self):
        return tuple(dict.fromkeys(_sample(f) for f in (self._folder, self._auto_folder, self._auto_other) if f))

    def _optical_earlier(self, folders):
        """Samples that were open before, also in an earlier session. A scan can take longer than one stays there."""
        from core.report.automatic import sample_key
        return tuple(f for f in dict.fromkeys(_sample(f) for f in self._recent_folders if f)
                     if f not in folders and sample_key(Path(f).name))

    def _optical_submit(self, stage, operation, subject=None):
        from core.load_cancellation import LoadCancellation, load_scope
        if self._optical_executor is None:
            self._optical_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-optical-auto")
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
        since = {kind: self._optical_since(kind) for kind in _KINDS if self._optical_on[kind]}
        if self._closed or not since or self._optical_job is not None:
            return
        folders, earlier = self._optical_folders(), ()
        if "PL" in since:
            earlier = self._optical_earlier(folders)
            since[_SCANS] = max(since["PL"], self._optical_since(_SCANS, _SCANS_SINCE))
        self._optical_states = {f: s for f, s in self._optical_states.items() if (f[0] if isinstance(f, tuple) else f) in (*folders, *earlier)}
        if folders or earlier:
            known, postponed = dict(self._optical_states), dict(self._optical_postponed)
            axis = self._pl_display.manual_axis_context
            unfit = dict(self._optical_unfit)
            self._optical_submit("look", lambda: _look(folders, since, known, postponed, axis, unfit, earlier))

    def _optical_finished(self, job, stage, result, error):
        if self._optical_job is not job:
            if stage == "save" and isinstance(result, dict):
                self._optical_report(job.subject, result)  # It was complete before the switch.
            return
        self._optical_job = None
        if stage == "look":
            if error:
                if error not in self._optical_logged:
                    self._optical_logged.add(error)
                    logging.getLogger("dptk").warning("Auto Save could not check the samples for PL and SHG: %s", error)
                return
            states, item, data, problem = result
            self._optical_states.update(states)
            if item is not None:
                self._optical_save(item, data, problem)
        else:
            item = job.subject
            if result == _BUSY:
                self._optical_texts[item.kind] = _BUSY
                if (item.name, _BUSY) not in self._optical_logged:
                    self._optical_logged.add((item.name, _BUSY))
                    logging.getLogger("dptk").warning("%s Auto Save waits with %s. %s", item.kind, item.name, _BUSY)
            elif error:
                self._optical_fail(item, error)
            elif isinstance(result, Exception):
                self._optical_unfit[str(item.root), item.name] = item.stamp, str(result)
                self._optical_texts[item.kind] = ""
                self._optical_tick()
            else:
                self._optical_postponed.pop((str(item.root), item.name), None)
                self._optical_failed.pop((str(item.root), item.name), None)
                self._optical_texts[item.kind] = f"{job.said}: {item.path.name}" if result else ""
                logging.getLogger("dptk").info("%s Auto Save: %s", item.kind, f"saved {len(result)} files of {item.name} in {item.root}"
                                               if result else f"nothing was missing of {item.name}")
                if result:
                    self._optical_report(item, result)
                self._optical_tick()  # There may be more files.
        self._optical_show()

    def _optical_save(self, item, data, problem):
        said = "Saved PL, Linear and Log"
        if item.scan:
            logging.getLogger("dptk").info("PL Auto Save starts with %s in %s", item.name, item.root)
            said = "Saved all slices and the full-spectrum map"
            same_scale = self.settings.value("quick/megasweep/same_color_scale", True, type=bool)
            from ui_qt.quick.megasweep_peaks import known_ranges
            ranges = known_ranges(self.settings)
            save = lambda: _save_scan(item, same_scale, ranges)
        elif not problem and item.kind == "SHG":
            said = "Saved SHG images" + ("" if data.fits[0] is not None else " without an angle")
            save = lambda: _save_sweep(item, data)
        elif not problem:
            try:
                params, display = pl_params(self.settings, data, width=self._png_export_width())
                save = lambda: _save(item, data, params, display)
            except (ValueError, IndexError, TypeError, KeyError) as exc:
                problem = str(exc) or type(exc).__name__
        if problem:
            self._optical_fail(item, problem)
            return
        self._optical_texts[item.kind] = f"Saving {item.path.name}"
        self._optical_submit("save", save, item)
        self._optical_job.said = said

    def _optical_fail(self, item, reason):
        """Try this file again after a growing pause, or as soon as it changes."""
        key = str(item.root), item.name
        stamp, _, count, _ = self._optical_failed.get(key, (None, "", 0, ""))
        count = count if stamp == item.stamp else 0
        self._optical_texts[item.kind] = ""
        self._optical_failed[key] = item.stamp, "Saving failed: " + reason, count + 1, item.kind
        self._optical_postponed[key] = item.stamp, time() + _RETRY_AFTER[min(count, len(_RETRY_AFTER) - 1)]

    def _optical_report(self, item, paths):
        """Add them to the report of this sample. One that is created later collects them itself."""
        if self._report_bridge is None and self._report_links is None:
            return
        reports, root = self._reports(), str(item.root)
        if reports.target(root) is not None or reports._linking or reports.samples.busy(root):
            reports.outputs(root, "megasweep" if item.scan else item.kind.lower(), list(paths.values()), unattended=True)

    def _optical_details(self, kind):
        """Every file of this kind that was not saved with its reason, then those still being measured."""
        if not self._optical_states or not self._optical_on[kind]:
            return []  # At startup the modules below are not loaded yet.
        from core.optical_auto import WAITING
        roots = {str(s.root) for s in self._optical_states.values()}
        rows = [(name, reason) for (root, name), (_, reason, _, of) in self._optical_failed.items() if root in roots and of == kind]
        # What concerns the whole sample is listed once, under the first switch that is on.
        first = kind == next(k for k in _KINDS if self._optical_on[k])
        # A scan is no single gate sweep, so only the check of the scans speaks about it.
        scans = {path for s in self._optical_states.values() for path in getattr(s, "judged", ())}
        rows += [(name, reason) for s in self._optical_states.values() for name, reason, of in s.skipped
                 if (of == kind or not of and first) and (isinstance(s, _ScanState) or s.root / name not in scans)]
        return [dict(file=name, reason=reason, waiting=reason in WAITING)
                for name, reason in sorted(dict.fromkeys(rows), key=lambda x: x[1] in WAITING)]

    def _optical_status(self, kind):
        rows, enabled = self._optical_details(kind), self._optical_on[kind]
        problems = [x for x in rows if not x["waiting"]]
        first = f"{Path(problems[0]['file']).name}: {problems[0]['reason']}" if problems else ""
        text = (f"{kind} Auto Save is off. New {_KINDS[kind]} are not saved." if not enabled else self._optical_texts[kind] or first
                or ("Checked. Nothing to save." if self._optical_states else "Waiting for a sample folder."))
        return dict(enabled=enabled, text=text, skipped=len(problems), first=first, waiting=len(rows) - len(problems))

    def _optical_show(self):
        for kind in _KINDS:
            for row in self._optical_details(kind):
                key = row["file"], row["reason"]
                if not row["waiting"] and key not in self._optical_logged:
                    self._optical_logged.add(key)
                    logging.getLogger("dptk").warning("%s Auto Save skipped %s. %s", kind, *key)
        status = [self._optical_status(kind) for kind in _KINDS]
        if status != self._optical_shown:
            self._optical_shown = status
            self.opticalAutoChanged.emit()
