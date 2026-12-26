"""Cartesian and polar angular plots shared by the SHG workspace and PNG export."""
from __future__ import annotations

from math import isfinite
from textwrap import fill

import numpy as np

from core.shg_angle import GOOD_R2


def _angle(value, uncertainty=None, *, signed=False):
    if not isfinite(value):
        return "unavailable"
    value = round(float(value), 4) + 0.  # No "-0" and no digits below what a fit can tell.
    text = f"{value:+.5g}°" if signed else f"{value:.5g}°"
    if uncertainty is not None and isfinite(uncertainty):
        text += f" ± {uncertainty:.2g}°"
    return text


def twist_angle_label(twist):
    if twist is None:
        return "Twist angle unavailable"
    first, other = twist.possible_twist_angles_deg
    return f"Twist angle = {_angle(first, signed=True)} or " + _angle(other, twist.twist_uncertainty_deg, signed=True)


def fit_name(scale=1.):
    return f"Fit with {4 * abs(float(scale)):g} lobes per motor turn"


def angle_axis_label(settings):
    """What the horizontal axis shows. The multiplier turns motor angles into polarization angles."""
    scale, offset = float(settings.angle_scale), float(settings.angle_offset_deg)
    shift = f" {'+' if offset > 0 else '−'} {abs(offset):g}°" if offset else ""
    if scale == 1. and not shift:
        return "Motor angle (°)"
    if scale == 2.:
        return f"Polarization angle = 2 × motor angle{shift} (°)"
    return f"Angle = {scale:g} × motor angle{shift} (°)"


def _quality(fit):
    return f"R² = {fit.r_squared:.3f}" + (", not reliable" if fit.r_squared < GOOD_R2 else "")


def angular_title(fits, twist, *, enabled, message="", scale=1., note=""):
    title = _angular_title(fits, twist, enabled, message, fit_name(scale))
    return title + "\n" + note if note else title


def _angular_title(fits, twist, enabled, message, name):
    if len(fits) == 1 and fits[0] is not None:
        fit = fits[0]
        return f"{name} · xc = " + _angle(fit.x_center_deg, fit.x_center_uncertainty_deg) + " · " + _quality(fit)
    if len(fits) == 2:
        heading = twist_angle_label(twist)
        if not any(fit is not None for fit in fits):
            return heading + (" · fit disabled" if not enabled else "")
        centers = "     ".join("xc " + role + " = " + (f"{_angle(fit.x_center_deg)}, {_quality(fit)}" if fit else "unavailable")
                               for role, fit in zip(("A", "B"), fits))
        return f"{heading}\n{name} · {centers}"
    if not enabled:
        return "Measured SHG · fit disabled"
    if len(fits) == 1 and message:
        return fill(message.removeprefix("SHG angular fit ").replace("; found", ", found").rstrip("."), width=42,
                    initial_indent="Angular fit ", subsequent_indent="")
    return "Measured SHG · angular fit unavailable"


def _intensity_scale(area, finite, fit, normalized):
    if not normalized or not np.any(finite):
        return 0., 1.
    offset = fit.i0 if fit is not None else float(np.min(area[finite]))
    scale = fit.amplitude if fit is not None else float(np.ptp(area[finite]))
    return offset, scale if abs(scale) > np.finfo(float).eps else 1.


def _series(results, fits):
    labels = ("SHG",) if len(results) == 1 else ("Reference A", "Sample B")
    return zip(results, fits, ("#2878b5", "#c43c39"), labels)


def plot_shg_curve(axis, residual_axis, result, fit, color, label, normalized=False):
    from core.shg_fit import evaluate_shg_angular_model
    angle, area = result.measured_angle_deg, result.integrated_area
    finite = np.isfinite(angle) & np.isfinite(area)
    offset, scale = _intensity_scale(area, finite, fit, normalized)
    included = finite & result.included
    order = np.argsort(angle[included], kind="stable")
    y = (area - offset) / scale
    uncertainty = np.where(np.isfinite(result.area_uncertainty), result.area_uncertainty, 0.) / abs(scale)
    axis.errorbar(angle[included][order], y[included][order], yerr=uncertainty[included][order],
        color=color, marker="o", ms=3, lw=1., capsize=2, label=label)
    excluded = finite & ~result.included
    if np.any(excluded):
        axis.scatter(angle[excluded], y[excluded], color=color, marker="x", s=27, label=label + " excluded")
    dense, prediction, offsets = np.array([]), np.array([]), np.empty((0, 2))
    if fit is not None:
        dense = np.linspace(float(np.min(angle[finite])), float(np.max(angle[finite])), 721)
        prediction = (evaluate_shg_angular_model(dense, fit.i0, fit.amplitude, fit.x_center_deg) - offset) / scale
        offsets = np.column_stack((angle[fit.fit_mask], fit.residual[fit.fit_mask] / scale))
    fit_line, = axis.plot(dense, prediction, color=color, lw=1.5, alpha=.8,
                         label=label + " fit" if fit is not None else "_nolegend_", visible=fit is not None)
    residual = residual_axis.scatter(offsets[:, 0], offsets[:, 1], color=color, s=12)
    return dict(axis=axis, residual_axis=residual_axis, fit_line=fit_line,
                residual=residual, fit=fit, label=label)


def plot_shg_polar(axis, results, fits, title, *, normalized=False):
    """Plot only acquired azimuths and the fit over them. Keep negative intensities on their measured azimuth."""
    from core.shg_fit import evaluate_shg_angular_model
    for result, fit, color, label in _series(results, fits):
        angles, area = result.measured_angle_deg, result.integrated_area
        finite = np.isfinite(angles) & np.isfinite(area)
        offset, scale = _intensity_scale(area, finite, fit, normalized)
        radius = (area - offset) / scale
        theta = np.deg2rad(np.mod(angles, 360.))
        included = finite & result.included
        axis.scatter(theta[included], radius[included], s=14, color=color, label=label, zorder=3)
        excluded = finite & ~result.included
        if np.any(excluded):
            axis.scatter(theta[excluded], radius[excluded], s=21, marker="x", color=color,
                         label=label + " excluded", alpha=.65)
        if fit is not None:
            low, high = float(np.min(angles[finite])), float(np.max(angles[finite]))
            dense = np.linspace(low, min(high, low + 360.), 721)
            model = (evaluate_shg_angular_model(dense, fit.i0, fit.amplitude, fit.x_center_deg) - offset) / scale
            axis.plot(np.deg2rad(dense), model, color=color, lw=1.3, alpha=.8, label=label + " fit")
    low, high = axis.get_ylim()
    has_negative = axis.dataLim.ymin < 0
    axis.set_ylim(low if has_negative else 0., max(0., high))
    if has_negative:
        axis.plot(np.linspace(0., 2 * np.pi, 361), np.zeros(361), linestyle="--",
                  linewidth=.8, color="#798595", label="Zero intensity")
    heading = "Measured SHG · polar"
    if len(results) == 2:
        heading = title + "\n" + heading
    elif any(fit is not None for fit in fits):
        heading += "\n" + title
    axis.set_title(heading, fontsize=12, fontweight="bold", pad=12)
    axis.set_xlabel(("Normalized area" if normalized else "Integrated area (counts·nm)") + " against "
                    + angle_axis_label(results[0].settings).replace(" (°)", "").replace("Motor", "motor").replace("Polarization", "polarization"))
    axis.legend(loc="upper center", bbox_to_anchor=(.5, -.13), ncol=2, fontsize=8)


def format_angular_axes(angle, residual, title, *, normalized=False, guide_color="#687586", angle_label="Motor angle (°)"):
    angle.set_title(title, fontsize=12, fontweight="bold", pad=6)
    angle.set_ylabel("Normalized area" if normalized else "Integrated area\n(counts·nm)")
    angle.tick_params(labelbottom=False)
    angle.legend(fontsize=8, loc="best")
    residual.axhline(0, color=guide_color, lw=.7)
    residual.set_xlabel(angle_label)
    residual.set_ylabel("Normalized\nresidual" if normalized else "Residual")


def save_angular_png(stream, results, fits, *, polar, normalized, title):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from core.typography import matplotlib_font_context, save_figure

    with matplotlib_font_context():
        figure = Figure(figsize=(6.5, 6.2) if polar else (8, 5.5), layout="constrained")
        FigureCanvasAgg(figure)
        if polar:
            axis = figure.add_subplot(projection="polar")
            plot_shg_polar(axis, results, fits, title, normalized=normalized)
        else:
            angle, residual = figure.subplots(2, 1, sharex=True, height_ratios=(3, 1))
            for result, fit, color, label in _series(results, fits):
                plot_shg_curve(angle, residual, result, fit, color, label, normalized=normalized)
            format_angular_axes(angle, residual, title, normalized=normalized, angle_label=angle_axis_label(results[0].settings))
            for axis in (angle, residual):
                axis.grid(alpha=.2)
        save_figure(figure, stream, format="png", dpi=200, facecolor="white",
                    metadata={"Title": figure.axes[0].get_title()})
