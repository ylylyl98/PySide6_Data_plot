"""The one folder that holds a sample's raw data, results, records and reports."""
from __future__ import annotations

from pathlib import Path


def sample_root(folder) -> Path:
    """The sample folder of a selection such as ``YZ900/Initial Data/REF``.

    Results are never written below Initial Data. Any other folder is its own root.
    """
    path = Path(folder).resolve()
    return next((p.parent for p in (path, *path.parents) if p.name.casefold() == "initial data"), path)
