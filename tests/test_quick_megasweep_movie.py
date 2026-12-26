"""The video window starts with what the slice shows. Every name and value is made up."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

from tests.test_quick_megasweep_peaks import write_scan


class MovieWindowTests(unittest.TestCase):
    def test_movie_adopts_the_slice_and_keeps_edits(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", MPLCONFIGDIR=matplotlib.get_configdir(),
                               LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_movie", folder],
                                    cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_settings_of_earlier_versions(self):
        from core.megasweep.spectral_movie import MovieOptions
        MovieOptions(hold=.25, color_mode="global").validate()
        with self.assertRaises(ValueError):
            MovieOptions(cmap="no such map").validate()


def main(temp):
    import shutil
    import time
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from core.megasweep.megasweep_analysis import display_extrema
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table, reference = write_scan(root)
    another = shutil.copy(table, table.with_name("YZ900~bg-6to6x17_tg-6to6x17~760nm_0.1sx20~pb_PIXIS.csv"))
    bridge = MegasweepBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat), session_directory=temp / "sessions")

    def settle():
        until = time.monotonic() + 60
        while bridge.snapshot["busy"] or bridge._timer.isActive() or bridge._pending or bridge._movie_timer.isActive():
            assert time.monotonic() < until, bridge.snapshot["status"]
            app.processEvents()
            time.sleep(.004)
        app.processEvents()
        assert not bridge.snapshot["error"] and not bridge.snapshot["movieError"], (bridge.snapshot["error"], bridge.snapshot["movieError"])

    def change(**values):
        for key, value in values.items():
            bridge.setParameter(key, value)
        settle()

    def reopen():
        bridge.invoke("movie-close")
        bridge.invoke("movie-open")
        settle()
        return bridge.snapshot["movieOptions"]

    def limits():
        return bridge._preview_session.limits

    def open_scan(path):
        bridge.selectFiles([str(path)])
        bridge.openFiles("background", [str(reference)])
        settle()
        change(view="slice", cut_type="x", cut_value=0.)
        bridge.invoke("show-spectral-cut")
        settle()

    bridge.setParameter("mode", "Reflection")
    bridge.setExperimentFolder(str(root))
    open_scan(table)
    for key, value in dict(width=420, height=288, hold=.1, fps=10).items():
        bridge.setParameter("movie." + key, value)

    # Automatic colors of the slice are one scale for the movie, which starts at the shown slice.
    options = reopen()
    assert options["color_mode"] == "global" and options["cmap"] == "RdBu_r" and options["x_min"] is None
    assert bridge.snapshot["moviePreviewUrl"] and bridge._preview_value == 0.
    whole = limits()["clim"]
    assert whole[1] > .3 and abs(whole[0]) < .1, "The contrast is not centered at 0"

    # Colormap, typed colors and the shown ranges come along, also when the view was only zoomed.
    bridge.setParameter("cmap", "RdBu")
    bridge.applyMapLimits([dict(key="color_auto", automatic=False, low="-0.03", high="0.04")])
    bridge._map_axes().set_xlim(1.82, 1.87)
    options = reopen()
    assert (options["cmap"], options["color_mode"], options["vmin"], options["vmax"]) == ("RdBu", "manual", -.03, .04), options
    assert (options["x_min"], options["x_max"]) == (1.82, 1.87) and limits()["clim"] == (-.03, .04)

    # Global limits hold for the shown energies only.
    bridge.setParameter("movie.color_mode", "global")
    settle()
    data = bridge._cached_dataset(bridge._state["source"], "Reflection")
    from core.megasweep.megasweep_analysis import compute_rc_spectra, load_spectral_csv
    contrast = compute_rc_spectra(data["Intensity"], load_spectral_csv(str(reference))["Intensity"].mean(axis=0))
    inside = (data["energy"] >= 1.82) & (data["energy"] <= 1.87)
    # Edited limits stay for this scan, and one typed bound keeps the other one as it is shown.
    assert np.allclose(limits()["clim"], display_extrema(contrast[:, inside].ravel()), atol=.003), limits()
    low, high = limits()["clim"]
    url = bridge.snapshot["moviePreviewUrl"]
    bridge.setParameter("movie.vmin", -.02)
    settle()
    options = bridge.snapshot["movieOptions"]
    assert options["color_mode"] == "manual" and (options["vmin"], options["vmax"]) == (-.02, high) and bridge.snapshot["moviePreviewUrl"] != url
    bridge.setParameter("movie.x_max", 1.88)
    settle()
    assert limits()["xlim"] == (1.82, 1.88)
    bridge.setParameter("cmap", "RdBu_r")
    options = reopen()
    assert options["vmin"] == -.02 and options["x_max"] == 1.88 and options["cmap"] == "RdBu_r", options

    # The second derivative is another signal, whose shared limits stay symmetric.
    change(derivative="second_derivative", color_auto=True)
    options = reopen()
    assert options["color_mode"] == "global" and limits()["clim"][0] == -limits()["clim"][1]
    change(derivative="spectrum")

    bridge.setParameter("movie.vmax", .05)
    settle()
    bridge.invoke("export-video")
    settle()
    sidecar, = (root / "Processed Data").rglob("*.settings.json")
    saved = json.loads(sidecar.read_text())
    assert saved["options"]["cmap"] == "RdBu_r" and saved["view"]["clim"][1] == .05 and saved["view"]["xlim"] == [1.82, 1.88]

    # Another scan starts with its own slice again.
    bridge.invoke("movie-close")
    open_scan(another)
    options = reopen()
    assert options["color_mode"] == "global" and options["x_min"] is None, options
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
