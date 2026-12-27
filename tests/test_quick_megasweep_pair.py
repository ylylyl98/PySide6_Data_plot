"""Peak-to-peak and peak position together, from the page to the saved files. Every name and value is made up."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

from tests.test_quick_megasweep_peaks import moving, write_scan


class PairPageTests(unittest.TestCase):
    def test_two_maps_share_everything_but_their_colors(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1",
                               MPLCONFIGDIR=matplotlib.get_configdir(), LOCALAPPDATA=folder, HOME=folder,
                               XDG_CONFIG_HOME=folder, XDG_CACHE_HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_pair", folder],
                                    cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    from matplotlib.backend_bases import MouseEvent
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtCore import QSettings
    import time
    from core.megasweep import megasweep_analysis, workflow
    from ui_qt.quick.megasweep_bridge import MegasweepBridge

    app = QGuiApplication([])
    root = (temp / "data" / "YZ900").resolve()
    table, reference = write_scan(root)
    bridge = MegasweepBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat), session_directory=temp / "sessions")
    contrasts, original = [], megasweep_analysis.compute_rc_spectra

    def settle():
        until = time.monotonic() + 40
        while bridge.snapshot["busy"] or bridge._timer.isActive() or bridge._pending:
            assert time.monotonic() < until, bridge.snapshot["status"]
            app.processEvents()
            time.sleep(.004)
        for _ in range(10):
            app.processEvents()
        assert not bridge.snapshot["error"], bridge.snapshot["error"]

    def change(**values):
        for key, value in values.items():
            bridge.setParameter(key, value)
        settle()

    def files():
        return sorted(p.name for p in (root / "Processed Data").rglob("*.*") if p.is_file())

    bridge.setParameter("mode", "Reflection")
    bridge.setExperimentFolder(str(root))
    bridge.selectFiles([str(table)])
    bridge.openFiles("background", [str(reference)])
    settle()
    bridge.invoke("return-to-map")
    settle()
    change(energy_min=1.82, energy_max=1.86)
    single, limits = bridge._result["z"].copy(), dict(cmap="RdBu")
    change(**limits)
    change(view="rc_peak")
    alone = bridge._result["z"].copy()

    megasweep_analysis.compute_rc_spectra = lambda *a, **k: contrasts.append(1) or original(*a, **k)
    change(view="rc_both")
    assert len(contrasts) == 1, "The contrast was calculated more than once"
    megasweep_analysis.compute_rc_spectra = original
    values = bridge.snapshot["values"]
    assert (values["energy_min"], values["energy_max"], values["auto_energy_window"]) == (1.82, 1.86, False)
    # The same numbers as each map alone, with the colors that each had.
    first, second = bridge._result, bridge._result["second"]
    assert np.array_equal(first["z"], single, equal_nan=True) and np.array_equal(second["z"], alone, equal_nan=True)
    assert (values["cmap"], values["second_cmap"]) == ("RdBu", "RdBu_r")
    left, right = bridge._pair_axes
    figure = bridge._canvas.figure
    bridge._canvas.set_logical_size(1200, 600)
    bridge._canvas.draw()
    assert left.get_position().y0 == right.get_position().y0 and left.get_position().x1 < right.get_position().x0
    bridge._canvas.set_logical_size(500, 700)
    bridge._canvas.draw()
    assert left.get_position().x0 == right.get_position().x0 and left.get_position().y0 > right.get_position().y1
    bridge._canvas.set_logical_size(1200, 600)
    bridge._canvas.draw()

    # Zoom and typed limits hold for both, colors for one.
    assert [row["key"] for row in bridge.mapLimits()] == ["x_auto", "y_auto", "color_auto", "second_color_auto"]
    left.set_xlim(-2, 3)
    assert right.get_xlim() == (-2, 3)
    assert not bridge.applyMapLimits([dict(key="x_auto", automatic=True, low=0, high=0)])
    assert right.get_xlim()[0] < -6
    assert not bridge.applyMapLimits([dict(key="y_auto", automatic=False, low="-4", high="4")])
    assert left.get_ylim() == right.get_ylim() == (-4, 4)
    before = left.collections[0].get_clim()
    assert not bridge.applyMapLimits([dict(key="second_color_auto", automatic=False, low="1.83", high="1.85")])
    assert right.collections[0].get_clim() == (1.83, 1.85) and left.collections[0].get_clim() == before
    bridge.setParameter("second_cmap", "RdBu")
    assert right.collections[0].get_cmap().name == "RdBu"

    # The pointer on one map shows on the other.
    draws = bridge._canvas.draw_count
    bridge._canvas.draw()
    x, y = right.transData.transform((1., 2.))
    bridge._canvas.callbacks.process("motion_notify_event", MouseEvent("motion_notify_event", bridge._canvas, x, y))
    assert np.allclose(np.ravel(bridge._pointer._marks[0].get_data()), (1, 2)) and bridge._canvas.draw_count == draws + 1

    # One save writes both, with the same range, background and scan. A second one adds nothing.
    change(save_both_maps=False)
    bridge.invoke("export")
    settle()
    names = files()
    assert names == sorted(f"{stem}{ext}" for stem in ("rc_p2p_1.82-1.86eV", "rc_position_auto_1.82-1.86eV") for ext in (".csv", ".png", ".json")), names
    folder = next((root / "Processed Data").rglob("*.png")).parent
    p2p, position = (json.loads((folder / name).read_text(encoding="utf-8")) for name in names if name.endswith(".json"))
    assert (p2p["parameters"]["view"], position["parameters"]["view"]) == ("rc_p2p", "rc_peak")
    assert (position["parameters"]["vmin"], position["parameters"]["vmax"], position["parameters"]["cmap"]) == (1.83, 1.85, "RdBu")
    for key in ("energy_min", "energy_max", "background_role", "xmin", "ymin", "transformed", "tg_is_y"):
        assert p2p["parameters"][key] == position["parameters"][key], key
    assert p2p["source_path"] == position["source_path"] and p2p["background_sources"] == position["background_sources"]
    assert not any(key.startswith("second_") for key in p2p["parameters"])
    bridge.invoke("export")
    settle()
    assert files() == names
    # Alone, each map is the same figure.
    change(view="rc_peak")
    assert bridge.snapshot["values"]["vmin"] == 1.83
    bridge.invoke("export")
    settle()
    assert files() == names, files()

    # In both coordinates.
    change(view="rc_both", ratio=1.2, save_both_maps=True)
    bridge.invoke("export")
    settle()
    assert len(files()) == 12 and "rc_position_auto_1.82-1.86eV_D-E.csv" in files(), files()

    # A new range moves both maps at once.
    change(energy_max=1.87)
    assert {part["parameters"]["energy_max"] for part in (bridge._result, bridge._result["second"])} == {1.87}

    # Beside a cut stand both maps, and the two curves with their own axes.
    change(view="slice", cut_type="x", cut_value=0.)
    bridge._canvas.set_logical_size(1200, 600)
    bridge._canvas.draw()
    assert len(bridge._cut_map.axes) == 2 and len(bridge._cut_curves) == 2
    curve = bridge._cut_curves[1].lines[0]
    assert np.nanmedian(np.abs(curve.get_xdata() - moving(0, curve.get_ydata()))) < .006
    assert bridge._cut_curves[0].get_shared_y_axes().joined(bridge._cut_curves[0], figure.axes[0])
    if os.environ.get("DPTK_SCREENSHOTS"):
        figure.savefig(Path(os.environ["DPTK_SCREENSHOTS"]) / "pair-cut.png")
        change(view="rc_both")
        bridge._canvas.draw()
        figure.savefig(Path(os.environ["DPTK_SCREENSHOTS"]) / "pair-map.png")
        change(view="slice")
    bridge.invoke("return-to-map")
    settle()
    assert bridge.snapshot["values"]["view"] == "rc_both" and bridge._pair_axes
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
