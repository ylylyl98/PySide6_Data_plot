"""Two recent DRR previews. Selection and background ranking stay upstream."""
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from threading import Lock

from core.load_cancellation import check_load_cancelled


def _plain_preview(request, product):
    """Only accept the exact common recipe the quick picker would construct."""
    from core.drr_quick_review import _kind
    from ui_qt.quick.drr_background_workflow import BackgroundDraft, _recipe
    from ui_qt.quick.drr_workflow import background_context

    if (request.background_recipe is not None or not request.files or not product.input_signatures
            or product.second_error or product.second is None
            or replace(product.request, background_recipe=None) != request):
        return False
    if request.background_mode in ('self-last', 'self-first') and not request.backgrounds and (
            request.background_frame == request.background_mode[5:]):
        draft = BackgroundDraft(kind='self', which=request.background_frame)
    elif request.background_mode == 'external' and len(request.backgrounds) == 1:
        from core.drr_bn_store import is_bn_calibration_source
        from core.drr_composite_background import is_composite_background

        name, = request.backgrounds
        kind = _kind(Path(name))
        if kind not in ('bn', 'p', 'n'):
            return False
        folder = request.experiment_folder or str(Path(request.files[0]).parent)
        if is_bn_calibration_source(folder, name) or is_composite_background(Path(folder) / name):
            return False
        draft = BackgroundDraft(kind=kind, files=request.backgrounds, which=request.background_frame)
    else:
        return False
    return product.request.background_recipe == _recipe(background_context(request), draft)


class DrrReviewCache:
    """Worker-side LRU of immutable load results, one variant per group.

    Call only after resolving saved backgrounds and choosing a current reference.
    The lookup request contains that choice but no recipe. The result retains
    the original validated recipe and a newly read display history.
    """

    def __init__(self):
        self._lock = Lock()
        self._groups = OrderedDict()

    def clear(self):
        with self._lock:
            self._groups.clear()

    def put(self, request, product):
        check_load_cancelled()
        try:
            if not _plain_preview(request, product):
                return
        except (OSError, ValueError):
            return
        key = request.experiment_folder, request.files
        with self._lock:
            check_load_cancelled()
            self._groups[key] = (request, replace(product, history_candidates=None))
            self._groups.move_to_end(key)
            if len(self._groups) > 2:
                self._groups.popitem(last=False)

    def get(self, request):
        check_load_cancelled()
        key = request.experiment_folder, request.files
        with self._lock:
            entry = self._groups.get(key)
        if entry is None or request.background_recipe is not None or entry[0] != request:
            return None

        from core.drr_display_settings import find_candidates
        from ui_qt.quick.drr_background_workflow import _unchanged
        from ui_qt.quick.drr_workflow import _input_signatures

        product = entry[1]
        # Use the stored recipe: it resolves portable references relative to
        # the experiment and includes sidecars in the normal SHA-256 check.
        try:
            fresh = _input_signatures(product.request) == product.input_signatures
        except (OSError, ValueError):
            fresh = False
        if fresh:
            history = find_candidates(request.experiment_folder or str(Path(request.files[0]).parent),
                                      request.files, restore_files=request.restore_files,
                                      restore_centers=request.restore_centers)
            # An early input could change while reading later files or history.
            fresh = _unchanged(product.input_signatures)
        check_load_cancelled()
        with self._lock:
            # A clear or a newer result may have arrived during worker I/O.
            if self._groups.get(key) is not entry:
                return None
            if not fresh:
                del self._groups[key]
                return None
            self._groups.move_to_end(key)
        return replace(product, history_candidates=history)
