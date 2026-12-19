"""Reuse only the last complete Auto Report export of a loaded PL cube."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
from PIL import Image

from core.provenance import sha256_file


@dataclass(frozen=True)
class _Export:
    key: str
    paths: tuple[tuple[str, Path], ...]
    digests: tuple[tuple[Path, str], ...]


def export_key(folder, cube, request, display, params):
    from core.export import _fingerprint_json, HEATMAP_PNG_RENDER_VERSION

    # The validated snapshot includes source and dependency hashes, both axes'
    # coordinate digests and labels, both color banks, and the display locks.
    values = np.ascontiguousarray(cube.Z)
    return _fingerprint_json(dict(
        root=Path(folder).resolve(), signatures=cube._quick_pl_signatures, request=request,
        display=display, plots=params, renderer=HEATMAP_PNG_RENDER_VERSION,
        shape=values.shape, dtype=values.dtype.str, intensity=sha256(values).hexdigest()))


def verified_paths(previous, key):
    """Require identical bytes for every file, including the final sidecar."""
    if previous is None or previous.key != key:
        return None
    try:
        for path, digest in previous.digests:
            if path.resolve() != path or not path.is_file() or sha256_file(path) != digest:
                return None
    except (OSError, RuntimeError):
        return None
    return dict(previous.paths)


def remember_export(key, folder, paths, display, params):
    """Trust only outputs just published by this process, never old history."""
    expected = {"dat", "png_linear", "png_log"}
    expected.update(f"png_{scale}_wide" for scale in ("linear", "log")
                    if params[scale].png_width_scale > 1)
    if set(paths) != expected:
        return None
    directory = Path(folder).resolve() / "Processed Data" / "PL"
    metadata = paths["dat"].with_suffix(".metadata.json")
    try:
        for path in [*paths.values(), metadata]:
            if path.parent != directory or path.resolve() != path or not path.is_file():
                return None
        raw = metadata.read_bytes()
        payload = json.loads(raw)
        if (payload.get("operation") != "PL" or payload.get("pl_display_save_pending")
                or payload.get("display_save_pending") or payload.get("pl_display") != display
                or set(payload["outputs"]) != {p.name for p in paths.values()}):
            return None
        digests = [(metadata, sha256(raw).hexdigest())]
        for role, path in paths.items():
            if role == "dat":
                digest = sha256_file(path)
                if (not digest or not path.stat().st_size or payload["pl_display_output"] !=
                        {"filename": path.name, "sha256": digest}):
                    return None
            else:
                if payload["figures"][path.name]["data_file"] != paths["dat"].name:
                    return None
                with path.open("rb") as stream:
                    digest = sha256(stream.read()).hexdigest()
                    stream.seek(0)
                    with Image.open(stream, formats=["PNG"]) as image:
                        image.verify()
            digests.append((path, digest))
        return _Export(key, tuple(paths.items()), tuple(digests))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, Image.DecompressionBombError):
        # A cache failure must not turn a successful normal export into an error.
        return None
