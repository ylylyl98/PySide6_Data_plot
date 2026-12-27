"""Pictures of many cuts with the same axes, colors and size, each exactly as if it were drawn alone.

Most of the time of one picture goes into its axes, names and numbers, which are the same for all. They are drawn
once. Then only the cells of the cut, the frame over their edge and the title change.
"""
from __future__ import annotations

import io

import numpy as np


def _covering(renderer_size, mesh, coordinates, count, axis):
    """For each pixel along one side of the canvas the last cell that Agg draws on it, or -1. Cells are numbered by their color."""
    from matplotlib.backends.backend_agg import RendererAgg
    from matplotlib.colors import to_rgba_array
    width, height, dpi = renderer_size
    numbers = np.arange(count)
    colors = np.stack([numbers & 255, numbers >> 8 & 255, numbers >> 16 & 255, np.full(count, 255)], axis=1) / 255.
    renderer = RendererAgg(width, height, dpi)
    gc = renderer.new_gc()
    gc.set_snap(mesh.get_snap())
    mesh._set_gc_clip(gc)
    gc.set_linewidth(mesh.get_linewidth()[0])
    renderer.draw_quad_mesh(gc, mesh.get_transform().frozen(), coordinates.shape[1] - 1, coordinates.shape[0] - 1, coordinates,
                            mesh.get_offsets(), mesh.get_offset_transform(), colors, False, to_rgba_array('none'))
    gc.restore()
    pixels = np.asarray(renderer.buffer_rgba())
    lines = np.flatnonzero(pixels[..., 3].any(axis=axis))   # The columns or rows that have cells at all.
    if not lines.size: return np.full(pixels.shape[axis], -1)
    line = lines[len(lines) // 2]
    line = (pixels[:, line] if axis == 0 else pixels[line]).astype(np.int64)
    return np.where(line[:, 3] == 255, line[:, 0] + (line[:, 1] << 8) + (line[:, 2] << 16), -1)


class CellPainter:
    """Paints the cells of a mesh on a canvas as Agg does, but looks at the cells that end up on a pixel only.

    Cells can be narrower than a pixel. Agg then leaves the last one that touches the pixel. The first picture is
    also drawn by Agg. If they ever differed, all further ones would be left to Agg.
    """

    def __init__(self):
        self._key, self._places, self.works = None, None, None

    def _find(self, canvas, mesh):
        """The rows and columns of the canvas with cells and the cell on each of them, or None for other grids."""
        grid = mesh._coordinates
        x, y = grid[0, :, 0], grid[:, 0, 1]
        matrix = mesh.get_transform().frozen().get_matrix()
        renderer = canvas.get_renderer()
        size = int(renderer.width), int(renderer.height), renderer.dpi
        key = x.tobytes(), y.tobytes(), matrix.tobytes(), size, mesh.get_clip_box().bounds
        if key != self._key:
            self._key, self._places = key, None
            if (matrix[0, 1] == matrix[1, 0] == 0 and np.all(grid[..., 0] == x) and np.all(grid[..., 1] == y[:, None])
                    and not mesh._antialiased and mesh.get_clip_path() is None):
                columns = _covering(size, mesh, grid[[0, -1]], len(x) - 1, 1)
                rows = _covering(size, mesh, grid[:, [0, -1]], len(y) - 1, 0)
                self._places = [(slice(*(places := np.flatnonzero(cells >= 0))[[0, -1]] + (0, 1)), cells[places]) for cells in (rows, columns)
                                if (cells >= 0).any() and np.ptp(np.flatnonzero(cells >= 0)) + 1 == np.count_nonzero(cells >= 0)]
                if len(self._places) != 2: self._places = None
        return self._places

    def paint(self, canvas, mesh):
        places = self._find(canvas, mesh) if self.works is not False else None
        colors = None
        if places is not None:
            (rows, row_cells), (columns, column_cells) = places
            # Each cell that is seen is colored once.
            row_used, row_at = np.unique(row_cells, return_inverse=True)
            column_used, column_at = np.unique(column_cells, return_inverse=True)
            values = mesh.get_array()[row_used][:, column_used]
            colors = mesh.cmap(mesh.norm(values))
            if mesh.get_alpha() is not None or (colors[..., 3] != 1).any(): colors = None   # Agg shows what lies below.
        if colors is None:
            mesh.draw(canvas.get_renderer())
            return
        colors = (colors * 255. + .5).astype(np.uint8).view(np.uint32)[..., 0]
        colors = np.take(np.take(colors, row_at, axis=0), column_at, axis=1)
        pixels = np.asarray(canvas.buffer_rgba())
        target = pixels.view(np.uint32)[..., 0]
        if self.works is None:
            before = pixels.copy()
            mesh.draw(canvas.get_renderer())
            drawn = target.copy()
            pixels[:] = before
            target[rows, columns] = colors
            self.works = np.array_equal(drawn, target)
            target[:] = drawn
            return
        target[rows, columns] = colors


class SlicePictures:
    """Saves cuts as PNG files with the bytes of :func:`workflow.save_slice_png`."""

    def __init__(self):
        self._key = self._figure = self._before = None
        self._works = False

    def close(self):
        if self._figure is not None: self._figure.clear()
        self._key = self._figure = None

    def png(self, result, p, clim, xlim, ylim):
        """The bytes of the picture. The first two with the same axes and colors are drawn in the usual way. The second is
        then drawn once more to compare. Where each picture has its own colors, nothing is prepared in vain."""
        from . import workflow as w
        if clim is None or xlim is None or ylim is None: return self._usual(result, p, clim, xlim, ylim)[0]
        key = (tuple(clim), tuple(xlim), tuple(ylim), result['signal_label'], result['data'].get('axis_label'), p['cmap'], w.log_colors(result, p),
               p['x_reverse'], p['y_reverse'], p['export_dpi'], bool(result['title']))
        if key == self._key and self._works: return self._next(result)
        if key == self._key: return self._usual(result, p, clim, xlim, ylim)[0]
        if key != self._before:
            self._before = key
            return self._usual(result, p, clim, xlim, ylim)[0]
        self.close()
        usual, figure, title = self._usual(result, p, clim, xlim, ylim, keep=True)
        self._key, self._figure, self._title = key, figure, title
        try:
            self._prepare(int(p['export_dpi']))
            self._works = self._next(result) == usual
        except Exception:   # Then every picture is drawn in the usual way.
            self._works = False
        return usual

    @staticmethod
    def _usual(result, p, clim, xlim, ylim, keep=False):
        from . import workflow as w
        stream = io.BytesIO()
        figure, title = w.draw_slice_png(result, stream, p, clim, xlim, ylim)
        if keep: return stream.getvalue(), figure, title
        figure.clear()
        return stream.getvalue(), None, None

    def _prepare(self, dpi):
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        figure = self._figure
        self._axes = figure.axes[0]
        self._mesh, self._cells = self._axes.collections[0], CellPainter()
        self._grid = None
        self._canvas = FigureCanvasAgg(figure)
        figure.set_dpi(dpi)
        self._over = [*self._axes.spines.values(), *([self._title.text] if self._title else [])]
        for artist in (self._mesh, *self._over): artist.set_animated(True)
        figure.set_facecolor(figure.get_facecolor())
        self._canvas.draw()
        self._background = self._canvas.copy_from_bbox(figure.bbox)

    def _next(self, result):
        from matplotlib.image import imsave
        cut = result['data']
        grid = np.asarray(cut['energy'], dtype=float), np.asarray(cut['axis_values'], dtype=float)
        if self._grid is not None and all(map(np.array_equal, grid, self._grid)): self._mesh.set_array(np.asarray(cut['spectra'], dtype=float))
        else:
            old, self._grid = self._mesh, grid
            old.remove()
            self._mesh = self._axes.pcolormesh(*np.meshgrid(*grid), np.asarray(cut['spectra'], dtype=float), shading='auto', cmap=old.cmap,
                                               norm=old.norm, animated=True)
        if self._title: self._title.write(result['title'])
        self._canvas.restore_region(self._background)
        self._cells.paint(self._canvas, self._mesh)
        renderer = self._canvas.get_renderer()
        for artist in self._over: artist.draw(renderer)
        stream = io.BytesIO()
        imsave(stream, self._canvas.buffer_rgba(), format='png', origin='upper', dpi=self._figure.dpi)
        return stream.getvalue()
