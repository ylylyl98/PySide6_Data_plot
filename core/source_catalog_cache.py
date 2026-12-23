"""Persistent catalog snapshots; source contents are never read for validation.

``read`` is deliberately optimistic for immediate display. ``refresh`` validates
the recursive inventory before reusing a snapshot, and builds only on changes.
"""
from __future__ import annotations

from array import array
from dataclasses import fields, is_dataclass, replace
from functools import lru_cache
from itertools import chain
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable
from collections import OrderedDict
from threading import RLock


_DRR_SNAPSHOTS = OrderedDict()
# Inventories of snapshots found stale, so an unchanged stale file is not
# parsed again by every refresh during a long acquisition.
_STALE_INVENTORIES = OrderedDict()
_SNAPSHOT_LOCK = RLock()


def _signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=3)
def _record_type(tag):
    # Fixed imports only: cache files cannot select arbitrary Python objects.
    # Resolve the requested record alone so DRR snapshots never import the
    # unrelated plotting, SciPy and pandas dependency chains of data_io.
    if tag == 'DrrSource':
        from core.drr_sources import DrrSource
        return DrrSource
    if tag == 'PowerSeriesSource':
        from core.data_io import PowerSeriesSource
        return PowerSeriesSource
    if tag == 'PowerSeriesFile':
        from core.processing import PowerSeriesFile
        return PowerSeriesFile
    return None


_PLAIN = frozenset({str, bool, int, float, type(None)})
_FLOATS = frozenset({float})
_SEQUENCES = {'tuple': tuple, 'list': list, 'set': set}


def _exact_grid_key(grid):
    """Name a gate grid by its bits: 0.0 and -0.0 or 1 and 1.0 stay distinct."""
    if type(grid) is not tuple or set(map(type, grid)) != {tuple}:
        return None
    if not _FLOATS.issuperset(map(type, chain.from_iterable(grid))):
        return None
    widths = set(map(len, grid))
    if len(widths) == 1:
        # The usual rectangular trace needs one pass over its numbers.
        return b'u%d,%d;' % (len(grid), widths.pop()) + array('d', chain.from_iterable(grid)).tobytes()
    parts = [b'r']
    for row in grid:
        parts.append(len(row).to_bytes(4, 'little'))
        parts.append(array('d', row).tobytes())
    return b''.join(parts)


class _SharedGateGrids:
    """Store a gate grid once when several sources of a snapshot repeat it.

    Repeats of one acquisition share their gate trace, and the traces are most
    of a DRR snapshot. A grid used by a single source stays in its record.
    """

    def __init__(self, payload):
        self.values = []
        self._keys = {}
        self._index = {}
        counts = {}
        if isinstance(payload, list):
            for item in payload:
                if type(item).__name__ != 'DrrSource' or not is_dataclass(item):
                    continue
                grid = item.gate_grid
                if not grid:
                    continue
                # The payload keeps every grid alive, so ids cannot repeat here.
                if id(grid) in self._keys:
                    key = self._keys[id(grid)]
                else:
                    key = self._keys[id(grid)] = _exact_grid_key(grid)
                if key is not None:
                    counts[key] = counts.get(key, 0) + 1
        self._repeated = {key for key, count in counts.items() if count > 1}

    def index(self, grid):
        key = self._keys.get(id(grid))
        if key is None or key not in self._repeated:
            return None
        found = self._index.get(key)
        if found is None:
            found = self._index[key] = len(self.values)
            self.values.append(_encode(grid))
        return found


def _encode(value, grids=None, grid_ids=None, shared=None):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if is_dataclass(value) and type(value) is _record_type(type(value).__name__):
        encoded = {}
        source = type(value).__name__ == 'DrrSource'
        for field in fields(value):
            item = getattr(value, field.name)
            if source and field.name == 'spectral_grid' and item and grids is not None:
                if item not in grid_ids:
                    grid_ids[item] = len(grids)
                    grids.append(_encode(item))
                encoded[field.name] = {'type': 'grid', 'value': grid_ids[item]}
                continue
            if source and field.name == 'gate_grid' and item and shared is not None:
                index = shared.index(item)
                if index is not None:
                    encoded[field.name] = {'type': 'shared', 'value': index}
                    continue
            encoded[field.name] = _encode(item, grids, grid_ids, shared)
        return {'type': type(value).__name__, 'value': encoded}
    if isinstance(value, dict):
        return {'type': 'dict', 'value': [[_encode(k, grids, grid_ids, shared), _encode(v, grids, grid_ids, shared)]
                                          for k, v in value.items()]}
    for cls, tag in ((tuple, 'tuple'), (list, 'list'), (set, 'set')):
        if isinstance(value, cls):
            # Rows of plain numbers or names encode to themselves.
            if _PLAIN.issuperset(map(type, value)):
                return {'type': tag, 'value': list(value)}
            return {'type': tag, 'value': [_encode(item, grids, grid_ids, shared) for item in value]}
    raise TypeError(f'Unsupported catalog value: {type(value).__name__}')


def _decode(value, grids=(), shared=()):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if not isinstance(value, dict) or set(value) != {'type', 'value'}:
        raise ValueError('Invalid catalog value')
    tag, payload = value['type'], value['value']
    if tag == 'grid':
        if type(payload) is not int or not 0 <= payload < len(grids):
            raise ValueError('Invalid grid reference')
        return grids[payload]
    if tag == 'shared':
        if type(payload) is not int or not 0 <= payload < len(shared):
            raise ValueError('Invalid shared value reference')
        return shared[payload]
    if tag == 'dict' and isinstance(payload, list):
        return {_decode(k, grids, shared): _decode(v, grids, shared) for k, v in payload}
    if tag in _SEQUENCES and isinstance(payload, list):
        # Numeric grids are most of a snapshot; plain items decode to themselves.
        if _PLAIN.issuperset(map(type, payload)):
            return _SEQUENCES[tag](payload)
        return _SEQUENCES[tag](_decode(v, grids, shared) for v in payload)
    cls = _record_type(tag)
    if cls is not None and isinstance(payload, dict):
        return cls(**{k: _decode(v, grids, shared) for k, v in payload.items()})
    raise ValueError('Unsupported catalog type')


def _drr_snapshot(payload) -> bool:
    """Whether a payload is a DRR source list worth keeping decoded."""
    if not isinstance(payload, list) or len(payload) > 10000:
        return False
    if not payload:
        return True
    # Plain catalogs (for example Slides dictionaries) do not need
    # the numerical stack just to rule out a DRR memory snapshot.
    if not is_dataclass(payload[0]):
        return False
    from core.drr_sources import DrrSource
    return all(isinstance(item, DrrSource) for item in payload)


def _share_gate_grids(sources: list) -> tuple[list, bool]:
    """Give sources with bit-identical gate grids one tuple for them all.

    Also tell whether any grid was repeated at all.
    """
    pool = {}
    shared = []
    repeated = False
    for source in sources:
        grid = source.gate_grid
        key = _exact_grid_key(grid) if grid else None
        if key is not None:
            known = pool.setdefault(key, grid)
            if known is not grid:
                repeated = True
                source = replace(source, gate_grid=known)
        shared.append(source)
    return shared, repeated


class SourceCatalogCache:
    SCHEMA_VERSION = 2
    # Written only when a snapshot shares gate grids between its sources.
    SHARED_SCHEMA_VERSION = 3
    EXTENSIONS = frozenset({'.csv', '.dat', '.xlsx', '.xls', '.json', '.png',
                            '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.tsv', '.txt'})
    IMAGE_EXTENSIONS = frozenset({'.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp'})
    DATA_MODES = frozenset({'pl', 'mcd', 'compare', 'shg', 'shg processing',
                            'power', 'power dependent', 'drr'})

    def __init__(self, folder: str, namespace: str, cache_root: Path | None = None, *, inventory_provider: Callable[[], list] | None = None):
        self.folder = Path(folder).resolve()
        self.namespace = str(namespace)
        self._inventory_provider = inventory_provider
        # The application appends a legacy-discovery flag to the mode namespace.
        mode = self.namespace.casefold()
        if mode.endswith(('-0', '-1')):
            mode = mode[:-2]
        self._extensions = (self.EXTENSIONS - self.IMAGE_EXTENSIONS
                            if mode in self.DATA_MODES else self.EXTENSIONS)
        if cache_root is None:
            base = os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_CACHE_HOME')
            cache_root = (Path(base) if base else Path.home() / '.cache') / 'PySide6_Data_Plot' / 'source-catalog'
        self.cache_root = Path(cache_root).resolve()
        self._identity = os.path.normcase(str(self.folder))
        digest = hashlib.sha256((self._identity + '\0' + self.namespace).encode()).hexdigest()
        self.path = self.cache_root / (digest + '.json')

    def inventory(self) -> list[list[Any]]:
        """List relative names, sizes and nanosecond mtimes; fail on partial scans."""
        if self._inventory_provider is not None:
            return self._inventory_provider()
        if not self.folder.is_dir():
            raise OSError(f'Source directory is unavailable: {self.folder}')
        records = []
        pending = [(str(self.folder), '')]
        while pending:
            directory, prefix = pending.pop()
            # Keep DirEntry metadata: on Windows enumeration already supplies
            # size/mtime, avoiding separate Path.is_symlink/stat calls per file.
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    relative = prefix + entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if Path(entry.path).resolve() != self.cache_root:
                            pending.append((entry.path, relative + '/'))
                    elif os.path.splitext(entry.name)[1].lower() in self._extensions:
                        if Path(entry.path) == self.path:
                            continue
                        stat = entry.stat(follow_symlinks=False)
                        records.append([relative, stat.st_size, stat.st_mtime_ns])
        return sorted(records)

    def _read_record(self, expected=None):
        """Read the snapshot; with ``expected``, only if its inventory matches.

        A stale snapshot which nobody previews is rejected before the large
        payload is turned back into objects.
        """
        try:
            signature = _signature(self.path)
            key = (self.path, self._identity, self.namespace)
            with _SNAPSHOT_LOCK:
                cached = _DRR_SNAPSHOTS.get(key)
                if cached is not None and cached[0] == signature:
                    _DRR_SNAPSHOTS.move_to_end(key)
                    if expected is not None and cached[1] != expected:
                        return None
                    return [row[:] for row in cached[1]], list(cached[2])
                stale = _STALE_INVENTORIES.get(key)
                if expected is not None and stale is not None and stale[0] == signature and stale[1] != expected:
                    return None
            record = json.loads(self.path.read_text(encoding='utf-8'))
            if (record['schema'] not in (1, self.SCHEMA_VERSION, self.SHARED_SCHEMA_VERSION)
                    or record['folder'] != self._identity
                    or record['namespace'] != self.namespace or not isinstance(record['inventory'], list)):
                return None
            if expected is not None and record['inventory'] != expected:
                with _SNAPSHOT_LOCK:
                    _STALE_INVENTORIES[key] = (signature, record['inventory'])
                    _STALE_INVENTORIES.move_to_end(key)
                    while len(_STALE_INVENTORIES) > 4:
                        _STALE_INVENTORIES.popitem(last=False)
                return None
            grids = tuple(_decode(grid) for grid in record.get('grids', ()))
            if any(not isinstance(grid, tuple) or any(type(v) not in (int, float) for v in grid) for grid in grids):
                return None
            stored = record.get('shared', [])
            if not isinstance(stored, list):
                return None
            payload = _decode(record['payload'], grids, tuple(_decode(value) for value in stored))
            if _signature(self.path) != signature:
                return None
            # Upgrade old snapshots once; every later process reads shared grids.
            if record['schema'] == 1:
                self._write(record['inventory'], payload)
                return record['inventory'], payload
            if not stored and _drr_snapshot(payload):
                # A snapshot of an earlier release repeats each gate grid in
                # every source; store it once more with the grids shared.
                payload, repeated = _share_gate_grids(payload)
                if repeated:
                    self._write(record['inventory'], payload)
                    return record['inventory'], payload
            self._remember(signature, record['inventory'], payload)
            return record['inventory'], payload
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return None

    def _remember(self, signature, inventory, payload):
        """Keep a DRR snapshot decoded for the next read of this very file."""
        if _drr_snapshot(payload):
            key = (self.path, self._identity, self.namespace)
            with _SNAPSHOT_LOCK:
                _DRR_SNAPSHOTS[key] = (signature, [row[:] for row in inventory], tuple(payload))
                _DRR_SNAPSHOTS.move_to_end(key)
                while len(_DRR_SNAPSHOTS) > 4:
                    _DRR_SNAPSHOTS.popitem(last=False)

    def read_with_inventory(self) -> tuple[list, Any] | None:
        """Return the stored inventory and snapshot without scanning the folder."""
        return self._read_record()

    def store(self, inventory: list, payload: Any) -> None:
        """Save a snapshot with the inventory its caller checked it against."""
        self._write(inventory, payload)

    def read(self) -> Any | None:
        """Return the last snapshot without scanning the source directory."""
        record = self._read_record()
        return record[1] if record is not None else None

    def refresh(self, builder: Callable[[], Any], *, force: bool = False,
                publish_cached: Callable[[Any], None] | None = None,
                accept_cached: Callable[[Any], bool] | None = None,
                defer_write: Callable[[Callable[[], None]], None] | None = None) -> Any:
        """Return the certified snapshot, building it if the inventory changed.

        ``defer_write`` receives the job that persists a new snapshot, for a
        caller that shows the result first and saves it afterwards.
        """
        # One decoded record supplies both immediate preview and validation.
        # Without a preview, the inventory decides whether the snapshot is read.
        deferred = publish_cached is None and accept_cached is None and not force
        record = self._read_record() if not deferred and (publish_cached is not None or not force) else None
        if record is not None and accept_cached is not None and not accept_cached(record[1]):
            record = None
        if record is not None and publish_cached is not None:
            publish_cached(record[1])
        try:
            before = self.inventory()
        except OSError:
            return builder()
        if deferred:
            record = self._read_record(before)
        if not force and record is not None and record[0] == before:
            return record[1]
        payload = builder()
        try:
            # Do not certify a catalog built across a concurrent acquisition.
            if self.inventory() == before:
                if defer_write is None:
                    self._write(before, payload)
                else:
                    # The job keeps its own list; the caller may reorder its copy.
                    certified = list(payload) if type(payload) is list else payload
                    defer_write(lambda: self._write(before, certified))
        except OSError:
            pass
        return payload

    def _write(self, inventory, payload):
        temporary = None
        try:
            grids = []
            shared = _SharedGateGrids(payload)
            record = {'schema': self.SCHEMA_VERSION, 'folder': self._identity,
                      'namespace': self.namespace, 'inventory': inventory,
                      'payload': _encode(payload, grids, {}, shared), 'grids': grids}
            if shared.values:
                # Earlier releases reject this version and rebuild their own.
                record['schema'] = self.SHARED_SCHEMA_VERSION
                record['shared'] = shared.values
            self.cache_root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.cache_root,
                                             suffix='.tmp', delete=False) as handle:
                temporary = Path(handle.name)
                # dumps uses the C encoder; dump streams many small Python writes.
                try:
                    serialized = json.dumps(record, ensure_ascii=False)
                except MemoryError:
                    json.dump(record, handle, ensure_ascii=False)
                else:
                    handle.write(serialized)
            os.replace(temporary, self.path)
            # The next check in this process reads what it has just written.
            self._remember(_signature(self.path), inventory, payload)
        except (OSError, TypeError, ValueError, RecursionError):
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
