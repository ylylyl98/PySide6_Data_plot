"""Show what each CSV of a sample is and which images it would get. Reads only.

``python -m core.measurement_review <sample folder> [...]`` prints for every
file its type and what says so, whether it is measured to the end, what the
automatic PL and SHG output would save or why it would not, and which results
exist already. ``--below`` takes every sample folder inside the given folders,
``--since 2026-12-01`` leaves out what was measured earlier.
Nothing is written, moved or registered.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path

from core import drr_run_records as run_records
from core import measurement_kind as kinds
from core.measurement_kind import BACKGROUND, PL, REF, SHG
from core.pl_completion import ERRORS

_RAW_FOLDERS = "motion_sweep", "PL", "REF"


@dataclass
class Finding:
    """What is known about one CSV."""
    path: Path
    kind: str = ""
    save: bool = False
    measured: float = 0.
    lines: list = field(default_factory=list)   # (heading, text)

    def add(self, heading, text):
        self.lines.append((heading, str(text)))


@dataclass
class Folder:
    root: Path
    csvs: tuple = ()          # (path, size, mtime_ns)
    records: list = field(default_factory=list)
    runs: dict = field(default_factory=dict)      # path -> run id in the event log
    logged: set = field(default_factory=set)      # ids of the runs whose event log names files
    items: dict = field(default_factory=dict)     # complete captures of the DR/R catalog
    reasons: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)
    growing: bool = False                         # a log was written to while it was read
    recheck: float | None = None                  # when an unchanged file may count as complete


def list_folder(folder) -> tuple:
    """The sample folder, its CSVs and its records. Opens no file, so it can tell whether anything changed."""
    from core.drr_quick_review import review_inventory
    from core.sample_folder import sample_root
    root = sample_root(folder)
    if root.name.casefold() == "motion_sweep":
        root = root.parent
    csvs, logs = review_inventory(str(root))
    known, extra = {p for p, *_ in csvs}, []
    records = {p: (p, *rest) for p, *rest in logs}
    for name in _RAW_FOLDERS:
        try:
            with os.scandir(root / name) as entries:
                for entry in entries:
                    path, lower = Path(entry.path), entry.name.lower()
                    if lower.endswith(".csv") and path not in known and entry.is_file():
                        info = entry.stat()
                        extra.append((path, info.st_size, info.st_mtime_ns))
                    elif lower.endswith((run_records.RUN_SUFFIX, ".experiment.events.jsonl")):
                        info = entry.stat()
                        records.setdefault(path, (path, info.st_size, info.st_mtime_ns))
        except (FileNotFoundError, NotADirectoryError):
            continue
    return root, tuple(csvs) + tuple(sorted(extra)), logs, tuple(records.values())


def open_folder(folder, listed=None) -> Folder:
    """Read the records of one sample once. ``listed`` is what :func:`list_folder` just returned."""
    from core.drr_quick_review import LogChanged, _read_log, review_catalog
    root, csvs, logs, records = listed or list_folder(folder)
    found = Folder(root, csvs)
    latest = {}
    for item in records:
        try:
            if item[0].name.lower().endswith(run_records.RUN_SUFFIX):
                if (record := kinds.read_record(*item)) is not None:
                    found.records.append(record)
            elif item[0].name.lower().endswith(".experiment.events.jsonl"):
                for path, capture in _read_log(*item):
                    found.logged.add(str(capture.run[1]))
                    if capture.start >= latest.get(path, 0.):
                        latest[path], found.runs[path] = capture.start, str(capture.run[1])
        except LogChanged:
            found.growing = True
        except (OSError, TypeError, AttributeError, *ERRORS) as exc:
            found.problems.append(f"{item[0].name} cannot be read: {exc}")
    try:
        review = review_catalog(str(root), (csvs, logs))
        found.items, found.recheck = review.snapshot[1], review.recheck
        found.reasons = {root / name: text for name, text in review.skipped}
    except LogChanged:
        found.growing = True
    except (OSError, ValueError) as exc:
        found.problems.append(f"The acquisition logs cannot be used: {exc}")
    return found


def _existing(folder: Folder):
    """Relative names of the CSVs that have PL, SHG and DR/R results, with the time of the newest."""
    from core.drr_sources import _read_all_drr_metadata
    from core.pl_sources import discover_pl_processing_status
    from core.shg_history import scan_shg_history
    names = [p.relative_to(folder.root).as_posix() for p, *_ in folder.csvs]
    results = {}
    for label, times in ((PL, discover_pl_processing_status(folder.root, names)),
                         (SHG, scan_shg_history(folder.root, names).processed_at)):
        for name, stamp in times.items():
            results.setdefault(name.casefold(), []).append(f"{label} ({stamp[:16].replace('T', ' ')})")
    for recipe in _read_all_drr_metadata(folder.root, require_drr_operation=True)[1]:
        for name in recipe.measurement_files:
            texts = results.setdefault(str(name).replace("\\", "/").casefold(), [])
            if "DR/R" not in texts:
                texts.append("DR/R")
    return results


def _measured(folder, path, record, finding):
    from core.pl_completion import gate_sweep
    state = gate_sweep(path, folder.items.get(path), folder.reasons.get(path, ""), record, folder.records, folder.logged)
    finding.add("Measured", ("yes, " if state.ready else "no. ") + state.text)
    return state


def _review_pl(folder, finding, kind):
    """The first reason against an automatic PL map, or what it would show."""
    from core.data_io import load_pl_cube
    path = finding.path
    record = kinds.record_of(path, folder.records, folder.runs.get(path, ""))
    if not _measured(folder, path, record, finding).ready:
        return "It is not confirmed as one complete gate sweep."
    if why := kinds.unattended_pl(path, kind, record):
        return why
    try:
        cube = load_pl_cube(str(folder.root), path.relative_to(folder.root).as_posix())
    except ERRORS as exc:
        return f"The PL page cannot load it: {exc}"
    unit = f" ({cube.gate_unit})" if cube.gate_unit and cube.gate_unit not in cube.gate_label else ""
    finding.add("Map", f"photon energy against {cube.gate_label}{unit}, {cube.Z.shape[0]} × {cube.Z.shape[1]}")
    return ""


def _span(pair):
    return f"{pair[0]:g}–{pair[1]:g}"


def _review_shg(finding, kind, record):
    from core.shg import load_shg_sweep_csv
    from core.shg_auto import analyze
    from core.shg_completion import completion
    path, motion = finding.path, kind.motion
    state = completion(path, record, motion)
    finding.add("Measured", ("yes. " if state.ready else "no. ") + state.text)
    if state.note:
        finding.add("Note", f"The image would say: {state.note}.")
    if not state.ready:
        return "It is not measured to the end."
    try:
        found = analyze(load_shg_sweep_csv(str(path.parent), path.name), kind.excitation_nm / 2, path.name)
    except ERRORS as exc:
        return f"It cannot be processed: {exc}"
    window, fit = found.window, found.fit
    finding.add("Excitation", f"{kind.excitation_nm:g} nm ({kind.excitation_from}), SHG expected at {kind.excitation_nm / 2:g} nm")
    finding.add("Window", f"{_span(window.gate)} nm ({window.gate[1] - window.gate[0]:.1f} nm wide), background "
                          f"{_span(window.left)} and {_span(window.right)} nm, used: {window.sides}. {window.message}"
                          + (f" FWHM {window.fwhm_nm:g} nm, signal to noise {window.snr:g}." if window.found else ""))
    finding.add("Lobes", found.multiplier.message)
    finding.add("Spikes", f"{int(found.result.cosmic_pixels_removed.sum())} points replaced")
    if fit is None:
        finding.add("Angle", "none. " + found.problem)
        return ""
    finding.add("Angle", f"xc {fit.x_center_deg:.3f} ± {fit.x_center_uncertainty_deg:.3f}°, R² {fit.r_squared:.3f}, over all angles. "
                         f"Other windows and backgrounds move it by up to {fit.window_uncertainty_deg or 0.:.3f}°, which the error includes. "
                          f"First maximum at a motor angle of {fit.x_center_deg / found.multiplier.value:.3f}°")
    return ""


def review_file(folder: Folder, path, existing=None) -> Finding:
    """Everything about one CSV. An unreadable file is reported and never ends the list."""
    finding = Finding(path)
    record = kinds.record_of(path, folder.records, folder.runs.get(path, ""))
    capture = folder.items.get(path)
    finding.measured = (capture.start if capture is not None and capture.run else None) or (
        record.run.started if record is not None else None) or path.stat().st_mtime
    try:
        kind = kinds.classify(path, record, [p for p, *_ in folder.csvs if p.parent == path.parent])
    except ERRORS as exc:
        kind = kinds.Kind(kinds.UNKNOWN, "", f"It cannot be read: {exc}")
    finding.kind = kind.kind
    finding.add("Type", kind.kind + (f" ({kind.basis})" if kind.basis else ""))
    finding.add("Record", f"{record.run.record[0].name}, {record.run.status or 'no status'}" if record is not None else "none found")
    if kind.kind == PL and kind.excitation_nm:
        finding.add("Excitation", f"{kind.excitation_nm:g} nm ({kind.excitation_from})")
    why = kind.problem
    if kind.kind == PL and not why:
        why = _review_pl(folder, finding, kind)
        finding.save = not why
        result = "PL maps, Linear and Log"
    elif kind.kind == PL:
        _measured(folder, path, record, finding)
    elif kind.kind == SHG and not why:
        why = _review_shg(finding, kind, record)
        finding.save = not why
        result = "SHG angle and polar images"
    elif kind.kind == REF:
        result = "nothing new, DR/R handles reflection"
    elif kind.kind == BACKGROUND:
        result = "nothing, it is a background"
    else:
        result, why = "", why or "There is no automatic image for this type."
    finding.add("Automatic", f"no. {why}" if why else ("yes, " if finding.save else "") + result)
    for note in kind.notes:
        finding.add("Note", note)
    if existing:
        finding.add("Results so far", ", ".join(existing))
    return finding


def _begins(record):
    return datetime.fromtimestamp(record.run.started).strftime("%Y-%m-%d %H:%M") if record.run.started else "?"


def report(folder, since=0.):
    """Lines about one sample folder. The last item is the Counter of its summary."""
    opened = open_folder(folder)
    counts = Counter()
    yield f"Folder: {opened.root}"
    for problem in opened.problems:
        yield f"  Problem: {problem}"
    if opened.growing:
        yield "  A measurement is writing to its log now. Look again when it has ended."
    try:
        existing = _existing(opened)
    except (OSError, *ERRORS) as exc:
        existing = {}
        yield f"  Problem: saved results cannot be read: {exc}"
    findings = []
    for path, *_ in opened.csvs:
        name = path.relative_to(opened.root).as_posix()
        try:
            finding = review_file(opened, path, existing.get(name.casefold()))
        except OSError as exc:
            yield f"  {name}: it cannot be opened now: {exc}"
            counts["could not be opened"] += 1
            continue
        if finding.measured >= since:
            findings.append((name, finding))
    for name, finding in sorted(findings, key=lambda x: (x[1].measured, x[0])):
        yield f"  {name}"
        yield f"    Time: {datetime.fromtimestamp(finding.measured):%Y-%m-%d %H:%M}"
        for heading, text in finding.lines:
            yield f"    {heading}: {text}"
        counts[f"{finding.kind}, {'an image would be saved' if finding.save else 'no automatic image'}"] += 1
    here = {run_records.file_key(p) for p, *_ in opened.csvs}
    names = {run_records.file_key(p.name) for p, *_ in opened.csvs}
    for record in sorted(opened.records, key=lambda r: r.run.started or 0.):
        if (record.run.started or since) < since:
            continue
        gone = [text for text, key, name in record.listed if (key not in here if key else name not in names)]
        if gone or not record.listed:
            yield (f"  Record {record.run.record[0].name} ({_begins(record)}, {record.run.status or 'no status'}): "
                   + (f"{len(gone)} of {len(record.listed)} listed CSV files are not here: {', '.join(gone[:4])}"
                      + (" …" if len(gone) > 4 else "") if gone else "it lists no CSV file."))
            counts["records with missing files" if gone else "records without files"] += 1
    yield counts


def samples_below(parent):
    """Folders directly inside ``parent`` that hold raw data."""
    def raw(folder):
        try:
            with os.scandir(folder) as entries:
                return any(e.name.casefold() in ("initial data", "motion_sweep") and e.is_dir()
                           or e.name.lower().endswith((".csv", run_records.RUN_SUFFIX)) for e in entries)
        except OSError:
            return False
    with os.scandir(parent) as entries:
        return sorted(Path(e.path) for e in entries if e.is_dir(follow_symlinks=False) and raw(e.path))


def main(arguments=None):
    import argparse
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m core.measurement_review",
        description="Show the type of every CSV, whether it is complete and which PL or SHG images it would get. Reads only.")
    parser.add_argument("folders", nargs="+", help="sample folder, or its Initial Data or motion_sweep folder")
    parser.add_argument("--below", action="store_true", help="take every sample folder directly inside the given folders")
    parser.add_argument("--since", type=lambda x: datetime.fromisoformat(x).timestamp(), default=0., metavar="DATE",
                        help="leave out what was measured before this date, such as 2026-12-01")
    options = parser.parse_args(arguments)
    total = Counter()
    folders = [x for f in options.folders for x in samples_below(f)] if options.below else options.folders
    for folder in folders:
        if not Path(folder).is_dir():
            print(f"Folder: {folder}\n  Problem: it is not available.")
            continue
        try:
            for line in report(folder, options.since):
                if isinstance(line, Counter):
                    total += line
                else:
                    print(line, flush=True)
        except OSError as exc:
            print(f"  Problem: {exc}")
    print("Summary")
    for text, count in sorted(total.items()):
        print(f"  {count:5} {text}")


if __name__ == "__main__":
    main()
