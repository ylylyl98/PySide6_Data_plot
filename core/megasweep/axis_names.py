"""Axis columns of a scan and how their coordinates are written, without the analysis libraries."""
import math
import re

from core.megasweep import display_axis_name

# A magnetic field is not the electric field of two gates.
_MAGNETIC = re.compile(r"(?i:magnet|(?:^|_)b_?field)|\((?:m?T)\)|_m?T(?=_|\s|$)")
_UNITS = {"V", "mV", "T", "mT", "K", "mK", "A", "mA", "uA", "µA", "nA", "pA", "deg", "W", "mW", "uW", "µW", "nW", "nm", "um", "µm", "Hz", "kHz"}
_ROLE_NAMES = {"tg": "TG", "bg": "BG", "doping": "Doping", "efield": "E-field", "vbias": "Vbias"}


def normalize_axis_name(name):
    """Normalize a column name for axis-role matching."""
    return ''.join(ch for ch in str(name).lower() if ch.isalnum())


def classify_axis_role(name):
    """
    Classify a column name as a likely sweep-axis role.

    Returns one of: 'tg', 'bg', 'doping', 'efield', 'vbias', or 'unknown'.
    """
    if _MAGNETIC.search(str(name)):
        return 'unknown'
    text = normalize_axis_name(name)
    role_tokens = [
        ('doping', ('dopingset', 'doping', 'carrierdensity', 'carrier', 'density')),
        ('efield', ('efieldset', 'efield', 'electricfield', 'fieldset', 'field')),
        ('vbias', ('vbiasset', 'vbias', 'biasset', 'bias')),
        # axis_a_set / axis_b_set describe sweep order, not physical gate roles.
        ('tg', ('vtg', 'topgate', 'topg', 'gatea', 'tg')),
        ('bg', ('vbg', 'backgate', 'bottomgate', 'bottomg', 'gateb', 'bg')),
    ]
    matches = []
    for role, tokens in role_tokens:
        for priority, token in enumerate(tokens):
            if token in text:
                matches.append((len(token), -priority, role))
                break
    if not matches:
        return 'unknown'
    matches.sort(reverse=True)
    return matches[0][2]


def guess_sweep_axis_columns(columns):
    """
    Return the most likely (x, y) sweep columns.

    Explicit acquisition markers take precedence: axis_a_set is X and
    axis_b_set is Y. Physical-role matching is only a fallback for older files
    that do not carry those markers.
    """
    candidates = list(columns)
    if not candidates:
        return "", ""

    def first_with_token(token, exclude=""):
        for column in candidates:
            if column != exclude and token in normalize_axis_name(column):
                return column
        return ""

    x_marked = first_with_token("axisaset")
    y_marked = first_with_token("axisbset", exclude=x_marked)
    if x_marked and y_marked:
        marked_roles = {
            classify_axis_role(x_marked),
            classify_axis_role(y_marked),
        }
        # Preserve the application's established raw-gate orientation.
        if marked_roles == {'bg', 'tg'}:
            bg_column = x_marked if classify_axis_role(x_marked) == 'bg' else y_marked
            tg_column = x_marked if classify_axis_role(x_marked) == 'tg' else y_marked
            return bg_column, tg_column
        # Likewise Doping is always X, whichever axis the acquisition swept
        # first (e.g. Vbias_axis_a_set with Doping_axis_b_set).
        if marked_roles in ({'doping', 'vbias'}, {'doping', 'efield'}):
            if classify_axis_role(x_marked) != 'doping':
                return y_marked, x_marked
        return x_marked, y_marked

    # A readback of the gates beside the set values of other axes does not make them the scan axes.
    asked = [column for column in candidates if not normalize_axis_name(column).endswith("meas")]

    def first_with_role(role, exclude=""):
        for column in pool:
            if column != exclude and classify_axis_role(column) == role:
                return column
        return ""

    for pool, x_role, y_role in (
        *((asked, *pair) for pair in (("doping", "efield"), ("doping", "vbias"), ("bg", "tg"),
                                      ("efield", "vbias"), ("bg", "vbias"), ("tg", "vbias"))),
        *((candidates, *pair) for pair in (("doping", "efield"), ("doping", "vbias"), ("bg", "tg"))),
    ):
        x_guess = first_with_role(x_role)
        y_guess = first_with_role(y_role, exclude=x_guess)
        if x_guess and y_guess:
            return x_guess, y_guess

    x_guess = candidates[0]
    y_guess = next((column for column in candidates if column != x_guess), "")
    return x_guess, y_guess


def axis_quantity(column):
    """The name and unit of a scan axis. A name that is not known stays as it is written, and no unit is guessed."""
    text = display_axis_name(str(column).strip())
    unit = ""
    if match := re.fullmatch(r"(.*?)\s*\(([^()]*)\)", text):
        text, unit = match[1], match[2].strip()
    else:
        head, _, tail = text.rpartition("_")
        if head and tail in _UNITS:
            text, unit = head, tail
    if name := _ROLE_NAMES.get(classify_axis_role(column)):
        return name, unit or "V"
    return text, unit


def report_axis(name):
    """An axis as every file for other programs names it: the report, the tables and the settings of cuts."""
    return {"Doping": "doping", "E-field": "efield"}.get(name, name)


def file_token(name):
    """A quantity as it is written in folder and file names."""
    known = report_axis(name)
    return known if known != name else re.sub(r"[^\w.-]+", "-", name).strip("-.")[:24] or "axis"


def axis_decimals(values):
    """Decimals that show set values as they are, or else tell neighbouring ones apart."""
    ordered = sorted({float(v) for v in values if math.isfinite(v)})
    if not ordered:
        return 3
    span = ordered[-1] - ordered[0]
    noise = min(1e-7, (span or abs(ordered[0])) * 1e-6)
    for decimals in range(4):
        if all(abs(v - round(v, decimals)) <= noise for v in ordered):
            return decimals
    # The two gates of a doping or E-field axis never line up exactly.
    # Such small shifts are no steps of the scan.
    steps = [b - a for a, b in zip(ordered, ordered[1:]) if b - a > span * 1e-3]
    step = min(steps, default=span * 1e-3) or abs(ordered[0]) or 1.
    return min(12, max(0, math.floor(-math.log10(step)) + 2))


def axis_text(value, decimals):
    """A coordinate without the digits that floating-point arithmetic adds."""
    value = float(value)
    if value and (abs(value) < 1e-3 and decimals > 4 or abs(value) >= 1e6):
        return f'{value:.4g}'
    text = f'{value:.{decimals}f}'
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return '0' if text in ('-0', '') else text
