#!/usr/bin/env python3
"""Run the exam and say which of its cases passed.

The exam is copied into a folder under the toolkit's home, never run from the
project, run with pytest against the project's code, and the folder is removed
again whatever happens. What the run prints is not passed on: the caller gets
one outcome per case and decides how much of it the agent may see.

Also here: listing the tests in a draft's file.

Python and pytest only. A project in another language has no exam runner yet.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

RUN_FOLDER = "exam-runs"
RESULT_NAME = "exam-result.json"
DEFAULT_TIMEOUT_SECONDS = 300
# Settings that change what a test run means, or load code before it starts. The exam
# is run without them, whatever the command that started precommit set.
SCRUBBED_VARIABLES = (
    "PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_DEBUG",
    "PYTHONOPTIMIZE", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONHOME", "PYTHONBREAKPOINT", "PYTHONDEBUG",
)
MAX_OUTPUT_CHARS = 6000
PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
PROJECT_PYTHONS = (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe")

# Written beside the opened exam. It records one outcome per test and why a file could not be loaded.
RECORDER = '''
import json
import sys

# The project goes on the path here, after Python has started, so that nothing in
# it (a sitecustomize.py, a .pth file) is loaded before the exam.
sys.path[:0] = __PROJECT_PATHS__

_outcomes = {}
_details = {}
_unloadable = {}
_RANK = {"passed": 0, "skipped": 1, "failed": 2}


def pytest_runtest_logreport(report):
    if report.when != "call" and report.outcome == "passed":
        return
    if _RANK[report.outcome] >= _RANK.get(_outcomes.get(report.nodeid, "passed"), 0):
        _outcomes[report.nodeid] = report.outcome
        if report.outcome != "passed":
            _details[report.nodeid] = str(report.longrepr)[-3000:]


def pytest_collectreport(report):
    if report.failed:
        _unloadable[report.nodeid] = str(report.longrepr)[-3000:]


def pytest_sessionfinish(session):
    with open(__RESULT_FILE__, "w", encoding="utf-8") as handle:
        json.dump({"outcomes": _outcomes, "details": _details, "unloadable": _unloadable}, handle)
'''


class ExamNotRun(Exception):
    """The exam could not be run at all; nothing about the code was learned."""


def case_key(slab: str, case: dict) -> str:
    return f"{slab}/{case['test_file']}::{function_name(case['test_name'])}"


def function_name(test_name: str) -> str:
    """The function a plan's test name ends in: ``TestScore::test_empty[a::b]`` -> ``test_empty``."""
    return str(test_name).split("[", 1)[0].rsplit("::", 1)[-1].strip()


def _python_for(project_dir: Path, configured: str = "") -> str:
    if configured:
        return configured
    for relative in PROJECT_PYTHONS:
        candidate = Path(project_dir) / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return sys.executable


STARTER = "import sys\n\nimport pytest\n\nsys.exit(pytest.main(sys.argv[1:]))\n"
STARTER_NAME = "run_exam.py"


def _open_into(folder: Path, parts: List[dict], project_dir: Path, result_file: Path) -> None:
    for part in parts:
        for name, source in part["files"].items():
            target = folder / part["slab"] / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
    paths = [str(project_dir)] + [str(project_dir / "src")] * (project_dir / "src").is_dir()
    recorder = RECORDER.replace("__PROJECT_PATHS__", repr(paths)).replace("__RESULT_FILE__", repr(str(result_file)))
    (folder / "conftest.py").write_text(recorder, encoding="utf-8")
    (folder / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    # Started as a script, not with `-m`: `-m` puts the project folder on the path before Python's own start-up.
    (folder / STARTER_NAME).write_text(STARTER, encoding="utf-8")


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


def _stop_cleanly(signum, frame):  # noqa: ARG001 — the signature a signal handler has
    raise SystemExit(143)


def run_parts(
    project_dir: Path, parts: List[dict], home: Optional[Path] = None, timeout: int = DEFAULT_TIMEOUT_SECONDS,
    python: str = "",
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Run these parts of the exam. Returns (outcome per case key, detail per failing case key).

    A case whose test did not run counts as failed: an exam test that was
    never collected proves nothing.
    """
    project_dir = Path(project_dir).resolve()
    clear_leftovers(project_dir, home)
    base = run_dir(project_dir, home)
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="exam-", dir=str(base)))
    result_file = folder / RESULT_NAME
    # A tool that gives up on the command sends SIGTERM; the opened exam must still be removed.
    try:
        previous_handler = signal.signal(signal.SIGTERM, _stop_cleanly)
    except ValueError:  # not the main thread: nothing to install, the next run clears leftovers
        previous_handler = None
    try:
        _open_into(folder, parts, project_dir, result_file)
        command = [
            _python_for(project_dir, python), str(folder / STARTER_NAME), str(folder), "--rootdir", str(folder),
            "-c", str(folder / "pytest.ini"), "--import-mode=importlib", "-p", "no:cacheprovider", "-q", "--tb=short",
        ]
        try:
            finished = subprocess.run(
                command, cwd=str(project_dir), env=_environment(project_dir),
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise ExamNotRun(f"the exam did not finish within {timeout} seconds") from None
        except OSError as exc:
            raise ExamNotRun(f"the test runner could not be started ({exc})") from exc
        try:
            raw = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ExamNotRun(
                f"pytest ended with exit code {finished.returncode} before it wrote a result"
                + _startup_error(finished.stderr)
            ) from None
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        if previous_handler is not None:
            signal.signal(signal.SIGTERM, previous_handler)
    return _per_case(parts, raw, folder.name)


def _startup_error(stderr: str) -> str:
    """Why pytest did not start, when it said so. Never a line that could come from an exam test."""
    for line in reversed((stderr or "").splitlines()):
        text = line.strip()
        if "No module named pytest" in text or "No module named 'pytest'" in text:
            return (
                ": pytest is not installed for the Python that ran it. The user can name the project's Python "
                'with "exam_python" in gates.json'
            )
        if text.startswith("ERROR: usage:") or text.startswith("pytest: error:"):
            return f": {text[:200]}"
    return ""


def _per_case(parts: List[dict], raw: dict, folder: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    seen: Dict[str, str] = {}
    seen_detail: Dict[str, str] = {}
    rank = {PASSED: 0, SKIPPED: 1, FAILED: 2}
    for node, outcome in raw.get("outcomes", {}).items():
        path, _, rest = node.partition("::")
        key = f"{path}::{function_name(rest)}"
        if rank.get(outcome, 2) >= rank.get(seen.get(key, PASSED), 0):
            seen[key] = outcome if outcome in rank else FAILED
            if node in raw.get("details", {}):
                seen_detail[key] = raw["details"][node]
    unloadable = {node.partition("::")[0]: text for node, text in raw.get("unloadable", {}).items()}

    outcomes: Dict[str, str] = {}
    details: Dict[str, str] = {}
    for part in parts:
        for case in part["plan"]["cases"]:
            key = case_key(part["slab"], case)
            file_key = f"{part['slab']}/{case['test_file']}"
            if file_key in unloadable:
                outcomes[key] = FAILED
                details[key] = "the test file could not be loaded:\n" + unloadable[file_key]
            elif key not in seen:
                outcomes[key] = FAILED
                details[key] = "the test did not run"
            else:
                # A skipped exam test proved nothing, so it does not pass.
                outcomes[key] = PASSED if seen[key] == PASSED else FAILED
                if outcomes[key] == FAILED:
                    details[key] = seen_detail.get(key, "the test was skipped")
            if key in details:
                # pytest prints the folder the exam was opened into; it is gone by now and says nothing.
                details[key] = re.sub(r"[^\s'\"]*" + re.escape(folder) + r"[/\\]", "", details[key])[-MAX_OUTPUT_CHARS:]
    return outcomes, details


def load_error_line(detail: str) -> str:
    """The one line that says why a test file could not be loaded (a missing module or name), or ""."""
    if not detail.startswith("the test file could not be loaded"):
        return ""
    for line in reversed(detail.splitlines()):
        text = line.strip().lstrip("E").strip()
        if text.startswith(("ModuleNotFoundError", "ImportError", "AttributeError", "SyntaxError", "NameError")):
            return text[:200]
    return ""


# --- Reading a draft's test files ---------------------------------------------------------


def _is_test_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")


def tests_outside_the_plan(source: str) -> List[str]:
    """Test functions pytest or unittest could run that ``tests_in`` does not list.

    A test under an ``if``, inside another function, or in a class not named
    ``Test...`` would run without a case in the plan, so its failure would be
    ignored. A draft that holds one is refused.
    """
    listed = tests_in(source)
    found = [node.name for node in ast.walk(ast.parse(source)) if _is_test_function(node)]
    return sorted({name for name in found if found.count(name) > listed.count(name)})


def tests_in(source: str) -> List[str]:
    """Names of the test functions in a Python test file, at the top level and inside Test classes."""
    names: List[str] = []

    def visit(nodes: list) -> None:
        for node in nodes:
            if _is_test_function(node):
                names.append(node.name)
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                visit(node.body)

    visit(ast.parse(source).body)
    return names
