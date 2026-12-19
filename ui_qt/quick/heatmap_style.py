"""Update existing native heatmap colors without resetting their axes."""
from __future__ import annotations


def channel_auto_sides(action, split):
    if action == "auto-color":
        return ("left", "right") if split else (None,)
    return (action.removeprefix("auto-"),)


def channel_auto_limits(cubes, values, fixed, side, *, vp, log, axes=None):
    """Calculate a shared Compare/Power scale from each channel's visible cells."""
    import numpy as np
    from core.plotting import resolve_split_boundary

    keys = ("vpMin", "vpMax") if vp else ((side + "Min", side + "Max") if side else ("vmin", "vmax"))
    old_low, old_high = (values[key] for key in keys)
    if all(fixed[key] for key in keys):
        raise ValueError("Both color limits are fixed. Release a Fix to apply Auto.")
    parts = []
    for name, cube in cubes.items():
        x, y = np.asarray(cube.energy), np.asarray(cube.gate)
        axis = axes.get(name) if axes else None
        xmin, xmax = sorted(axis.get_xlim()) if axis is not None else (values["xmin"], values["xmax"])
        ymin, ymax = sorted(axis.get_ylim()) if axis is not None else (values["ymin"], values["ymax"])
        xm, ym = (x >= xmin) & (x <= xmax), (y >= ymin) & (y <= ymax)
        if values.get("powerLog"):
            ym &= y > 0
        if side and not vp:
            cut, _ = resolve_split_boundary(x, values["splitX"])
            if side == "left":
                xm[cut:] = False
            else:
                xm[:cut] = False
        region = np.asarray(cube.Z)[np.ix_(ym, xm)]
        parts.append(region[np.isfinite(region)])
    finite = np.concatenate(parts) if parts else np.array([])
    if log:
        finite = finite[finite > 0]
    if finite.size:
        low, high = (float(finite.min()), float(finite.max())) if vp else map(float, np.percentile(finite, [.01, 99.99]))
        if high <= low:
            pad = abs(low) * .01 if log else max(abs(low) * .01, .005 if vp else 1e-12)
            low, high = low - pad, high + pad
        if vp:
            low, high = max(-1., low), min(1., high)
            if high <= low:
                low, high = -1., 1.
    elif log and old_low <= 0 and not fixed[keys[0]]:
        # A new log view still needs a valid norm for a completely blank band.
        high = old_high if old_high > 0 else 1.
        low = min(1e-12, high * .5)
    else:
        kind = "positive" if log else "finite"
        raise ValueError(f"Auto color range found no {kind} data within the current axis limits.")
    if fixed[keys[0]]:
        low = old_low
    if fixed[keys[1]]:
        high = old_high
        if log and old_low <= 0 < high and low >= high and not fixed[keys[0]]:
            low = high / 1.01
    if not (np.isfinite(low) and np.isfinite(high) and low < high and (not log or low > 0)):
        raise ValueError("Auto color range conflicts with a fixed bound.")
    return dict(zip(keys, (low, high)))


def update_heatmap_colors(render, cube, params):
    """Apply colors to unchanged mesh geometry, using original scientific data.

    Clipped meshes must use the source array again when vmax increases. Reusing
    the previous clipped values would permanently hide the original intensity.
    """
    import numpy as np
    from core.plotting import _norm_from_params, split_color_layers

    if params.split_scale is None:
        values = np.asarray(cube.Z, float)
        if params.clip_outliers:
            values = np.minimum(values, params.vmax)
        layers = [(values, _norm_from_params(values, params))]
    else:
        layers, _ = split_color_layers(cube, params)
    if len(layers) != len(render.images):
        raise ValueError("Color update requires unchanged heatmap regions.")
    for image, (values, norm) in zip(render.images, layers):
        # Matplotlib copies and masks the entire array in set_array. Compare
        # actual values, not source identity: scientific arrays can be edited
        # in place, and clipped values must be restored when vmax increases.
        current = image.get_array()
        if (current is None or np.ma.is_masked(current)
                or not np.array_equal(np.ma.getdata(current), values)):
            image.set_array(values)
        if type(norm) is type(image.norm):
            image.set_clim(norm.vmin, norm.vmax)
        else:
            # Keep the compact inspection bar's endpoint formatter/locator
            # when a VP range starts or stops straddling zero.
            bar = image.colorbar
            locator, formatter = (bar.locator, bar.formatter) if bar else (None, None)
            image.set_norm(norm)
            if bar:
                bar.locator, bar.formatter = locator, formatter
                bar.update_ticks()
        # set_cmap emits a change even for an equivalent registry colormap;
        # on a colorbar this rebuilds its artists for every unchanged region.
        from matplotlib import colormaps
        cmap = colormaps.get_cmap(params.cmap)
        if image.get_cmap() != cmap:
            image.set_cmap(cmap)
