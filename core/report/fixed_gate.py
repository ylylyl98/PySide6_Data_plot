"""The set voltage of the gate that stays fixed while the other one is swept.

Read from the set columns of the original CSV. Nothing is concluded from names
such as "TGonly" or from measured voltages, which drift.
"""
from __future__ import annotations

import csv
from functools import lru_cache
import math
from pathlib import Path
import re

from .average_key import _relative

FIELDS = ("fixed_bg_v", "fixed_tg_v")
_COLUMNS = ("vbgset", "vtgset")


@lru_cache(maxsize=4096)
def _read(path, _size, _mtime):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        lines = (line for line in stream if line.strip())
        first = next(lines, "")
        separator = max(",\t;", key=first.count)
        header = [re.sub(r"[^a-z0-9]", "", name.casefold()) for name in next(csv.reader([first], delimiter=separator), ())]
        if any(header.count(name) != 1 for name in _COLUMNS):
            return {}
        places = [header.index(name) for name in _COLUMNS]
        start, varies = None, [False, False]
        for line in lines:
            cells = line.split(separator, max(places) + 1)  # The spectrum behind the gates is not needed.
            values = [float(cells[i]) for i in places]
            if not all(map(math.isfinite, values)):
                return {}
            start = start or values
            varies = [seen or value != other for seen, value, other in zip(varies, values, start)]
            if all(varies):
                return {}
    if varies[0] == varies[1]:
        return {}
    fixed = varies.index(False)
    return {FIELDS[fixed]: start[fixed] + 0.}  # never -0.0


def places(root, sources) -> list:
    """(path below the experiment folder, recorded size) of each source, without paths of a computer."""
    found = [(_relative(root, source), source.get("size_bytes")) for source in sources]
    return [(relative.as_posix() if relative is not None else "", size) for relative, size in found]


def read(root, sources) -> dict:
    """``sources`` come from ``places``. The fixed gate that every source file agrees on, or nothing if any of them cannot tell."""
    found = []
    for relative, size in sources:
        if not relative:
            return {}
        try:
            path = Path(root) / relative
            info = path.stat()
            if size not in (None, info.st_size):
                return {}  # Another measurement was saved under this name later.
            found.append(_read(path, info.st_size, info.st_mtime_ns))
        except (OSError, ValueError, IndexError, csv.Error):
            return {}
    return dict(found[0]) if found and all(found) and all(row == found[0] for row in found) else {}
