"""Run report template checks and installs outside the UI process."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from core.report.check_update import valid_version
from core.report.template_store import MIN_VERSION


PACKAGE_VERSION = MIN_VERSION
CHECK_TIMEOUT_SECONDS = 10
UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class CheckResult:
    status: str
    package_version: int | None = None
    website_version: int | None = None
    changes: tuple[str, ...] = ()
    ui_version: str | None = None


def handoff_directories(configured_directory=""):
    override = (configured_directory or os.environ.get("DPTK_REPORT_HANDOFF_DIR", "")).strip()
    return (override,) if override else ()


def _python_command():
    if not getattr(sys, "frozen", False):
        return [sys.executable] if sys.executable else []
    if sys.platform == "win32":
        # Frozen DPTK cannot interpret a Python script. Use a locally installed
        # launcher by absolute path so the working directory and PATH are irrelevant.
        for variable, suffix in (
            ("SystemRoot", "py.exe"),
            ("LOCALAPPDATA", "Programs/Python/Launcher/py.exe"),
        ):
            root = Path(os.environ.get(variable, ""))
            if root.is_absolute() and (launcher := root / suffix).is_file():
                return [str(launcher), "-3.12"]
    return []


def _parse_result(stdout, current_version):
    lines = stdout.splitlines()
    if len(lines) != 1 or len(lines[0]) > 65536:
        raise ValueError("Expected one JSON result")
    output = json.loads(lines[0])
    if not isinstance(output, dict):
        raise ValueError("Expected a status object")
    status = output.get("status")
    if status in ("missing", "unavailable", "invalid"):
        return CheckResult(status)
    package, website = output.get("package_version"), output.get("website_version")
    if (status not in ("up_to_date", "update_available")
            or not valid_version(package) or not valid_version(website)
            or (package > current_version) != (status == "update_available")):
        raise ValueError("Inconsistent version result")
    changes = output.get("changes", []) if status == "update_available" else []
    if (not isinstance(changes, list)
            or (status == "update_available" and not 1 <= len(changes) <= 12)
            or any(not isinstance(line, str) or not 1 <= len(line) <= 200
                   or not line.isprintable() for line in changes)):
        raise ValueError("Invalid change summary")
    return CheckResult(status, package, website, tuple(changes))


def check_template_update(directories, current_version=PACKAGE_VERSION):
    """Run the reviewed local checker in a worker with one deadline per check."""
    if not directories or not valid_version(current_version):
        return CheckResult(UNCONFIRMED)
    script = Path(__file__).with_name("check_update.py").absolute()
    try:
        python = _python_command()
        if not python or not script.is_file():
            return CheckResult(UNCONFIRMED)
        deadline = monotonic() + CHECK_TIMEOUT_SECONDS
        for directory in directories:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            process = subprocess.run(
                [*python, "-I", "-B", str(script), str(directory), str(current_version)],
                cwd=script.parent, capture_output=True, input="",
                timeout=remaining, check=True, text=True, encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            result = _parse_result(process.stdout, current_version)
            if result.status not in ("missing", "unavailable"):
                return result
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        pass
    return CheckResult(UNCONFIRMED)


def sync_templates(_directories=()):
    """Use a killable helper so disconnected network shares cannot stall DPTK."""
    from .template_store import store_path

    try:
        if not (store_path() / "trust.json").is_file():
            return CheckResult("not_enrolled")
        with TemporaryDirectory(prefix="dptk-template-") as folder:
            output = Path(folder) / "result.json"
            if getattr(sys, "frozen", False):
                args = [sys.executable]
            else:
                entry = Path(__file__).resolve().parents[2] / "run_qt.py"
                args = [sys.executable, "-s", "-B", str(entry)]
            env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
            subprocess.run(
                [*args, "--update-report-template", str(output)], env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=40, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            value = json.loads(output.read_text(encoding="utf-8"))
            status = value["status"]
            if status not in ("up_to_date", "installed", "paused", "rollback_rejected", "not_enrolled",
                              "unavailable", "rejected", "unconfirmed"):
                return CheckResult(UNCONFIRMED)
            return CheckResult(status, value.get("package_version"), value.get("website_version"),
                               tuple(value.get("changes", ())), value.get("ui_version"))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return CheckResult(UNCONFIRMED)


def worker(output):
    from .project import encode, write
    from .template_probe import probe
    from .template_store import store_path, sync

    write(Path(output), encode(sync(store_path(), probe=probe)), create=True)
    return 0
