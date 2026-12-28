"""One portable report per folder. Inputs are immutable and local bindings stay on the PC."""
from __future__ import annotations

from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

from .render import render_html
from . import unified
from . import acquisition, data_files, fixed_gate, gate_maps
from .acquisition import label


JOURNAL_NAME = "report-publish.json"
_BUSY_DELAYS = (.05, .1, .2, .4, .8)


class SyncConflict(ValueError):
    """A sync client kept two copies of a file that every PC rewrites."""


def read_json(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}.")
    return value


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def write(path, data, *, create=False, before=None):
    """Publish complete files only. Never truncate existing images or a user's layout.

    ``before`` can still stop the commit by raising, once the bytes are complete.
    """
    if path.is_symlink():
        raise ValueError(f"Cannot replace a linked file: {path.name}")
    with NamedTemporaryFile(dir=path.parent, prefix=".dptk-", delete=False) as fp:
        temp = Path(fp.name)
        try:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        except BaseException:
            fp.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if before is not None:
            before()
        if create:
            if os.name == "nt":
                temp.rename(path)  # Windows refuses to replace an existing file.
            else:
                os.link(temp, path)
        else:
            # Sync clients, indexers and virus scanners hold a file open for a moment.
            for delay in (*_BUSY_DELAYS, None):
                try:
                    temp.replace(path)
                    break
                except PermissionError:
                    if delay is None:
                        raise
                    time.sleep(delay)
                    if before is not None:
                        before()
    finally:
        temp.unlink(missing_ok=True)


def _notes(path):
    try:
        return read_json(path)
    except (OSError, ValueError):
        return {}


def device_name(value):
    value = value.strip()
    if (not re.fullmatch(r"[\w][\w .()+-]{0,79}", value) or value.endswith(".")
            or getattr(os.path, "isreserved", lambda _: False)(value)):
        raise ValueError("Enter a device ID using letters, numbers, spaces, dots or hyphens.")
    return value


def _version(src):
    return {"src": src, "when": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}


def _validate_layout(layout, report_id):
    if layout.get("report_id") != report_id:
        raise ValueError("layout.json is for a different report.")
    sections, order, figures = (layout.get(key) for key in ("sections", "order", "figures"))
    if not (isinstance(order, list) and all(isinstance(i, str) for i in order)
            and len(set(order)) == len(order) and isinstance(sections, list)
            and isinstance(figures, dict)):
        raise ValueError("Check the sections, order and figures in layout.json.")
    for item in sections:
        if not (isinstance(item, dict) and isinstance(item.get("title"), str)
                and all(isinstance(item.get(key, ""), str) for key in ("note", "caption", "details", "anchor"))):
            raise ValueError("Each section needs a title and optional text or anchor.")
    zh = layout.get("zh", {})
    if not isinstance(zh, dict) or not all(isinstance(v, str) for v in zh.values()):
        raise ValueError("Use a dictionary of English text to Chinese translations in layout.json.")
    for item in figures.values():
        if not (isinstance(item, dict) and all(
                isinstance(v, bool) if k == "hidden" else k in {
                    "title", "section", "note", "point", "temperature", "field", "angle", "scan"
                } and isinstance(v, str) for k, v in item.items())):
            raise ValueError("Check figure overrides in layout.json. Use text and a boolean hidden flag.")


_FIXED_GATE = re.compile(r"(?i)(?<![a-z0-9])(\d+(?:[p.]\d+)?)?TG([+-])(\d+(?:[p.]\d+)?)?BG"
                         r"(?:=([+-]?\d+(?:[p.]\d+)?)V?)?(?![a-z0-9=.])")


def _gate_token(name):
    return _FIXED_GATE.search(re.sub("[−–]", "-", name or ""))


def _number(text, default):
    return float((text or default).lower().replace("p", "."))


def _fixed_gate(source):
    """Return the voltage a combined gate sweep holds fixed, such as -5 for `TG−1BG=-5`.

    A name without a value means zero. Any other sweep has none.
    """
    match = _gate_token(source)
    if match:
        return _number(match.group(4), "0")


def _titles(rows, written):
    """Name a plot at a fixed gate voltage by what tells it apart: `pan1 · In 30° · TG−BG = −10 V`.

    Only a title that still repeats the file name is replaced, or a missing one.
    A title typed in DPTK or written in layout.json stays.
    """
    for row in rows:
        match = _gate_token(row.get("source"))
        if not match or written.get(row["id"], {}).get("title"):
            continue
        exported = _gate_token(row.get("title"))
        if row.get("title") and (not exported or exported.group().lower() != match.group().lower()):
            continue
        top, sign, bottom, volts = match.groups()
        held = "".join(("" if _number(factor, "1") == 1 else f"{_number(factor, '1'):g}") + gate
                       for factor, gate in ((top, "TG" + sign), (bottom, "BG")))
        held = f"{held} = {_number(volts, '0') + 0.0:g} V".replace("-", "−")
        row["title"] = " · ".join(filter(None, (row.get("position") or row.get("point"), row.get("angle"), held,
                                              label(row.get("acquisition") or {}))))


def _series(rows):
    """Keep a series at several fixed gate voltages in one place and in voltage order.

    A new voltage joins the section that already shows the series, unless its plots
    are spread over several sections. Within a section the whole series takes the
    position of its first plot listed in `order`, so the page can sort it by voltage.
    A plot given its own section in layout.json stays there.
    """
    labels = ("device", "point", "position", "temperature", "field", "workflow", "scan")
    series = {}
    for row in rows:
        if row.get("gate") is not None:
            product = "" if row.get("workflow") in ("PL", "DRR") else row.get("product", "")
            series.setdefault((*(row.get(key, "") for key in labels), product), []).append(row)
    for members in series.values():
        sections = {row["section"] for row in members if row["section"]}
        if len(sections) == 1:
            for row in members:
                row["section"] = next(iter(sections))
        for section in {row["section"] for row in members}:
            together = [row for row in members if row["section"] == section]
            listed = [row["priority"] for row in together if row["priority"] is not None]
            for row in together if listed else ():
                row["priority"] = min(listed)


def _cards(rows, written):
    """Show the views of one measurement as one card. Leave anything doubtful on its own.

    Text written in layout.json for one view describes the measurement. The other
    views use it too, unless they have their own or two views disagree. DPTK saves
    an empty string for a field the user left blank, which is not text of their own.
    """
    labels = ("section", "device", "point", "position", "temperature", "field", "angle", "scan", "date")
    groups = {}
    for row in rows:
        if row.get("view_group") and row.get("product"):
            groups.setdefault(row["view_group"], []).append(row)
    for group, members in groups.items():
        shared = {}
        for row in members:
            for key, value in written.get(row["id"], {}).items():
                if key != "hidden" and value:
                    shared.setdefault(key, set()).add(value)
        for key, values in shared.items():
            if len(values) == 1:
                for row in members:
                    if not written.get(row["id"], {}).get(key):
                        row[key] = next(iter(values))
        # The page groups, sorts and captions by these labels. A card cannot span two of them.
        places = {}
        for row in members:
            places.setdefault(tuple(row.get(key, "") for key in labels), []).append(row)
        for place, same in places.items():
            views = {}
            # Saving a view again keeps the earlier plot. The card follows the latest save.
            for row in sorted(same, key=lambda row: (row.get("exported_utc", ""), row.get("part", 1), row["id"])):
                views[row["product"]] = row
            if len(views) > 1:
                # Stay the same card when another view of the measurement arrives.
                card = sha256(json.dumps([group, place]).encode()).hexdigest()[:24]
                for row in views.values():
                    row["card"] = card


def _gate_chapter(row):
    """A physical position, field and measured scan axis identify a gate chapter."""
    spot = (row.get("position") or row.get("point") or "").strip()
    field = (row.get("field") or "").strip().replace("−", "-")
    scan = (row.get("scan") or "").replace("−", "-").replace(" ", "").upper()
    field_match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*T", field, re.I)
    if not field_match or not re.fullmatch(r"[\w][\w .()+-]{0,79}", spot):
        return None
    if scan not in {"TG", "BG", "TG+BG", "TG-BG"}:
        return None
    # TG+BG is the equal-gate sweep. Keep other axes in distinct chapters.
    axis = "" if scan == "TG+BG" else scan + " "
    return f"{spot} · {field_match[1]} T {axis}栅压扫描"


def _missing_gate_sections(rows, layout, catalog_rows):
    """Leave split cards and hidden authored views under manual control."""
    written = layout["figures"]
    reserved = {f["view_group"] for f in catalog_rows
                if f.get("view_group") and written.get(f["id"], {}).get("section")}
    for row in rows:
        if not row["section"] and row.get("view_group") not in reserved:
            if title := _gate_chapter(row):
                yield row, title


def _gate_sections(rows, layout, catalog_rows, *, anchors):
    """Generate chapters without altering manual layout, card IDs or earlier_for."""
    sections = list(layout["sections"])
    refs = {s["title"]: s["title"] for s in sections}
    reserved = set(refs) | {s.get("anchor") for s in sections}
    for row, title in _missing_gate_sections(rows, layout, catalog_rows):
        if title not in refs:
            anchor = "gate-sweep-" + sha256(title.encode()).hexdigest()[:16]
            while anchors and anchor in reserved:
                anchor += "-auto"
            reserved.add(anchor)
            sections.append(dict(title=title, anchor=anchor))
            refs[title] = anchor if anchors else title
        row["section"] = refs[title]
    return sections


def _card_members(rows):
    """Use identical membership as evidence that a spot edit only renamed a card."""
    members = {}
    for row in rows:
        if key := row.get("card"):
            members.setdefault(key, set()).add(row["id"])
    return {frozenset(ids): key for key, ids in members.items()}


class Report:
    """Separate the machine-written catalog, editable arrangement and rendered HTML."""

    def __init__(self, folder, device, *, filename=None):
        self.folder = Path(folder).resolve()
        self.device = device_name(device)
        default = f"{self.device} Report.html"
        # An existing curated report can keep its familiar filename on every PC.
        if filename is None and not (self.folder / default).with_suffix(".assets").exists():
            for catalog in self.folder.glob("* Report.assets/catalog.json"):
                if catalog.resolve() != catalog:
                    continue
                data = read_json(catalog)
                candidate = catalog.parent.with_suffix(".html").name
                if data.get("device") == self.device and data.get("html_name") == candidate:
                    filename = candidate
                    break
        if filename is not None and not re.fullmatch(r"[\w][\w .()+-]{0,90} Report\.html", filename):
            raise ValueError("Invalid custom report filename.")
        self.html = self.folder / (filename or default)
        self.assets = self.html.with_suffix(".assets")
        self.catalog = self.assets / "catalog.json"
        self.layout_path = self.folder / "layout.json"
        self.guide = self.folder / "REPORT.md"
        # Set to a file outside the synced folder to finish an interrupted publish.
        self.journal = None
        # Only the local registry supplies this path. Never persist it in the catalog.
        self.experiment_root = None
        self._rendered_template = None
        self._previous = None
        self._ingested = False
        if self.assets.resolve() != self.assets or (self.assets / "images").resolve() != self.assets / "images":
            raise ValueError("Report assets must stay in the report directory.")
        if self.catalog.is_file():
            self._previous = self.catalog.read_bytes()
            self.data = read_json(self.catalog)
            if (self.data.get("schema") != 1 or self.data.get("device") != self.device
                    or not re.fullmatch("[a-f0-9]{32}", self.data.get("report_id", ""))):
                raise ValueError("Unsupported report or different device. Choose another output folder.")
            self._layout_bytes = self.layout_path.read_bytes()
            self.layout = read_json(self.layout_path)
            _validate_layout(self.layout, self.id)
        else:
            if any(p.exists() for p in (self.html, self.assets, self.layout_path, self.guide)):
                raise ValueError("This folder already contains a report. Choose a new output folder.")
            self.data = dict(schema=1, report_id=uuid4().hex, revision=0, link_seed=token_hex(32), device=self.device,
                             title=f"{self.device} Report", description="", map="", points=[], figures=[])
            if self.html.name != default:
                self.data["html_name"] = self.html.name
            self.layout = dict(report_id=self.id, sections=[], order=[], figures={})
            self._layout_bytes = None

    @property
    def id(self):
        return self.data["report_id"]

    def image(self, src):
        if not re.fullmatch(r"images/[a-f0-9]{64}\.png", src):
            raise ValueError("Unexpected image path in report.")
        path = self.assets / src
        if path.resolve() != path:
            raise ValueError("Report image is outside its image directory.")
        return path

    def store(self, data, expected=None):
        digest = sha256(data).hexdigest()
        if expected and digest != expected:
            raise ValueError("The PNG changed while importing. Scan the report again.")
        src = f"images/{digest}.png"
        target = self.image(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            write(target, data, create=True)
        elif sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("An archived report image has changed. Check the synced folder.")
        return src

    def set_map(self, source):
        from PIL import Image, ImageOps
        with Image.open(source) as image:
            with BytesIO() as buf:
                ImageOps.exif_transpose(image).convert("RGBA").save(buf, "PNG")
                self.data["map"] = self.store(buf.getvalue())

    def point(self, name, *, remove=False, x=0, y=0, aliases="", layers="", originalName=""):
        name = name.strip()
        if not name or not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("Choose a position and enter a point name.")
        def split(value):
            return [s.strip() for s in value.split(",") if s.strip()]
        points = [p for p in self.data["points"] if p["name"].casefold() != (originalName or name).casefold()]
        if not remove:
            occupied = {v.casefold() for p in points for v in [p["name"], *p["aliases"]]}
            if occupied.intersection(v.casefold() for v in [name, *split(aliases)]):
                raise ValueError("This name or alias already belongs to another point.")
            points.append(dict(name=name, x=x, y=y, aliases=split(aliases), layers=split(layers)))
        if self.data["points"] == points:
            return
        # The historical card hash includes the human name of a spot. Resolve
        # aliases without breaking previously published links or earlier_for.
        before = _card_members(self._placed_rows())
        self.data["points"] = points
        if before:
            for ids, key in _card_members(self._placed_rows()).items():
                if ids in before and before[ids] != key:
                    self.data.setdefault("card_aliases", {})[key] = before[ids]

    def ingest(self, root, entries, *, editing=None):
        from .average_series import is_full, latest_part, merge_series, next_part, repeats_figure, separate_batches
        from .averages import merge_averages
        from . import backgrounds
        figures = {f["id"]: f for f in self.data["figures"]}
        imported = {key: f.get("png_sha256") for key, f in figures.items()}
        expected = self.data.get("sample_id", self.device).casefold()
        eligible = [dict(f) for f in entries if not f.get("mixed_device")
                    and (not f["device"] or f["device"].casefold() == expected)]
        for entry in eligible:
            # Only automatic reports publish these fields, except those of Megasweep. Others stay exactly as they were.
            stated = self.data.get("automatic") or entry.get("kind") == "megasweep"
            sources = entry.pop("_gate_sources", None)
            if sources and self.data.get("automatic") and acquisition.WEBSITE_READY:
                entry["_acquisition"] = {**(entry.get("_acquisition") or {}), **fixed_gate.read(root, sources)}
            light, shg, group = (entry.pop(name, None) for name in ("_light", "_shg", "_view_group"))
            if light and self.data.get("automatic") and acquisition.WEBSITE_READY:
                entry["_acquisition"] = {**(entry.get("_acquisition") or {}), **light}
            if shg and self.data.get("automatic") and acquisition.WEBSITE_READY:
                entry["shg"] = shg
            if group and self.data.get("automatic"):
                entry["view_group"] = group
            if (fields := entry.pop("_acquisition", None)) and stated:
                entry["acquisition"] = fields
            if (fields := entry.pop("_gate_map", None)) and stated:
                entry["gate_map"] = fields
        previews = {}
        for entry in eligible:
            if settings := entry.pop("_drr_preview", None):
                previews[entry["id"]] = (entry, *settings)
        separate_batches(figures, eligible)
        entries, bound = merge_series(self, root, figures, eligible)
        if backgrounds.enabled(self):
            entries, placed = backgrounds.place_results(self, root, figures, entries)
            bound += placed
        entries, accepted = merge_averages(self, root, figures, entries)
        accepted += bound
        # Remember previous export IDs, so importing the experiment again
        # after an edit cannot resurrect old images as separate plots.
        aliases = {export: f for f in figures.values() for export in f.get("exports", ())}
        selected = figures.get(editing)
        target = None
        if selected and selected.get("series"):
            matching = [row for row in entries if row.get("series") == selected["series"]]
            if len(matching) == 1:
                target = matching[0]["id"]
        for entry in entries:
            entry = dict(entry)
            source = entry.pop("local_png", None)
            generated = entry.pop("generated_png", None)
            key = entry["id"]
            old = latest_part(figures, aliases.get(key) or figures.get(key))
            if key == target and (old is None or old is selected):
                old = selected
            elif old and old.get("exports") and old["exports"][-1] != key:
                continue
            if old is None and repeats_figure(figures.values(), entry):
                continue
            if old and old.get("exports"):
                entry.update(id=old["id"], exports=list(old["exports"]))
            elif old and old.get("part_of"):
                entry["id"] = old["id"]
            if old and entry.get("kind") == "mcd_peak_shift" and old["png_sha256"] != entry["png_sha256"]:
                # Reopening an earlier setup can expose an old copy of the
                # same analysis. Keep the newer published result authoritative.
                if (entry["exported_utc"] < old.get("exported_utc", "") or
                        (not old.get("exported_utc") and any(
                            v["src"] == f'images/{entry["png_sha256"]}.png' for v in old["versions"]))):
                    continue
            if not old or entry.get("kind") == "mcd_peak_shift" or key == target:
                data = generated if generated is not None else (Path(source) if source else root / entry["png"]).read_bytes()
                src = self.store(data, entry["png_sha256"])
                versions = list(old["versions"]) if old else []
                added = False
                if not versions or src != versions[-1]["src"]:
                    version = _version(src)
                    if entry.get("kind") == "mcd_peak_shift":
                        version["when"] = entry["exported_utc"]
                    versions.append(version)
                    added = True
                if old and key == target:
                    exports = old.get("exports") or [old["id"]]
                    entry.update(id=old["id"], exports=[k for k in exports if k != key] + [key])
                if added and old and is_full(old):
                    entry["id"] = next_part(figures, old, version, **entry)["id"]
                else:
                    parts = {k: old[k] for k in ("part_of", "part", "continues") if old and k in old}
                    figures[entry["id"]] = dict(entry, **parts, versions=versions)
            elif old["dat_sha256"] != entry["dat_sha256"]:
                raise ValueError("The numerical source changed. Review the original export.")
            elif old["png_sha256"] == entry["png_sha256"] and "view_group" in entry:
                # Plots imported by an earlier DPTK learn their card from this verified export.
                old["view_group"] = entry["view_group"]
            accepted.append(entry)
        self.data["figures"] = list(figures.values())
        for entry in accepted:
            for name in ("drr_background", "acquisition", "gate_map"):
                if entry.get(name):
                    row = figures[entry["id"]]
                    if row["png_sha256"] == entry["png_sha256"] and row["dat_sha256"] == entry["dat_sha256"]:
                        # A fixed gate stays known after its original CSV was moved away.
                        known = {k: v for k, v in (row.get(name) or {}).items() if k in fixed_gate.FIELDS} \
                            if name == "acquisition" and not any(k in entry[name] for k in fixed_gate.FIELDS) else {}
                        if name == "gate_map" and imported.get(entry["id"]) == entry["png_sha256"]:
                            # A figure from before states no more than it did then.
                            if "slice_quantity" in entry[name] or set(row.get(name) or {}) & set(gate_maps.NEW_FIELDS):
                                continue
                            entry[name] = {k: v for k, v in entry[name].items() if k in gate_maps.FIELDS}
                        row[name] = {**known, **entry[name]} if known else entry[name]
            if results := entry.get("shg"):
                # An analysis belongs to its own version. A later one can find another angle.
                for version in figures[entry["id"]]["versions"]:
                    if version["src"] == f'images/{entry["png_sha256"]}.png':
                        version["shg"] = results
            data_files.bind(figures[entry["id"]], entry)
        for row in figures.values():
            for name in ("data_file", "_dat_verified"):  # Known for a version, not for its figure.
                row.pop(name, None)
        if backgrounds.enabled(self):
            backgrounds.assign(figures, eligible, accepted)
        if previews:
            from .full_range import attach_previews
            attach_previews(self, root, previews)
        self._ingested = bool(eligible)
        return accepted

    def figure(self, key):
        for f in self.data["figures"]:
            if f["id"] == key:
                return f
        raise ValueError("Unknown report figure.")

    def current(self, key):
        """The figure that holds the latest version, after a full one was continued."""
        from .average_series import latest_part
        return latest_part({f["id"]: f for f in self.data["figures"]}, self.figure(key))

    def confirm_correction(self, export_id, reason):
        """Record that a kept average deliberately leaves out batches of the current one."""
        from .average_order import members
        item = next((x for x in self.data.get("held_averages", ()) if x["export_id"] == export_id), None)
        if item is None or not reason.strip():
            raise ValueError("Choose an average that is kept for review and give a reason.")
        excluded = members(self.current(item["figure"])) - members(item)
        if not members(item) or not excluded:
            raise ValueError("This average leaves out no recorded batch of the current one.")
        self.data.setdefault("average_corrections", {})[export_id] = dict(
            excluded=sorted(excluded), reason=reason.strip(),
            confirmed_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def append(self, key, before, data):
        from .average_series import is_full, next_part
        fig = self.figure(key)
        if fig.get("continued_by"):
            raise ValueError("This plot reached its version limit. Edit the figure that continues it.")
        if self.image(fig["versions"][-1]["src"]) != before:
            raise ValueError("Another edit was saved. Reopen this plot.")
        src = self.store(data)
        if src != fig["versions"][-1]["src"]:
            version = _version(src)
            if fig.get("average_count"):
                version.update(average_count=fig["average_count"], source=fig["source"])
            if fig.get("average_series"):
                version.update(average_batches=fig["average_batches"], dat_sha256=fig["dat_sha256"])
            if fig.get("workflow") == "PL" and fig["versions"][-1].get("dat_sha256") == fig["dat_sha256"]:
                version.update(dat_sha256=fig["dat_sha256"], edited=True)  # The same data, drawn again in the report.
            if is_full(fig):
                figures = {f["id"]: f for f in self.data["figures"]}
                next_part(figures, fig, version)
                self.data["figures"] = list(figures.values())
            else:
                fig["versions"].append(version)
        return self.image(src)

    def _written(self):
        """Authored text and visibility. A continued figure inherits its predecessor's."""
        written = self.layout["figures"]
        parts = {row["id"]: written[row["part_of"]] for row in self.data["figures"]
                 if row.get("part_of") in written and row["id"] not in written}
        return {**written, **parts}

    def arranged(self):
        aliases = {v.casefold(): p["name"] for p in self.data["points"] for v in [p["name"], *p["aliases"]]}
        order = {key: i for i, key in enumerate(self.layout["order"])}
        written = self._written()
        figures = []
        for row in self.data["figures"]:
            if row.get("part_of") in order:
                order.setdefault(row["id"], order[row["part_of"]])
            point = aliases.get(row["position"].casefold(), row["position"])
            f = dict(row, point=point, hidden=False, section="", note="", priority=order.get(row["id"]))
            gate = _fixed_gate(row.get("source"))
            if gate is not None:
                f["gate"] = gate
            f.update(written.get(row["id"], {}))
            figures.append(f)
        return sorted(figures, key=lambda f: order.get(f["id"], len(order)))

    def _embedded(self, src):
        return "data:image/png;base64," + b64encode(self.image(src).read_bytes()).decode("ascii")

    def _snapshot_version(self, version, previews):
        snapshot = dict(version, src=self._embedded(version["src"]))
        if src := snapshot.pop("full_src", None):
            try:
                # X-only edits and separate zoom windows can all share one PNG.
                if src not in previews:
                    previews[src] = self._embedded(src)
                snapshot["full_src"] = src
            except (OSError, ValueError):
                pass  # A partially synced optional preview must not block sharing.
        return snapshot

    def _placed_rows(self, published=(), withheld=()):
        from .averages import mark_earlier_results

        rows = [row for row in self.arranged() if (not row["hidden"] or row["id"] in published)
                and row["id"] not in withheld]
        _series(rows)
        written = self._written()
        _titles(rows, written)
        _cards(rows, written)
        aliases = self.data.get("card_aliases", {})
        for row in rows:
            if row.get("card") in aliases:
                row["card"] = aliases[row["card"]]
        mark_earlier_results(rows, self.layout)
        return rows

    def needs_gate_sections(self):
        """A saved legacy catalog must keep its old projection until a new revision is written."""
        if self.data.get("gate_sections_version") not in (None, 1):
            return False
        if not any(f.get("field") and f.get("scan") for f in self.data["figures"]) and not any(
                "field" in item or "scan" in item for item in self.layout["figures"].values()):
            return False
        candidates = _missing_gate_sections(self._placed_rows(), self.layout, self.data["figures"])
        return next(candidates, None) is not None

    def _page_model(self, published=(), withheld=()):
        """Use the same chapter membership in the local viewer and the public JSON.

        Hiding is a local choice. Figures already published stay in the public model.
        """
        rows = self._placed_rows(published, withheld)
        sections = self.layout["sections"]
        version = self.data.get("gate_sections_version")
        if self._previous is None or version in (1, 2):
            sections = _gate_sections(rows, self.layout, self.data["figures"], anchors=version != 1)
        return dict(self.data, device=self.data.get("sample_id") or self.device, figures=rows,
                    sections=sections, zh=self.layout.get("zh", {}))

    def render(self, *, standalone=False):
        model = self._page_model()
        previews = {}
        for row in model["figures"]:
            if standalone:
                row["versions"] = [self._snapshot_version(v, previews) for v in row["versions"]]
            elif row["editable"]:
                row["token"] = self.token(row["id"])
        if standalone and model["map"]:
            model["map"] = self._embedded(model["map"])
        model.update(assets=self.assets.name, standalone=standalone, previews=previews)
        if not standalone:
            page, self._rendered_template = unified.render_local(self, model)
            if page is not None:
                return page.encode("utf-8")
        return render_html(model).encode("utf-8")

    def token(self, key):
        # Stable opaque ID for synced PCs. The local allowlist is populated ONLY
        # from validated local exports, never from the shared catalog or layout.
        return sha256(f"{self.data['link_seed']}:{self.id}:{key}".encode()).hexdigest()

    def conflicts(self):
        """Extra copies such as "catalog (PC's conflicted copy 2026-12-18).json".

        The wording depends on the sync client's language. The parenthesized
        suffix does not. A shared snapshot ends in "- Share <id>" and is unaffected.
        """
        found = []
        for path in (self.html, self.catalog, self.layout_path):
            if path.parent.is_dir():
                copy = re.compile(re.escape(path.stem) + r" \(.+\)" + re.escape(path.suffix), re.I)
                found += sorted(name for name in os.listdir(path.parent) if copy.fullmatch(name))
        return found

    def conflict_message(self):
        found = self.conflicts()
        if not found:
            return ""
        more = f" and {len(found) - 1} more" if len(found) > 1 else ""
        return (f'Sync conflict: two PCs changed this report. Move "{found[0]}"{more} '
                "out of the report folder, then import the results again on each PC.")

    def _page(self):
        return sha256(self.html.read_bytes()).hexdigest() if self.html.exists() else None

    def _pending(self):
        """This PC's note that it wrote the catalog now on disk, perhaps without its page.

        The note stays on this PC. A half-synced folder on another PC looks the
        same, and that PC must keep waiting for the page to arrive.
        """
        if self.journal is None or self._previous is None:
            return None
        note = _notes(self.journal).get(self.id)
        if isinstance(note, dict) and note.get("catalog") == sha256(self._previous).hexdigest():
            return note
        return None

    def _note(self, value):
        if self.journal is None:
            return
        notes = _notes(self.journal)
        if value is None:
            if notes.pop(self.id, None) is None:
                return
        else:
            notes[self.id] = value
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        write(self.journal, encode(notes))

    def publish(self, *, force=False, edit_layout=False):
        # A failed render or write must not consume an in-memory revision on retry.
        before = self.data.copy()
        try:
            self._publish(force=force, edit_layout=edit_layout)
        except BaseException:
            self.data = before
            raise

    def _publish(self, *, force, edit_layout):
        _validate_layout(self.layout, self.id)
        if message := self.conflict_message():
            raise SyncConflict(message)
        layout_bytes = encode(self.layout) if edit_layout or self._previous is None else self._layout_bytes
        self.data["layout_sha256"] = sha256(layout_bytes).hexdigest()
        pending = self._pending()
        # The page on disk predates a catalog this PC already published. Finish that update.
        resume = pending is not None and self._page() == pending.get("before")
        previous = json.loads(self._previous) if self._previous is not None else {}
        # A new section is public content. Leave the raw figures, original
        # timestamps and authored layout untouched and advance exactly once.
        if self.needs_gate_sections():
            self.data["gate_sections_version"] = 2
        # Normalize tuples from fresh imports to the arrays in the saved JSON.
        current = json.loads(encode(self.data))
        # A stable rescan may coincide with a status-only or layout update.
        # Preserve the timestamp of the last actual data import in both cases.
        if self._ingested and (not self.data.get("synced_utc")
                               or previous.get("figures") != current["figures"]):
            self.data["synced_utc"] = current["synced_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        changed = current != previous
        # A template upgrade only affects the local artifact. It must never
        # advance the data revision or trigger a new public JSON revision.
        unchanged = not (changed or force or resume) and self.html.exists()
        if unchanged and not unified.wants_migration(self.data.get("html_template")):
            self._ingested = False
            return
        # Repair a missing page or finish an interrupted publish at the saved revision.
        if changed:
            self.data["revision"] = previous.get("revision", 0) + 1
            # Private catalog marker. Prevent a second revision merely for linking a NAS.
            self.data.setdefault("public_text_version", 1)
        html = self.render()
        if self._rendered_template:
            self.data["html_template"] = self._rendered_template
        elif unchanged:
            # Retain the complete last good page if a new template is unavailable.
            self._ingested = False
            return
        else:
            self.data.pop("html_template", None)
        expected = self.data.get("html_sha256")
        self.data["html_sha256"] = sha256(html).hexdigest()
        self.assets.mkdir(exist_ok=True, parents=True)
        page = None
        if self._previous is not None:
            if self.catalog.read_bytes() != self._previous or self.layout_path.read_bytes() != self._layout_bytes:
                raise ValueError("Report changed on disk. Reload before saving.")
            page = self._page()
            if page and expected and page != expected and not (pending and page == pending.get("before")):
                raise ValueError("HTML changed outside DPTK. Check sync and preserve independent edits in layout.json.")
        catalog_bytes = encode(self.data)
        if self._previous == catalog_bytes and page == self.data["html_sha256"] and not resume:
            self._ingested = False
            return
        self._note(dict(catalog=sha256(catalog_bytes).hexdigest(), before=page))
        if self._previous is None:
            write(self.guide, _guide(self).encode("utf-8"), create=True)
            write(self.layout_path, layout_bytes, create=True)
        elif edit_layout:
            write(self.layout_path, layout_bytes)
        try:
            if self._previous != catalog_bytes:
                write(self.catalog, catalog_bytes, create=self._previous is None)
            # Readers see a complete page referencing only immutable images.
            write(self.html, html, create=self._previous is None)
        except OSError:
            if self._previous is not None:
                if self.catalog.read_bytes() == catalog_bytes:
                    write(self.catalog, self._previous)
                if edit_layout and self.layout_path.read_bytes() == layout_bytes:
                    write(self.layout_path, self._layout_bytes)
            raise
        self._previous, self._layout_bytes = catalog_bytes, layout_bytes
        self._ingested = False
        try:
            self._note(None)
        except OSError:
            pass  # A leftover note is compared with the files on disk before it is used.

    def snapshot(self):
        data = self.render(standalone=True)
        path = self.html.with_name(f"{self.html.stem} - Share {uuid4().hex[:8]}.html")
        write(path, data, create=True)
        return path


def _guide(report):
    return f"""# {report.device} experimental report

Open `{report.html.name}` in a browser. Keep this folder together when syncing.
The report ID is `{report.id}`. Work on this sample only.

## Organize this sample in its analysis chat

Read `{report.assets.name}/catalog.json` for the available figures and their stable IDs.
Each figure's latest image is the last entry in `versions`, relative to that assets folder.
For DR/R and D2E, `src` is the saved view and optional `full_src` shows the entire
measured X range with the same Y range and color scales.
Dates can be acquisition dates, filename dates or fallback timestamps. Check `date_source`.
Use the user's confirmed interpretation for scientific conclusions.

Edit only `layout.json` for presentation. Preserve the report ID and unrelated edits.
Use UTF-8 JSON. Each `sections` entry has a title and optional note, caption, details
and anchor. Add an optional `zh` dictionary mapping exact English titles or notes
to Chinese translations to support the language switch in the HTML. List preferred
figure IDs in `order`. A figure's section matches a section title. Unlisted new figures
continue to appear automatically, after the last section that shows their position.
A plot at a fixed gate voltage without a title of its own is named by its position,
angle and voltage. Give it a `title` to replace that name.
For example, replace the example ID with a real one.

```json
{json.dumps(dict(report_id=report.id, sections=[dict(title="Gate sweeps", note="")],
                 order=["example_id"], figures={"example_id": dict(section="Gate sweeps",
                 title="Top gate", note="", hidden=False)}), ensure_ascii=False, indent=2)}
```

Figure overrides also accept point, temperature, field, angle and scan as text.
PL or DRR figures with the same non-empty `view_group` are views of one measurement
and share a card. Text set for one view applies to the card unless another view sets
its own. `hidden` applies to that view only. Views in different sections stay apart.
Do not edit generated HTML, the catalog, images, measurement files or local links.
Refresh from DPTK's Report page, or from the DPTK source checkout run
`python -m core.report "<path to this report folder>"`. Later exports reuse these edits.
Wait for Dropbox to finish syncing before changing computers. Do not edit concurrently.
"""
