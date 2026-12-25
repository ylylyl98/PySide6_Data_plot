"""The scans an experiment was asked for, read from its own record.

The record stores the planned points as a list of rows or as a table of columns
that are each compressed in one of five ways. Any value can also be a reference
to another place of the same record. A column that cannot be read is named in
``Plan.problem``. Its content is never guessed.

``python -m core.drr_run_plan <record.experiment.metadata.json>`` prints what is
read from a real record and which scans can be saved now. It changes nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import unicodedata

MAX_POINTS = 1_000_000


@dataclass(frozen=True)
class Planned:
    label: str  # condition in the filename
    points: int

    def names(self, path):
        """Whether a filename holds this condition, "=-1" not being "=-12"."""
        label, name = _plain(self.label), _plain(Path(path).stem)
        return bool(label) and f"_{label}_" in f"_{name}_"


@dataclass(frozen=True)
class Plan:
    scans: tuple = ()   # Planned scans in their order. Empty if the record does not tell them.
    problem: str = ""   # why there are none

    def scan(self, path, index):
        """The planned scan of one file, measured as number ``index`` of its run, or None if that is not certain."""
        named = [x for x in self.scans if x.names(path)]
        if len({x.points for x in named}) == 1:
            return named[0]
        return self.scans[index] if index < len(self.scans) and self.scans[index] in named else None


NO_SCHEDULE = "the record holds no planned points (acquisition_schedule)"


class Unreadable(ValueError):
    """A part of the record that is missing or stored in an unknown way."""


def _plain(text):
    return re.sub(r"\s+", "_", unicodedata.normalize("NFC", str(text)).strip()).replace("\u2212", "-").casefold()


class Schedule:
    """The stored schedule of one record, with its references followed."""

    def __init__(self, data):
        self._data, self._followed = data, {}
        try:
            schedule = self.follow(self.follow(self.follow(self.follow(data["settings"])["requested"])["executed_plan"])
                                   ["acquisition_schedule"])
        except (KeyError, TypeError):
            schedule = None
        if not schedule:
            raise Unreadable(NO_SCHEDULE)
        self.rows, self.columns = None, {}
        table = self.follow(schedule.get("$table")) if isinstance(schedule, dict) else None
        if isinstance(table, dict) and isinstance(table.get("columns"), dict) and type(table.get("count")) is int:
            self.columns, self.count = table["columns"], table["count"]
        elif isinstance(schedule, list):
            self.rows, self.count = [self.follow(x) for x in schedule], len(schedule)
            if not all(isinstance(x, dict) for x in self.rows):
                raise Unreadable("the planned points (acquisition_schedule) are stored in an unknown way")
        else:
            raise Unreadable("the planned points (acquisition_schedule) are stored in an unknown way")
        if not 0 < self.count <= MAX_POINTS:
            raise Unreadable(f"the record plans {self.count} points")

    def follow(self, value, seen=()):
        """The value itself, or the one its reference leads to inside this record."""
        if not isinstance(value, dict) or "$ref" not in value:
            return value
        ref = value["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/") or len(value) != 1:
            raise Unreadable(f"reference {ref!r} does not lead into this record")
        if ref in seen or len(seen) > 50:
            raise Unreadable(f"reference {ref} leads in a circle")
        if ref not in self._followed:
            seen, found = (*seen, ref), self._data
            for part in ref[2:].split("/"):
                part, found = part.replace("~1", "/").replace("~0", "~"), self.follow(found, seen)
                try:
                    if isinstance(found, list) and not part.isdecimal():
                        raise KeyError(part)
                    found = found[int(part)] if isinstance(found, list) else found[part]
                except (KeyError, IndexError, TypeError) as exc:
                    raise Unreadable(f"reference {ref} leads nowhere") from exc
            self._followed[ref] = self.follow(found, seen)
        return self._followed[ref]

    def text(self, value, seen=()):
        """One spelling of a value for comparisons, the same whether or not parts of it are references."""
        def plain(value, seen):
            if isinstance(value, dict) and "$ref" in value:
                ref = value["$ref"]
                if ref in seen:
                    raise Unreadable(f"reference {ref} leads in a circle")
                value, seen = self.follow(value), (*seen, ref)
            if isinstance(value, dict):
                return {key: plain(x, seen) for key, x in value.items()}
            return [plain(x, seen) for x in value] if isinstance(value, list) else value
        return json.dumps(plain(value, seen), sort_keys=True)

    def _expand(self, column, name):
        """Every value of one stored column."""
        column = self.follow(column)
        kind = column.get("kind") if isinstance(column, dict) else None
        count = self.count
        try:
            if kind == "constant":
                values = [column["value"]] * count
            elif kind == "values":
                values = self.follow(column["values"])
            elif kind == "runs":
                runs = self.follow(column["runs"])
                if sum(number for number, _ in runs) != count:
                    raise Unreadable(f"column {name} does not hold {count} values")
                values = [value for number, value in runs for _ in range(number)]
            elif kind == "dictionary":
                known, indices = self.follow(column["values"]), self.follow(column["indices"])
                if any(type(i) is not int or not 0 <= i < len(known) for i in indices):
                    raise Unreadable(f"column {name} points outside its dictionary")
                values = [known[i] for i in indices]
            elif kind == "records":
                parts = {key: self._expand(part, f"{name}.{key}") for key, part in self.follow(column["columns"]).items()}
                values = [{key: part[i] for key, part in parts.items()} for i in range(count)]
            else:
                found = f"kind {kind!r}" if kind is not None else (
                    "keys " + ", ".join(sorted(map(str, column))[:8]) if isinstance(column, dict) else type(column).__name__)
                raise Unreadable(f"column {name} is stored in an unknown way ({found})")
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            if isinstance(exc, Unreadable):
                raise
            raise Unreadable(f"column {name} of kind {kind!r} is not complete") from exc
        if not isinstance(values, list) or len(values) != count:
            raise Unreadable(f"column {name} does not hold {count} values")
        return values

    def __contains__(self, name):
        return name in self.columns if self.rows is None else any(name in row for row in self.rows)

    def column(self, *names):
        """Every value of one column. Raises :class:`Unreadable` with its name."""
        name = ".".join(names)
        try:
            values, rest = self.rows, names
            if values is None:
                columns = self.columns
                for depth, part in enumerate(names):
                    if part not in columns:
                        raise Unreadable(f"column {name} is missing")
                    column = self.follow(columns[part])
                    if depth == len(names) - 1 or not isinstance(column, dict) or column.get("kind") != "records":
                        break
                    columns = self.follow(column.get("columns"))
                    if not isinstance(columns, dict):
                        raise Unreadable(f"column {'.'.join(names[:depth + 1])} of kind 'records' is not complete")
                # The same record at every point can be stored as one value.
                values, rest = self._expand(column, ".".join(names[:depth + 1])), names[depth + 1:]
            values = [self.follow(x) for x in values]
            for key in rest:
                if not all(isinstance(x, dict) and key in x for x in values):
                    raise Unreadable(f"column {name} is missing")
                values = [self.follow(x[key]) for x in values]
        except Unreadable as exc:
            raise exc if str(exc).startswith("column") else Unreadable(f"column {name}: {exc}") from exc
        return values

    def stored(self):
        """(name, stored kind, whether it can be read) of every column of a table."""
        def walk(columns, before):
            for key, column in columns.items():
                names, kind, readable = (*before, key), "?", True
                try:
                    column = self.follow(column)
                    kind = str(column.get("kind")) if isinstance(column, dict) else type(column).__name__
                    if kind == "records" and isinstance(self.follow(column.get("columns")), dict):
                        yield from walk(self.follow(column["columns"]), names)
                        continue
                    for value in self._expand(column, key):
                        self.follow(value)
                except Unreadable:
                    readable = False
                yield ".".join(names), kind, readable
        return tuple(walk(self.columns, ()))


def _whole(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or value < 1:
        raise Unreadable(f"{name} holds {value!r} instead of a number of points")
    return int(value)


# What the points of one file have in common. ``row.repeat`` stays 1 in repeats.
# Columns that count through the whole run, as ``seq_i`` does, are no part of it.
_SAME = ("row_i", "repeat_i", "ctx"), ("row_i", "repeat_i", "ctx", "loop_context_i")


def _scheduled(data):
    """The scans in the order of their first points, also if they take turns."""
    table = Schedule(data)
    labels, totals = table.column("row", "condition_label"), table.column("gate_point", "point_total")
    points, known = table.column("gate_point", "point_i"), {}

    def texts(name):
        # The rows of a list are kept, so one object is one id. Most points share their values.
        values = table.column(name)
        return [known[id(x)] if id(x) in known else known.setdefault(id(x), table.text(x)) for x in values], values
    columns = {name: texts(name) for name in dict.fromkeys(sum(_SAME, ())) if name == "row_i" or name in table}
    for names in _SAME:
        scans = {}
        for i, key in enumerate(zip(*(columns[name][0] for name in names if name in columns))):
            scans.setdefault(key, []).append(i)
        for members in scans.values():
            total = _whole(totals[members[0]], "column gate_point.point_total")
            if (len(members) != total or len({str(points[i]) for i in members}) != total
                    or len({str(labels[i]) for i in members}) != 1 or any(totals[i] != total for i in members)):
                break
        else:
            return tuple(Planned(str(labels[members[0]]), len(members)) for members in scans.values())
    raise Unreadable("its points cannot be divided into scans of point_total points")


def read_plan(data) -> Plan:
    try:
        return Plan(_scheduled(data))
    except Unreadable as exc:
        return Plan(problem=str(exc))


def report(path):
    """Lines about one record: how it is stored, its scans, and which can be saved now. Reads only."""
    from core import drr_run_records as records
    from core.drr_quick_review import review_catalog, review_inventory
    path = Path(path).resolve()
    info = path.stat()
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    run = records.read_run(path, info.st_size, info.st_mtime_ns)
    if run is None:
        yield "This is no experiment record."
        return
    plan = read_plan(data)
    yield f"Status: {run.status}"
    try:
        table = Schedule(data)
        if table.rows is not None:
            yield "  stored as a list of points"
        for name, kind, readable in table.stored():
            yield f"  column {name}: {kind}" + ("" if readable else "  NOT READABLE")
    except Unreadable:
        pass  # Named below.
    yield f"Plan: {len(plan.scans)} scans, {sum(x.points for x in plan.scans)} points" + (f". Problem: {plan.problem}" if plan.problem else "")
    folder = path.parent.parent if path.parent.name.casefold() == "initial data" else path.parent
    inventory = review_inventory(str(folder))
    review = review_catalog(str(folder), inventory)
    reasons, runs = dict(review.skipped), []
    for item in inventory[1]:
        if item[0].name.lower().endswith(records.RUN_SUFFIX):
            try:
                found = records.read_run(*item)
            except (OSError, ValueError):
                continue
            if found is not None:
                runs.append(run if item[0] == path else found)
    pairs = [x for x in inventory[1] if x[0].name.lower().endswith(records.PAIRS_SUFFIX)]
    measured = records.scans_of(run, runs, pairs)
    if not measured:
        yield "No pair record of two detectors was found beside it. Only the plan is shown."
        for number, scan in enumerate(plan.scans, 1):
            yield f"{number:3} {scan.label}: planned {scan.points}"
        return
    for number, scan in enumerate(plan.scans, 1):
        at = next((i for i, (file, _) in enumerate(measured) if plan.scan(file[0], i) == scan
                   and sum(x == scan for x in plan.scans[:number]) == 1 + sum(
                       plan.scan(f[0], j) == scan for j, (f, _) in enumerate(measured[:i]))), None)
        if at is None:
            yield f"{number:3} {scan.label}: planned {scan.points}, measured 0, save now: no (not begun)"
            continue
        file, found = measured[at]
        names = sorted(name for group in found.files for name in group) if found is not None else []
        files = [p for p, *_ in inventory[0] if p.parent == file[0].parent and records.file_key(p.name) in names]
        ready = len(files) == 2 and all(p in review.snapshot[1] for p in files)
        why = next((text for p in files if (text := reasons.get(p.relative_to(review.snapshot[0]).as_posix()))), "waiting for its files")
        yield (f"{number:3} {scan.label}: planned {scan.points}, measured {len(found.complete) if found is not None else 0}, "
               f"save now: {'yes' if ready else 'no (' + why.rstrip('.') + ')'}")


def main(arguments=None):
    import argparse
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Show the planned scans of an experiment record and which can be saved now. Reads only.")
    parser.add_argument("record", help="path of a *.experiment.metadata.json file")
    for line in report(parser.parse_args(arguments).record):
        print(line)


if __name__ == "__main__":
    main()
