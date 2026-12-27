"""What is subtracted from the PL counts of a two-dimensional scan. This is the only place that decides it.

New results subtract one dark spectrum from every spectrum of the scan. It is made of the scan itself: the median of its
darkest spectra in each channel holds the fixed pattern of the detector. What is smooth in it can also be emission that
all of them share, so only its lowest level is taken as background. Negative counts are kept.
Results of earlier versions keep their flat baseline, and a typed baseline is used as it was typed.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from math import ceil
from pathlib import Path

import numpy as np

from .megasweep_analysis import estimate_global_baseline

DARK, VERSION = "dark_spectrum", 1
SHARE, FEWEST = .05, 20        # of the spectra, and at least this many
MIN_CHANNELS = 32
_CLIP = 1., 99.                # percentiles of each spectrum, only to rank it
_SIGMA, _FLOOR = 12, 10.       # channels, percentile
_BLOCK = 1_000_000             # numbers that are ranked at once
SUBTRACTED = "PL counts, background subtracted"
NOT_SUBTRACTED = "PL counts, background not subtracted"
RAW = "PL Intensity (a.u.)"    # what the raw counts have always been called



def total(label):
    """The name of the sum over a range, for counts with this name."""
    return f"Total PL ({label.removeprefix('PL ')})"


@dataclass(frozen=True)
class DarkSpectrum:
    background: object = None   # counts per channel, NaN in a channel without any
    median: object = None
    smooth: object = None
    floor: float = float("nan")
    used: int = 0               # spectra
    complete: int = 0           # spectra without a missing channel
    wavelength: object = None
    energy: object = None
    problem: str = ""           # why there is none

    @property
    def low_confidence(self):
        return self.complete < FEWEST

    def about(self):
        """What every result states."""
        if self.problem:
            return dict(method="none", reason=self.problem)
        return dict(method=DARK, version=VERSION, spectra_used=self.used, spectra_available=self.complete, floor_counts=self.floor,
                    confidence="low" if self.low_confidence else "normal",
                    text=f"median of the darkest {self.used} spectra in each channel, without what is smooth in it above its floor")

    def note(self):
        if self.problem:
            return f"Background not subtracted: {self.problem}"
        return f"Background from only {self.used} spectra. Its confidence is low." if self.low_confidence else ""

    def table(self):
        lines = ["wavelength_nm,energy_ev,median_counts,smooth_counts,background_counts"]
        lines += [",".join(repr(float(v)) for v in row) for row in zip(self.wavelength, self.energy, self.median, self.smooth, self.background)]
        return ("\n".join(lines) + "\n").encode()

    def file(self):
        """(name, SHA-256) of its table. The name follows from the contents, so all results of a scan share one file."""
        digest = sha256(self.table()).hexdigest()
        return f"pl_background_{digest[:8]}.csv", digest


def _estimate(dataset):
    from scipy.ndimage import gaussian_filter1d
    counts, energy = np.asarray(dataset["Intensity"], float), np.asarray(dataset["energy"], float)
    if mixed := dataset.get("mixed_conditions"):
        return DarkSpectrum(problem=f"The table mixes {mixed}.")
    channels = np.flatnonzero(np.isfinite(energy) & np.isfinite(counts).any(axis=0))
    if channels.size < MIN_CHANNELS:
        return DarkSpectrum(problem=f"Only {channels.size} channels have counts, {MIN_CHANNELS} are needed.")
    every = channels.size == counts.shape[1]
    levels, rows = [], []
    step = max(1, _BLOCK // channels.size)
    for start in range(0, len(counts), step):
        block = counts[start:start + step] if every else counts[start:start + step, channels]
        complete = np.flatnonzero(np.isfinite(block).all(axis=1))
        if complete.size:
            block = block if complete.size == len(block) else block[complete]
            low, high = np.percentile(block, _CLIP, axis=1)
            levels.append(np.clip(block, low[:, None], high[:, None]).mean(axis=1))
            rows.append(complete + start)
    if not rows:
        return DarkSpectrum(problem="No spectrum is complete.")
    levels, rows = np.concatenate(levels), np.concatenate(rows)
    used = min(rows.size, max(FEWEST, ceil(SHARE * rows.size)))
    darkest = np.sort(rows[np.argsort(levels, kind="stable")[:used]])
    median = np.median(counts[np.ix_(darkest, channels)], axis=0)
    smooth = gaussian_filter1d(median, _SIGMA, mode="reflect", truncate=4.)
    floor = float(np.percentile(smooth, _FLOOR))

    def whole(values):
        filled = np.full(counts.shape[1], np.nan)
        filled[channels] = values
        return filled
    return DarkSpectrum(whole(median - smooth + floor), whole(median), whole(smooth), floor, used, int(rows.size),
                        np.asarray(dataset["wavelength"], float), energy)


def dark_spectrum(dataset):
    """The one of this scan. Calculated once and kept with it."""
    if "_dark_spectrum" not in dataset:
        dataset["_dark_spectrum"] = _estimate(dataset)
    return dataset["_dark_spectrum"]


class _Subtracted:
    """The spectra of a scan minus its background, calculated only for the rows, or rows and channels, that are asked for."""

    def __init__(self, counts, background):
        self._counts, self._background, self.shape = counts, background, counts.shape

    def __len__(self):
        return len(self._counts)

    def __getitem__(self, rows):
        return self._counts[rows] - self._background[rows[1] if isinstance(rows, tuple) else slice(None)]


@dataclass(frozen=True)
class Counts:
    """The spectra that a result shows, and what was subtracted from them."""
    rows: object
    dark: DarkSpectrum | None = None   # None: earlier methods, which leave the spectra as they are
    kept: dict | None = None  # What was found in these spectra once, see pl_peaks.

    @property
    def subtracted(self):
        return self.dark is not None and not self.dark.problem

    @property
    def label(self):
        return RAW if self.dark is None else SUBTRACTED if self.subtracted else NOT_SUBTRACTED

    @property
    def key(self):
        return "raw" if not self.subtracted else (DARK, VERSION)


def uses_dark(parameters):
    return parameters.get("pl_background") == DARK and bool(parameters.get("auto_baseline", True))


def pl_counts(dataset, parameters):
    """The spectra of a PL scan as these parameters show them, on the page and in every export."""
    counts = dataset["Intensity"]
    if dataset["mode"] != "PL" or not uses_dark(parameters):
        return Counts(counts, kept=_kept(dataset, "raw"))
    dark = dark_spectrum(dataset)
    if dark.problem:
        return Counts(counts, dark, _kept(dataset, "raw"))
    return Counts(_Subtracted(counts, dark.background), dark, _kept(dataset, (DARK, VERSION)))


def _kept(dataset, key):
    """A place for results that hold for all spectra of this scan. Other spectra never get them."""
    whole = dataset.get("_kept_of_counts")
    if whole is None or whole[0] is not dataset["Intensity"]:
        whole = dataset["_kept_of_counts"] = dataset["Intensity"], {}
    return whole[1].setdefault(key, {})


def flat_baseline(dataset, low, high):
    """(counts per channel, how they were found) as earlier versions did for the map of one energy range (eV)."""
    value, info = estimate_global_baseline(dataset["Intensity"], dataset["energy"], low, high, return_info=True)
    return float(value), info


def integrate(dataset, counts, low, high):
    """(sum of the shown counts, of the raw counts, of the background) between two energies (eV).

    A point that misses a channel in there has no value. A missing count is not zero.
    """
    energy = dataset["energy"]
    inside = np.flatnonzero((energy > low) & (energy < high))
    if counts.subtracted:
        inside = inside[np.isfinite(counts.dark.background[inside])]
    if not inside.size:
        raise ValueError(f"No spectral channels found in energy window [{low}, {high}] eV. "
                         f"Energy range of data: [{energy.min():.3f}, {energy.max():.3f}] eV.")
    raw = dataset["Intensity"][:, inside].sum(axis=1)
    background = float(counts.dark.background[inside].sum()) if counts.subtracted else 0.
    return raw - background, raw, background


def save_table(dark, directory):
    """Put the background beside the results. Returns what they state about it."""
    if dark is None or dark.problem:
        return {} if dark is None else dark.about()
    import os
    from tempfile import NamedTemporaryFile
    name, digest = dark.file()
    path = Path(directory) / name
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, prefix=".background-", suffix=".tmp", delete=False) as stream:
            stream.write(dark.table())
        os.replace(stream.name, path)
    return dict(dark.about(), file=name, file_sha256=digest)


def stated(payload):
    """Report fields about the background of a saved PL map or series of slices. Earlier files state little."""
    diagnostics = payload.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return {}
    number = lambda value: value if type(value) in (int, float) and np.isfinite(value) else None
    found = diagnostics.get("background")
    if isinstance(found, dict):
        return dict(background_method=found.get("method"), background_version=number(found.get("version")),
                    background_spectra=number(found.get("spectra_used")), background_floor=number(found.get("floor_counts")),
                    background_confidence=found.get("confidence"))
    if (baseline := number(diagnostics.get("baseline"))) is None:
        return {}
    return dict(background_method="flat_percentile" if isinstance(diagnostics.get("baseline_info"), dict) else "typed", background_floor=baseline)
