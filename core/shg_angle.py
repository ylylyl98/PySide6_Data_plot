"""Whether an SHG angle sweep covers a full turn, and what its motor angle means.

The angular fit expects the polarization angle. A half-wave plate before the
sample turns the polarization by twice its own angle: eight lobes in one turn of
the motor and a multiplier of 2. Behind the sample it gives four lobes, as if
the polarization itself was turned: a multiplier of 1. The multiplier is the
``angle_scale`` of the settings. The twist angle needs no other factor.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

import numpy as np

GOOD_R2, MARGIN_R2 = .7, .4   # of the better multiplier, and how much worse the other one must be
FULL_GAP_DEG = 5.   # a sweep with fine steps is still a full turn if a few of them are missing
_PLATE = re.compile(r"(?<![a-z0-9])hwp[ _-]*(in|out)(?![a-z])", re.I)


def plate_in_name(name) -> int | None:
    """The multiplier that the place of the half-wave plate in a filename suggests."""
    places = {x.casefold() for x in _PLATE.findall(str(name))}
    return {"in": 2, "out": 1}[places.pop()] if len(places) == 1 else None


@dataclass(frozen=True)
class Turn:
    full: bool    # no gap of more than a few degrees
    step: float   # typical distance between neighbouring angles
    gap: float    # the largest one, also from the last angle to the first
    span: float
    missing: int = 0   # angles left out between equal steps

    @property
    def covered(self):
        """Degrees of one turn without its largest gap."""
        return min(self.span, 360. - self.gap + self.step, 360.) if self.gap > self.step else min(self.span, 360.)


def turn(angles) -> Turn:
    """How much of a full turn was measured. 0–359° in steps of 1° is a full turn, also if a few angles are missing."""
    values = np.asarray(angles, float)
    values = values[np.isfinite(values)]
    if values.size < 3:
        return Turn(False, 0., 360., float(np.ptp(values)) if values.size else 0.)
    span, folded = float(np.ptp(values)), np.sort(values % 360.)
    steps = np.diff(folded)
    typical = float(np.median(steps[steps > .1 * steps.max()])) if steps.max() > 0 else 0.
    # A repeated angle, such as 0° and 360°, is no step.
    gaps = np.append(steps, folded[0] + 360. - folded[-1])
    gap = float(gaps.max())
    missing = int(sum(max(0, round(x / typical) - 1) for x in gaps[gaps > 1.5 * typical])) if typical else 0
    return Turn(bool(typical and gap <= max(1.5 * typical, FULL_GAP_DEG)), typical, gap, span, missing)


@dataclass(frozen=True)
class Multiplier:
    value: int | None         # None: neither can be trusted, so no angle may be given
    r_squared: tuple          # (for 1, for 2), None where no fit was possible
    named: int | None = None  # from the filename
    message: str = ""


def decide(one, two, named=None) -> Multiplier:
    """The multiplier from R² of the fit with 1 and with 2, None where no fit was possible."""
    found = one, two
    values = [-np.inf if x is None or not np.isfinite(x) else x for x in found]
    best = int(np.argmax(values))
    text = " and ".join(f"R² {'–' if x is None else format(x, '.2f')} for ×{i}" for i, x in enumerate(found, 1))
    if values[best] < GOOD_R2:
        return Multiplier(None, found, named, f"The angular fit is too poor to tell four from eight lobes ({text}).")
    if values[best] - values[1 - best] < MARGIN_R2:
        return Multiplier(None, found, named, f"The angular fit does not tell four from eight lobes ({text}).")
    if named not in (None, best + 1):
        return Multiplier(None, found, named,
                          f"The filename says the half-wave plate is {'before' if named == 2 else 'behind'} the sample (×{named}), "
                          f"but the data show {4 * (best + 1)} lobes ({text}).")
    return Multiplier(best + 1, found, named, f"{4 * (best + 1)} lobes in one turn, ×{best + 1} ({text}).")


def choose_multiplier(result, name="") -> Multiplier:
    """Compare both multipliers over all angles of one processed sweep. The filename only confirms.

    Without weights: uncertainties grow with the signal, so that a weighted fit of the wrong
    number of lobes follows the minima and its R² says little.
    """
    from core.shg_fit import fit_shg_angular_result
    from core.shg_settings import ShgFitSettings
    angles, found = np.asarray(result.data.measured_angle_deg, float), []
    for factor in (1, 2):
        try:
            fit = fit_shg_angular_result(replace(result, measured_angle_deg=factor * angles),
                                         ShgFitSettings(use_uncertainty_weights=False))
            found.append(float(fit.r_squared) if np.isfinite(fit.r_squared) else None)
        except ValueError:
            found.append(None)
    return decide(*found, plate_in_name(name))
