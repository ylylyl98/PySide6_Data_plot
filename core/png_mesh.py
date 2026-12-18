"""Pixel-aligned rectangular heatmaps for the standalone Agg PNG canvas."""
from contextlib import contextmanager

import numpy as np


def _indices(edges, low, high):
    """Map a clipped integer pixel interval to its original flat-shaded cells."""
    reverse = edges[0] > edges[-1]
    if reverse:
        edges = edges[::-1]
    if np.any(np.diff(edges) < 0):
        return None
    start, stop = max(low, int(edges[0])), min(high, int(edges[-1]))
    if start >= stop:
        return None
    # Coincident snapped edges have zero width and contribute no pixels.
    cells = np.searchsorted(edges, np.arange(start, stop), side='right') - 1
    return start, len(edges) - 2 - cells if reverse else cells


def _draw_rectangles(renderer, gc, transform, width, height, coordinates,
                     offsets, offset_transform, colors, antialiased, edges):
    """Return False to delegate any unsupported geometry or styling to Agg."""
    if (width * height < 16384 or antialiased or edges.size or not gc.get_snap()
            or gc.get_clip_path()[0] is not None or gc.get_hatch() is not None
            or colors.shape != (width * height, 4) or offsets.shape != (1, 2)
            or offset_transform.transform(offsets).any() or not transform.is_separable):
        return False
    clip = gc.get_clip_rectangle()
    if (clip is None or not np.isfinite(clip.extents).all()
            or np.any(np.abs(clip.extents % 1 - .5) < 1e-7)):
        # At half-pixel clips Agg can round an image and a path differently.
        return False
    # Only a rectilinear grid permits independent X/Y lookups. Keep custom
    # alpha blending and arbitrary polygon/path rendering on the original path.
    if (not np.all(coordinates[..., 0] == coordinates[0, :, 0])
            or not np.all(coordinates[..., 1] == coordinates[:, :1, 1])
            or not np.all((colors[:, 3] == 1) | (colors[:, 3] == 0))
            or not colors.min() >= 0 or not colors.max() <= 1):
        return False
    x = transform.transform(coordinates[0])[:, 0]
    y = transform.transform(coordinates[:, 0])[:, 1]
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        return False
    # Agg snaps vertices in top-down raster coordinates. draw_image accepts
    # bottom-up rows, so reflect Y around the canvas before and after rounding.
    canvas_height = int(renderer.height)
    left, bottom, right, top = np.floor(clip.extents + .5).astype(int)
    if left < 0 or bottom < 0 or right > int(renderer.width) or top > canvas_height:
        return False
    xs = _indices(np.floor(x + .5), left, right)
    ys = _indices(canvas_height - np.floor(canvas_height - y + .5), bottom, top)
    if xs is None or ys is None:
        return False
    # Use the exact RGBA values provided by Matplotlib's normalizer/colormap.
    # No interpolation, resampling of data, or reduction of PNG resolution.
    rgba = colors * 255
    rgba += .5
    pixels = rgba.astype(np.uint8).reshape(height, width, 4)
    renderer.draw_image(gc, xs[0], ys[0], pixels[np.ix_(ys[1], xs[1])])
    return True


@contextmanager
def fast_png_meshes(renderer):
    """Limit the fast path to one export renderer for the duration of its draw."""
    original = renderer.draw_quad_mesh

    def draw(*args, **kwargs):
        if kwargs or len(args) != 10 or not _draw_rectangles(renderer, *args):
            return original(*args, **kwargs)

    renderer.draw_quad_mesh = draw
    try:
        yield
    finally:
        renderer.draw_quad_mesh = original
