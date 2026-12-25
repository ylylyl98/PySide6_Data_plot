"""What the acquisition recorded about a gate map beside its table."""
import json
import math
from pathlib import Path

_SUFFIX = ".experiment.metadata.json"
_CANDIDATES = 5  # A record is written right after its tables. A folder can hold hundreds of them.


def recorded_ratio(path):
    """The lever-arm ratio that the acquisition used for this table, or None."""
    path = Path(path)
    name = path.name.casefold()
    try:
        written = path.stat().st_mtime
        records = sorted((abs(p.stat().st_mtime - written), str(p)) for p in path.parent.iterdir()
                         if p.name.casefold().endswith(_SUFFIX) and not p.name.startswith("."))
    except OSError:
        return None
    for _, record in records[:_CANDIDATES]:
        try:
            data = json.loads(Path(record).read_text(encoding="utf-8-sig"))
            files = [str(item["path"]).replace("\\", "/").rsplit("/", 1)[-1].casefold() for item in data["files"]]
            if name not in files:
                continue
            ratio = float(data["settings"]["requested"]["ratio"])
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            continue
        return ratio if math.isfinite(ratio) and ratio > 0 else None
    return None
