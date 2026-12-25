"""Recognize a two-dimensional scan from a few rows, never by reading its whole table."""
from __future__ import annotations

import csv
import math
from pathlib import Path
import re

from core.megasweep.axis_names import classify_axis_role, guess_sweep_axis_columns, normalize_axis_name
from core.spectral_header import parse_spectral_column_name

_BLOCK = 1 << 16
_HEADER_LIMIT = 1 << 22
_RANGES = re.compile(r"[-+]?\d+(?:[.p]\d+)?to[-+]?\d+(?:[.p]\d+)?x(\d+)", re.I)
_REFERENCE = re.compile(r"(?<![a-z0-9])(?:(?:[np]|bn[ _-]*)?back(?:ground)?\d*|ref(?:erence)?|dark)(?=$|[^a-z0-9])", re.I)
_PAIRS = re.compile(r"_pairs(?:_\d+)?$", re.I)
_CONDITION = re.compile(r"\d+(?:\.\d+)?nm_\d+(?:[.p]\d+)?sx\d+", re.I)
_DETECTOR = re.compile(r"(?<![a-z0-9])(?:pixis|andor[_\- ]?ingaas|ingaas|andor)(?![a-z0-9])", re.I)


def planned_size(name):
    """The points per axis that the acquisition writes into a map's name, or ()."""
    counts = [int(n) for n in _RANGES.findall(name)]
    return tuple(counts) if len(counts) == 2 and min(counts) > 1 else ()


def is_no_scan(relative):
    """Point records and references, by their name or folder."""
    path = Path(relative)
    return bool(_PAIRS.search(path.stem) or _REFERENCE.search(path.stem)
                or any(part.casefold() == "ref" for part in path.parts[:-1]))


def scan_key(name):
    """One key for the tables that several detectors wrote during the same scan."""
    return re.sub(r"[~_\s]+", "_", _DETECTOR.sub("", _CONDITION.sub("", re.sub(r"\.csv$", "", Path(name).name, flags=re.I)))).strip("_").casefold()


class Peek:
    """Column names and a few rows from the start and the end of a CSV."""

    def __init__(self, path):
        self.path = Path(path)
        self.columns, self.rows = (), []
        with self.path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(0)
            data = stream.read(_BLOCK)
            # A header with a thousand wavelengths is long. Its rows are longer.
            while len(data) < min(size, _HEADER_LIMIT) and data.count(b"\n") < 8:
                data += stream.read(_BLOCK)
            lines = self._lines(data, whole=len(data) >= size)
            start = next((i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")), None)
            if start is None:
                return
            self.columns = tuple(next(csv.reader([lines[start]])))
            self._read, self._size = len(data), size
            self._add(lines[start + 1:None if len(data) >= size else start + 8])
            self._block = max(_BLOCK, 3 * max(map(len, lines[start:]), default=0))
            if size > len(data):
                self._sample(stream, max(len(data), size - self._block))

    @staticmethod
    def _lines(data, *, whole):
        lines = data.decode("utf-8-sig", errors="replace").splitlines()
        return lines if whole or data.endswith(b"\n") else lines[:-1]

    def _add(self, lines):
        for line in lines:
            if line.strip():
                row = next(csv.reader([line]))
                if len(row) == len(self.columns):
                    self.rows.append(row)

    def _sample(self, stream, position):
        stream.seek(position)
        # The first line starts anywhere in a row and the last one may still be written.
        self._add(self._lines(stream.read(self._block), whole=False)[1:])

    def read_middle(self):
        if self._size > self._read:
            with self.path.open("rb") as stream:
                for part in (.37, .71):
                    self._sample(stream, self._read + int(part * (self._size - self._read)))

    def numbers(self, *names):
        """The finite values of these columns, row by row."""
        places = [self.columns.index(name) for name in names]
        found = []
        for row in self.rows:
            try:
                values = tuple(float(row[i]) for i in places)
            except ValueError:
                continue
            if all(map(math.isfinite, values)):
                found.append(values)
        return found


def axis_pairs(columns):
    """Pairs of columns that can be the two axes, the most explicit ones first."""
    names = [c for c in columns if parse_spectral_column_name(c) is None]
    marked = [c for c in names if re.search("axis[ab]set", normalize_axis_name(c))]
    if len(marked) >= 2:
        return [guess_sweep_axis_columns(names)]
    roles = {}
    for name in names:
        if (role := classify_axis_role(name)) != "unknown":
            known = roles.get(role)
            # A requested value is exact, a measured one carries noise.
            if known is None or "set" in normalize_axis_name(name) and "set" not in normalize_axis_name(known):
                roles[role] = name
    pairs = [(roles[a], roles[b]) for a, b in (("bg", "tg"), ("doping", "efield"), ("doping", "vbias"),
             ("bg", "vbias"), ("tg", "vbias"), ("efield", "vbias")) if a in roles and b in roles]
    return pairs or ([tuple(names)] if len(names) == 2 else [])


def _spread(points, exact):
    """How far the points leave one straight line, relative to the ranges of both axes. 0 for a single sweep."""
    axes = list(zip(*points))
    spans = [max(axis) - min(axis) for axis in axes]
    if min(spans) <= 1e-9 * max(map(abs, (*axes[0], *axes[1]))) or not exact and min(spans) < 2e-3 * max(spans):
        return 0.
    scaled = [((x - min(axes[0])) / spans[0], (y - min(axes[1])) / spans[1]) for x, y in points]
    first = scaled[0]
    far = max(scaled, key=lambda p: math.dist(p, first))
    length = math.dist(first, far)
    return max(abs((far[0] - first[0]) * (p[1] - first[1]) - (far[1] - first[1]) * (p[0] - first[0]))
               for p in scaled) / length


def is_map(peek):
    """Whether two axes were varied independently, not one gate or both along one line.

    None if no column is known as an axis.
    """
    pairs = axis_pairs(peek.columns)
    if not pairs:
        return None
    looked_twice = False
    for pair in pairs:
        exact = all("set" in normalize_axis_name(name) for name in pair) or len(peek.columns) < 3
        while len(points := peek.numbers(*pair)) > 2:
            spread = _spread(points, exact)
            if spread > .02:
                return True
            if spread < 3e-4 or looked_twice:
                break
            peek.read_middle()
            looked_twice = True
    return False


def line_ratio(peek):
    """The lever-arm ratio |ΔTG/ΔBG| of a sweep that moved both gates along one line, or None."""
    names = {}
    for name in peek.columns:
        role = classify_axis_role(name)
        if role in ("tg", "bg") and "set" in normalize_axis_name(name):
            names.setdefault(role, name)
    if len(names) != 2:
        return None
    points = sorted(set(peek.numbers(names["tg"], names["bg"])))
    if len(points) < 4 or _spread(points, True) > 2e-3:
        return None
    (tg, bg), (tg2, bg2) = points[0], points[-1]
    if min(abs(tg2 - tg), abs(bg2 - bg)) < .5:
        return None
    ratio = round(abs((tg2 - tg) / (bg2 - bg)), 3)
    # Equal steps on both gates are the choice of someone who had no ratio.
    return ratio if .05 <= ratio <= 20 and ratio != 1 else None
