from __future__ import annotations

if __name__ == '__main__':
    # Dispatch frozen process workers before importing Qt or creating an app.
    from multiprocessing import freeze_support
    freeze_support()
    import sys
    if sys.argv[1:2] == ["--watch-report-background"]:
        from core.report.__main__ import main as report_main
        raise SystemExit(report_main(["--watch", *sys.argv[2:]]))
    if sys.argv[1:2] == ["--update-report-template"] and len(sys.argv) == 3:
        from core.report.template_update import worker
        raise SystemExit(worker(sys.argv[2]))
    from windows_source import protect_source_code
    protect_source_code()
    # Take the lifetime guard before importing application code. Child analysis
    # processes have their own IPC and are dispatched separately below.
    if not any(flag in sys.argv for flag in (
        "--mcd-organizer-quick", "--mcd-organizer", "--peak-analysis-quick", "--peak-analysis",
        "--drr-analysis-quick", "--drr-analysis", "--check-quick-display",
        "--check-megasweep-runtime", "--check-powerpoint-integration",
    )):
        from windows_source import acquire_source_instance
        if not acquire_source_instance():
            raise SystemExit(0)
        if not getattr(sys, "frozen", False):
            from scripts.source_dependencies import repair_in_background
            repair_in_background()

import sys
import os
import argparse
import faulthandler
import logging
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QIcon

from app_version import __version__

from windows_source import app_user_model_id

APP_USER_MODEL_ID = app_user_model_id()
APP_ICON_PATH = Path("assets") / "icons" / "app_icon.ico"
_diagnostic_stream = None


def enable_crash_diagnostics() -> None:
    """Keep Python/Qt error output available after a pythonw native abort."""
    global _diagnostic_stream
    if _diagnostic_stream is not None:
        return
    log_dir = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'DPTK' / 'logs'
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        stream = (log_dir / f'app-{stamp}-{os.getpid()}.log').open('a', encoding='utf-8', buffering=1)
    except OSError:
        return
    _diagnostic_stream = stream  # faulthandler requires an open file for the process lifetime.
    if sys.stderr is None:
        sys.stderr = stream
    if sys.stdout is None:
        sys.stdout = stream
    stream.write(f'DPTK {__version__} | Python {sys.version} | {Path(__file__).resolve()}\n')
    # Windows also reports exceptions that COM or another caller handles. CPython reads the
    # stacks of all threads for that while they run, which ended the process on 3.13.9.
    windows = sys.platform == 'win32'
    if windows:
        stream.write('A "Windows fatal exception" below can be harmless. The process handled it if later entries follow.\n')
    faulthandler.enable(file=stream, all_threads=not windows)
    logger = logging.getLogger('dptk')
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger.addHandler(handler)
    from PySide6.QtCore import qInstallMessageHandler, QtMsgType

    def qt_message(kind, context, message):
        stream.write(f'Qt {kind}: {message}\n')
        if kind == QtMsgType.QtFatalMsg:
            faulthandler.dump_traceback(file=stream, all_threads=True)

    qInstallMessageHandler(qt_message)


def resource_path(relative_path: str | Path) -> Path:
    base_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base_path / relative_path


def set_windows_app_user_model_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def load_app_icon() -> QIcon:
    icon_path = resource_path(APP_ICON_PATH)
    if icon_path.exists():
        return QIcon(str(icon_path))
    return QIcon()


def main() -> int:
    from core.console import accept_any_text
    accept_any_text()
    enable_crash_diagnostics()
    if "--mcd-organizer-quick" in sys.argv or "--mcd-organizer" in sys.argv:
        index = sys.argv.index("--mcd-organizer-quick" if "--mcd-organizer-quick" in sys.argv else "--mcd-organizer")
        from run_mcd_organizer_quick import main as organizer_quick_main
        return organizer_quick_main(sys.argv[index + 1:])
    if "--peak-analysis-quick" in sys.argv or "--peak-analysis" in sys.argv:
        index = sys.argv.index("--peak-analysis-quick" if "--peak-analysis-quick" in sys.argv else "--peak-analysis")
        from run_peak_analysis_quick import main as peak_quick_main
        return peak_quick_main(sys.argv[index + 1:])
    if "--drr-analysis-quick" in sys.argv or "--drr-analysis" in sys.argv:
        index = sys.argv.index("--drr-analysis-quick" if "--drr-analysis-quick" in sys.argv else "--drr-analysis")
        from run_drr_analysis_quick import main as drr_quick_main
        return drr_quick_main(sys.argv[index + 1:])
    if "--qt-quick" in sys.argv:
        from run_quick import main as quick_main
        return quick_main([value for value in sys.argv[1:] if value != "--qt-quick"], production=True)
    if "--check-quick-display" in sys.argv:
        from scripts.check_quick_display import check_quick_display
        return check_quick_display()
    if "--check-megasweep-runtime" in sys.argv:
        index = sys.argv.index("--check-megasweep-runtime")
        from ui_qt.quick.megasweep_runtime_check import main as megasweep_runtime_check
        return megasweep_runtime_check(sys.argv[index + 1:])
    if "--check-powerpoint-integration" in sys.argv:
        from core.presentation import powerpoint_integration_available

        available, _message = powerpoint_integration_available()
        return 0 if available else 2

    if "--legacy-widgets" not in sys.argv:
        from run_quick import main as quick_main
        return quick_main(sys.argv[1:], production=True)

    from windows_source import acquire_source_instance
    if not acquire_source_instance():
        return 0
    set_windows_app_user_model_id()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--drr-display", choices=("quick", "widgets"),
                        default=os.environ.get("DPTK_DRR_DISPLAY", "quick"))
    display_options, qt_options = parser.parse_known_args([value for value in sys.argv[1:] if value != "--legacy-widgets"])
    if display_options.drr_display not in {"quick", "widgets"}:
        parser.error("DPTK_DRR_DISPLAY must be 'quick' or 'widgets'")

    from PySide6.QtWidgets import QApplication
    app = QApplication([sys.argv[0], *qt_options])
    from ui_qt.typography import install_application_font
    install_application_font(app)
    app.setApplicationName("DPTK Desktop")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("ylylyl98")
    app.setStyle("Fusion")
    from ui_qt.theme import install_theme

    install_theme(app)
    app_icon = load_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    from ui_qt.main_window import MainWindow

    window = MainWindow(drr_display_backend=display_options.drr_display)
    if not app_icon.isNull():
        window.setWindowIcon(app_icon)
    window.show()
    from windows_source import attach_source_window
    attach_source_window(window)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
