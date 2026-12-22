"""Save every measured background for each completed DRR group, unattended.

Workers read, compare and export. The GUI thread only resolves display ranges,
on a detached display state that cannot change the user's current view.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, time

from PySide6.QtCore import QTimer, Qt

_WAIT_FOR_REFERENCE = 1800


@dataclass(frozen=True)
class Survey:
    token: tuple
    files: tuple[str, ...] = ()
    snapshot: object = None
    backlog: int = 0
    waiting: tuple[str, ...] = ()
    fresh: bool = False
    anchor: str = ""  # set for an average: the group whose reference is used


@dataclass(frozen=True)
class Prepared:
    folder: str
    files: tuple[str, ...]
    results: tuple       # ((kind, recommendation, products), ...), default first
    manual: bool
    seen: tuple[str, ...]
    errors: tuple[str, ...]
    stamps: tuple = ()   # measurement size and time when loading began
    kept: tuple = ()     # ((kind, recommendation), ...) already saved from this reference
    matches: tuple = ()  # distant batches of the same measurement with an equal D2E map
    replacing: bool = False  # only references changed since the last automatic save
    average: bool = False    # agreeing batches of one measurement
    batches: tuple = ()      # ledger keys of the averaged batches
    presets: tuple = ()      # region boundaries a person confirmed for this series


class DetachedSettings:
    """Read the user's display preferences without ever saving over them."""
    def __init__(self, settings):
        self._settings = settings

    def value(self, *args, **kwargs):
        return self._settings.value(*args, **kwargs)

    def setValue(self, *_):
        pass

    def remove(self, *_):
        pass

    def sync(self):
        pass


def _identity(folder, files):
    from core.drr_sources import resolve_source_path
    return frozenset(str(resolve_source_path(folder, name)).casefold() for name in files)


def _stamps(folder, files):
    infos = [(Path(folder) / name).stat() for name in files]
    return [[i.st_size, i.st_mtime_ns] for i in infos]


def _reference_stamp(folder, source):
    """Name, size and time: a repeated reference can reuse its filename."""
    info = (Path(folder) / source).stat()
    return f"{source}|{info.st_size}|{info.st_mtime_ns}"


def _references(root, catalog):
    from core.drr_quick_review import _kind
    return tuple(sorted(_reference_stamp(root, p.relative_to(root).as_posix())
                        for p in catalog if _kind(p) in ("bn", "p", "n")))


def _unseen(references, entry):
    # Earlier records hold plain names.
    seen = set(entry.get("seen", ()))
    return {r for r in references if r not in seen and r.split("|", 1)[0] not in seen}


def survey(folder, *, since, backlog, skipped, waited):
    """Find one group to process. Newest completed work comes first."""
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import (_complete, _groups, pending_backgrounds, read_review_catalog,
                                       recommend_backgrounds, review_inventory)
    from core.drr_batches import average_sets
    from core.drr_reference_score import compared
    from core.drr_sources import _read_all_drr_metadata, split_by_time
    from core.load_cancellation import check_load_cancelled
    inventory = review_inventory(folder)
    fresh = any(time() - stamp / 1e9 < 5 for _, _, stamp in inventory[0])
    snapshot = root, catalog, _ = read_review_catalog(folder, inventory)
    entries = ledger.read(folder)
    _, records = _read_all_drr_metadata(Path(folder), require_drr_operation=True)
    saved = {_identity(folder, r.measurement_files) for r in records}
    times = {str(p).casefold(): stamp / 1e9 for p, _, stamp in inventory[0]}

    def one_batch(group):
        # An average over distant batches does not stand in for each of them.
        return len(split_by_time([times[x] for x in group if x in times], lambda t: t)) < 2
    averages = [group for group in saved if len(group) > 1 and one_batch(group)]
    references = _references(root, catalog)
    ready, earlier, extend, waiting = [], [], [], []
    active_runs = set()
    for paths in reversed(_groups(catalog)):
        check_load_cancelled()
        if not _complete(paths, catalog):
            continue
        finished = max(2 * catalog[p].midpoint - catalog[p].start for p in paths)
        run = catalog[paths[0]].run
        # A log path is the review catalog's fallback when run_id is absent.
        # It cannot prove that two acquisitions belong to the same run.
        if finished >= since and run and isinstance(run[1], str) and run[1].strip():
            # A later group may already be saved when a new survey starts.
            active_runs.add(run)
        files = tuple(p.relative_to(root).as_posix() for p in paths)
        key = ledger.group_id(files)
        if skipped.get(key) == tuple(p.stat().st_mtime_ns for p in paths):
            continue
        entry = entries.get(key)
        if entry is not None:
            # A repeated acquisition can reuse the same filename.
            if entry.get("saving") and not entry.get("manual") or not entry.get("complete") or entry.get("stamps") != _stamps(folder, files):
                ready.append(files)
            elif not entry.get("manual"):
                if entry["default"] != "self" and "self" in entry["results"]:
                    _drop_self(folder, key)
                    entry = ledger.read(folder)[key]
                if _unseen(references, entry):
                    extend.append((key, files, entry))
            continue
        # Runs of repeats are often saved together as one larger average.
        identity = _identity(folder, files)
        if identity in saved or any(identity <= group for group in averages):
            continue
        if finished >= since:
            ready.append(files)
        else:
            earlier.append((run, files))

    # Prefer new work. Recover earlier unsaved groups only in a verified run
    # spanning activation. Other history still requires Process unsaved.
    old = []
    for run, files in earlier:
        (ready if run in active_runs else old).append(files)

    def result(files=()):
        return Survey(inventory, files, snapshot, len(old), tuple(waiting), fresh)
    for files in ready:
        try:
            pending = pending_backgrounds(folder, files, snapshot=snapshot)
        except (OSError, ValueError):
            pending = ()  # Processing reports the actual problem once.
        key = ledger.group_id(files)
        if pending and monotonic() - waited.setdefault(key, monotonic()) < _WAIT_FOR_REFERENCE:
            waiting.extend(pending)
            continue
        return result(files)
    for key, files, entry in extend:
        check_load_cancelled()
        try:
            candidates = compared(recommend_backgrounds(folder, files, snapshot=snapshot))
        except (OSError, ValueError):
            continue
        new = {r.split("|", 1)[0] for r in _unseen(references, entry)}
        if any(x.source in new or x.kind not in entry["results"] for x in candidates):
            return result(files)
        # Nothing new applies to this group. Remember that these were checked.
        ledger.update(folder, key, lambda e: {**e, "seen": list(references)} if e else None)
    if backlog and old:
        return result(old[0])
    entries = ledger.read(folder)
    for anchor, files in average_sets(entries):
        paths = tuple(root / name for name in files)
        key, identity = ledger.group_id(files), _identity(folder, files)
        if any(p not in catalog for p in paths) or skipped.get(key) == tuple(p.stat().st_mtime_ns for p in paths):
            continue
        entry = entries.get(key)
        wanted = [f"{kind}|{source}" for kind, source in _average_references(entries[anchor])]
        if entry is not None and entry.get("complete") and not entry.get("saving") and entry.get("stamps") == _stamps(folder, files) and (
                entry.get("manual") or entry.get("seen") == wanted):
            continue
        if entry is None and any(identity <= group for group in saved):
            continue  # The user already saved an average of these files.
        return replace(result(files), anchor=anchor)
    return result()


def _average_references(entry):
    """The anchor's measured references, default first, as ((kind, source), ...)."""
    kinds = [entry["default"], *(k for k in ("n", "p", "bn") if k != entry["default"])]
    return tuple((k, entry["results"][k].get("source", "")) for k in kinds if k in entry["results"] and k != "self")


def _load_all(request, items):
    """Load one product per reference. The first one sets the D2E kernel for all."""
    from core.drr_reference_score import _fixed
    from ui_qt.quick.drr_review import _preview_product
    results, errors = [], []
    for kind, item in items:
        if kind == "self" and results:
            continue
        try:
            product = _preview_product(request, item, True, None, verify=False)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{kind.upper()}: {exc}")
            continue
        if results and results[0][2].d2e is not None and product.d2e is not None:
            reason = "Same D2E settings as this group's default background."
            product = replace(product, d2e=replace(product.d2e, reason=reason))
        elif product.d2e is not None:
            # Every later background uses this kernel, so maps stay comparable.
            kernel = _fixed(product.d2e)
            request = replace(request, d2e_mode=kernel.mode, gaussian_sigma_mev=kernel.sigma_mev,
                              window=kernel.window, polyorder=kernel.polyorder)
        results.append((kind, item, product))
    if not results:
        raise ValueError("No background could be calculated. " + " ".join(errors))
    return results, errors


def prepare_average(folder, request, files, anchor):
    """Average agreeing batches with every reference saved for the anchor group."""
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import Recommendation
    entry = ledger.read(folder)[anchor]
    references, items = _average_references(entry), []
    for kind, source in references:
        row = entry["results"][kind]
        items.append((kind, Recommendation(source, kind, row.get("summary", ""), tuple(row.get("warnings", ())),
            row.get("quality", "ok") != "ok", gap_minutes=row.get("gap_minutes"), residual=row.get("residual"),
            reason=f"Average of {len(files)} files whose D2E maps agree.")))
    request = replace(request, files=tuple(str(Path(folder) / name) for name in files), backgrounds=(),
                      background_mode="self-last", background_frame="last", background_recipe=None,
                      raw_derivative=None, second_derivative=2)
    stamps = _stamps(folder, files)
    results, errors = _load_all(request, items)
    from core.drr_region_presets import presets
    return Prepared(folder, files, tuple(results), False, tuple(f"{k}|{s}" for k, s in references),
                    tuple(errors), stamps, replacing=True, average=True, presets=presets(folder, files),
                    batches=(anchor, *(ledger.group_id(m["files"]) for m in entry["matches"])))


def prepare(folder, request, files, snapshot, *, preferred="", forced=None):
    """Compare references by D2E, then load one complete result per background.

    A group that is already saved is compared in memory first. Results whose
    reference is still the choice are kept and not written again.
    """
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import Recommendation, recommend_backgrounds
    from core.drr_reference_score import KINDS, D2eChoice, _fixed, rank_references
    from ui_qt.quick.drr_review import _preview_product
    request = replace(request, files=tuple(str(Path(folder) / name) for name in files), backgrounds=(),
                      background_mode="self-last", background_frame="last", background_recipe=None,
                      raw_derivative=None, second_derivative=2)
    stamps = _stamps(folder, files)
    items = recommend_backgrounds(folder, files, snapshot=snapshot)
    ranked = rank_references(folder, files, items, preferred=preferred, y_axis=request.y_axis,
        choice=D2eChoice(request.d2e_mode, request.gaussian_sigma_mev, request.window, request.polyorder))
    chosen = {}
    if forced is not None:
        chosen[forced.kind] = next((x for x in ranked if x.source == forced.source), forced)
    for item in ranked:
        if item.kind in KINDS:
            chosen.setdefault(item.kind, item)
    # Saved only when no measured reference can be used.
    fallback = Recommendation("", "self", "Self Last · temporary",
                              ("The last frame may contain sample signal.",), True)
    if not chosen:
        chosen["self"] = fallback
    root, catalog, _ = snapshot
    references = _references(root, catalog)
    entry = ledger.read(folder).get(ledger.group_id(files))
    replacing = bool(entry and entry.get("complete") and not entry.get("manual") and forced is None
                     and entry.get("stamps") == stamps)
    kept = {}
    if replacing:
        for kind, item in chosen.items():
            row = entry["results"].get(kind)
            if row is not None and row.get("source", "") == item.source and (
                    not item.source or row.get("source_stamp", s := _reference_stamp(folder, item.source)) == s):
                kept[kind] = item
        default = next(iter(chosen))
        if default != entry.get("default") or default not in kept:
            kept = {}  # A new default sets the kernel and ranges for every map.
        elif len(kept) == len(chosen):
            return Prepared(folder, files, (), False, references, (), stamps, tuple(kept.items()), replacing=True)
        else:
            chosen = {k: x for k, x in chosen.items() if k == default or k not in kept}
    results, errors = _load_all(request, {**chosen, "self": fallback}.items())
    if kept and results[0][0] not in kept:
        raise ValueError("The saved default could not be read again. " + " ".join(errors))
    matches = ()
    _, item, product = results[0]
    if item.source and product.d2e is not None and product.second is not None:
        from core.drr_batches import matching_batches
        try:
            matches = tuple(matching_batches(folder, files, product.second, source=item.source, choice=_fixed(product.d2e),
                energies=product.lit_range, snapshot=snapshot, y_axis=request.y_axis))
        except (OSError, ValueError):
            pass  # Only a hint. It must never prevent saving.
    from core.drr_region_presets import presets
    return Prepared(folder, files, tuple(results), forced is not None and results[0][0] == forced.kind,
                    references, tuple(errors), stamps, tuple(kept.items()), matches, replacing,
                    presets=presets(folder, files))


def _release_colors(display, product):
    for region in ("", "left_", "middle_", "right_"):
        for limit in ("vmin", "vmax"):
            display._memory.release("numbers", f"{product}.{region}{limit}")


def _center_second(display):
    """Keep zero curvature on the neutral color in every region of a D2E map."""
    if display._flags["log"]:
        return
    for region in (("",), ("left_", "right_"), ("left_", "middle_", "right_"))[display._choices["regionCount"]]:
        keys = f"second.{region}vmin", f"second.{region}vmax"
        if any(display._flags.get("fix." + key) for key in keys):
            continue
        limit = max(abs(display._numbers[key]) for key in keys)
        for key, value in zip(keys, (-limit, limit)):
            display._numbers[key] = value
    display.refresh()


def display_params(settings, prepared, *, width=1.):
    """Resolve plot ranges exactly as a preview does. GUI thread only.

    All maps share the default background's ranges and regions. Each one scales
    its own colors: strong reference features would otherwise hide weak ones.
    """
    from ui_qt.quick.drr_display_state import DrrDisplayState
    display = DrrDisplayState(settings=DetachedSettings(settings))
    try:
        params = []
        for index, (_, _, product) in enumerate(prepared.results):
            with display.batch_refresh(preview=product):
                display.sync_cube(product.raw, product.second, preserve_view=index > 0,
                                  axis_coordinates=getattr(product.raw, "gate_coordinates", {}))
                if not index:
                    display.set_memory_status("", available=True)
                    display.restore_candidates(product.history_candidates, folder=prepared.folder,
                        files=product.request.files, y_axis_spec=product.request.y_axis)
                    display.apply_preview_trim()
                    # New maps join saved ones only in the ranges those already use.
                    joining = prepared.kept and (product.history_candidates or {}).get("exact")
                    if not joining:
                        # Boundaries found per map, or left over from another
                        # one, would jump between the figures of a series.
                        display.apply_region_preset(())
                        display.apply_lit_range(product.lit_range)
                        display.apply_region_preset(prepared.presets)
                # Remembered limits come from another map, often of another
                # reference or a narrower energy range. Only a Fix is kept.
                _release_colors(display, "second")
                display._second_auto_scale = True
                if display.apply_preview_contrast():
                    _center_second(display)
                _release_colors(display, "raw")
                display._auto_product("raw", all_regions=True)
            raw = display.heatmap_params(product.raw)
            second = display.heatmap_params(product.second, "second") if product.second is not None else None
            params.append((replace(raw, png_width_scale=width),
                           replace(second, png_width_scale=width) if second is not None else None))
        return params
    finally:
        display.close()
        display.deleteLater()


def _reported(folder):
    """Whether a report reads this folder. Unknown counts as yes."""
    from ui_qt.quick.report_links import _read, configuration_path
    try:
        path = configuration_path()
        if not path.is_file():
            return False
        root = Path(folder).resolve()
        return any(Path(r["root"]).resolve() == root for r in _read(path).get("reports", {}).values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True


def _recycle(folder, key, names):
    """Move replaced automatic results to the recycle bin, never delete them."""
    from PySide6.QtCore import QFile
    from core import drr_auto_ledger as ledger
    groups = ledger.read(folder)
    entry = groups[key]
    if entry.get("manual"):
        return
    used = {n for e in groups.values() for r in e["results"].values() for n in r["metadata"]}
    if _reported(folder):
        used.update(entry.get("shown", ()))
    gone = set()
    for name in names:
        files = () if name in used else ledger.outputs_of(folder, name)
        # Metadata goes last. A result that cannot move completely stays hidden.
        if files and all(QFile.moveToTrash(str(path)) for path in files):
            gone.add(name)
    if gone:
        ledger.update(folder, key, lambda e: {**e, "superseded": [n for n in e.get("superseded", ()) if n not in gone]})


def _drop_self(folder, key):
    """Recycle an automatic Self Last result once a measured reference replaced it."""
    from core import drr_auto_ledger as ledger
    names = []

    def change(entry):
        row = entry["results"].pop("self", None)
        names.extend(row["metadata"] if row else ())
        entry["superseded"] = list(dict.fromkeys((*entry.get("superseded", ()), *names)))
        return entry
    ledger.update(folder, key, change)
    _recycle(folder, key, names)


def _row(item):
    from core.drr_reference_score import quality
    return dict(residual=item.residual, gap_minutes=item.gap_minutes, quality=quality(item),
                summary=item.summary, warnings=list(item.warnings), reason=item.reason)


def save(prepared, params):
    """Save one group. Reports ignore its new files until all of them are recorded."""
    from core import drr_auto_ledger as ledger
    key = ledger.begin(prepared.folder, prepared.files)
    try:
        return _save(prepared, params)
    finally:
        ledger.finish(prepared.folder, key)


def _save(prepared, params):
    """Export the default first, so an interruption never leaves only alternates."""
    from core import drr_auto_ledger as ledger
    from core.load_cancellation import check_load_cancelled
    from ui_qt.quick.drr_workflow import export_drr
    key, errors, default, paths = ledger.group_id(prepared.files), list(prepared.errors), None, ()
    kept, replaced = dict(prepared.kept), []
    series = ledger.series_of(prepared.folder, prepared.files) if prepared.average else ""
    if kept:
        default = next(iter(kept))
        ledger.update(prepared.folder, key, lambda e: {**e, "results": {
            k: {**r, **_row(kept[k])} if k in kept else r for k, r in e["results"].items()}})
    for (kind, item, product), (raw, second) in zip(prepared.results, params, strict=True):
        check_load_cancelled()
        if kind in kept:
            continue  # Loaded only to give new maps the saved kernel and ranges.
        try:
            stamp = _reference_stamp(prepared.folder, item.source) if item.source else ""
            outputs = export_drr(product, folder=prepared.folder, raw_params=raw, second_params=second,
                                 view="pair" if product.second is not None else "raw")
        except (OSError, ValueError) as exc:
            errors.append(f"{kind.upper()}: {exc}")
            continue
        names = [Path(p).with_suffix(".metadata.json").name for k, p in outputs.items() if k in ("raw_dat", "second_dat")]
        row = dict(source=item.source, source_stamp=stamp, metadata=names, **_row(item))
        first = default is None
        if first:
            default = kind
        if first or not kind.startswith("self"):
            paths = (*paths, *outputs.values())

        def change(entry):
            entry = entry or dict(files=list(prepared.files), results={}, superseded=[])
            old = entry["results"].get(kind, {}).get("metadata", [])
            if first and prepared.average and not entry.get("manual"):
                old = [n for r in entry["results"].values() for n in r["metadata"]]
                entry["results"] = {}
                entry["average"] = True
                entry["batches"] = sorted(set(prepared.batches))
                entry.setdefault("series", series)
                entry.setdefault("since", datetime.now(timezone.utc).isoformat(timespec="microseconds"))
            dropped = [n for n in old if n not in names]
            replaced.extend(dropped)
            entry["superseded"] = [n for n in dict.fromkeys((*entry.get("superseded", ()), *dropped))
                                   if n not in names]
            entry["results"][kind] = row
            # A user may have chosen another default while this was running.
            if first and not entry.get("manual"):
                entry.update(default=kind, manual=prepared.manual)
            entry.setdefault("complete", False)
            return entry
        ledger.update(prepared.folder, key, change)
    if default is None:
        raise ValueError("No background could be saved. " + " ".join(errors))
    entry = ledger.update(prepared.folder, key, lambda e: {**e, "complete": True, "seen": list(prepared.seen),
                                                             "matches": list(prepared.matches) if prepared.results
                                                             else e.get("matches", []),
                                                             "stamps": prepared.stamps})
    if prepared.average:
        replaced.extend(ledger.absorb(prepared.folder, key))
    if prepared.replacing and replaced:
        _recycle(prepared.folder, key, replaced)
        entry = ledger.read(prepared.folder)[key]
    if entry["default"] != "self" and "self" in entry["results"] and not entry.get("manual"):
        _drop_self(prepared.folder, key)
        entry = ledger.read(prepared.folder)[key]
    return entry, paths, tuple(errors)


def last_kind(folder):
    """Type of the most recent background the user saved, ignoring automatic saves."""
    from core import drr_auto_ledger as ledger
    from core.drr_quick_review import _kind
    from core.drr_sources import _read_all_drr_metadata
    automatic = {name for e in ledger.read(folder).values() if not e.get("manual")
                 for r in e["results"].values() for name in r["metadata"]}
    _, records = _read_all_drr_metadata(Path(folder), require_drr_operation=True)
    for record in sorted(records, key=lambda r: r.saved_time, reverse=True):
        if Path(record.metadata_path).name in automatic:
            continue
        kinds = {_kind(Path(name)) for name in record.baseline_files}
        if len(kinds) == 1 and (kind := kinds.pop()) in ("bn", "p", "n"):
            return kind
    return ""


def _match_text(entry):
    times = [f"{datetime.fromtimestamp(m['finished']):%m-%d %H:%M}" for m in entry.get("matches", ())]
    return f" · D2E agrees with batch {', '.join(times)}" if times else ""


class DrrAutoMixin:
    def _auto_init(self):
        self._auto_enabled = self.settings.value("drr/auto_save", False, type=bool)
        self._auto_executor = None
        self._auto_job = None
        self._auto_folder = ""
        self._auto_entries = {}
        self._auto_picks = {}
        self._auto_region_key, self._auto_region_text = None, ""
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(3000)
        self._auto_timer.timeout.connect(self._auto_tick)
        self.autoReady.connect(self._auto_finished, Qt.ConnectionType.QueuedConnection)
        self._auto_forget()
        if self._auto_enabled:
            self._auto_timer.start()

    def _auto_forget(self):
        self._auto_backlog = False
        self._auto_count = 0
        self._auto_token = None
        self._auto_skipped = {}
        self._auto_waited = {}
        self._auto_message = ""
        self._auto_error = ""

    def _auto_close(self):
        self._auto_timer.stop()
        self._auto_cancel()
        if self._auto_executor is not None:
            self._auto_executor.shutdown(wait=False)

    def _auto_cancel(self):
        if self._auto_job is not None:
            self._auto_job.cancel()
            self._auto_job = None

    def _auto_submit(self, stage, operation, subject=None):
        from core.load_cancellation import LoadCancellation, load_scope
        if self._auto_executor is None:
            # One worker of its own: saving never delays the user's loads.
            self._auto_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-drr-auto")
        job = self._auto_job = LoadCancellation()

        def run():
            with load_scope(job):
                return operation()

        def done(task):
            try:
                result, error = task.result(), ""
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__
            if not self._closed:
                self.autoReady.emit(job, stage, subject, result, error)
        self._auto_executor.submit(run).add_done_callback(done)

    def _auto_tick(self):
        if self._closed or not (self._auto_enabled or self._auto_backlog):
            self._auto_timer.stop()
            return
        if self._workflow == "drr" and self._folder != self._auto_folder:
            self._auto_cancel()
            self._auto_forget()
            self._auto_folder = self._folder
        if not self._auto_folder or self._auto_job is not None or self._drr_display is None:
            return
        folder, backlog = self._auto_folder, self._auto_backlog
        since = float(self.settings.value("drr/auto_save_since", 0.)) if self._auto_enabled else float("inf")
        token, skipped, waited = self._auto_token, dict(self._auto_skipped), self._auto_waited

        def look():
            from core.drr_quick_review import review_inventory
            if token is not None and review_inventory(folder) == token:
                return None
            return survey(folder, since=since, backlog=backlog, skipped=skipped, waited=waited)
        self._auto_submit("survey", look)

    def _auto_finished(self, job, stage, subject, result, error):
        if self._auto_job is not job:
            return
        self._auto_job = None
        if error:
            if stage == "survey":
                self._auto_error = error
            else:
                self._auto_skip(subject)
                self._auto_error = f"{Path(subject[0]).name}: {error}"
                self._message("Auto Save skipped a group. " + self._auto_error)
            self._publish()
            if stage != "survey":
                self._auto_tick()
            return
        if stage == "survey":
            self._auto_surveyed(result)
        elif stage == "prepare":
            try:
                params = display_params(self.settings, result, width=self._png_export_width())
            except (ValueError, IndexError, TypeError, KeyError) as exc:
                self._auto_finished_error(subject, exc)
                return
            self._auto_submit("save", lambda: save(result, params), subject)
        else:
            self._auto_saved(subject, *result)

    def _auto_finished_error(self, files, exc):
        self._auto_skip(files)
        self._auto_error = f"{Path(files[0]).name}: {exc}"
        self._message("Auto Save skipped a group. " + self._auto_error)
        self._auto_tick()

    def _auto_skip(self, files):
        from core.drr_auto_ledger import group_id
        try:
            stamp = tuple((Path(self._auto_folder) / name).stat().st_mtime_ns for name in files)
        except OSError:
            stamp = ()
        self._auto_skipped[group_id(files)] = stamp

    def _auto_surveyed(self, found):
        if found is None:
            return
        previous = self._auto_count, self._auto_message
        self._auto_count = found.backlog
        if not found.files:
            # Poll again only after a change, a settling file or a finished wait.
            self._auto_token = None if found.fresh or found.waiting else found.token
            self._auto_backlog = False
            if found.waiting:
                self._auto_message = "Waiting for " + Path(found.waiting[0]).name
            elif self._auto_message.startswith(("Waiting", "Processing")):
                self._auto_message = ""
            if previous != (self._auto_count, self._auto_message):
                self._publish()
            return
        from core.drr_auto_ledger import group_id
        folder, files = self._auto_folder, found.files
        self._auto_message = f"Processing {Path(files[0]).name}"
        request = replace(self._drr_request(), experiment_folder=folder)
        if found.anchor:
            self._auto_submit("prepare", lambda: prepare_average(folder, request, files, found.anchor), files)
            self._publish()
            return
        forced = self._auto_picks.get((folder, group_id(files)))
        preferred = self._auto_preferred(folder)
        self._auto_submit("prepare", lambda: prepare(folder, request, files, found.snapshot,
            preferred=preferred or last_kind(folder), forced=forced), files)
        self._publish()

    def _auto_saved(self, files, entry, paths, errors):
        names = [kind.upper() if kind != "self" else "Self Last" for kind in entry["results"]]
        default = entry["results"][entry["default"]]
        self._auto_message = (f"Saved {len(names)} background{'s' * (len(names) != 1)} ({', '.join(names)}) · Default "
                              + ("Self Last, temporary" if entry["default"] == "self" else entry["default"].upper()))
        if default.get("reason"):
            self._auto_message += " · " + default["reason"]
        self._auto_message += _match_text(entry)
        self._auto_error = "; ".join(errors)
        self._auto_entries.clear()
        self._message(f"{Path(files[0]).name}: {self._auto_message}")
        self._auto_report(paths)
        current = self._review_current
        if self._auto_entry() == entry and current is not None and current.source == default["source"]:
            self._review_saved, self._review_watch, self._review_error = True, False, ""
            self._publish()
        self._auto_tick()

    def _auto_report(self, paths):
        # The report decides whether it shows only the default or every background.
        if paths and (self._report_bridge is not None or self._report_links is not None):
            self._reports().outputs(self._auto_folder or self._folder, "drr", [Path(p) for p in paths])

    def _auto_entry(self):
        """Saved backgrounds of the displayed group, cached until one changes."""
        if self._workflow != "drr" or not self._folder or not self._sources:
            return None
        key = self._folder, self._sources
        if key not in self._auto_entries:
            from core import drr_auto_ledger as ledger
            try:
                files = [Path(name).resolve().relative_to(Path(self._folder).resolve()).as_posix()
                         for name in self._sources]
                entry = ledger.read(self._folder).get(ledger.group_id(files))
            except (OSError, ValueError):
                entry = None
            self._auto_entries = {key: entry if entry and entry.get("complete") else None}
        return self._auto_entries[key]

    def _auto_items(self, entry):
        from core.drr_quick_review import Recommendation
        order = [entry["default"], *(k for k in ("n", "p", "bn", "self") if k != entry["default"])]
        return tuple(Recommendation(row.get("source", ""), kind, row.get("summary", ""), tuple(row.get("warnings", ())),
                                    row.get("quality", "ok") != "ok", gap_minutes=row.get("gap_minutes"),
                                    residual=row.get("residual"), reason=row.get("reason", ""))
                     for kind in order if kind in ("n", "p", "bn", "self")
                     and (row := entry["results"].get(kind)) is not None)

    def _auto_preferred(self, folder):
        from hashlib import sha256
        key = sha256(str(Path(folder).resolve()).casefold().encode()).hexdigest()[:24]
        return str(self.settings.value("drr/preferred_reference/" + key, "") or "")

    def _auto_pick(self, choice):
        """A person's choice: remember its type and make it this group's default."""
        from hashlib import sha256
        from core import drr_auto_ledger as ledger
        folder = self._folder
        if choice.kind in ("bn", "p", "n"):
            key = sha256(str(Path(folder).resolve()).casefold().encode()).hexdigest()[:24]
            self.settings.setValue("drr/preferred_reference/" + key, choice.kind)
        try:
            files = [Path(n).resolve().relative_to(Path(folder).resolve()).as_posix() for n in self._sources]
        except ValueError:
            return
        self._auto_picks[(folder, ledger.group_id(files))] = choice
        entry = self._auto_entry()
        if entry is not None and entry["results"].get(choice.kind, {}).get("source") == choice.source:
            self._auto_default(folder, files, choice.kind)

    def _auto_default(self, folder, files, kind, metadata=()):
        from core import drr_auto_ledger as ledger
        base = Path(folder) / "Processed Data" / "DRR"
        try:
            entry = ledger.set_default(folder, files, kind, metadata=metadata)
        except (OSError, ValueError) as exc:
            self._message(f"Default background was not changed: {exc}")
            return
        self._auto_entries.clear()
        if entry is not None:
            self._auto_report([base / name.replace(".metadata.json", ".dat")
                               for name in entry["results"][kind]["metadata"]])

    def _auto_exported(self, products, outputs):
        """An ordinary Save overrides the automatic default of the same group."""
        request, folder = products.request, products.request.experiment_folder
        draft = getattr(request.background_recipe, "draft", None)
        kind = getattr(draft, "kind", "self" if request.background_mode.startswith("self") else "")
        if kind == "self" and request.background_frame == "first":
            kind = "self-first"
        names = [Path(p).with_suffix(".metadata.json").name for k, p in outputs.items() if k in ("raw_dat", "second_dat")]
        try:
            files = [Path(n).resolve().relative_to(Path(folder).resolve()).as_posix() for n in request.files]
        except ValueError:
            return
        if kind and names:
            self._auto_default(folder, files, kind, names)

    def _auto_regions(self):
        """Confirmed boundaries of the displayed series, re-read only after a change."""
        if self._workflow != "drr" or not self._folder or not self._sources:
            return ""
        from core import drr_region_presets as regions
        try:
            stamp = regions._path(self._folder).stat().st_mtime_ns
        except OSError:
            return ""
        key = self._folder, self._sources, stamp
        if key != self._auto_region_key:
            try:
                items = regions.presets(self._folder, self._sources)
                text = "; ".join(", ".join(f"{x:.5g}" for x in cuts) + f" eV in {view[0]:.4g}–{view[1]:.4g}"
                                 for cuts, view in items)
            except (OSError, ValueError) as exc:
                text = str(exc)
            self._auto_region_key, self._auto_region_text = key, text
        return self._auto_region_text

    def _auto_region_action(self, action):
        from core import drr_region_presets as regions
        display = self._drr_display
        try:
            if action == "drr-clear-regions":
                done = regions.clear(self._folder, self._sources)
                self._message("Auto Save no longer splits this series." if done else "No confirmed regions here.")
            elif not display._choices["regionCount"]:
                self._message("Split the map into two or three regions first, then confirm them.")
            else:
                cuts = [display._numbers[f"boundary.x{i}"] for i in range(display._choices["regionCount"])]
                regions.confirm(self._folder, self._sources, cuts,
                                (display._numbers["axis.xmin"], display._numbers["axis.xmax"]))
                self._message("Auto Save will split new maps of this series at "
                              + ", ".join(f"{x:.5g} eV" for x in cuts) + ". Saved maps are unchanged.")
        except (OSError, ValueError) as exc:
            self._message(f"Regions were not confirmed: {exc}")
        self._auto_region_key = None

    def _auto_snapshot(self):
        return dict(autoRegions=self._auto_regions(), autoSave=self._auto_enabled, autoRunning=self._auto_backlog, autoBacklog=self._auto_count,
                    autoMessage=self._auto_error or self._auto_message, autoWarning=bool(self._auto_error))

    def _auto_parameter(self, value):
        self._auto_enabled = bool(value)
        self.settings.setValue("drr/auto_save", self._auto_enabled)
        self._auto_token = None
        if self._auto_enabled:
            # Older groups are offered as a separate, explicit batch.
            self.settings.setValue("drr/auto_save_since", time())
            self._auto_timer.start()
            self._auto_tick()
        else:
            self._auto_backlog = False
            self._auto_cancel()
            self._auto_message = ""

    def _auto_process_unsaved(self):
        self._auto_backlog = not self._auto_backlog
        self._auto_token = None
        if self._auto_backlog:
            self._auto_skipped = {}
            self._auto_error = ""
            self._auto_timer.start()
            self._auto_tick()
        else:
            self._auto_cancel()
            self._auto_message = "Stopped. Finished groups are saved."
