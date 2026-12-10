"""The requirement list of a /pilot-assist run, and whether each requirement has a test.

Two files. The agent writes the list, ``.scratch/pilot-assist/requirements.json``::

    {"feature": "invoice-export",
     "requirements": [{"id": "REQ-1", "text": "Export the visible invoices as CSV"}]}

The hooks keep their own copy under ``.session/`` (which the agent cannot
write) and merge the agent's list into it: an ID that disappears from the
agent's list is not forgotten, it is marked removed and shown to the user.

At precommit every requirement still on the list must have at least one test
that carries its ID: a comment or marker such as ``# REQ-1`` inside the test.
A requirement with no such test blocks. Whether the tests pass is decided by
precommit's own run of the test command, not here.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_record as work_record

AGENT_LIST_RELATIVE = Path(".scratch") / "pilot-assist" / "requirements.json"
KEPT_LIST_RELATIVE = work_record.KEPT_REQUIREMENTS_RELATIVE
REQUIREMENT_ID = re.compile(r"^[A-Z][A-Z0-9]{1,11}-[A-Z0-9][A-Za-z0-9]{0,11}$")
MAX_REQUIREMENTS = 300
MAX_TEXT_CHARS = 300
MAX_TEST_FILE_BYTES = 1_000_000
GIT_TIMEOUT_SECONDS = 10
SKIPPED_DIRS = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".tox", ".session", ".gates",
    ".scratch", "reports",
})
PYTHON_TEST = re.compile(r"^(\s*)(?:async\s+)?def\s+(test\w*)\s*\(")
PYTHON_DEF_OR_CLASS = re.compile(r"^(\s*)(?:(?:async\s+)?def|class)\s+\w+")
# How far above a test a marker or comment may sit and still belong to it.
LINES_ABOVE_A_TEST = 4


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clip(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_TEXT_CHARS else text[: MAX_TEXT_CHARS - 1] + "…"


def read_agent_list(project_dir: Path) -> Tuple[Optional[Dict[str, str]], str, str]:
    """(id -> text, feature, problem). The list is None when the file is not there or cannot be used."""
    path = Path(project_dir) / AGENT_LIST_RELATIVE
    if not path.is_file():
        return None, "", ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, "", f"{AGENT_LIST_RELATIVE} cannot be read as JSON ({exc})"
    rows = data.get("requirements") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None, "", f'{AGENT_LIST_RELATIVE} must be an object with a "requirements" list'
    if len(rows) > MAX_REQUIREMENTS:
        return None, "", f"{AGENT_LIST_RELATIVE} lists {len(rows)} requirements; the limit is {MAX_REQUIREMENTS}"
    listed: Dict[str, str] = {}
    for position, row in enumerate(rows, start=1):
        identifier = row.get("id") if isinstance(row, dict) else None
        text = row.get("text") if isinstance(row, dict) else None
        if not isinstance(identifier, str) or not REQUIREMENT_ID.match(identifier):
            return None, "", (
                f"{AGENT_LIST_RELATIVE}: requirement {position} has no usable id "
                '(capital letters, a dash, then letters or digits, such as "REQ-1")'
            )
        if not isinstance(text, str) or not text.strip():
            return None, "", f"{AGENT_LIST_RELATIVE}: requirement {identifier} has no text"
        if identifier in listed:
            return None, "", f"{AGENT_LIST_RELATIVE}: the id {identifier} is used twice"
        listed[identifier] = _clip(text)
    return listed, _clip(data.get("feature", "")), ""


def read_kept(project_dir: Path) -> Dict[str, dict]:
    """The hooks' own copy: id -> {text, added_at, removed_at}. Empty when there is none."""
    try:
        data = json.loads((Path(project_dir) / KEPT_LIST_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("requirements") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {key: value for key, value in rows.items() if isinstance(key, str) and isinstance(value, dict)}


def _write_kept(project_dir: Path, kept: Dict[str, dict], feature: str) -> None:
    path = Path(project_dir) / KEPT_LIST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"feature": feature, "requirements": kept}, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def sync(project_dir: Path) -> Tuple[Dict[str, dict], str]:
    """Merge the agent's list into the hooks' copy. Returns (the copy, a problem with the agent's file or "").

    Nothing is ever dropped from the copy: an ID missing from the agent's list
    is marked removed, a changed text keeps the first wording beside the new one.
    A list that cannot be used changes nothing.
    """
    kept = read_kept(project_dir)
    listed, feature, problem = read_agent_list(project_dir)
    if listed is None:
        return kept, problem
    changed = False
    for identifier, text in listed.items():
        row = kept.get(identifier)
        if row is None:
            kept[identifier] = {"text": text, "added_at": _now(), "removed_at": None}
            work_record.record(project_dir, "requirement_added", id=identifier, text=text)
            changed = True
            continue
        if row.get("removed_at"):
            row["removed_at"] = None
            work_record.record(project_dir, "requirement_restored", id=identifier)
            changed = True
        if row.get("text") != text:
            row.setdefault("first_text", row.get("text", ""))
            row["text"] = text
            work_record.record(project_dir, "requirement_changed", id=identifier, text=text)
            changed = True
    for identifier, row in kept.items():
        if identifier not in listed and not row.get("removed_at"):
            row["removed_at"] = _now()
            work_record.record(project_dir, "requirement_removed", id=identifier, text=row.get("text", ""))
            changed = True
    if changed:
        try:
            _write_kept(project_dir, kept, feature)
        except OSError as exc:
            return kept, f"the hooks' copy of the requirement list could not be written ({exc})"
    return kept, ""


def _candidate_files(project_dir: Path) -> List[str]:
    """Project files, relative, that git tracks or would track. Falls back to walking the folder."""
    try:
        done = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=project_dir,
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False,
        )
        if done.returncode == 0:
            return [name for name in done.stdout.split("\0") if name]
    except (OSError, subprocess.SubprocessError):
        pass
    found = []
    for folder, dirs, files in os.walk(project_dir):
        dirs[:] = [name for name in dirs if name not in SKIPPED_DIRS]
        for name in files:
            found.append((Path(folder) / name).relative_to(project_dir).as_posix())
    return found


def test_files(project_dir: Path) -> List[str]:
    from strict_mode import is_test_file

    return sorted(
        name for name in _candidate_files(project_dir)
        if is_test_file("/" + name) and not SKIPPED_DIRS.intersection(Path(name).parts)
    )


def _python_test_at(lines: List[str], index: int) -> str:
    """The test function a tag on this line belongs to; "" when it belongs to none.

    Inside a test's body, or on a comment or decorator just above one. A tag in
    a module docstring or a helper covers nothing: one line could otherwise
    claim every requirement.
    """
    indent = len(lines[index]) - len(lines[index].lstrip())
    for above in range(index, -1, -1):
        match = PYTHON_DEF_OR_CLASS.match(lines[above])
        if not match:
            continue
        if above != index and len(match.group(1)) >= indent:
            continue  # a sibling or something nested deeper: keep looking for what encloses the tag
        test = PYTHON_TEST.match(lines[above])
        if test:
            return test.group(2)
        break
    if not lines[index].lstrip().startswith(("#", "@")):
        return ""  # only a comment or a decorator can belong to the test below it
    for below in range(index + 1, min(index + 1 + LINES_ABOVE_A_TEST, len(lines))):
        test = PYTHON_TEST.match(lines[below])
        if test:
            return test.group(2)
        if not lines[below].lstrip().startswith(("#", "@")):
            break  # a blank line or code ends the block above the test
    return ""


def _tag(identifier: str) -> "re.Pattern[str]":
    return re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(identifier) + r"(?![A-Za-z0-9_-])")


def find_tests(project_dir: Path, identifiers: List[str]) -> Dict[str, List[str]]:
    """id -> where a test carries it: ``file::test_name`` for Python, ``file:line`` elsewhere."""
    found: Dict[str, List[str]] = {identifier: [] for identifier in identifiers}
    if not identifiers:
        return found
    tags = {identifier: _tag(identifier) for identifier in identifiers}
    for name in test_files(project_dir):
        path = Path(project_dir) / name
        try:
            if path.stat().st_size > MAX_TEST_FILE_BYTES:
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        is_python = name.endswith(".py")
        for index, line in enumerate(lines):
            if "-" not in line:
                continue
            for identifier, tag in tags.items():
                if not tag.search(line):
                    continue
                if is_python:
                    test = _python_test_at(lines, index)
                    where = f"{name}::{test}" if test else ""
                else:
                    where = f"{name}:{index + 1}"
                if where and where not in found[identifier]:
                    found[identifier].append(where)
    return found


def compare(project_dir: Path) -> dict:
    """The requirement list set against the tests. Nothing here blocks; ``precommit_reasons`` decides."""
    kept, problem = sync(project_dir)
    active = {key: row for key, row in kept.items() if not row.get("removed_at")}
    tests = find_tests(project_dir, sorted(active))
    return {
        "problem": problem,
        "covered": {key: tests[key] for key in sorted(active) if tests[key]},
        "uncovered": {key: active[key].get("text", "") for key in sorted(active) if not tests[key]},
        "removed": {key: row.get("text", "") for key, row in sorted(kept.items()) if row.get("removed_at")},
        "changed": {key: row["first_text"] for key, row in sorted(active.items()) if row.get("first_text")},
    }


def precommit_reasons(project_dir: Path) -> Tuple[List[str], List[str]]:
    """(what blocks this precommit, notes that block nothing). Both empty when no run is going."""
    from pilot_assist_state import run_is_going

    if not run_is_going(project_dir):
        return [], []
    result = compare(project_dir)
    blocking: List[str] = []
    notes: List[str] = []
    if result["problem"]:
        blocking.append(f"requirement list: {result['problem']}")
    listed = len(result["covered"]) + len(result["uncovered"])
    if not listed and not result["problem"]:
        ran_requirements = "requirements" in work_record.summary(project_dir).get("skills_run", [])
        if ran_requirements:
            blocking.append(
                f"requirement list missing: /requirements ran in this pilot-assist run but {AGENT_LIST_RELATIVE} "
                "lists no requirement, so the work cannot be compared with what was asked for"
            )
        else:
            notes.append(
                "REQUIREMENTS (non-blocking): this pilot-assist run has no requirement list, so nothing was "
                "compared with what was asked for"
            )
    if result["uncovered"]:
        names = "; ".join(f"{key} ({text})" for key, text in result["uncovered"].items())
        blocking.append(f"requirements without a test: {len(result['uncovered'])} of {listed} — {names}")
    if result["covered"]:
        names = "; ".join(f"{key} → {', '.join(where[:3])}" for key, where in result["covered"].items())
        notes.append(f"REQUIREMENTS (non-blocking): {len(result['covered'])} of {listed} have a test — {names}")
    if result["removed"]:
        names = "; ".join(f"{key} ({text})" for key, text in result["removed"].items())
        notes.append(f"REQUIREMENTS (non-blocking): taken off the list during the run, tell the user — {names}")
    if result["changed"]:
        names = "; ".join(f"{key} (first written as: {text})" for key, text in result["changed"].items())
        notes.append(f"REQUIREMENTS (non-blocking): reworded during the run, tell the user — {names}")
    left = work_record.summary(project_dir).get("left_planned_order", [])
    if left:
        names = "; ".join(f"{entry['what']} (plan was at {entry['planned']})" for entry in left[:10])
        notes.append(f"PILOT-ASSIST (non-blocking): left the planned order {len(left)} time(s) — {names}")
    work_record.record(
        project_dir, "requirements_compared", covered=len(result["covered"]), uncovered=len(result["uncovered"]),
        removed=len(result["removed"]),
    )
    return blocking, notes


def checked_at_precommit(project_dir: Path, tests_passed: bool) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls: notes the suite result in the work record, then compares.

    A crash here must read as "not compared", never as "all covered".
    """
    try:
        work_record.record_suite(project_dir, tests_passed, "precommit's own run of the test command")
        return precommit_reasons(project_dir)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The requirement comparison could not run ({type(exc).__name__}: {exc}). This is a fault in "
            "the toolkit, not in your work. What to do: stop and tell the user this message."
        ], []
