"""Optional full-energy views of DRR exports, owned by individual report versions."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, replace
from hashlib import sha256
import json
import logging
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from .view_settings import read_views, view_source


_log = logging.getLogger(__name__)
_PREVIEW_ERRORS = (OSError, ValueError, TypeError, RuntimeError, LookupError, AttributeError, ArithmeticError)


def _bounds(cube):
    import numpy as np

    x = np.asarray(cube.energy, dtype=float)
    if x.size < 2 or not np.isfinite(x).all():
        raise ValueError("No finite energy span for a full-range preview.")
    low, high = float(x.min()), float(x.max())
    if low == high:
        raise ValueError("No energy span for a full-range preview.")
    return low, high


def _covers(limits, bounds):
    # Exported DAT coordinates have 10 significant digits. A round-trip
    # difference at either end is not a newly visible measurement.
    low, high = bounds
    tol = 1e-9 * max(abs(low), abs(high))
    return limits[0] <= low + tol and limits[1] >= high - tol


def _covered_span(dat, digest, jobs):
    """Check just the X column. Stop as soon as any view needs the matrix."""
    limits = max(p.xlim[0] for _, _, p, _ in jobs), min(p.xlim[1] for _, _, p, _ in jobs)
    low, high = float("inf"), -float("inf")
    check = sha256()
    with dat.open("rb") as stream:
        header = next(stream, b"")
        if not header.strip() or header.lstrip().startswith(b"#"):
            return None  # Let the full DAT reader handle legacy headers.
        check.update(header)
        for line in stream:
            check.update(line)
            end = line.find(b"\t")
            if end < 1:
                return None
            x = float(line[:end])
            if not isfinite(x):
                return None
            low, high = min(x, low), max(x, high)
            if not _covers(limits, (low, high)):
                return None
    if check.hexdigest() != digest:
        raise ValueError("The preview source changed during import.")
    return (low, high) if low < high else None


def _render(cube, params, title):
    from core.export import _save_heatmap_png

    with TemporaryDirectory(prefix="dptk-full-") as folder:
        path = Path(folder) / "full.png"
        _save_heatmap_png(path, cube, params, drr=True, png_title=title)
        return path.read_bytes()


def _edited_params(report, row, version, digest, original):
    """Recover older edits only if their immutable PNG names the same source."""
    from core.pptx_figure_edit import figure_params

    path = report.image(version["src"])
    data = path.read_bytes()
    if sha256(data).hexdigest() != path.stem:
        raise ValueError("Edited report image changed.")
    history = read_views(data, view_source(report.id, row["id"], digest))
    if history:
        return figure_params(SimpleNamespace(plot={**asdict(original), **history[-1]}))


def _cache(report):
    # The saved PNG address is content based. A second key avoids rendering
    # those bytes again when only the focus window changed.
    return {v["full_key"]: v["full_src"] for row in report.data["figures"]
            for v in row["versions"] if isinstance(v.get("full_key"), str) and v.get("full_src")}


def _saved_bounds(version):
    bounds = version.get("full_x")
    if (isinstance(bounds, list) and len(bounds) == 2
            and all(isinstance(x, float) and isfinite(x) for x in bounds) and bounds[0] < bounds[1]):
        return tuple(bounds)


def _available(report, src):
    try:
        return report.image(src).is_file()
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


def _attach(report, version, digest, params, title, bounds, load, cache):
    if _covers(params.xlim, bounds):
        version["full_x"] = list(bounds)
        return
    full = replace(params, xlim=bounds)
    key = sha256(json.dumps([digest, asdict(full), title], sort_keys=True,
                            allow_nan=False, separators=(",", ":")).encode()).hexdigest()
    src = cache.get(key)
    if not src or not _available(report, src):
        src = report.store(_render(load(), full, title))
        cache[key] = src
    version.update(full_src=src, full_key=key, full_x=list(bounds))


def attach_edit(report, row, cube, params, title):
    """The editor has already verified and loaded this DAT on its worker."""
    version = row["versions"][-1]
    version["dat_sha256"] = row["dat_sha256"]
    try:
        _attach(report, version, row["dat_sha256"], params, title, _bounds(cube),
                lambda: cube, _cache(report))
    except _PREVIEW_ERRORS:
        _log.warning("Could not render the full X range for report edit %s", row["id"], exc_info=True)


def attach_previews(report, root, previews):
    """Only local, validated catalog entries may supply paths or numerical data.

    Join after average merging, since each historical average has its own DAT.
    Batch missing views by DAT and release each matrix before reading the next.
    """
    from core.loader import load_dat
    from core.provenance import sha256_file
    from .catalog import _inside

    pending = defaultdict(list)
    spans = {}
    for row in report.data["figures"]:
        if row.get("workflow") != "DRR":
            continue
        parent = row["id"]
        digest = row["dat_sha256"]
        for version in row["versions"]:
            parent = version.get("export_id", parent)
            digest = version.get("dat_sha256", digest)
            bounds = _saved_bounds(version)
            if bounds:
                spans[digest] = bounds
            if parent not in previews:
                continue
            entry, params, title = previews[parent]
            if entry["dat_sha256"] != digest:
                continue
            if bounds and not version.get("full_key") and not version.get("full_src"):
                continue
            if bounds and _available(report, version.get("full_src")):
                continue
            if version["src"] != f'images/{entry["png_sha256"]}.png':
                try:
                    params = _edited_params(report, row, version, digest, params)
                except _PREVIEW_ERRORS:
                    continue
                if params is None:
                    continue
            pending[digest].append((entry, version, params, title))
    if not pending:
        return

    cache = _cache(report)
    for digest, jobs in pending.items():
        dat = Path(root) / jobs[0][0]["dat"]
        cube = None

        def load():
            nonlocal cube
            if cube is None:
                loaded = load_dat(dat)
                if sha256_file(dat) != digest:
                    raise ValueError("The preview source changed during import.")
                cube = loaded
            return cube

        try:
            if not _inside(dat, Path(root) / "Processed Data"):
                raise ValueError("The preview source moved.")
            bounds = spans.get(digest) or _covered_span(dat, digest, jobs) or _bounds(load())
        except _PREVIEW_ERRORS:
            _log.warning("Could not read the X range for %s", jobs[0][0]["id"], exc_info=True)
            continue
        for entry, version, params, title in jobs:
            try:
                _attach(report, version, digest, params, title, bounds, load, cache)
            except _PREVIEW_ERRORS:
                # A bad view must not block the other widths or the original PNG.
                _log.warning("Could not build a full X preview for %s", entry["id"], exc_info=True)
