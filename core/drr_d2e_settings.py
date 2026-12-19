"""D2E parameters shared by the Quick shell and scientific worker."""
from __future__ import annotations

from dataclasses import dataclass


DEFAULT_SIGMA_MEV = 1.14
GAUSSIAN_RADIUS_SIGMAS = 6


@dataclass(frozen=True)
class D2eSettings:
    method: str
    window: int | None
    polyorder: int | None
    span_mev: float
    reason: str
    sigma_mev: float | None = None
    sigma_points: float | None = None

    @property
    def summary(self):
        if self.method == "gaussian":
            return f"Gaussian · σ {self.sigma_mev:g} meV (≈ {self.sigma_points:.2f} pts). {self.reason}"
        name = "Weighted SG" if self.method == "weighted" else "Standard SG"
        return f"{name} · {self.window} points · order {self.polyorder}. {self.reason}"

    @property
    def grid(self):
        if self.method == "gaussian":
            return "Measured energy (Gaussian second derivative)"
        return "Measured energy (Hann-squared weights)" if self.method == "weighted" else "More correct (regrid)"
