"""Render the Peak Shift result plot from a frozen analysis or its legacy CSV."""
from __future__ import annotations

import csv
from io import BytesIO, StringIO
import math

_SPLITTING = "delta_E_Kp_minus_K_eV"
_LABELS = {_SPLITTING: "K′ − K (meV)", "delta_E_eV": "Shift from E(0) (meV)",
           "E_peak_eV": "Peak energy (eV)"}


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _result_key(metadata):
    identity = metadata.get("analysis_identity") or {}
    settings = metadata.get("processing") or {}
    mode = identity.get("result_type") or settings.get("resultMode")
    if mode == "Valley splitting":
        return _SPLITTING
    display = identity.get("display") or settings.get("peakDisplay")
    return "E_peak_eV" if display == "Absolute E" else "delta_E_eV"


def _legacy(data, metadata, key):
    # Older exports only contain the tracks and, sometimes, a repeated split
    # column. Do not infer a valley pair or join different peaks into one line.
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = reader.fieldnames or []
    if len(set(header)) != len(header) or not {"B_T", "E_peak_eV"}.issubset(header):
        raise ValueError("Missing Peak Shift CSV columns.")
    rows = [row for row in reader if _number(row["B_T"]) is not None]
    if not rows or any(None in row or None in row.values() for row in rows):
        raise ValueError("No complete Peak Shift measurements.")
    selection = (metadata.get("selection") or {}).get("feature")
    fallback = False
    for column in dict.fromkeys((key, "E_peak_eV")):
        if column not in header:
            continue
        groups = {}
        seen = set()
        for row in rows:
            x = _number(row["B_T"])
            y = _number(row.get(column))
            label = (row.get("branch") or "Sweep")[:40]
            if column != _SPLITTING:
                if selection and len(selection) == 4 and (
                        row.get("peak_id") != str(selection[1]) or row.get("feature_kind") != selection[3]
                        or (row.get("channel") or "pos") != selection[0]):
                    continue
                if row.get("status") not in ("", None, "tracked"):
                    y = None
                if row.get("peak_id"):
                    label += " · " + " ".join(s for s in (row.get("channel"), row.get("feature_kind"),
                                                          row["peak_id"]) if s)[:36]
            curve = groups.setdefault(label, {"x": [], "y": [], "branch": label, "method": ""})
            if column == _SPLITTING:
                if y is None or (label, x, y) in seen:
                    continue
                seen.add((label, x, y))
            if y is not None and column != "E_peak_eV":
                y *= 1000
            curve["x"].append(x)
            curve["y"].append(y)
        if any(any(y is not None for y in row["y"]) for row in groups.values()):
            fallback = column != key
            return column, list(groups.values()), fallback
    return key, [], False


def peak_png(data, metadata):
    """Return the report-ready PNG and the quantity actually available for plotting."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from core.typography import matplotlib_font_context

    key = _result_key(metadata)
    curves = metadata.get("result_curves")
    fallback = False
    if curves is None:
        key, curves, fallback = _legacy(data, metadata, key)
    with matplotlib_font_context():
        fig = Figure(figsize=(7.6, 5.3), dpi=180, layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        colors = ("#1769aa", "#d1495b", "#0078d4", "#7a5099", "#8a7434", "#4e587b")
        methods = {"Raw spectrum": colors[0], "Second derivative": colors[1], "Local mixed fit": colors[2]}
        ax.grid(True, color="#d9e2e7", linewidth=.65)
        ax.set_axisbelow(True)
        ax.spines[["top", "right"]].set_visible(False)
        if key != "E_peak_eV":
            ax.axhline(0, color="#738392", lw=.9, zorder=1)
        count = 0
        for row in curves:
            x, y = row["x"], row["y"]
            if len(x) != len(y) or not any(_number(v) is not None for v in y):
                continue
            label = " · ".join(str(row.get(k, ""))[:80] for k in ("method", "branch") if row.get(k))
            line = "--" if "decreasing" in str(row.get("branch", "")).casefold() else "-"
            ax.plot([_number(v) for v in x], [_number(v) for v in y],
                    color=methods.get(row.get("method"), colors[count % len(colors)]),
                    marker=("o", "s", "^", "D")[count % 4], linestyle=line,
                    ms=4, lw=1.4, label=label.replace("$", r"\$"))
            count += 1
        if 0 < count <= 12:
            ax.legend(fontsize=9, framealpha=.9, ncol=1 if count <= 4 else 2)
        if not count:
            ax.text(.5, .65, "No valid points for the selected result", ha="center", transform=ax.transAxes)
        if fallback:
            ax.set_title("Peak energy · requested shift or splitting unavailable", fontsize=12)
        elif key == _SPLITTING:
            ax.set_title("Valley splitting · positive-B energy convention", fontsize=12)
        elif feature := (metadata.get("analysis_identity") or {}).get("feature"):
            locations = feature.get("locations") or []
            center = _number(locations[0].get("energy_ev")) if locations else None
            if center is not None:
                ax.set_title(f"Selected reflection feature · {center:.6f} eV", fontsize=12)
        ax.set_xlabel("Magnetic field (T)", fontsize=12)
        ax.set_ylabel(_LABELS[key], fontsize=12)
        ax.tick_params(labelsize=10)
        with BytesIO() as out:
            fig.savefig(out, format="png")
            return out.getvalue(), _LABELS[key]
