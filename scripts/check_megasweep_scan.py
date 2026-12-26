"""Walk through the Megasweep page with a real scan, without a window, and keep a picture, the time and the errors of each step.

    python scripts/check_megasweep_scan.py SCAN.csv --background REFERENCE.csv --role n --output FOLDER
    python scripts/check_megasweep_scan.py SCAN.csv --mode PL --range 1.62 1.66 --output FOLDER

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
    parser.add_argument("--no-series", action="store_true", help="leave out Export all slices and the video")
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
        settings.setValue("drr/auto_save", False)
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
        self.wait(lambda: not page.snapshot["busy"] and not page._timer.isActive() and not page._movie_timer.isActive(), "The calculation")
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
        folders = sorted({str(Path(file).parent) for file in self.notes["files"]})
        self.note(files=len(self.notes["files"]), folders=folders,
                  pictures_saved=sum(len(list((self.folder / folder).glob("*.png"))) for folder in folders))
        self.picture("all-slices")

    def video(self):
        self.put(view="slice")
        self.page.invoke("movie-open")
        try:
            self.spin(.2)
            self.settle()
            self.wait(lambda: self.page.snapshot["moviePreviewUrl"] or self.page.snapshot["movieError"], "The video preview")
            if self.page.snapshot["movieError"]: raise StepFailed(self.page.snapshot["movieError"])
            self.note(frames=self.page.snapshot["moviePreviewFrameCount"])
            self.picture("video-window")
            self.export("export-video")
            if not any(file.endswith(".mp4") for file in self.notes["files"]): raise StepFailed("No MP4 was saved")
        finally:
            self.page.invoke("movie-close")

    def run(self):
        reflection = self.args.mode == "Reflection"
        if not self.step("Read the file", self.read): return
        if not self.step("Open the scan" + (" and its background" if reflection else ""), self.open): return
        self.step("Mark the peaks", self.marks)
        if reflection:
            self.step("Click the marks to fill in the range", self.fill_ranges)
            maps = (("Fixed range", dict(view="rc_both", p2p_mode="range")), ("Tracked", dict(view="rc_both", p2p_mode="peak")))
        else:
            self.step("Type the energy range", self.type_range)
            maps = (("PL intensity and peak energy", dict(view="pl_both")),)
        for transformed, place in ((False, "gates"), (True, "doping and E-field")):
            for name, values in maps:
                self.step(f"{name}, {place}", self.one_map(f"{name.split(',')[0].lower().replace(' ', '-')}-{'d-e' if transformed else 'gates'}", transformed, **values))
            if reflection and not transformed: self.step("RC feature Peak and Dip", self.both_sides)
            self.step(f"Slices, {place}", self.slices(transformed))
        if not self.args.no_series:
            self.step("Export all slices", self.all_slices)
            self.step("Video", self.video)

    def close(self):
        self.bridge.close()
        self.engine.deleteLater()
        self.spin(.1)


def main():
    args = arguments()
    folder = args.output.expanduser().resolve() / f"{datetime.now():%m%d-%H%M%S}"  # Short, because Windows limits the length of a path.
    work = isolate(folder)
    sys.path.insert(0, str(ROOT))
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
