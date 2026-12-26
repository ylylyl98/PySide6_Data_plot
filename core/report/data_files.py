"""The numerical file behind a saved figure, stated for the exact version that shows it.

DR/R and PL figures have a DAT, named by ``dat_sha256``. A Megasweep plot has a CSV and an
SHG analysis has a workbook. Those are other formats and are therefore stated in a field of
their own, ``data_file``. A binding is only added where none is known and never changes.
"""
from __future__ import annotations

from core.provenance import sha256_file
from . import gate_maps

FORMATS = ("csv", "xlsx")
CONTENTS = ("megasweep_map", "megasweep_slice", "megasweep_slices", "megasweep_curve", "shg_workbook")


def pl_dat_agrees(payload, dat, digest):
    """False if the PL metadata states another DAT, or other contents of it. Older metadata states none."""
    stated = payload.get("pl_display_output")
    return stated is None or (isinstance(stated, dict) and stated.get("filename") == dat.name
                              and stated.get("sha256") == digest)


def describe(root, png, metadata, workflow, payload):
    """The data file of one Megasweep or SHG image, or nothing if it cannot be told."""
    if workflow == "megasweep" and payload.get("format") == gate_maps.SERIES:
        path, content = metadata.with_name("index.csv"), "megasweep_slices"
    elif workflow == "megasweep":
        path, content = png.with_suffix(".csv"), f"megasweep_{payload.get('kind')}"
    elif workflow == "shg" and "shg.xlsx" in (payload.get("outputs") or ()):
        path, content = metadata.with_name("shg.xlsx"), "shg_workbook"
    else:
        return None
    if content not in CONTENTS or path.resolve() != path or not path.is_file():
        return None
    size, digest = path.stat().st_size, sha256_file(path)
    if not size or not digest:
        return None
    relative = lambda p: p.relative_to(root).as_posix()
    return dict(format=path.suffix[1:].lower(), content=content, name=path.name, sha256=digest, size_bytes=size,
                files=dict(data=relative(path), metadata=relative(metadata), png=relative(png)))  # Not published.


def bind(row, entry):
    """Add what is missing to the versions of ``row`` that show the image of ``entry``."""
    if row["png_sha256"] != entry["png_sha256"] or row["dat_sha256"] != entry["dat_sha256"]:
        return
    src = f'images/{entry["png_sha256"]}.png'
    found = entry.get("data_file")
    dat = entry["dat_sha256"] if entry.get("workflow") == "PL" and entry.get("_dat_verified") else ""
    # Without another export, all versions are views of this one DAT, changed in the report.
    single = not any(row.get(k) for k in ("exports", "average_id", "average_series", "part_of", "continued_by"))
    for version in row["versions"]:
        shown = version["src"] == src
        if found and shown:
            version.setdefault("data_file", found)
        if dat and (shown or single) and "dat_sha256" not in version:
            version["dat_sha256"] = dat
            if not shown:
                version["edited"] = True


def public(value):
    """The published part of a stored binding."""
    if not isinstance(value, dict) or value.get("format") not in FORMATS or value.get("content") not in CONTENTS:
        return None
    return {k: value[k] for k in ("format", "content", "name", "sha256", "size_bytes")}
