"""Walk through the Megasweep page with a real scan, without a window, and keep a picture, the time and the errors of each step.

    python scripts/check_megasweep_scan.py SCAN.csv --background REFERENCE.csv --role n --output FOLDER
    python scripts/check_megasweep_scan.py SCAN.csv --mode PL --range 1.62 1.66 --output FOLDER
    python scripts/check_megasweep_scan.py SCAN.csv --mode PL --range 1.62 1.66 --only-clicks --output FOLDER

    python scripts/check_megasweep_scan.py SCAN.csv --background REFERENCE.csv --role n --only-clicks --output FOLDER
    python scripts/check_megasweep_scan.py SCAN.csv --mode PL --only-auto --output FOLDER
    python scripts/check_megasweep_scan.py SCAN.csv --mode PL --only-background --window 1.60 1.70 --window 1.75 1.80 --output FOLDER

--only-clicks opens the scan, clicks on the map and on the cut, and measures how long each click takes until the page
shows its cut and its spectrum. The times stand in report.json under "clicks", in milliseconds. --only-auto copies the
scan with its record into FOLDER and lets PL Auto Save find it there, as after a measurement. Its time, its files and the
longest pause of the page meanwhile stand under "automatic". --only-background prints the background that is subtracted
from a PL scan, its floor F, and the smallest and largest integral over all channels and over each --window. They stand
under "background". Without these options, every step is made.

Everything is written into a new folder inside FOLDER, also settings, caches and exports. The scan, its folder and
the results that the application saved there are only read. The exit code is 0 if every step passed, 1 if one failed,
and 3 if this file cannot be used in this way. The last line and report.json then say why, for example that the columns
are pixel numbers without wavelengths, or that a reflection scan needs a background.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import re
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
_QML_ERRORS = ("ReferenceError", "TypeError", "Binding loop", "Cannot assign", "Unable to assign", "Error:")


class StepFailed(Exception):
    pass


class Skipped(Exception):
    pass


class NotUsable(Exception):
    """The file lacks something. This is no fault of the application."""


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scan", type=Path, help="CSV of a Megasweep scan")
    parser.add_argument("--background", type=Path, action="append", default=[], help="reference spectrum, can be repeated")
    parser.add_argument("--role", choices=("n", "p", "bn", "custom"), default="custom", help="what the background is")
    parser.add_argument("--mode", choices=("Reflection", "PL"), help="default: PL if the file name has a laser power or --range is given, else Reflection")
    parser.add_argument("--output", type=Path, required=True, help="folder for the results of this check")
    parser.add_argument("--ratio", type=float, help="lever-arm ratio, if the scan has no record of it")
    parser.add_argument("--peak", type=float, action="append", default=[], help="click the mark nearest to this energy (eV), can be repeated")
    parser.add_argument("--point", type=float, nargs=2, action="append", default=[], metavar=("X", "Y"), help="show the spectrum of this point, can be repeated")
    parser.add_argument("--range", type=float, nargs=2, metavar=("LOW", "HIGH"), help="PL energy range (eV), default: around the highest mark")
    parser.add_argument("--timeout", type=float, default=1800, help="seconds that one step may take")
    parser.add_argument("--size", type=int, nargs=2, default=(1920, 1080), metavar=("WIDTH", "HEIGHT"), help="size of the page in the pictures")
    parser.add_argument("--no-series", action="store_true", help="leave out Export all slices")
    parser.add_argument("--only-clicks", action="store_true", help="only open the scan, click on it and measure the time of each click")
    parser.add_argument("--only-auto", action="store_true", help="only let PL Auto Save make the slices and the full-spectrum map of a copy")
    parser.add_argument("--only-background", action="store_true", help="only print the PL background and the integrals of the energy windows")
    parser.add_argument("--window", type=float, nargs=2, action="append", default=[], metavar=("LOW", "HIGH"), help="energy window (eV) for the integrals, can be repeated")
    parser.add_argument("--clicks", type=int, default=12, help="how many places of the map are clicked")
    args = parser.parse_args()
    args.scan = args.scan.expanduser().resolve()
    args.background = [path.expanduser().resolve() for path in args.background]
    for path in (args.scan, *args.background):
        if not path.is_file(): parser.error(f"No such file: {path}")
    if not args.mode:
        power = re.search(r"\d(?:\.\d+)?\s*[nu\u00b5\u03bcm]W(?![A-Za-z])", args.scan.stem)
        args.mode = "Reflection" if args.background else "PL" if args.range or power else "Reflection"
    return args


def isolate(folder):
    """Keep settings and caches of this check apart from those of the installed application."""
    work = folder / "work"
    work.mkdir(parents=True)
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1", MPLCONFIGDIR=str(work / "matplotlib"),
                      PYTHONIOENCODING="utf-8", **{name: str(work) for name in ("LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")})
    return work


def listing(folder):
    """Every file below this folder with its size and time."""
    found = {}
    for place, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(place, name)
            try: found[path] = (os.stat(path).st_size, os.stat(path).st_mtime_ns)
            except OSError: found[path] = None
    return found


class Check:
    def __init__(self, args, folder, work):
        from PySide6.QtCore import QSettings, QUrl, qInstallMessageHandler
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuickControls2 import QQuickStyle
        self.args, self.folder, self.exports = args, folder, folder / "exports"
        self.steps, self.messages = [], []
        QQuickStyle.setStyle("Basic")
        self.app = QGuiApplication([])
        if self.app.platformName() != "offscreen": raise SystemExit("This check runs only offscreen.")
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        from ui_qt.quick.plot_surface import register_plot_surface
        from ui_qt.typography import install_application_font
        install_application_font(self.app)
        qInstallMessageHandler(lambda kind, context, text: self.messages.append(text) if any(e in text for e in _QML_ERRORS) else None)
        settings = QSettings(str(work / "settings.ini"), QSettings.Format.IniFormat)
        for kind in ("drr", "pl", "shg"): settings.setValue(kind + "/auto_save", False)
        self.bridge = QuickApplicationBridge(settings=settings, deckcraft_role=None)
        register_plot_surface()
        self.engine = QQmlApplicationEngine()
        self.engine.setInitialProperties({"appBridge": self.bridge, "startMinimized": False})
        self.engine.load(QUrl.fromLocalFile(str(ROOT / "ui_qt/quick/qml/Application.qml")))
        if not self.engine.rootObjects(): raise SystemExit("The page did not load: " + "; ".join(self.messages))
        self.window = self.engine.rootObjects()[0]
        self.window.setWidth(args.size[0]); self.window.setHeight(args.size[1])
        self.bridge.selectWorkflow("megasweep")
        self.page = self.bridge.workflowBridge
        self.page._session_directory = work / "sessions"
        self.page.logMessage.connect(self.messages.append)
        self.spin(.5)

    # --- waiting and looking

    def spin(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.005)

    def wait(self, done, what):
        end = time.monotonic() + self.args.timeout
        while not done():
            if time.monotonic() > end: raise StepFailed(f"{what} took longer than {self.args.timeout:g} s. Status: {self.page.snapshot['status']}")
            self.app.processEvents()
            time.sleep(.005)

    def settle(self):
        page = self.page
        self.spin(.05)
        self.wait(lambda: not page.snapshot["busy"] and not page._timer.isActive(), "The calculation")
        self.spin(.1)
        if page.snapshot["error"]: raise StepFailed(page.snapshot["error"])

    def put(self, **values):
        for key, value in values.items(): self.page.setParameter(key, value)
        self.settle()

    def picture(self, name):
        self.spin(.5)
        file = f"{len(self.steps) + 1:02d}-{name}.png"
        if self.window.grabWindow().save(str(self.folder / file)): self.pictures.append(file)
        else: raise StepFailed(f"The picture {file} could not be saved")

    def step(self, name, run):
        """Run one step. The next ones go on after an error."""
        self.pictures, self.notes, before = [], {}, len(self.messages)
        start, status, error = time.perf_counter(), "ok", ""
        try:
            run()
        except Skipped as exc:
            status, error = "skipped", str(exc)
        except NotUsable as exc:
            status, error = "unusable", str(exc)
        except Exception as exc:
            status, error = "failed", str(exc) or type(exc).__name__
            if not isinstance(exc, StepFailed): error += "\n" + traceback.format_exc()
            try: self.picture("failed")
            except Exception as again: error += f"\nNo picture: {again}"
        found = self.messages[before:]
        self.steps.append(dict(step=name, status=status, seconds=round(time.perf_counter() - start, 2), error=error,
                               pictures=self.pictures, messages=found, details=self.notes))
        self.report()
        print(f"{status:9}{self.steps[-1]['seconds']:9.2f} s  {name}" + (f"  {error.splitlines()[0]}" if error else ""), flush=True)
        return status == "ok"

    def report(self, **more):
        """Written after each step, so that a crash leaves what was found before it."""
        steps, args = self.steps, self.args
        found = dict(scan=str(args.scan), backgrounds=[str(path) for path in args.background], mode=args.mode, python=platform.python_version(),
                     system=platform.platform(), seconds=round(sum(step["seconds"] for step in steps), 2),
                     failed=[step["step"] for step in steps if step["status"] == "failed"],
                     not_usable=next((step["error"] for step in steps if step["status"] == "unusable"), ""), **more, steps=steps)
        (self.folder / "report.json").write_text(json.dumps(found, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return found

    def note(self, **values):
        self.notes.update(values)

    # --- the page

    def read(self):
        """What the file holds, before the page opens it."""
        import numpy as np
        from core.megasweep import workflow
        args = self.args
        try: data = workflow.load_dataset(args.scan, args.mode)
        except ValueError as exc: raise NotUsable(str(exc)) from exc
        waves, x, y = (np.asarray(data[key], float) for key in ("wavelength", "x_data", "y_data"))
        places = len({*zip(x.round(6), y.round(6))})
        cells = np.unique(x.round(6)).size * np.unique(y.round(6)).size
        self.note(points=len(x), channels=waves.size, axes=[data["x_name"], data["y_name"]], wavelength_nm=[float(waves.min()), float(waves.max())],
                  wavelength_order="rising" if waves[0] < waves[-1] else "falling", x=[float(x.min()), float(x.max())], y=[float(y.min()), float(y.max())],
                  places=places, places_of_a_full_grid=cells)
        if args.mode == "Reflection" and not args.background:
            raise NotUsable("This reflection scan has no background. Give its reference with --background. --mode PL shows the measured intensity.")

    def open(self):
        page, args = self.page, self.args
        page.setParameter("mode", args.mode)
        page.selectFiles([str(args.scan)])
        self.own_folder()
        if args.mode == "Reflection":
            page.setParameter("background_role", args.role)
            page.openFiles("background", [str(path) for path in args.background])
        self.settle()
        if args.ratio: self.put(ratio=args.ratio)
        self.to_map()
        data = self.data()
        self.note(points=len(data["Intensity"]), channels=int(data["Intensity"].shape[1]), axes=[data["x_name"], data["y_name"]],
                  ratio=page.snapshot["values"]["ratio"], ratio_source=data.get("ratio_source"), title=page._result["title"],
                  background_mismatch=page.snapshot["backgroundMismatch"])
        self.picture("open")

    def own_folder(self):
        self.page._state["output_directory"] = str(self.exports)

    def data(self):
        data = self.page._cached_dataset(self.page._state["source"], self.page._mode)
        if data is None: raise StepFailed("The scan is not open")
        return data

    def to_map(self):
        self.page.invoke("return-to-map")
        self.settle()

    def spectra(self):
        if not self.page.snapshot["reflectionPreviewVisible"]:
            self.page.invoke("reflection-preview")
            self.settle()

    def points(self):
        import numpy as np
        if self.args.point: return self.args.point
        data = self.data()
        low, high = ([f(data[k + "_data"]) for k in "xy"] for f in (np.nanmin, np.nanmax))
        return [[a + part * (b - a) for a, b in zip(low, high)] for part in (.5, .25, .75)]

    def go_to(self, point):
        """The measured point nearest to this place."""
        import numpy as np
        data = self.data()
        x, y = np.asarray(data["x_data"], float), np.asarray(data["y_data"], float)
        near = int(np.nanargmin(((x - point[0]) / (np.nanmax(x) - np.nanmin(x) or 1)) ** 2 + ((y - point[1]) / (np.nanmax(y) - np.nanmin(y) or 1)) ** 2))
        self.page.setReferencePoint(float(x[near]), float(y[near]), 1)
        self.settle()
        return dict(x=float(x[near]), y=float(y[near]))

    def shown_marks(self):
        return [{key: round(value, 5) if isinstance(value, float) else value for key, value in mark.items()} for mark in self.page._marks]

    def marks(self):
        self.spectra()
        if self.args.mode == "Reflection":
            start = time.perf_counter()
            self.wait(lambda: self.page._peaks and self.page._peaks["scan"] is not None or any("Peaks were not found" in m for m in self.messages), "The peak search")
            self.note(search_wait_seconds=round(time.perf_counter() - start, 2))
            if self.page._peaks["scan"] is None: raise StepFailed(next(m for m in self.messages if "Peaks were not found" in m))
            self.note(peaks=self.tracks())
        shown = []
        for number, point in enumerate(self.points(), 1):
            shown.append(dict(self.go_to(point), marks=self.shown_marks()))
            self.picture(f"marks-{number}")
        self.note(points_shown=shown)
        if not any(point["marks"] for point in shown): raise StepFailed("No peak has a mark")

    def tracks(self):
        """Where each peak was found. A wide spread or a large jump is worth a look."""
        import numpy as np
        from core.megasweep import peaks
        scan, found = self.page._peaks["scan"], []
        for mark in peaks.marks(None, scan=scan):
            energies = scan.energies[mark["peak"]]
            there = energies[np.isfinite(energies)]
            chosen = peaks.recommend_range(scan, mark["peak"])
            found.append(dict(peak=mark["peak"], strongest_ev=round(mark["energy"], 5), certain=mark["certain"], dip=mark["dip"],
                              median_top_ev=round(float(np.nanmedian(scan.sides[0, mark["peak"]])), 5), median_dip_ev=round(float(np.nanmedian(scan.sides[1, mark["peak"]])), 5), coverage=round(there.size / energies.size, 3),
                              lowest_ev=round(float(there.min()), 5), median_ev=round(float(np.median(there)), 5), highest_ev=round(float(there.max()), 5),
                              recommended=[round(float(chosen.low), 5), round(float(chosen.high), 5)]))
        return found

    def click(self, energy):
        """Press and release the left button on the line of the peak nearest to this energy."""
        from matplotlib.backend_bases import MouseButton, MouseEvent
        canvas, marks = self.page._canvas, self.page._marks
        if not marks: raise StepFailed("There is no mark to click")
        mark = min(marks, key=lambda m: abs(m["energy"] - energy))
        ax = canvas.figure.axes[1]
        x, y = ax.transData.transform((mark["energy"], 0))[0], ax.bbox.y0 + .5 * ax.bbox.height
        for kind in ("button_press_event", "button_release_event"):
            canvas.callbacks.process(kind, MouseEvent(kind, canvas, x, y, MouseButton.LEFT))
        self.settle()
        return mark

    def fill_ranges(self):
        self.spectra()
        self.go_to(self.points()[0])
        marks = self.page._marks
        # The maps follow the last one: the last --peak, or the one that was found at most points.
        coverage = {peak["peak"]: peak["coverage"] for peak in self.tracks()}
        marks = sorted([m for m in marks if m["certain"]] or marks, key=lambda m: coverage[m["peak"]])
        wanted = self.args.peak or [m["energy"] for m in marks]
        clicks = []
        for number, energy in enumerate(wanted, 1):
            self.spectra()
            mark = self.click(energy)
            values = self.page.snapshot["values"]
            clicks.append(dict(clicked_ev=round(mark["energy"], 5), here=mark["here"], range=[values["energy_min"], values["energy_max"]], followed_ev=values["track_energy"]))
            self.spectra()
            self.picture(f"range-{number}")
        self.note(clicks=clicks)
        if self.page.snapshot["values"]["auto_energy_window"]: raise StepFailed("The click filled in no range")

    def type_range(self):
        self.spectra()
        if self.args.range: low, high = sorted(self.args.range)
        else:
            import numpy as np
            preview = self.page._reflection_preview
            if not self.page._marks: raise StepFailed("No peak has a mark. Give the range with --range")
            order = np.argsort(preview["energy"])
            top = max(self.page._marks, key=lambda m: np.interp(m["energy"], preview["energy"][order], preview["highest"][order]))["energy"]
            low, high = round(top - .02, 4), round(top + .02, 4)
        self.page.setParameter("energy_max", high)
        self.put(energy_min=low, energy_max=high)
        self.note(range=[low, high])
        self.picture("typed-range")

    def one_map(self, name, transformed=False, **values):
        def run():
            self.to_map()
            self.coordinates(transformed)
            self.put(**values)
            result = self.page._result
            self.note(title=result["title"], maps=[self.numbers(part) for part in ((result, result["second"]) if "second" in result else (result,))])
            self.picture(name)
            self.export("export")
        return run

    def both_sides(self):
        """RC feature Peak and Dip: the same peak at its top and at its valley, with the same peak-to-peak."""
        import numpy as np
        self.to_map()
        self.coordinates(False)
        self.put(view="rc_both", p2p_mode="peak")
        before = self.page.snapshot["values"]["rc_feature"]
        heights, found = {}, []
        try:
            for feature in ("track", "peak", "dip"):
                self.put(rc_feature=feature)
                result = self.page._result
                heights[feature] = np.asarray(result["data"]["z_flat"], float)
                found.append(dict(rc_feature=feature, side=result["second"]["diagnostics"]["tracked_side"], title=result["second"]["title"], position=self.numbers(result["second"])))
                if feature != "track": self.picture(f"rc-feature-{feature}")
        finally:
            self.put(rc_feature=before)
        self.note(sides=found)
        if not all(np.array_equal(heights["track"], heights[feature], equal_nan=True) for feature in ("peak", "dip")):
            raise StepFailed("Peak-to-peak changed with the RC feature")

    @staticmethod
    def numbers(part):
        import numpy as np
        z = np.asarray(part["z"], float)
        there = z[np.isfinite(z)]
        return dict(quantity=part.get("quantity") or part["signal_label"], points=int(there.size), empty=int(z.size - there.size),
                    percentiles_2_50_98=[float(f"{v:.6g}") for v in np.percentile(there, (2, 50, 98))] if there.size else [])

    def coordinates(self, transformed):
        page = self.page
        if page.snapshot["values"]["transformed"] == transformed: return
        if not page.snapshot["coordinateButtons"]: raise Skipped("These axes are not the two gates")
        page.setCoordinates(transformed)
        self.settle()
        if page.snapshot["values"]["transformed"] != transformed: raise Skipped("The lever-arm ratio is unknown. Give it with --ratio")

    def export(self, action):
        """Export into the folder of this check and name the files."""
        page, saved = self.page, []
        self.own_folder()
        receive = lambda _, paths: saved.extend(map(str, paths))
        page.exportCompleted.connect(receive)
        try:
            start = time.perf_counter()
            page.invoke(action)
            self.wait(lambda: not page.snapshot["busy"], "The export")
            self.spin(.1)
        finally:
            page.exportCompleted.disconnect(receive)
        if page.snapshot["error"]: raise StepFailed(page.snapshot["error"])
        outside = [path for path in saved if not Path(path).resolve().is_relative_to(self.exports.resolve())]
        if outside: raise StepFailed(f"Saved outside the folder of this check: {outside}")
        missing = [path for path in saved if not Path(path).is_file()]
        if not saved or missing: raise StepFailed(f"Missing files: {missing or 'all'}. Status: {page.snapshot['status']}")
        self.note(export_seconds=round(self.notes.get("export_seconds", 0) + time.perf_counter() - start, 2), status=page.snapshot["status"],
                  files=self.notes.get("files", []) + [Path(path).resolve().relative_to(self.folder.resolve()).as_posix() for path in saved])

    def find(self, name):
        def walk(item): return item if item.objectName() == name else next(filter(None, map(walk, item.childItems())), None)
        return walk(self.window.contentItem())

    def click_page(self):
        """Click on the map beside the cut, on the cut itself, and step. Measure until the new picture is drawn."""
        from matplotlib.backend_bases import MouseButton, MouseEvent
        page, found = self.page, []
        page.invoke("show-spectral-cut")
        self.settle()
        if page.snapshot["values"]["view"] != "slice" or page._cut_map is None: raise Skipped("This scan has no cut with a map beside it")
        self.picture("before-clicks")
        drawn = []
        canvas = page._canvas
        surface = self.find("megasweep_plot_surface")
        connection = canvas.mpl_connect("draw_event", lambda _: drawn.append(time.perf_counter()))

        def shown():
            spectrum = page._result.get("_spectrum") if page._current() else None
            return page._current() and not page.snapshot["busy"] and page._drawn[0] is page._result and (spectrum is None or page._point is not None)

        def measure(kind, act):
            drawn.clear()
            start = time.perf_counter()
            act()
            answered = time.perf_counter()
            self.wait(lambda: shown() and drawn and not page._timer.isActive() and not canvas.backend._timer.isActive()
                      and surface.property("paintedGeneration") == canvas.frame_generation, "The click")
            end = time.perf_counter()
            point = page.snapshot["referencePoint"]
            searching = self.args.mode == "Reflection" and page._peaks is not None and page._peaks["scan"] is None
            found.append(dict(kind=kind, peaks_still_searched=searching, ms=round((end - start) * 1000, 1), handler_ms=round((answered - start) * 1000, 1), draws=len(drawn),
                              fixed=page.snapshot["values"]["cut_value"], **({"x": point["x"], "y": point["y"]} if point else {})))

        def press(ax, fx, fy):
            x, y = ax.transAxes.transform((fx, fy))
            for kind in ("button_press_event", "button_release_event"):
                canvas.callbacks.process(kind, MouseEvent(kind, canvas, x, y, MouseButton.LEFT))
        try:
            for number in range(self.args.clicks):
                place = (.13 + .618034 * number) % .96 + .02, (.31 + .414214 * number) % .96 + .02
                before = page.snapshot["values"]["cut_value"]
                measure("map", lambda: press(page._cut_map.axes[0], *place))
                if page.snapshot["values"]["cut_value"] == before: found[-1]["kind"] = "map, same cut"
                if number in (0, 1): self.picture(f"click-{number + 1}")
            if page._point is not None:
                for level in (.2, .5, .8): measure("cut", lambda: press(canvas.figure.axes[0], .5, level))
                self.picture("click-on-cut")
            for action in ("slice-next", "slice-previous"): measure(action, lambda: page.invoke(action))
        finally:
            canvas.mpl_disconnect(connection)
        times = {}
        for click in found: times.setdefault(click["kind"], []).append(click["ms"])
        self.note(clicks=found, milliseconds={kind: dict(count=len(all_), median=sorted(all_)[len(all_) // 2], longest=max(all_)) for kind, all_ in times.items()})
        print("          " + ", ".join(f"{kind}: {sorted(v)[len(v) // 2]:.0f} ms (longest {max(v):.0f})" for kind, v in times.items()), flush=True)

    def slices(self, transformed):
        def run():
            self.to_map()
            self.coordinates(transformed)
            cuts = []
            for cut in ("doping", "efield") if transformed else ("x", "y"):
                self.put(view="slice", cut_type=cut)
                self.put(cut_value=self.fullest_cut())
                result = self.page._result
                cuts.append(dict(title=result["title"], points=len(result["data"]["axis_values"])))
                self.picture(f"slice-{cut}")
                self.export("export")
            self.note(cuts=cuts)
        return run

    def fullest_cut(self):
        """The fixed value with the most points, close to the middle of the scan."""
        import numpy as np
        from core.megasweep import workflow
        data, values = self.data(), self.page._effective_values()
        choices = np.asarray(workflow.slice_choices(data, values), float)
        if not choices.size: raise StepFailed("There is no value for a slice")
        counts = workflow.slice_point_counts(data, values, choices)
        full = choices[counts == counts.max()]
        return float(full[np.argmin(abs(full - np.median(choices)))])

    def all_slices(self):
        self.put(view="slice")
        self.note(plan=self.page.snapshot["sliceExport"]["plan"])
        self.export("export-batch")
        files = self.notes["files"]
        folders = sorted({str(Path(file).parent) for file in files})
        self.note(files=len(files), folders=folders,
                  pictures_saved=sum(len(list((self.folder / folder).glob("*.png"))) for folder in folders))
        if sum(file.endswith(".mp4") for file in files) != len(folders): raise StepFailed("Not every folder has its MP4")
        self.picture("all-slices")

    def background(self):
        """What is subtracted from every spectrum, and the integrals as the page shows them."""
        import numpy as np
        from core.megasweep import workflow
        from core.megasweep.baseline import DARK, dark_spectrum
        data = self.data()
        data.pop("_dark_spectrum", None)
        start = time.perf_counter()
        dark = dark_spectrum(data)
        seconds = time.perf_counter() - start
        parameters = dict(self.page._effective_values(), mode="PL", view="intensity", pl_background=DARK, auto_baseline=True)
        results = [("all channels", workflow.full_spectrum_map(data, parameters))]
        for low, high in self.args.window:
            low, high = sorted((low, high))
            results.append((f"{low:g} to {high:g} eV", workflow.analyze(data, dict(parameters, energy_min=low, energy_max=high))))
        found = [dict(window=name, smallest=float(np.nanmin(result["data"]["z_flat"])), largest=float(np.nanmax(result["data"]["z_flat"]))) for name, result in results]
        self.note(background=dict(dark.about(), seconds=round(seconds, 2)), integrals=found)
        print(f"          F = {dark.floor:.4f}, {dark.used} of {dark.complete} spectra, {seconds:.2f} s. {dark.note()}")
        for row in found: print(f"          {row['window']}: {row['smallest']:.3f} to {row['largest']:.3f}", flush=True)

    def automatic(self):
        """PL Auto Save on a copy of the scan. The page must stay usable meanwhile."""
        import shutil
        from core.megasweep.acquisition import _sample_folder
        scan, bridge = self.args.scan, self.bridge
        root = self.folder / "auto" / _sample_folder(scan).name
        folder = root / "megasweep"
        folder.mkdir(parents=True)
        shutil.copy2(scan, folder)
        records = [path for path in scan.parent.glob("*.experiment.metadata.json") if scan.name in path.read_text(encoding="utf-8-sig", errors="replace")]
        for path in records: shutil.copy2(path, folder)
        before, states = bridge._folder, bridge._optical_states
        for key in ("pl/auto_save_since", "pl/auto_save_scans_since"): bridge.settings.setValue(key, 0.)
        bridge._optical_on["PL"], bridge._folder, bridge._optical_states = True, str(root), {}
        start = last = time.perf_counter()
        pauses, tick = [], 0.
        try:
            while not (text := bridge._optical_texts["PL"]).startswith("Saved"):
                reasons = [row for row in bridge.plAutoSaveDetails()]
                if reasons and bridge._optical_job is None and all(row["reason"].startswith("Still being measured") for row in reasons):
                    raise Skipped("The scan has no final record and changed in the last ten minutes. PL Auto Save waits for it.")
                if reasons and bridge._optical_job is None: raise StepFailed("Not saved: " + "; ".join(row["reason"] for row in reasons))
                if time.perf_counter() - start > self.args.timeout: raise StepFailed(f"It took longer than {self.args.timeout:g} s. {text}")
                if bridge._optical_job is None and time.perf_counter() - tick > 1:
                    bridge._optical_tick()
                    tick = time.perf_counter()
                self.app.processEvents()
                time.sleep(.002)
                now = time.perf_counter()
                pauses.append(now - last)
                last = now
            seconds = time.perf_counter() - start
        finally:
            bridge._optical_on["PL"], bridge._folder, bridge._optical_states = False, before, states
            bridge._optical_cancel()
        results = root / "Processed Data" / "Megasweep" / scan.stem
        files = [path for path in results.rglob("*") if path.is_file()]
        full = json.loads((results / "pl_intensity_full_spectrum.json").read_text(encoding="utf-8"))["diagnostics"]
        same = []
        for series in sorted(path for path in results.iterdir() if path.is_dir()):
            manual = self.exports / scan.stem / series.name
            if manual.is_dir():
                same.append(all((manual / path.name).is_file() and (manual / path.name).read_bytes() == path.read_bytes()
                                for path in series.iterdir() if path.suffix in (".png", ".csv")))
        self.note(automatic=dict(seconds=round(seconds, 1), files=len(files), megabytes=round(sum(path.stat().st_size for path in files) / 1e6, 1),
                                 longest_pause_ms=round(1000 * max(pauses)), text=text, records=len(records), folders=sorted(p.name for p in results.iterdir()),
                                 background=full["background"], equal_to_the_button=same or "not compared"))
        print(f"          {len(files)} files in {seconds:.0f} s, longest pause of the page {1000 * max(pauses):.0f} ms", flush=True)
        if same and not all(same): raise StepFailed("The automatic slices differ from those of the button")

    def run(self):
        reflection = self.args.mode == "Reflection"
        if not self.step("Read the file", self.read): return
        if not self.step("Open the scan" + (" and its background" if reflection else ""), self.open): return
        if self.args.only_auto:
            self.step("Save automatically", self.automatic)
            return
        if not reflection: self.step("Calculate the background", self.background)
        if self.args.only_background: return
        if not reflection and self.args.range: self.step("Type the energy range", self.type_range)
        self.step("Click the map and the cut", self.click_page)
        if self.args.only_clicks: return
        self.step("Mark the peaks", self.marks)
        if reflection:
            self.step("Click the marks to fill in the range", self.fill_ranges)
            maps = (("Fixed range", dict(view="rc_both", p2p_mode="range")), ("Tracked", dict(view="rc_both", p2p_mode="peak")))
        else:
            if not self.args.range: self.step("Type the energy range", self.type_range)
            maps = (("PL intensity and peak energy", dict(view="pl_both")),)
        for transformed, place in ((False, "gates"), (True, "doping and E-field")):
            for name, values in maps:
                self.step(f"{name}, {place}", self.one_map(f"{name.split(',')[0].lower().replace(' ', '-')}-{'d-e' if transformed else 'gates'}", transformed, **values))
            if reflection and not transformed: self.step("RC feature Peak and Dip", self.both_sides)
            self.step(f"Slices, {place}", self.slices(transformed))
        if not self.args.no_series:
            self.step("Export all slices", self.all_slices)
        if not reflection: self.step("Save automatically", self.automatic)

    def close(self):
        self.bridge.close()
        self.engine.deleteLater()
        self.spin(.1)


def main():
    args = arguments()
    folder = args.output.expanduser().resolve() / f"{datetime.now():%m%d-%H%M%S}"  # Short, because Windows limits the length of a path.
    work = isolate(folder)
    sys.path.insert(0, str(ROOT))
    from core.console import accept_any_text
    accept_any_text()
    results = args.scan.parent / "Processed Data" / "Megasweep" / args.scan.stem
    before = listing(results)
    check = Check(args, folder, work)
    try:
        check.run()
    finally:
        changed = sorted(path for path, state in listing(results).items() if before.get(path) != state)
        found = check.report(changed_in_the_usual_results=changed)
        failed, unusable = found["failed"], found["not_usable"]
        check.close()
    print(f"\n{len(failed)} of {len(check.steps)} steps failed. {folder}")
    if changed: print(f"Files of this scan in the usual results folder changed meanwhile: {len(changed)}. This check does not write there.")
    if unusable: print(f"Not usable: {unusable}")
    sys.stdout.flush()
    return 1 if failed else 3 if unusable else 0


if __name__ == "__main__":
    os._exit(main())
