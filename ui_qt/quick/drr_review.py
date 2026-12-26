"""Opt-in local DRR previews. Previews never save; Auto Save is a separate switch."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic, time

from PySide6.QtCore import QFileSystemWatcher, QTimer, Qt, QUrl


@dataclass(frozen=True)
class _Navigation:
    paths: tuple[str, ...]
    product: object = None
    suggestions: tuple | None = None
    fixed: object = None


def _default_ranking():
    from core.drr_reference_score import D2eChoice
    return D2eChoice(), "auto", "", ()


def _choice_key(item):
    """What identifies a choice in the reference list. Both frames have no source."""
    return item.source or item.kind


def _preview_product(request, choice, manual, cache, *, verify=True):
    from core.drr_quick_review import recommend_backgrounds
    from ui_qt.quick.drr_background_workflow import BackgroundDraft, prepare_application
    from ui_qt.quick.drr_workflow import background_context, load_drr
    which = "first" if choice.kind == "self-first" else "last"
    draft = (BackgroundDraft(kind=choice.kind, files=(choice.source,), which="all")
             if choice.source else BackgroundDraft(kind="self", which=which))
    request = replace(request, background_mode="external" if choice.source else "self-" + which,
                      backgrounds=draft.files, background_frame=draft.which, background_recipe=None)
    product = cache.get(request) if cache is not None else None
    if product is None:
        prepared = prepare_application(background_context(request), draft)
        recipe = prepared.recipe
        captured = replace(request, backgrounds=recipe.files, background_frame=recipe.which, background_recipe=recipe)
        product = load_drr(captured, prepared_background=prepared)
        from core.drr_lit_range import lit_range_of
        product = replace(product, lit_range=lit_range_of(request.experiment_folder, request.files, choice.source))
        if cache is not None:
            cache.put(request, product)
    if verify and choice.source and choice not in recommend_backgrounds(
            request.experiment_folder, request.files):
        raise ValueError("Reference changed while loading. Refresh suggestions.")
    return product


def _navigate(folder, files, direction, request, auto, automatic_bn, cache, ranking=None):
    """Prepare the destination without changing the currently displayed group."""
    from core.drr_quick_review import navigate_group
    from ui_qt.quick.drr_background_restore import restore_saved_background
    from ui_qt.quick.drr_workflow import load_drr
    paths = tuple(str(Path(folder) / name) for name in navigate_group(folder, files, direction))
    if request is None:
        return _Navigation(paths)
    fixed = request.background_recipe
    request = replace(request, files=paths, backgrounds=(), background_mode="self-last",
                      background_frame="last", background_recipe=None)
    if fixed is not None and fixed.fixed:
        prepared, product = _load_fixed(request, fixed)
        return _Navigation(paths, product, fixed=prepared)
    saved = restore_saved_background(request, auto_bn_compare=automatic_bn)
    if saved.background_recipe is not None:
        return _Navigation(paths, load_drr(saved))
    if not auto:
        return _Navigation(paths)
    scan = _scan(folder, paths, False, True, ranking=ranking)
    choices = scan[2]
    if not choices:
        return _Navigation(paths)
    product = _preview_product(replace(request, second_derivative=2), choices[0], False, cache)
    return _Navigation(paths, product, suggestions=scan)


def _load_fixed(request, previous_recipe):
    from ui_qt.quick.drr_background_workflow import prepare_fixed_application
    from ui_qt.quick.drr_workflow import background_context, load_drr
    prepared = prepare_fixed_application(previous_recipe, background_context(request))
    recipe = prepared.recipe
    captured = replace(request, background_mode="external", backgrounds=recipe.files,
                       background_frame=recipe.which, background_recipe=recipe)
    return prepared, load_drr(captured, prepared_background=prepared)


def _scan(folder, files, follow, suggest, previous=None, *, ranking=None, executor=None):
    from core.drr_quick_review import (NoCompleteGroup, navigate_group, pending_backgrounds,
                                       read_review_catalog, recommend_backgrounds, review_inventory)
    inventory = review_inventory(folder)
    # The legacy no-log settling interval can end without another filesystem event.
    now = time()
    fresh = tuple(path for path, _, stamp in inventory[0] if now - stamp / 1e9 < 5)
    token = (inventory, fresh, follow, suggest, ranking)
    if token == previous:
        return None
    snapshot = read_review_catalog(folder, inventory)
    if follow:
        def prefetch(path):
            if executor is None or str(path) in files:
                return
            if any(p == path and size >= 1024 * 1024 for p, size, _ in inventory[0]):
                from core.drr_quick_review import warm_review_spectrum
                executor.submit(warm_review_spectrum, path)
        try:
            group = navigate_group(folder, (), "latest", snapshot=snapshot, prefetch=prefetch)
        except NoCompleteGroup:
            group = ()
        paths = tuple(str(Path(folder) / name) for name in group)
        if paths and paths != files:
            return token, paths, (), ()
    if suggest:
        items = recommend_backgrounds(folder, files, snapshot=snapshot)
        if len(items) > 1:
            from core.drr_reference_score import rank_references
            from ui_qt.quick.drr_auto_process import last_kind
            choice, y_axis, preferred, _ = ranking or _default_ranking()
            items = rank_references(folder, files, items, choice=choice, y_axis=y_axis,
                                    preferred=preferred or last_kind(folder))
        if not items:
            from ui_qt.quick.drr_auto_process import frame_choice, temporary_choice
            frame = frame_choice(folder, files, dict((ranking or _default_ranking())[3]))[1][0]
            items = tuple(temporary_choice(k) for k in (frame, "self-first" if frame == "self" else "self"))
        return token, (), items, pending_backgrounds(folder, files, snapshot=snapshot)
    return token, (), (), ()


class DrrReviewMixin:
    def _review_init(self):
        from ui_qt.quick.drr_review_cache import DrrReviewCache
        self._review_cache = DrrReviewCache()
        self._review_auto = self.settings.value("drr/auto_preview", False, type=bool)
        self._review_timer = QTimer(self)
        self._review_timer.setInterval(1000)
        self._review_timer.timeout.connect(self._review_poll)
        self._review_watcher = QFileSystemWatcher(self)
        self._review_change = QTimer(self, singleShot=True, interval=20)
        self._review_change.timeout.connect(self._review_poll)
        self._review_watcher.directoryChanged.connect(self._review_changed)
        self._review_watcher.fileChanged.connect(self._review_changed)
        self.reviewReady.connect(self._review_polled, Qt.ConnectionType.QueuedConnection)
        self._review_job = None
        self._review_reset()

    def _review_changed(self, _path):
        # Coalesce bursts without postponing the first scan under continuous writes.
        self._review_dirty = self._review_follow or self._review_watch
        self._review_wake()

    def _review_wake(self):
        if self._review_dirty and not self._review_change.isActive() and not self._busy and not self._review_job:
            self._review_change.start()

    def _review_sync_watches(self, inventory):
        # Directory notifications alone miss appends to an existing log on Windows.
        # Bound file handles for folders with years of earlier runs.
        csvs, logs = inventory
        root = Path(self._folder)
        paths = {root}
        if root.name.casefold() in ("ref", "pl"):
            paths.add(root.parent)
        paths.update(path.parent for path, *_ in csvs)
        logs = [item for item in logs if not item[0].name.lower().endswith("_pairs.jsonl")]
        for path, *_ in sorted(logs, key=lambda item: item[2], reverse=True)[:12]:
            paths.update((path, path.parent))
        wanted = {p.as_posix() for p in paths}
        watcher = self._review_watcher
        current = set(watcher.files() + watcher.directories())
        if current - wanted:
            watcher.removePaths(list(current - wanted))
        if wanted - current:
            watcher.addPaths(list(wanted - current))

    def _review_stop_watches(self):
        self._review_timer.stop()
        self._review_change.stop()
        self._review_dirty = False
        watcher = self._review_watcher
        paths = watcher.files() + watcher.directories()
        if paths:
            watcher.removePaths(paths)

    def _review_reset(self):
        self._review_stop_watches()
        if self._review_job:
            self._review_job.cancel()
            self._review_job = None
        self._review_follow = False
        self._review_quick = False
        self._review_watch = False
        self._review_token = None
        self._review_recheck = 0.
        self._review_navigation = None
        self._review_items = ()
        self._review_pending = ()
        self._review_current = None
        self._review_locked = False
        self._review_saved = False
        self._review_edited = False
        self._review_error = ""

    def _review_ranking(self):
        from core.drr_reference_score import D2eChoice
        request = self._drr_request()
        return (D2eChoice(request.d2e_mode, request.gaussian_sigma_mev, request.window, request.polyorder),
                request.y_axis, self._auto_preferred(self._folder), tuple(sorted(self._auto_frames().items())))

    def _review_available(self):
        return (not self._closed and self._workflow == "drr" and bool(self._folder) and not self._review_switching()
                and self._ppt_record is None and self._ppt_display_session is None
                and not self._background_open and not self._busy
                and not (self._bn_controller and self._bn_controller.running))

    def _review_switching(self):
        return (self._workflow == "drr" and self._review_navigation == self._sequence
                and self._cube is not None)

    def _review_frame_ready(self, *_):
        if self._review_switching() and not self._busy and not self._plot_dirty:
            self._review_navigation = None
            # The interactive cached frame can be presented in this event turn.
            self._publish_timer.stop()
            self.snapshotChanged.emit()

    def _review_snapshot(self):
        if self._workflow != "drr" or self._ppt_record is not None:
            return {}
        current = self._review_current
        entry = self._auto_entry()
        items = self._auto_items(entry) if entry is not None else self._review_items
        if entry is not None and current is None:
            applied = self._drr_backgrounds[0] if self._drr_backgrounds else (
                "self-first" if self._drr_processing["backgroundMode"] == "self-first" else "self")
            current = next((x for x in items if _choice_key(x) == applied), None)
        index = next((i for i, x in enumerate(items) if x == current), -1)
        focus = current or (items[0] if items else None)
        message = ""
        from core.drr_auto_ledger import FRAMES
        if entry is not None:
            default = items[0] if items else None
            message = f"Saved {len(items)} background{'s' * (len(items) != 1)}"
            if default is not None and default.kind == entry["default"]:
                message += " · Default " + FRAMES.get(default.kind, default.kind.upper())
                message += " · " + default.reason if default.reason else ""
            if current is not None and (current.residual or 0) >= 1.5:
                message += f" · {current.kind.upper()} D2E residual {current.residual:.1f}×, compare before use"
            from ui_qt.quick.drr_auto_process import _match_text
            message += _match_text(entry)
        elif self._review_saved:
            message = "Saved background · locked"
        elif self._review_watch:
            if current:
                label = "Pinned preview" if self._review_locked else "Preview"
                message = f"{label} · {current.summary}"
            elif not items:
                message = "No compatible, complete reference yet."
            else:
                message = "Suggested · " + items[0].summary
            if focus and focus.reason:
                message += f" · {focus.kind.upper()}: {focus.reason}"
            if self._review_pending:
                message = "Reference in progress. " + message
            if focus and (focus.needs_review or focus.uncertain):
                message = "Check reference · " + message
        if self._review_error:
            message = self._review_error
        details = [message]
        if focus:
            details.extend([focus.source, *focus.warnings])
        details.extend("In progress: " + name for name in self._review_pending)
        newer = self._auto_newer(entry) if self._auto_enabled else ""
        return dict(**self._auto_snapshot(), newer=newer, auto=self._review_auto, following=self._review_follow,
                    available=self._review_available(), selected=index,
                    canSuggest=self._drr_background_required and not self._drr_restore_pending,
                    canSplit=self._drr_products is not None and self._drr_products.second is not None
                        and self._drr_products.request.second_derivative == 2,
                    message=message, details="\n".join(details),
                    warning=bool(not self._review_saved and (self._review_error or self._review_pending
                                 or (focus and (focus.needs_review or focus.uncertain)))),
                    choices=[dict(source=_choice_key(x), text=(f"{i+1} · {x.kind.upper()} · {Path(x.source).stem[-14:]}"
                                  if x.source else FRAMES.get(x.kind, x.kind)
                                  + (" · temporary" if "temporary" in x.summary else ""))
                                  + (f" · D2E {x.residual:.2f}×" if x.residual is not None else ""),
                                  detail="\n".join((x.source, x.summary, *x.warnings)))
                             for i, x in enumerate(items)] if entry is not None or not self._review_saved else [])

    def _review_parameter(self, key, value):
        if key not in {"autoPreview", "reviewReference"}:
            return False
        if self._busy or self._ppt_record is not None or self._background_open:
            return True
        if key == "autoPreview":
            self._review_auto = bool(value)
            self.settings.setValue("drr/auto_preview", self._review_auto)
            self._review_follow = False
            if self._review_auto and self._folder:
                if not self._sources:
                    self._review_start_follow()
                elif self._drr_background_required and not self._drr_restore_pending:
                    self._review_suggest()
                elif self._review_watch and not self._review_locked:
                    self._review_token = None
                    self._review_poll()
        elif self._review_available() and (entry := self._auto_entry()) is not None:
            choice = next((x for x in self._auto_items(entry) if _choice_key(x) == value), None)
            if choice is not None:
                self._review_preview(choice, manual=True, saved=True)
        elif self._review_available() and self._review_watch:
            choice = next((x for x in self._review_items if _choice_key(x) == value), None)
            if choice is not None:
                self._review_preview(choice, manual=True)
        self._publish()
        return True

    def _review_invoke(self, action):
        if action not in {"drr-previous", "drr-next", "drr-latest", "drr-pause", "drr-suggest",
                          "drr-use-best", "drr-auto-regions", "drr-process-unsaved",
                          "drr-confirm-regions", "drr-clear-regions", "drr-use-newer"}:
            return False
        if action == "drr-use-newer":
            self._auto_use_newer()
            self._publish()
            return True
        if action == "drr-process-unsaved":
            self._auto_process_unsaved()
            self._publish()
            return True
        if not self._review_available():
            return True
        if action in ("drr-confirm-regions", "drr-clear-regions"):
            self._auto_region_action(action)
            self._publish()
            return True
        if action == "drr-pause":
            self._review_follow = False
            self._message("Live navigation paused. Choose Latest to resume.")
        elif action == "drr-auto-regions":
            if self._review_snapshot()["canSplit"]:
                edges = self._drr_display.apply_preview_regions()
                if edges:
                    self._review_follow = False
                    self._drr_display.apply_preview_contrast()
                    self.setParameter("drrView", "second")
                    self._message("D2E split at " + ", ".join(f"{x:.5g} eV" for x in edges))
                else:
                    self._message("Kept current regions. No clear D2E separation or layout already set.")
        elif action == "drr-use-best":
            if self._review_watch and self._review_items:
                self._review_preview(self._review_items[0], manual=True)
        elif action == "drr-suggest":
            if self._drr_background_required and not self._drr_restore_pending:
                self._review_suggest()
        else:
            self._review_follow = self._review_auto and action == "drr-latest"
            if self._review_follow:
                self._review_start_follow()
            else:
                folder, files, direction = self._folder, self._sources, action[4:]
                request = None
                if direction in {"previous", "next"} and self._drr_products is not None:
                    self._remember_drr_matching_pools()
                    if self._matching_draft_for_folder() is None:
                        request = self._drr_request()
                auto, cache = self._review_auto, self._review_cache
                ranking = self._review_ranking()
                automatic_bn = self.settings.value("drr/bn_auto_compare", False, type=bool)
                self._review_submit("navigate", lambda: _navigate(
                    folder, files, direction, request, auto, automatic_bn, cache, ranking))
                self._review_navigation = self._sequence
        return True

    def _review_start_follow(self):
        self._review_follow = True
        self._review_sync_watches(((), ()))
        # Import the scientific stack while the instrument is still acquiring.
        self._prepare_drr_imports(saved=False)
        self._review_timer.start()
        self._review_suggest(follow=True)

    def _review_submit(self, kind, operation):
        from core.load_cancellation import LoadCancellation, load_scope
        if self._load_cancellation is not None:
            self._load_cancellation.cancel()
        cancellation = self._load_cancellation = LoadCancellation()
        def run():
            with load_scope(cancellation):
                return operation()
        self._submit("load-drr-" + kind, run)

    def _review_suggest(self, *, follow=False):
        folder, files = self._folder, self._sources
        suggest = self._review_watch or (self._drr_background_required and not self._drr_restore_pending)
        self._review_watch = suggest
        self._review_timer.start()
        ranking = self._review_ranking()
        self._review_submit("suggest", lambda: _scan(folder, files, follow, suggest, ranking=ranking))

    def _review_poll(self):
        if not (self._review_watch or self._review_follow):
            self._review_stop_watches()
            return
        if not self._review_available() or self._review_job or self._drr_display.editing:
            return
        self._review_dirty = False
        self._review_change.stop()
        from core.load_cancellation import LoadCancellation, load_scope
        job = self._review_job = LoadCancellation()
        scope = (self._sequence, self._folder, self._sources, self._review_follow, self._review_watch)
        token = None if self._review_pending and monotonic() >= self._review_recheck else self._review_token
        ranking = self._review_ranking()
        def poll():
            with load_scope(job):
                return _scan(*scope[1:], token, ranking=ranking, executor=self._executor)
        def done(task):
            try:
                result, error = task.result(), ""
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__
            if not self._closed:
                self.reviewReady.emit(job, scope, result, error)
        self._executor.submit(poll).add_done_callback(done)

    def _review_polled(self, job, scope, result, error):
        if self._review_job is not job:
            return
        self._review_job = None
        self._review_wake()
        if (scope != (self._sequence, self._folder, self._sources, self._review_follow, self._review_watch)
                or not self._review_available() or self._drr_display.editing):
            return
        if error:
            self._review_token = None
            if self._review_error != error:
                self._review_error = error
                self._publish()
        elif result is not None:
            self._review_scanned(result)

    def _review_select(self, paths):
        self.selectFiles([QUrl.fromLocalFile(path) for path in paths], quick=True, follow=self._review_follow)

    def _review_adopt(self, destination):
        """Commit validated inputs together. Never clear or redraw the old canvas here."""
        if destination.fixed is not None:
            from ui_qt.quick.drr_background_workflow import commit_application
            from ui_qt.quick.drr_workflow import background_context
            current = replace(self._drr_request(), files=destination.paths)
            commit_application(destination.fixed, current_context=background_context(current), settings=self.settings)
        self._review_reset()
        self._review_navigation = self._sequence
        self._sources = destination.paths
        self._drr_condition_warning = ""
        self._result = ""
        self._bn_payload = self._drr_pending_background_draft = self._drr_export_state = None
        self._drr_restore_pending = self._drr_background_required = False
        self._drr_background_auto_open_sequence = None
        self._review_quick = destination.fixed is None
        if destination.suggestions is None:
            return "load-drr-selection", destination.product
        self._review_timer.start()
        token, _, choices, pending = destination.suggestions
        self._review_watch = True
        self._review_token = token
        self._review_sync_watches(token[0])
        self._review_items, self._review_pending = choices, pending
        self._review_recheck = monotonic() + 60
        return "load-drr-preview", (choices[0], False, destination.product)

    def _review_scanned(self, result):
        self._review_token, paths, choices, pending = result
        had_error = bool(self._review_error)
        self._review_error = ""
        if paths:
            inventory = self._review_token[0]
            if self._review_locked and not self._review_saved and not self._auto_enabled:
                # Moving on would discard a reference the user picked by hand.
                self._review_sync_watches(inventory)
                self._message("A new group is ready. Save this one to continue, or choose Next.")
                return
            self._review_select(paths)
            # File selection clears the old watches. Re-arm them even when
            # the saved background can be restored without a suggestion scan.
            if self._review_follow:
                self._review_sync_watches(inventory)
            return
        if self._review_watch or self._review_follow:
            self._review_sync_watches(self._review_token[0])
        if not self._review_watch:
            self._message("Watching for the next complete measurement group.")
            return
        if (not had_error and choices and choices == self._review_items and pending == self._review_pending
                and self._review_current == choices[0]):
            self._publish()
            return
        self._review_items, self._review_pending = choices, pending
        self._review_recheck = monotonic() + 60
        if self._review_current and self._review_current.source and self._review_current not in choices:
            self._review_error = "Reference changed or unavailable. Check before saving."
        if (self._review_auto and not self._review_locked and choices
                and self._review_current != choices[0]):
            self._review_preview(choices[0], manual=False)
        else:
            self._message(self._review_snapshot()["message"])

    def _review_preview(self, choice, *, manual, saved=False):
        if manual:
            # Keep following: a choice for this group is not a request to stop.
            self._auto_pick(choice)
        if choice == self._review_current:
            self._review_locked = True
            self._publish()
            return
        request = self._drr_request()
        if not self._review_current and not saved:
            request = replace(request, second_derivative=2)
        cache = self._review_cache
        def load():
            return choice, manual, _preview_product(request, choice, manual, cache, verify=not saved)
        self._review_submit("preview", load)

    def _review_first_frame(self, cube):
        from ui_qt.quick.drr_preview_frame import preview_frame
        self._ensure_plot()
        saved = self._alternate_plot
        if saved is not None and saved.artists["_plot_cubes"][0] is cube:
            # Let the interactive path validate the full retained view once.
            return
        current = self._review_current
        from core.drr_auto_ledger import FRAMES
        reference = current.kind.upper() if current.source else FRAMES[current.kind] + " (temporary)"
        try:
            image = preview_frame(cube, self._drr_display.heatmap_params(cube, "second"),
                                  self._canvas.get_width_height(), self.colors, self._values, reference)
        except ValueError:
            # Nonmonotone sweeps and unusual viewports need the regular renderer.
            return
        if image is not None:
            # Remove the loading message before the window swaps this frame.
            self._review_navigation = None
            self._publish_timer.stop()
            self.snapshotChanged.emit()
            self._canvas.show_preview(image)
            # Give Quick a presentation turn before building the interactive axes.
            self._plot_timer.start(32)
