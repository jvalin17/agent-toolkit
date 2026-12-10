#!/usr/bin/env python3
"""Run the sealed exam and say which of its cases passed.

The exam is opened into a folder under the toolkit's home, never into the
project, run with pytest against the project's code, and the folder is removed
again whatever happens. What the run prints is not passed on: the caller gets
one outcome per case and decides how much of it the agent may see.

Also here: cutting the failing tests out of an exam file, for the level at
which they are handed to the implementer.

Python and pytest only. A project in another language has no exam runner yet.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_seal as seal

RUN_FOLDER = "run"
RESULT_NAME = "exam-result.json"
DEFAULT_TIMEOUT_SECONDS = 600
MAX_OUTPUT_CHARS = 6000
PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
PROJECT_PYTHONS = (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe")

# Written beside the opened exam. It records one outcome per test and why a file could not be loaded.
RECORDER = '''
import json
import os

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
    with open(os.environ["ATK_EXAM_RESULT"], "w", encoding="utf-8") as handle:
        json.dump({"outcomes": _outcomes, "details": _details, "unloadable": _unloadable}, handle)
'''


class ExamNotRun(Exception):
    """The exam could not be run at all; nothing about the code was learned."""


def case_key(slab: str, case: dict) -> str:
    return f"{slab}/{case['test_file']}::{function_name(case['test_name'])}"


def function_name(test_name: str) -> str:
    """The function a plan's test name ends in: ``TestScore::test_empty[2]`` -> ``test_empty``."""
    return str(test_name).rsplit("::", 1)[-1].split("[", 1)[0].strip()


def _python_for(project_dir: Path) -> str:
    for relative in PROJECT_PYTHONS:
        candidate = Path(project_dir) / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return sys.executable


def _open_into(folder: Path, parts: List[dict]) -> None:
    for part in parts:
        for name, source in part["files"].items():
            target = folder / part["slab"] / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
    (folder / "conftest.py").write_text(RECORDER, encoding="utf-8")
    (folder / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")


def _environment(project_dir: Path, result_file: Path) -> Dict[str, str]:
    environment = {key: value for key, value in os.environ.items() if key != "PYTEST_CURRENT_TEST"}
    paths = [str(project_dir)] + [str(project_dir / "src")] * (project_dir / "src").is_dir()
    if environment.get("PYTHONPATH"):
        paths.append(environment["PYTHONPATH"])
    environment["PYTHONPATH"] = os.pathsep.join(paths)
    environment["ATK_EXAM_RESULT"] = str(result_file)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def run_parts(
    project_dir: Path, parts: List[dict], home: Optional[Path] = None, timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Run these parts of the exam. Returns (outcome per case key, detail per failing case key).

    A case whose test did not run counts as failed: an exam test that was
    never collected proves nothing.
    """
    project_dir = Path(project_dir).resolve()
    base = seal.store_dir(project_dir, home) / RUN_FOLDER
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="exam-", dir=str(base)))
    result_file = folder / RESULT_NAME
    try:
        _open_into(folder, parts)
        command = [
            _python_for(project_dir), "-m", "pytest", str(folder), "--rootdir", str(folder),
            "-c", str(folder / "pytest.ini"), "--import-mode=importlib", "-p", "no:cacheprovider", "-q", "--tb=short",
        ]
        try:
            finished = subprocess.run(
                command, cwd=str(project_dir), env=_environment(project_dir, result_file),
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
    return _per_case(parts, raw, folder.name)


def _startup_error(stderr: str) -> str:
    """Why pytest did not start, when it said so. Never a line that could come from an exam test."""
    for line in reversed((stderr or "").splitlines()):
        text = line.strip()
        if "No module named pytest" in text or "No module named 'pytest'" in text:
            return ": pytest is not installed for the Python that ran it"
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


# --- Handing failing tests to the implementer ---------------------------------------


def _is_test_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")


def _first_line(node: ast.AST) -> int:
    decorators = getattr(node, "decorator_list", [])
    return min([node.lineno] + [decorator.lineno for decorator in decorators])


def only_these_tests(source: str, keep: Dict[str, str]) -> str:
    """``source`` with every test removed except those named in ``keep``.

    ``keep`` maps a test function's name to the comment to put above it.
    Imports, fixtures and helpers stay, so what is left still runs. A test
    class with none of its tests kept is removed whole.
    """
    tree = ast.parse(source)
    lines = source.splitlines()
    removals: List[Tuple[int, int]] = []
    comments: List[Tuple[int, str]] = []

    def visit(nodes: list) -> int:
        kept = 0
        for node in nodes:
            if _is_test_function(node):
                if node.name in keep:
                    kept += 1
                    indent = " " * node.col_offset
                    comments.append((_first_line(node), f"{indent}# {keep[node.name]}"))
                else:
                    removals.append((_first_line(node), node.end_lineno or node.lineno))
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                before = (len(removals), len(comments))
                if visit(node.body):
                    kept += 1
                else:
                    del removals[before[0]:], comments[before[1]:]
                    removals.append((_first_line(node), node.end_lineno or node.lineno))
        return kept

    visit(tree.body)
    edits = [(start, end, None) for start, end in removals] + [(line, line, text) for line, text in comments]
    for start, end, text in sorted(edits, key=lambda edit: edit[0], reverse=True):
        if text is None:
            del lines[start - 1:end]
        else:
            lines.insert(start - 1, text)
    return re.sub(r"\n{4,}", "\n\n\n", "\n".join(lines)).rstrip() + "\n"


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
