"""What the acquisition recorded about a gate map, beside its table or for the same sample."""
from datetime import datetime
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re

_SUFFIX = ".experiment.metadata.json"
_META = "_pairs.meta.txt"
_RATIO = re.compile(r"(?<![a-z0-9])(?:lever[ _-]?arm[ _-]?)?ratio[\"']?\s*[:=]\s*[\"']?(\d+(?:\.\d+)?)", re.I)
_NEAREST = 40   # records or sweeps of a sample that are opened at most
RATIO_SOURCES = dict(record="From the record of this scan", table="From the doping and E-field of this scan",
                     sample="From another scan of this sample", sweep="From a doping or E-field sweep of this sample")


def _positive(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _name(path):
    return str(path).replace("\\", "/").rsplit("/", 1)[-1].casefold()


def _seconds(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo else None
    except ValueError:
        return None


@lru_cache(maxsize=512)
def _record(path, _size, _mtime):
    """The few values used here. A whole record holds a line for every file and point."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    requested = settings.get("requested") if isinstance(settings.get("requested"), dict) else {}
    files = data.get("files") if isinstance(data.get("files"), list) else []
    device = data.get("device") if isinstance(data.get("device"), dict) else {}
    sample = next((v for v in (requested.get("sample"), data.get("device_id"), device.get("device_id"))
                   if isinstance(v, str) and v.strip()), "")
    conditions = [c for c in (requested, data.get("conditions")) if isinstance(c, dict)]
    return dict(type=str(data.get("experiment_type") or ""), ratio=_positive(requested.get("ratio")),
                files=frozenset(_name(f["path"]) for f in files if isinstance(f, dict) and f.get("path")),
                sample=sample.strip(), base=_name(requested.get("base_name") or ""),
                started=_seconds(data.get("started_utc") or data.get("started_at")),
                finished=_seconds(data.get("completed_utc") or data.get("completed_at")),
                temperature=_condition(conditions, ("temperature", "temperature_k", "sample_temperature", "sample_temperature_k")),
                laser=_condition(conditions, ("laser_nm", "laser_wavelength_nm", "excitation_nm", "excitation_wavelength_nm"), text=True),
                field=_condition(conditions, ("field_t", "magnetic_field", "magnetic_field_t", "b_field", "b_field_t")))


def _condition(groups, names, *, text=False):
    for group in groups:
        for key, value in group.items():
            if str(key).casefold() in names:
                value = value.get("value") if isinstance(value, dict) else value
                if text and isinstance(value, str):
                    value = _positive(value)  # Some records hold the wavelength as text.
                if type(value) in (int, float) and math.isfinite(value):
                    return float(value)
    return None


def _read(entry):
    try:
        return _record(*entry)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None  # Locked or half written. The next look tries again.


def _listing(folder):
    """(records, tables) as (path, size, mtime_ns) in one folder, and its subfolders."""
    records, tables, folders = [], [], []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    name = entry.name.casefold()
                    if entry.is_dir():
                        folders.append(entry.path)
                    elif not name.startswith("."):
                        kind = records if name.endswith(_SUFFIX) else tables if name.endswith(".csv") else None
                        if kind is not None:
                            stat = entry.stat()
                            kind.append((entry.path, stat.st_size, stat.st_mtime_ns))
                except OSError:
                    continue
    except OSError:
        pass
    return records, tables, folders


def _by_time(entries, written):
    return sorted(entries, key=lambda item: (abs(item[2] - written), item[0]))


def record_of(path):
    """The record that lists this table, or {}."""
    path = Path(path)
    try:
        written = path.stat().st_mtime_ns
    except OSError:
        return {}
    for entry in _by_time(_listing(path.parent)[0], written)[:100]:  # The nearest in time first. It is usually the one.
        found = _read(entry)
        if found and path.name.casefold() in found["files"]:
            return found
    return {}


def recorded_ratio(path):
    """The lever-arm ratio that the acquisition used for this table, or None."""
    return record_of(path).get("ratio")


def plain_sample(name):
    """YZ900 for a name such as $YZ900MEGASWEEP$."""
    name = str(name).strip().strip("$")
    return re.sub(r"(?i)(?<=[^\s_-])[\s_-]*megasweep$", "", name)


def sample_of(path):
    """The sample at the start of a file name."""
    return plain_sample(re.split(r"[~_\s]", Path(path).stem, maxsplit=1)[0]).casefold()


def _sample_folder(path):
    sample = sample_of(path)
    for known in (str, plain_sample):  # A folder YZ900 goes before one named YZ900MEGASWEEP inside it.
        for folder in path.parents:
            if known(folder.name).casefold() == sample:
                return folder
    return path.parent.parent if (path.parent.parent / "Initial Data").is_dir() else path.parent


def _pairs_ratio(path):
    """The ratio in the settings file that the acquisition writes when a scan starts."""
    from core.megasweep.scan_table import scan_key
    try:
        for item in path.parent.iterdir():
            if (item.name.casefold().endswith(_META)
                    and scan_key(item.name[:-len(_META)]) == scan_key(path.name)):
                with item.open(encoding="utf-8-sig", errors="replace") as stream:
                    match = _RATIO.search(stream.read(1 << 16))
                if match and (ratio := _positive(match[1])):
                    return ratio
    except OSError:
        pass
    return None


def _table_ratio(peek):
    """The ratio between the gates and the doping and E-field written beside them."""
    from core.megasweep.axis_names import classify_axis_role, normalize_axis_name
    names = {}
    for name in peek.columns:
        if "set" in normalize_axis_name(name):
            names.setdefault(classify_axis_role(name), name)
    if not {"tg", "bg", "doping", "efield"} <= names.keys():
        return None
    ratios = []
    for tg, bg, doping, efield in peek.numbers(*(names[k] for k in ("tg", "bg", "doping", "efield"))):
        # Only D = TG + r BG with E = TG - r BG is the definition used in the records.
        if abs(bg) > .5 and abs(doping + efield - 2 * tg) < 2e-3:
            ratios.append((doping - efield) / (2 * bg))
    if not ratios or max(ratios) - min(ratios) > .01:
        return None
    return _positive(round(sum(ratios) / len(ratios), 3))


def find_ratio(path):
    """(ratio, where it is from), or (None, ""). Nobody's default is ever returned."""
    from core.megasweep.scan_table import Peek, line_ratio, scan_key
    path = Path(path)
    if ratio := recorded_ratio(path) or _pairs_ratio(path):
        return ratio, "record"
    try:
        written, own = path.stat().st_mtime_ns, Peek(path)
    except (OSError, ValueError):
        return None, ""
    if ratio := _table_ratio(own):
        return ratio, "table"
    # Renamed tables and scans in progress are not listed. Time or the planned name connects them.
    begun = None
    if "started_at" in own.columns and own.rows:
        begun = _seconds(own.rows[0][own.columns.index("started_at")])
    sample, folder = sample_of(path), _sample_folder(path)
    records, tables, pending = [], [], [str(folder)]
    from core.megasweep_catalog import _allowed_directory
    while pending:
        found = _listing(pending.pop())
        records += found[0]
        tables += found[1]
        pending += [p for p in found[2] if _allowed_directory(Path(p).name)]
    others = []
    for entry in _by_time(records, written)[:_NEAREST]:
        found = _read(entry)
        if not found or not found["ratio"]:
            continue
        named = {sample_of(name) for name in found["files"]}
        if plain_sample(found["sample"]).casefold() != sample if found["sample"] else named and sample not in named:
            continue
        if (Path(entry[0]).parent == path.parent and not found["files"]
                and (found["base"] and scan_key(found["base"]) in scan_key(path.name)
                     or begun and found["started"] and found["started"] - 5 <= begun <= (found["finished"] or math.inf) + 5)):
            return found["ratio"], "record"
        if found["ratio"] != 1:  # In another scan this can be a value that nobody set.
            others.append(found["ratio"])
    if others:
        return others[0], "sample"
    for entry in _by_time([t for t in tables if Path(t[0]) != path and sample_of(t[0]) == sample], written)[:_NEAREST]:
        try:
            if ratio := line_ratio(Peek(entry[0])):
                return ratio, "sweep"
        except (OSError, ValueError):
            continue
    return None, ""


def laser_of(path):
    """The laser wavelength (nm) in the record or the name of a scan, or None."""
    from core.measurement_kind import light_in_name
    # "~760nm_0.1sx20~" is the center of the spectrometer.
    named = light_in_name(re.sub(r"~\d+(?:\.\d+)?nm(?=_\d+(?:[.p]\d+)?sx\d+)", "~", Path(path).name))
    return record_of(path).get("laser") or (named[0] if named else None)


def reflection_hint(path):
    """Why a scan that was opened as PL may be reflection, or "". The rule of :mod:`core.measurement_kind` for 2-D scans."""
    from core.drr_quick_review import _kind
    from core.drr_reference_match import headers_apart, names_apart
    from core.megasweep_catalog import _allowed_directory
    path = Path(path)
    if laser_of(path):
        return ""
    sample, tables, pending = sample_of(path), [], [str(_sample_folder(path))]
    while pending:
        found = _listing(pending.pop())
        tables += [t for t in found[1] if _kind(Path(t[0])) in ("bn", "p", "n") and sample_of(t[0]) == sample]
        pending += [p for p in found[2] if _allowed_directory(Path(p).name)]
    try:
        written = path.stat().st_mtime_ns
    except OSError:
        return ""
    for entry in _by_time(tables, written)[:_NEAREST]:
        pair = (((str(path),), (str(entry[0]),)),)
        if not names_apart(pair, complete=False) and not headers_apart(path.parent, pair, complete=False):
            return f"May be reflection: no laser wavelength, and {Path(entry[0]).name} fits as background"
    return ""


def detector(name):
    """Detector and center wavelength as the reports name them."""
    from core.report import acquisition
    from core.report.gate_maps import center_wavelength
    name = _name(name) if "/" in str(name) or "\\" in str(name) else str(name)
    return acquisition.label({**acquisition.shared([name]), **center_wavelength([name])})


def scan_conditions(path):
    """Sample, point, detector and, only if recorded, temperature and field of a scan, ready to print."""
    from core.report.catalog import _conditions
    name = Path(path).name
    named, record = _conditions(name, "megasweep"), record_of(path)
    sample = named["device"] or plain_sample(record.get("sample", "") or (Path(name).stem.split("~")[0] if "~" in name else ""))

    def recorded(key, unit):
        value = record.get(key)
        return named[key] or (f"{value:g} {unit}" if value is not None else "")
    return dict(sample=sample, point=named["position"], detector=detector(name),
                temperature=recorded("temperature", "K"), field=recorded("field", "T"))
