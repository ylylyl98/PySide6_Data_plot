"""Captured, Widgets-free SHG load/fit/export transactions for native Quick.

The existing scientific functions remain the numerical authority.  Workers never
touch a figure or live GUI state, and history only sees complete export packages.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path


@dataclass(frozen=True)
class ShgRequest:
    folder: str
    mode: str
    sources: tuple[tuple[str, str], ...]
    settings: object
    fit_settings: object


@dataclass(frozen=True)
class ShgProducts:
    request: ShgRequest
    results: tuple
    fits: tuple
    twist: object
    fit_message: str
    signatures: tuple
    analyses: tuple = ()      # one Analysis for each result
    notes: tuple = ()         # one SourceNote for each result
    asked: ShgRequest | None = None  # the request before the automatic choices were filled in

    @property
    def scale(self):
        scales = {float(x.settings.angle_scale) for x in self.results}
        return scales.pop() if len(scales) == 1 else 1.

    @property
    def image_note(self):
        """What the images say about incomplete sweeps."""
        roles = ("Reference: ", "Sample: ") if len(self.notes) == 2 else ("",)
        return "; ".join(role + note.image_note for role, note in zip(roles, self.notes) if note.image_note)


def fingerprints(paths):
    import hashlib
    from core.load_cancellation import check_load_cancelled
    output = []
    for name in sorted(set(paths)):
        path = Path(name)
        if not path.is_file():
            raise ValueError(f"SHG source is missing. Reload before exporting: {path.name}")
        before = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                check_load_cancelled()
                digest.update(block)
        after = path.stat()
        identity = lambda stat: (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if identity(before) != identity(after):
            raise ValueError("An SHG source changed while reading. Reload the measurement.")
        output.append((str(path.resolve()), *identity(after), digest.hexdigest()))
    return tuple(output)


def sweep_kinds(files):
    """What the experiment records say about these files, for the list to choose from. No CSV is opened."""
    from core.measurement_kind import PL
    from core.pl_sources import classify_pl_source
    from core.shg_source import records_near
    found, folders = {}, {Path(name).parent: name for name in files}
    records = {folder: records_near(name, largest=2_000_000) for folder, name in folders.items()}
    for name in files:
        path = Path(name)
        record = next((r for r in records[path.parent] if r.lists(path)), None)
        sweeps = record.sweeps if record is not None else None
        named = classify_pl_source(path.name)
        if sweeps:
            found[name] = "Power sweep" if sweeps == ("stage",) else "Angle sweep" if "stage" not in sweeps else "Motion sweep"
        elif named in ("PL", "REF"):
            found[name] = PL if named == "PL" else "Reflection"
    return found


def catalog_shg(folder, extra_sources=(), cancellation=None):
    import json
    from core.load_cancellation import load_scope, check_load_cancelled
    from core.shg_history import scan_shg_history
    with load_scope(cancellation):
        root = Path(folder).resolve()
        files = {str(path.resolve()) for directory in (root, root / "motion_sweep") if directory.is_dir()
                 for path in directory.iterdir() if path.is_file() and path.suffix.lower() == ".csv"}
        files.update(str(Path(name).resolve()) for name in extra_sources if Path(name).is_file())
        ambiguous = set()
        identities = {}
        for name in files:
            path = Path(name)
            identities[name] = path.relative_to(root).as_posix() if path.is_relative_to(root) else name
        history = scan_shg_history(root, sorted(identities.values()), ambiguous_sources=ambiguous)
        status, roles = dict(history.processed_at), dict(history.roles)
        # External selections have an explicit absolute identity. The legacy
        # resolver intentionally ignores paths outside the experiment; match
        # these only against exact saved absolute paths, never a basename.
        external = {name for name in files if not Path(name).is_relative_to(root)}
        history_root = root / "Processed Data" / "SHG"
        if external and history_root.is_dir():
            for metadata in history_root.rglob("*_settings.json"):
                check_load_cancelled()
                try:
                    payload = json.loads(metadata.read_text(encoding="utf-8"))
                    if str(payload.get("workflow", "")).casefold() != "shg":
                        continue
                    for item in payload.get("inputs", ()):
                        source = Path(str(item.get("source_path", item.get("path", ""))))
                        if not source.is_absolute():
                            continue
                        source = str(source.resolve())
                        if source in external:
                            stamp = str(payload.get("created_utc", "processed"))
                            status[source] = max(status.get(source, ""), stamp)
                            roles[source] = tuple(sorted(set(roles.get(source, ())) | {str(item.get("role", "source"))}))
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
        output, kinds = [], sweep_kinds(files)
        for name in files:
            check_load_cancelled()
            try:
                stamp = Path(name).stat().st_mtime
            except OSError:
                continue
            output.append(dict(path=name, name=Path(name).name, modified=stamp,
                status="processed" if identities[name] in status else "unknown" if identities[name] in ambiguous else "new",
                processedAt=status.get(identities[name], ""), roles=list(roles.get(identities[name], ())),
                measured=kinds.get(name, "")))
        return sorted(output, key=lambda item: (-item["modified"], item["path"].casefold()))


def load_shg(request: ShgRequest, cancellation=None, previous: ShgProducts | None = None):
    from core.load_cancellation import load_scope, check_load_cancelled
    from core import shg
    from core import shg_auto
    from core.shg_source import describe_source, expected_peak
    with load_scope(cancellation):
        selected = dict(request.sources)
        paths = tuple(selected.values())
        before = fingerprints(paths)
        asked, known = request, (previous.asked or previous.request) if previous is not None else None
        # A page can ask again with the values that were filled in for it, or with the first ones.
        reusable = (previous is not None and previous.request.mode == request.mode and previous.request.sources == request.sources
                    and request.settings in (known.settings, previous.request.settings) and previous.signatures == before)
        if reusable and request.fit_settings == previous.request.fit_settings:
            # An explicit Update still validates the complete source contents.
            # Unchanged settings and source versions need neither another fit
            # nor a replacement figure that would discard navigation state.
            if before != fingerprints(paths):
                raise ValueError("An SHG source changed during processing. Reload the measurement.")
            return previous
        if reusable:
            request = replace(request, settings=previous.request.settings)
            asked = replace(request, settings=known.settings)
            notes = previous.notes
            analyses = tuple(shg_auto.fit_analysis(x, request.fit_settings) for x in previous.analyses)
        else:
            # The domain's legacy LRU uses mtime/size. Clear it for this explicit
            # transaction so same-size, restored-mtime edits cannot load old data.
            shg._load_shg_sweep_cached.cache_clear()
            loaded = {}
            for role, name in request.sources:
                check_load_cancelled()
                path = Path(name)
                loaded[role] = replace(shg.load_shg_sweep_csv(str(path.parent), path.name), source_file=str(path))
            roles = ("reference", "sample") if request.mode == "compare" else ("single",)
            measured = tuple(loaded[role] for role in roles)
            notes = tuple(describe_source(x.source_file, x.measured_angle_deg) for x in measured)
            settings, expected = request.settings, (None,) * len(roles)
            center_sources = ("manual",) * len(roles)
            if settings.automatic_window:
                expected = tuple(expected_peak(note, x, settings)[0] for note, x in zip(notes, measured))
            else:
                settings, center_sources = shg.resolve_shg_center(settings, measured, automatic=settings.automatic_center)
            check_load_cancelled()
            names = tuple(Path(x.source_file).name for x in measured)
            backgrounds = tuple(loaded.get({"single": "background", "reference": "backgroundA", "sample": "backgroundB"}[role])
                                for role in roles)
            if len(roles) == 2:
                analyses = shg_auto.process_pair(measured, settings, expected_nm=expected, names=names,
                    fit_settings=request.fit_settings, backgrounds=backgrounds, center_sources=center_sources)
            else:
                analyses = (shg_auto.process_sweep(measured[0], settings, expected_nm=expected[0], name=names[0],
                    fit_settings=request.fit_settings, background=backgrounds[0], center_source=center_sources[0]),)
            # What was found, as the settings of this result. The multiplier can differ between two sweeps.
            request = replace(request, settings=analyses[0].result.settings)
        results = previous.results if reusable else tuple(x.result for x in analyses)
        check_load_cancelled()
        fits, twist = tuple(x.fit for x in analyses), None
        if len(analyses) == 2:
            compared = shg_auto.compare(*analyses, request.fit_settings)
            twist, fit_message = compared.twist, compared.problem
        else:
            fit_message = analyses[0].problem
        if before != fingerprints(paths):
            raise ValueError("An SHG source changed during processing. Reload the measurement.")
        return ShgProducts(request, results, fits, twist, fit_message, before, analyses, notes, asked)


def export_shg(products: ShgProducts, cancellation=None, *, include_csv=False, include_cleaned=False,
               normalized=False, saved_by=""):
    import os
    from tempfile import TemporaryDirectory
    from core.load_cancellation import load_scope, check_load_cancelled
    from core.shg_workbook import export_shg_workbook
    from core.shg_export_paths import create_shg_package_dir
    request = products.request
    with load_scope(cancellation):
        if products.signatures != fingerprints(dict(request.sources).values()):
            raise ValueError("An SHG source changed after processing. Reload before exporting.")
        root = Path(request.folder)
        if not root.is_dir():
            raise ValueError("The SHG experiment folder no longer exists.")
        package = create_shg_package_dir(root, tuple(result.data.source_file for result in products.results),
            request.settings.peak_center_nm, compare=request.mode == "compare", reserve_staging=True)
        published = False
        try:
            # Stage outside the history tree. A failed/cancelled multi-file
            # export must never make a partial analysis appear processed.
            with TemporaryDirectory(prefix=".shg-export-", dir=root) as temporary:
                staged = Path(temporary) / package.name
                paths = export_shg_workbook(str(root), results=products.results, fits=products.fits,
                    twist=products.twist, fit_settings=request.fit_settings, fit_message=products.fit_message,
                    processed_name=str(staged), include_csv=bool(include_csv), include_cleaned=bool(include_cleaned),
                    normalized=normalized, note=products.image_note, saved_by=saved_by, analyses=[
                        dict(found.to_dict(), source=note.to_dict()) for found, note in zip(products.analyses, products.notes)])
                check_load_cancelled()
                if products.signatures != fingerprints(dict(request.sources).values()):
                    raise ValueError("An SHG source changed while exporting. Reload before exporting.")
                # Both locations are inside the same experiment volume. The
                # reserved destination is empty and owned by this transaction.
                package.rmdir()
                os.replace(staged, package)
                published = True
                return {key: package / Path(path).name for key, path in paths.items()}
        finally:
            if not published and package.is_dir():
                try:
                    package.rmdir()
                except OSError:
                    pass


__all__ = ["ShgRequest", "ShgProducts", "catalog_shg", "load_shg", "export_shg", "fingerprints"]
