"""First screen frame for live D2E, independent of the interactive figure."""
from __future__ import annotations

import numpy as np
from matplotlib import colormaps
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

from core.plotting import _axis_edges_from_centers, _norm_from_params, split_color_layers


def _cells(axis, limits, count):
    edges = _axis_edges_from_centers(axis)
    descending = edges[-1] < edges[0]
    if descending:
        edges = edges[::-1]
    lo, hi = limits
    if (not np.all(np.diff(axis[::-1] if descending else axis) > 0)
            or not np.all(np.diff(edges) > 0) or lo == hi
            or not edges[0] <= min(limits) <= max(limits) <= edges[-1]):
        raise ValueError("Use the interactive renderer for this viewport")
    points = lo + (hi - lo) * ((np.arange(count) + .5) / count)
    indices = np.searchsorted(edges, points) - 1
    return len(axis) - 1 - indices if descending else indices


def _pixels(cube, params, width, height):
    """Look up actual cells using the same snapped splits and norms as plot_drr."""
    cols = _cells(cube.energy, params.xlim, width)
    rows = _cells(cube.gate, params.ylim[::-1], height)
    if params.split_scale is None:
        values = np.minimum(cube.Z, params.vmax) if params.clip_outliers else cube.Z
        layers = [(values, _norm_from_params(values, params))]
        boundaries = ()
    else:
        layers, boundaries = split_color_layers(cube, params)
    cmap = colormaps.get_cmap(params.cmap)
    rgba = np.empty((height, width, 4), np.uint8)
    start = 0
    for data, norm in layers:
        stop = start + data.shape[1]
        use = (cols >= start) & (cols < stop)
        samples = data[np.ix_(rows, cols[use] - start)]
        rgba[:, use] = cmap(norm(np.ma.masked_invalid(samples)), bytes=True)
        start = stop
    return rgba, boundaries, [norm for _, norm in layers]


def _label(value):
    return f"{value:.3g}".replace("e+0", "e").replace("e-0", "e-")


def preview_frame(cube, params, size, colors, view, reference):
    """Draw the chosen viewport and spectrum. Never used by export or picking."""
    width, height = size
    if (width < 500 or height < 260 or params.y_axis_log or params.right_axis is not None
            or params.xlim[0] >= params.xlim[1]):
        return None
    left, top, bottom = 82, 46, height - 48
    span = width - left - 30
    depth = bottom - top
    if view["spectrumVisible"]:
        depth = round(depth * view["heatmapFraction"] / 1.11)
    pixels, boundaries, norms = _pixels(cube, params, span, depth)
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(colors["canvas"]))
    painter = QPainter(image)
    try:
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        center = Qt.AlignmentFlag.AlignCenter
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        x0, x1 = params.xlim
        y0, y1 = params.ylim
        painter.drawImage(left, top, QImage(pixels.data, span, depth, span * 4, QImage.Format.Format_RGBA8888))
        painter.setPen(QColor(colors["text"]))
        painter.drawText(QRectF(0, 2, width, 18), center, f"D2E   ·   {reference}   ·   Preview")
        ramp = colormaps.get_cmap(params.cmap)(np.linspace(0., 1., 128), bytes=True)
        bar = QImage(ramp.data, 128, 1, 512, QImage.Format.Format_RGBA8888)
        for i, norm in enumerate(norms):
            mid = left + (i + .5) * span / len(norms)
            half = max(8, min(56, span / (2 * len(norms)) - 54))
            painter.drawImage(QRectF(mid - half, 26, 2 * half, 8), bar)
            painter.drawText(QRectF(mid - half - 54, 20, 51, 18), right, _label(norm.vmin))
            painter.drawText(QRectF(mid + half + 3, 20, 51, 18),
                             Qt.AlignmentFlag.AlignVCenter, _label(norm.vmax))
        painter.setPen(QPen(QColor("#66758a"), 1, Qt.PenStyle.DashLine))
        for edge in boundaries if params.split_scale and params.split_scale.show_boundary else ():
            x = round(left + span * (edge - x0) / (x1 - x0))
            painter.drawLine(x, top, x, top + depth)
        row = int(np.argmin(np.abs(cube.gate - view["gate"])))
        gate = cube.gate[row]
        if min(y0, y1) <= gate <= max(y0, y1):
            y = round(top + depth * (y1 - gate) / (y1 - y0))
            painter.drawLine(left, y, left + span, y)
        painter.setPen(QColor(colors["muted"]))
        for f in np.linspace(0, 1, 5):
            painter.drawText(QRectF(16, top + depth * f - 9, left - 22, 18), right, f"{y1 + f * (y0-y1):.4g}")
        for f in np.linspace(0, 1, 7):
            painter.drawText(QRectF(left + span * f - 30, bottom + 3, 60, 18), center, f"{x0 + f * (x1-x0):.5g}")
        painter.drawText(QRectF(left, bottom + 23, span, 19), center, params.xlabel)
        painter.save()
        painter.rotate(-90)
        painter.drawText(QRectF(-top - depth, 0, depth, 18), center, params.ylabel)
        painter.restore()
        if view["spectrumVisible"]:
            gap = round((bottom - top) * .11 / 1.11)
            _spectrum(painter, cube, row, params.xlim, left, span, top + depth + gap, bottom, colors)
    finally:
        painter.end()
    return image


def _spectrum(painter, cube, row, xlim, left, width, top, bottom, colors):
    x0, x1 = xlim
    mask = (cube.energy >= x0) & (cube.energy <= x1)
    x, y = cube.energy[mask], cube.Z[row, mask]
    if not y.size or not np.isfinite(y).all() or bottom - top < 44:
        return
    low, high = float(y.min()), float(y.max())
    pad = max((high - low) * .08, max(abs(low), abs(high)) * .005, 1e-12)
    low, high = low - pad, high + pad
    for value, position in ((low, bottom), (high, top)):
        painter.drawText(QRectF(0, position - 9, left - 6, 18),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{value:.4g}")
    painter.drawText(left + 5, top + 12, f"Spectrum @ {cube.gate[row]:g}")
    painter.setPen(QColor(colors["border"]))
    painter.drawRect(left, top, width, bottom - top)
    painter.setPen(QColor("#1976c8"))
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    xs = left + width * (x - x0) / (x1 - x0)
    ys = bottom - (bottom - top) * (y - low) / (high - low)
    painter.drawPolyline(QPolygonF([QPointF(a, b) for a, b in zip(xs, ys)]))
