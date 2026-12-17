"""Reuse path resolution within one catalog scan.

Resolving a path asks the filesystem for its final name. One DRR scan asks for
the same source several times (discovery, history, composite markers), which
costs more than a second for a large experiment on Windows. Outside a scope
every call still resolves, so links changed between scans are always seen.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path


_RESOLVED: ContextVar[dict[str, Path] | None] = ContextVar("resolved_paths", default=None)


@contextmanager
def resolved_path_scope():
    """Share resolutions until the outermost scope exits."""
    if _RESOLVED.get() is not None:
        yield
        return
    token = _RESOLVED.set({})
    try:
        yield
    finally:
        _RESOLVED.reset(token)


def resolve_path(path: str | os.PathLike) -> Path:
    known = _RESOLVED.get()
    if known is None:
        return Path(path).resolve()
    key = os.fspath(path)
    resolved = known.get(key)
    if resolved is None:
        resolved = known[key] = Path(path).resolve()
        # A resolved path is its own resolution.
        known.setdefault(str(resolved), resolved)
    return resolved
