"""Plot completed MCD Peak Shift analyses without changing the source package."""
from __future__ import annotations

from collections.abc import Iterable
import csv
from hashlib import sha256
import json
import os
from pathlib import Path

from .catalog import _conditions, _date, _inside, _source_key, _source_name
from .average_key import _exported_at


_WORKFLOW = "MCD Peak Shift"


def _real_directory(path):
    try:
        return path.resolve() == path and path.is_dir()
    except (OSError, RuntimeError):
        return False


def _candidates(root, directory, paths):
    if paths is not None:
        for value in paths:
            path = Path(value)
            if path.is_absolute() or (root / path).is_relative_to(directory):
                yield root / path
        return
    if not _real_directory(directory):
        return
    for folder, dirs, files in os.walk(directory):
        parent = Path(folder)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".") and _real_directory(parent / name))
        yield from (parent / name for name in sorted(files) if not name.startswith("."))


def _entry(root, path):
    sidecar = path.with_suffix(".metadata.json")
    if not _inside(sidecar, path.parent):
        return None
    metadata = json.loads(sidecar.read_bytes())
    if metadata.get("workflow") != _WORKFLOW or metadata.get("output") != path.name:
        return None
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    png = path.with_suffix(".png")
    if metadata.get("png"):
        if (metadata["png"] != png.name or not _inside(png, path.parent)
                or metadata.get("csv_sha256") != digest):
            return None
        image_digest = sha256(png.read_bytes()).hexdigest()
        if image_digest != metadata.get("png_sha256"):
            return None
        quantity = metadata.get("quantity", "")
        generated = {}
    else:
        from core.mcd_peak_figure import peak_png
        image, quantity = peak_png(data, metadata)
        image_digest = sha256(image).hexdigest()
        generated = dict(generated_png=image)
    source = metadata.get("source_descriptor") or {}
    name = _source_name(source)
    date, basis = _date(source, metadata, {}, path)
    original = Path(source.get("path") or name)
    relative = original.relative_to(root).as_posix() if original.is_relative_to(root) else ""
    identity = [_WORKFLOW, _source_key(source), relative, metadata.get("analysis_id") or path.name]
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    result_type = ((metadata.get("analysis_identity") or {}).get("result_type")
                   or (metadata.get("processing") or {}).get("resultMode"))
    product = result_type if result_type in ("Valley splitting", "Single peak shift") else "Peak tracking"
    if quantity == "Peak energy (eV)":
        product = "Peak energy"
    feature = (metadata.get("analysis_identity") or {}).get("feature") or {}
    locations = feature.get("locations") or []
    center = f" · {float(locations[0]['energy_ev']):.6f} eV" if locations else ""
    title = product + center + (f" · {Path(name).stem}" if name else "")
    local = path.is_relative_to(root)
    return dict(id=key, workflow=_WORKFLOW, product=product, title=title,
                exported_utc=_exported_at({}, metadata, path),
                source=name, date=date, date_source="csv_mtime" if basis == "png_mtime" else basis,
                editable=bool(local and name), kind="mcd_peak_shift",
                png="" if generated else png.relative_to(root).as_posix() if local else png.name,
                png_sha256=image_digest, dat_sha256=digest,
                **({"local_png": str(png)} if not local and not generated else {}),
                dat=path.relative_to(root).as_posix() if local else path.name,
                metadata=sidecar.relative_to(root).as_posix() if local else sidecar.name,
                **generated, scan="Magnetic field", mixed_device=False, **_conditions(name, "mcd"))


def collect_peak_plots(root: Path, paths: Iterable[Path] | None = None) -> list[dict]:
    """Read the Peak Shift history or an explicit, successful export batch."""
    root = Path(root).resolve()
    directory = root / "Processed Data" / _WORKFLOW
    entries = {}
    seen = set()
    for path in _candidates(root, directory, paths):
        try:
            if path.suffix.casefold() == ".png":
                path = path.with_suffix(".csv")
            if path.suffix.casefold() != ".csv" or not _inside(path, path.parent):
                continue
            if path in seen:
                continue
            seen.add(path)
            if item := _entry(root, path):
                entries.setdefault(item["id"], item)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError, csv.Error):
            continue
    return list(entries.values())
