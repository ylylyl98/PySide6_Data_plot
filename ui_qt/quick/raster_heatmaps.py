"""Fast, cell-based screen painting for large rectilinear Quick heatmaps.

The complete QuadMesh stays the source for values, cursor readout and exports.
PcolorImage maps the original cell boundaries directly to screen pixels; it
does not interpolate intensities or build a reduced scientific data array.
"""
from contextlib import contextmanager


def _eligible(mesh, axis):
    import numpy as np
    from matplotlib.collections import QuadMesh
    if (type(mesh) is not QuadMesh or "draw" in mesh.__dict__ or not mesh.get_visible()
            or mesh._shading != "flat" or not axis.transData.is_affine
            or mesh.get_transform() != axis.transData
            or not mesh.get_clip_on() or np.ndim(mesh.get_alpha()) > 0
            or mesh.get_hatch() or len(mesh.get_edgecolors())
            or mesh.get_agg_filter() is not None
            or isinstance(mesh._original_facecolor, str) and mesh._original_facecolor == "none"
            or mesh.get_path_effects() or mesh.get_clip_path() is not None
            or np.any(mesh.get_offsets())):
        return False
    values = mesh.get_array()
    coordinates = mesh.get_coordinates()
    if values is None or values.ndim != 2 or values.size < 100_000:
        return False
    rows, columns = values.shape
    if coordinates.shape != (rows + 1, columns + 1, 2) or np.ma.is_masked(coordinates):
        return False
    coordinates = np.ma.getdata(coordinates)
    x, y = coordinates[0, :, 0], coordinates[:, 0, 1]
    return (np.isfinite(x).all() and np.isfinite(y).all()
            and (np.all(np.diff(x) > 0) or np.all(np.diff(x) < 0))
            and (np.all(np.diff(y) > 0) or np.all(np.diff(y) < 0))
            and np.all(coordinates[:, :, 0] == x[None, :])
            and np.all(coordinates[:, :, 1] == y[:, None]))


def _visible_cell_range(edges, limits):
    lower, upper = sorted(limits)
    descending = edges[-1] < edges[0]
    ascending = edges[::-1] if descending else edges
    count = len(edges) - 1
    # PcolorImage uses left-sided searchsorted. At an interior edge the
    # pixel belongs to the preceding cell, even on an inverted view.
    start = max(0, int(ascending.searchsorted(lower)) - 1)
    stop = min(count, int(ascending.searchsorted(upper)))
    return (count - stop, count - start) if descending else (start, stop)


def _draw_cells(mesh, fallback, renderer):
    if mesh.figure.canvas.is_saving():
        # Even a synchronous save triggered inside a screen draw context must
        # use the original full-resolution export renderer.
        return fallback(renderer)
    import numpy as np
    from matplotlib.colors import LinearSegmentedColormap, ListedColormap, LogNorm, Normalize, TwoSlopeNorm
    from matplotlib.image import PcolorImage

    coordinates = np.ma.getdata(mesh.get_coordinates())
    # Match the edge precision used by PcolorImage for its pixel lookup.
    x = np.asarray(coordinates[0, :, 0], dtype=float)
    y = np.asarray(coordinates[:, 0, 1], dtype=float)
    values = mesh.get_array()
    if getattr(mesh.figure.canvas, "color_range_preview", False):
        # This temporary nearest-cell preview trades resolution for latency.
        # Keep the mesh and its full-resolution scientific data untouched.
        from math import ceil
        rows, cols = values.shape
        width, height = mesh.axes.bbox.width, mesh.axes.bbox.height
        col_step = max(1, ceil(cols / max(1., width * .5)))
        row_step = max(1, ceil(rows / max(1., height * .5)))
        col_index = np.arange(0, cols, col_step)
        row_index = np.arange(0, rows, row_step)
        x = x[np.append(col_index, cols)]
        y = y[np.append(row_index, rows)]
        values = values[np.ix_(row_index, col_index)]
    norm, cmap = mesh.norm, mesh.get_cmap()
    if (type(norm) in (Normalize, LogNorm, TwoSlopeNorm) and norm.scaled()
            and type(cmap) in (ListedColormap, LinearSegmentedColormap)):
        # Fixed limits make the color of each cell independent of the rest of
        # the array. Keep every visible cell and its original boundaries.
        col_start, col_stop = _visible_cell_range(x, mesh.axes.viewLim.intervalx)
        row_start, row_stop = _visible_cell_range(y, mesh.axes.viewLim.intervaly)
        if row_start == row_stop or col_start == col_stop:
            return
        x = x[col_start:col_stop + 1]
        y = y[row_start:row_stop + 1]
        values = values[row_start:row_stop, col_start:col_stop]
    image = PcolorImage(mesh.axes, x, y, values, norm=norm, cmap=cmap,
                        alpha=mesh.get_alpha())
    image.set_figure(mesh.figure)
    image.set_clip_on(mesh.get_clip_on())
    image.set_clip_box(mesh.get_clip_box())
    image.draw(renderer)


@contextmanager
def screen_heatmaps(canvas):
    """Temporarily accelerate only large, plain, linear-axis screen meshes."""
    from functools import partial
    originals = []
    try:
        if not canvas.is_saving():
            for axis in canvas.figure.axes:
                for mesh in axis.collections:
                    if _eligible(mesh, axis):
                        originals.append((mesh, mesh.__dict__.get("draw")))
                        mesh.draw = partial(_draw_cells, mesh, mesh.draw)
        yield
    finally:
        for mesh, previous in originals:
            if previous is None:
                del mesh.draw
            else:
                mesh.draw = previous
