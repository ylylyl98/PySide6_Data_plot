"""Per-source MCD window history, independent of the current recommendations."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

from core.resolved_paths import resolve_path
from core.source_identity import SourceIdentityIndex


def _window_key(value):
    try:
        center, width = float(value['center_ev']), float(value['width_mev'])
        if math.isfinite(center) and math.isfinite(width) and width > 0:
            return round(center, 9), round(width, 6)
    except (KeyError, TypeError, ValueError):
        pass
    return None


def _read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def _read_history(path):
    # The picker only needs the fields shared with the processing-status scan.
    from core.mcd_catalog import read_history_settings
    try:
        return read_history_settings(path) or {}
    except (OSError, ValueError, UnicodeError):
        return {}


def _history_paths(directory):
    from core.load_cancellation import check_load_cancelled

    check_load_cancelled()
    if directory.is_dir():
        for path in directory.rglob('*_MCD_settings*.json'):
            check_load_cancelled()
            if not any(part.startswith('.staging-') for part in path.parts):
                yield path


def _history_identity_fields(payload):
    descriptors = payload.get('sources', [])
    descriptor = next((d for d in descriptors if isinstance(d, dict)
                       and str(d.get('role', '')).casefold() == 'measurement'), {}) if isinstance(descriptors, list) else {}
    return dict(
        relative_path=payload.get('source_relative_path', descriptor.get('source_relative_path', '')),
        path=payload.get('source_path', descriptor.get('source_path', '')),
        legacy_name=payload.get('source_file', descriptor.get('filename', '')),
    )


def _history_windows(payload):
    windows = payload.get('windows', [])
    windows = [windows] if isinstance(windows, dict) else windows if isinstance(windows, list) else []
    return [payload.get('mcd_b', {}), *windows]


def _history_stamp(payload, path):
    try:
        return payload.get('created_utc') or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    except OSError:
        return None


def discover_center_history_status(root, sources, listed_sources, *, extra_roots=()):
    """Find the latest saved window per source by scanning each history root once."""
    root = Path(root)
    source_names = {str(source).replace('\\', '/'): source for source in sources}
    sources = set(source_names)
    listed_sources = tuple(listed_sources)
    identities = SourceIdentityIndex(root, listed_sources)
    # A borrowed sweep participates in legacy basename matching only for its
    # own lookup, as in read_center_history. It must not affect other sweeps.
    extras = sources.difference(listed_sources)
    extra_identities = SourceIdentityIndex(root, tuple(extras))
    extras_by_path = {}
    for source in extras:
        extras_by_path.setdefault(source.strip().casefold(), []).append(source)
    scopes = {root / 'Processed Data' / 'MCD': sources}
    for source in sources:
        directory = (root / source).parent / 'Processed Data' / 'MCD'
        scopes.setdefault(directory, set()).add(source)
    for directory in extra_roots:
        if directory:
            scopes[Path(directory)] = sources

    status = {}
    records = {}
    for directory, eligible in scopes.items():
        for path in _history_paths(directory):
            identity = resolve_path(path)
            if identity not in records:
                payload = _read_history(path)
                record = None
                if str(payload.get('workflow', '')).casefold() == 'mcd' and any(
                    _window_key(window) is not None for window in _history_windows(payload)
                ):
                    stamp = _history_stamp(payload, path)
                    if stamp is not None:
                        record = _history_identity_fields(payload), str(stamp)
                records[identity] = record
            record = records[identity]
            if record is None:
                continue
            fields, stamp = record
            matched, ambiguous = identities.match(**fields)
            if matched in eligible:
                name = source_names[matched]
                status[name] = max(status.get(name, ''), stamp)
            if not extras or ambiguous:
                continue
            extra, candidates = extra_identities.match(**fields)
            if extra is not None:
                candidates = extras_by_path[extra.strip().casefold()]
            for source in candidates:
                if source not in eligible:
                    continue
                # Validate against only the matching listed source and this
                # borrowed source, preserving the single-source lookup rules.
                names = (source,) if matched is None else (matched, source)
                if SourceIdentityIndex(root, names).match(**fields)[0] == source:
                    name = source_names[source]
                    status[name] = max(status.get(name, ''), stamp)
    return status


def read_center_history(root, source, *, extra_roots=()):
    """Read every matching formally saved window off the UI thread."""
    from core.mcd_catalog import list_mcd_csv_files
    root = Path(root)
    source = str(source).replace('\\', '/')
    sources = list_mcd_csv_files(str(root))
    if source not in sources:
        sources.append(source)
    identities = SourceIdentityIndex(root, sources)
    found = {}

    def add(value, stamp, evidence, count=1):
        key = _window_key(value)
        if key is None:
            return
        row = found.setdefault(key, {'center_ev': key[0], 'width_mev': key[1],
                                     'last_used': '', 'uses': 0, 'records': []})
        if evidence in row['records']:
            return
        row['records'].append(evidence)
        row['uses'] += count
        row['last_used'] = max(row['last_used'], str(stamp))

    roots = [root / 'Processed Data' / 'MCD', (root / source).parent / 'Processed Data' / 'MCD',
             *[Path(p) for p in extra_roots if p]]
    seen = set()
    for directory in roots:
        for path in _history_paths(directory):
            identity = str(path.resolve()).casefold()
            if identity in seen:
                continue
            seen.add(identity)
            payload = _read_json(path)
            if str(payload.get('workflow', '')).casefold() != 'mcd':
                continue
            if identities.match(**_history_identity_fields(payload))[0] != source:
                continue
            stamp = _history_stamp(payload, path)
            if stamp is None:
                continue
            for window in _history_windows(payload):
                add(window, stamp, str(path))
    return sorted(found.values(), key=lambda row: (row['center_ev'], row['width_mev']))


def merge_center_candidates(recommendations, history):
    """Preserve H/R identity and merge coincident energy/width markers."""
    output = [dict(item) for item in recommendations]
    for item in output:
        if item.get('kind') == 'window':
            item['display_id'] = 'R' + str(item.get('label', item.get('display_id', '')))
    for number, record in enumerate(sorted(history, key=lambda r: (r['center_ev'], r['width_mev'])), 1):
        key = _window_key(record)
        if key is None:
            continue
        item = next((item for item in output if item.get('kind') == 'window' and _window_key(item) == key), None)
        if item is None:
            item = {'id': f'history-{key[0]:.9f}-{key[1]:.6f}', 'domain': 'mcd', 'source': 'MCD history',
                    'kind': 'window', 'center_ev': key[0], 'energy_ev': key[0], 'width_mev': key[1],
                    'recommended': False}
            output.append(item)
            item['display_id'] = f'H{number}'
        else:
            item['display_id'] = f'H{number}/{item["display_id"]}'
        item['history'] = dict(record)
    return output
