#!/usr/bin/env python3
"""Run the exam and say which of its cases passed. The same for every language.

A case is one command (``{python} -m pytest {exam}/test_checkout.py``,
``npx playwright test {exam}/checkout.spec.ts``, ``go test {exam}/...``,
``sh {exam}/checkout.sh``). It passed when the command ended with exit code 0.
What a failing command printed last is the error.

The exam's files are copied into a folder under the toolkit's home, never run
from the project; ``{exam}`` in a command stands for that folder and
``{python}`` for the project's Python. The commands run with the project as
their working folder, or with another folder when the caller wants to know
how the exam does without the app (an empty folder) or on the code before the
change.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

RUN_FOLDER = "exam-runs"
DEFAULT_TIMEOUT_SECONDS = 300
EXAM_PLACE = "{exam}"
PYTHON_PLACE = "{python}"
# Settings that change what a test run means, or load code before it starts. The exam
# is run without them, whatever the command that started precommit set.
SCRUBBED_VARIABLES = (
    "PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_DEBUG",
    "PYTHONOPTIMIZE", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONHOME", "PYTHONBREAKPOINT", "PYTHONDEBUG",
    "NODE_OPTIONS", "JEST_WORKER_ID", "RUBYOPT", "JAVA_TOOL_OPTIONS", "GOFLAGS",
)
MAX_OUTPUT_CHARS = 3000
PROJECT_PYTHONS = (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe")


class ExamNotRun(Exception):
    """The exam could not be run at all; nothing about the code was learned."""


def _home(home: Optional[Path] = None) -> Path:
    return Path(home) if home else Path.home()


def run_dir(project_dir: Path, home: Optional[Path] = None) -> Path:
    """Where this project's exam is copied to while it runs: outside the project, one folder per project."""
    name = hashlib.sha256(str(Path(project_dir).resolve()).encode("utf-8")).hexdigest()[:16]
    return _home(home) / ".agent-toolkit" / RUN_FOLDER / name


def clear_leftovers(project_dir: Path, home: Optional[Path] = None) -> None:
    """Remove any exam left by a run that was killed before it could tidy up."""
    base = run_dir(project_dir, home)
    if base.is_dir():
        for leftover in base.iterdir():
            shutil.rmtree(leftover, ignore_errors=True)


def python_for(project_dir: Path, configured: str = "") -> str:
    if configured:
        return configured
    for relative in PROJECT_PYTHONS:
        candidate = Path(project_dir) / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return sys.executable


def _inside(path: str, folder: Path) -> bool:
    try:
        Path(os.path.realpath(path or ".")).relative_to(folder)
        return True
    except ValueError:
        return False


def _environment(project_dir: Path) -> Dict[str, str]:
    environment = {key: value for key, value in os.environ.items() if key not in SCRUBBED_VARIABLES}
    kept = [entry for entry in environment.get("PYTHONPATH", "").split(os.pathsep) if entry and not _inside(entry, project_dir)]
    environment.pop("PYTHONPATH", None)
    if kept:
        environment["PYTHONPATH"] = os.pathsep.join(kept)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def command_of(case: dict, folder: Path, python: str) -> List[str]:
    """The case's command as a list of words, with the places filled in. No shell is involved."""
    words = shlex.split(str(case["run"]))
    return [word.replace(EXAM_PLACE, str(folder)).replace(PYTHON_PLACE, python) for word in words]


def _stop_cleanly(signum, frame):  # noqa: ARG001 — the signature a signal handler has
    raise SystemExit(143)


ON_WINDOWS = os.name == "nt"


def _end(process: subprocess.Popen) -> None:
    """Stop the command and everything it started (a test may have started the app)."""
    if ON_WINDOWS:
        # Windows has no process groups to signal: taskkill /T ends the command and its children.
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            process.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        process.kill()


def _run_one(command: List[str], cwd: Path, environment: Dict[str, str], seconds: float, label: str) -> Tuple[bool, str]:
    # What the command prints goes to a file, not a pipe: a pipe stays open for as long as anything the
    # command started is still running, and the run would wait for that instead of for the command.
    with tempfile.TemporaryFile() as printed:
        try:
            process = subprocess.Popen(
                command, cwd=str(cwd), env=environment, stdin=subprocess.DEVNULL, stdout=printed, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            raise ExamNotRun(f"the command of {label} could not be started ({exc})") from exc
        try:
            code = process.wait(timeout=max(seconds, 1))
        except subprocess.TimeoutExpired:
            raise ExamNotRun("timeout") from None
        finally:
            # Always, also after a clean exit: a test may have started the app and left it running.
            _end(process)
            process.wait()
        size = printed.seek(0, os.SEEK_END)
        printed.seek(max(size - 4 * MAX_OUTPUT_CHARS, 0))
        output = printed.read().decode("utf-8", errors="replace")
    return code == 0, output[-MAX_OUTPUT_CHARS:]


def run_cases(
    project_dir: Path, exam: dict, home: Optional[Path] = None, timeout: int = DEFAULT_TIMEOUT_SECONDS,
    python: str = "", cwd: Optional[Path] = None,
) -> Tuple[Dict[str, bool], Dict[str, str]]:
    """Run every case of this exam. Returns (passed per case id, what each failing command printed last).

    ``exam`` is ``{"files": {relative path: bytes}, "cases": [{"id", "run", ...}]}``.
    ``cwd`` is where the commands run; the project when not given.
    """
    project_dir = Path(project_dir).resolve()
    clear_leftovers(project_dir, home)
    base = run_dir(project_dir, home)
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="exam-", dir=str(base)))
    # A tool that gives up on the command sends SIGTERM; the copy of the exam must still be removed.
    try:
        previous_handler = signal.signal(signal.SIGTERM, _stop_cleanly)
    except ValueError:  # not the main thread: nothing to install, the next run clears leftovers
        previous_handler = None
    passed: Dict[str, bool] = {}
    printed: Dict[str, str] = {}
    try:
        for relative, data in exam["files"].items():
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        environment = _environment(project_dir)
        interpreter = python_for(project_dir, python)
        ends_at = time.monotonic() + timeout
        for case in exam["cases"]:
            try:
                ok, output = _run_one(
                    command_of(case, folder, interpreter), Path(cwd or project_dir), environment,
                    ends_at - time.monotonic(), case["id"],
                )
            except ExamNotRun as exc:
                if str(exc) == "timeout":
                    raise ExamNotRun(f"the exam did not finish within {timeout} seconds (it was at {case['id']})") from None
                raise
            passed[case["id"]] = ok
            if not ok:
                # The folder the exam was copied to is gone by now and says nothing.
                printed[case["id"]] = output.replace(str(folder) + os.sep, "").replace(str(folder), "")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        if previous_handler is not None:
            signal.signal(signal.SIGTERM, previous_handler)
    return passed, printed
