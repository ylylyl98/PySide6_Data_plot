"""Retain one alternate interactive view for the PL/DRR inspection surface."""
from __future__ import annotations

from dataclasses import dataclass, replace


_ARTISTS = ("_navigation", "_maps", "_spectra", "_captions", "_plot_cubes",
            "_grid", "_blitters", "_manual_artists")


def visible_regions(params, energy):
    """Crop a saved figure without moving the boundaries or recoloring cells."""
    from core.plotting import SplitColorScale, split_region_slices
    split = params.split_scale
    _, edges = split_region_slices(energy, split, (-float("inf"), float("inf")))
    low, high = sorted(params.xlim)
    active = [x for x in edges if low < x < high]
    requested = [split.split_x] + ([] if split.split_x2 is None else [split.split_x2])
    if len(active) == len(edges) and all(low < x < high for x in requested):
        return params
    start = sum(x <= low for x in edges)
    limits = split.bounds[start:start + len(active) + 1]
    if not active:
        return replace(params, split_scale=None, vmin=limits[0][0], vmax=limits[0][1])
    middle = limits[1] if len(active) == 2 else (None, None)
    projected = SplitColorScale(active[0], *limits[0], *limits[-1], split.show_boundary,
                                active[1] if len(active) == 2 else None, *middle)
    return replace(params, split_scale=projected)


def _target(owner):
    if owner._values["sideBySide"]:
        return None
    if owner._workflow == "pl":
        return owner._cube, owner._values["scale"]
    view = owner._drr_processing["drrView"]
    if view == "raw":
        return owner._cube, view
    if view == "second" and owner._drr_products is not None:
        return owner._drr_products.second, view
    return None


def _idle(owner):
    canvas = owner._canvas
    manual = owner._manual_states[owner._workflow]
    return (not canvas.widgetlock.locked() and canvas.mouse_grabber is None
            and not owner._navigation.mode and not owner._manual_task.busy
            and not manual["indices"] and manual["fit"] is None
            and not getattr(canvas, "color_range_preview", False))


def update_view_limits(owner):
    """Reuse full-resolution meshes for a new viewport on the same grids."""
    from ui_qt.quick.heatmap_style import update_heatmap_colors

    def geometry(params):
        regions = params.split_scale
        return (params.title, params.xlabel, params.ylabel, params.cbar_label,
                params.y_axis_log, params.right_axis,
                None if regions is None else (regions.split_x, regions.split_x2, regions.show_boundary))

    if not owner._maps or owner._canvas.figure._dptk_quick_colors != owner.colors:
        return False
    if owner._workflow == "drr":
        names = ("raw", "second") if owner._drr_processing["drrView"] == "pair" else (
            owner._drr_processing["drrView"],)
    else:
        names = ("linear", "log") if owner._values["sideBySide"] else (owner._values["scale"],)
    if len(owner._maps) != len(names):
        return False
    changed = False
    updates = []
    for (axis, gate_line), name in zip(owner._maps, names):
        render, previous, product = axis._dptk_quick_render
        if name != product or (name == "second" and owner._drr_products is None):
            return False
        cube = owner._drr_products.second if name == "second" else owner._cube
        if cube is not previous or gate_line.get_ydata()[0] != owner._values["gate"]:
            return False
        params = (owner._drr_display.heatmap_params(cube, name) if owner._workflow == "drr"
                  else owner._params(name))
        old = axis._dptk_heatmap_params
        if geometry(old) != geometry(params) or any(mesh.axes is not axis for mesh in render.images):
            return False
        changed |= old.xlim != params.xlim or old.ylim != params.ylim
        updates.append((axis, render, cube, params))
    if not changed:
        return False
    for axis, render, cube, params in updates:
        update_heatmap_colors(render, cube, params)
        axis._dptk_heatmap_params = params
        # Apply the model's own bounds without feeding intermediate ranges
        # back into PL's automatic ROI calculation. Keep shared X propagation.
        with axis.callbacks.blocked(signal="xlim_changed"), axis.callbacks.blocked(signal="ylim_changed"):
            if tuple(axis.get_xlim()) != params.xlim:
                axis.set_xlim(params.xlim)
            if tuple(axis.get_ylim()) != params.ylim:
                axis.set_ylim(params.ylim)
    owner._pl_draw_overlays(draw=False)
    for blitter in owner._blitters:
        blitter.invalidate()
    owner._plot_dirty = False
    owner._canvas.draw_idle()
    owner._publish()
    return True


@dataclass
class _RetainedPlot:
    figure: object
    callbacks: tuple
    artists: dict
    pixels: object
    product: str
    params: object
    gate: float
    fraction: float
    visible: bool
    energy: object
    gates: object


def matches_alternate(owner):
    """A hit requires current data, display settings, geometry and selection."""
    import numpy as np
    saved = owner._alternate_plot
    target = _target(owner)
    if saved is None or target is None or target[1] != saved.product:
        return False
    cube, product = target
    if cube is not saved.artists["_plot_cubes"][0] or not _idle(owner):
        return False
    figure = owner._canvas.figure
    if (tuple(saved.figure.bbox.bounds) != tuple(figure.bbox.bounds)
            or saved.figure.dpi != figure.dpi or saved.figure._dptk_quick_colors != owner.colors
            or saved.fraction != owner._values["heatmapFraction"]
            or saved.visible != owner._values["spectrumVisible"]
            or saved.gate != owner._values["gate"]):
        return False
    params = (owner._drr_display.heatmap_params(cube, product)
              if owner._workflow == "drr" else owner._params(product))
    if (params.right_axis is not None or saved.params != params
            or not np.array_equal(saved.energy, cube.energy)
            or not np.array_equal(saved.gates, cube.gate)):
        return False
    # Meshes own copies. Reject edits to the source in place, including values
    # above a clipping limit that could still change the linecut.
    axis = saved.artists["_maps"][0][0]
    from core.processing import nearest_gate_spectrum
    _, spectrum = nearest_gate_spectrum(cube, saved.gate)
    if not np.array_equal(saved.artists["_spectra"][0][1].get_ydata(), spectrum, equal_nan=True):
        return False
    bounds = params.split_scale.bounds if params.split_scale else ((params.vmin, params.vmax),)
    first = 0
    for mesh, (_, high) in zip(axis._dptk_quick_render[0].images, bounds):
        data = np.ma.getdata(mesh.get_array())
        last = first + data.shape[1]
        original = cube.Z[:, first:last]
        if params.clip_outliers:
            original = np.minimum(original, high)
        if not np.array_equal(data, original) and not np.array_equal(data, original, equal_nan=True):
            return False
        first = last
    return first == cube.Z.shape[1]


def _capture(owner, target):
    canvas = owner._canvas
    if (target is None or len(owner._maps) != 1 or not _idle(owner)
            or canvas.last_error or canvas.backend._timer.isActive()
            or not owner._blitters or owner._blitters[0]._background is None):
        return None
    axis, line = owner._maps[0]
    _, cube, product = axis._dptk_quick_render
    if cube is target[0] and product == target[1]:
        return None
    params = axis._dptk_heatmap_params
    figure = canvas.figure
    # Never retain manual zoom, overlays, oversized canvases or pending paints.
    if (params.right_axis is not None
            or tuple(axis.get_xlim()) != tuple(params.xlim)
            or tuple(axis.get_ylim()) != tuple(params.ylim)
            or not owner._spectra[0][0].get_autoscaley_on()
            or cube.Z.size > 2_000_000 or figure.bbox.width * figure.bbox.height > 4_000_000
            or any(len(artist.get_offsets()) for _, _, _, peaks, centers, spec, _ in owner._manual_artists
                   for artist in (peaks, centers, spec))
            or any(len(fit.get_xdata()) for *_, fit in owner._manual_artists)):
        return None
    return _RetainedPlot(figure, canvas._cursor_callbacks,
                         {name: getattr(owner, name) for name in _ARTISTS},
                         canvas.copy_from_bbox(figure.bbox), product, params, float(line.get_ydata()[0]),
                         float(owner._grid.get_height_ratios()[0]), owner._spectra[0][0].get_visible(),
                         cube.energy.copy(), cube.gate.copy())


def switch_plot(owner):
    """Restore the complete alternate, or park this plot before a rebuild."""
    from matplotlib.figure import Figure
    canvas = owner._canvas
    target = _target(owner)
    restore = owner._alternate_plot if matches_alternate(owner) else None
    current = _capture(owner, target)
    if restore is None and current is None:
        return False
    if restore is not None:
        canvas.attach_figure(restore.figure, restore.callbacks)
        for name, value in restore.artists.items():
            setattr(owner, name, value)
        canvas.toolbar = owner._navigation
        owner._navigation.update()
        owner._alternate_plot = current
        owner._plot_dirty = False
        canvas.restore_region(restore.pixels)
        canvas.blit()
        owner._publish()
        return True

    figure = Figure(figsize=current.figure.get_size_inches(), dpi=current.figure.dpi)
    figure._original_dpi = current.figure._original_dpi
    canvas.attach_figure(figure)
    owner._bind_plot_events()
    owner._alternate_plot = current
    owner._blitters, owner._maps, owner._spectra = [], [], []
    owner._captions, owner._plot_cubes, owner._manual_artists = [], [], []
    return False
