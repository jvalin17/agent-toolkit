#!/usr/bin/env python3
"""The feature log of /pilot-assist: one line per finished step or slab, kept for later documentation.

The agent writes one sentence saying what changed. A script fills in the rest
and nothing else is taken from the agent:

- the tests the work added, read from the lines added to test files (any
  language the requirement comparison knows);
- when it added none, the tests that already carry the requirement's ID;
- the result of the project's tests, from running them;
- the feature, the stage of the flow, the date.

Each line is shown to the user and appended to ``docs/feature-log.jsonl``,
which is committed with the work. The commit of an entry is not stored: it is
the commit that added the entry's line, and git says which when the log is
rendered to Markdown.

``"pilot_assist_feature_log"`` in gates.json names another file, or ``false``
switches the log off.

Standard library only.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for gate.attest

import pilot_assist_record as work_record
import pilot_assist_requirements as requirements

CONFIG_LOG = "pilot_assist_feature_log"
DEFAULT_LOG = "docs/feature-log.jsonl"
MAX_CHANGE_CHARS = 300
MAX_TESTS_LISTED = 12
COUNTS = re.compile(r"\b(\d+) (passed|failed|errors?|skipped)\b")
QUOTED = re.compile(r"[\"'`]([^\"'`]{1,120})[\"'`]")
NAMED = re.compile(r"\b(?:func|fn|def|function|void|fun)\s+(\w+)\s*\(|\b(\w+)\s*\(")
NOT_COMMITTED = "not committed yet"

Result = Tuple[bool, str]


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001 — an unreadable policy file must not switch the log off
        return {}


def log_path(project_dir: Path, config: Optional[dict] = None) -> Tuple[Optional[Path], str]:
    """(the log file, why there is none)."""
    project_dir = Path(project_dir).resolve()
    setting = (_config(project_dir) if config is None else config).get(CONFIG_LOG)
    if setting is False:
        return None, f'the feature log is switched off for this project ("{CONFIG_LOG}": false in gates.json)'
    name = setting.strip() if isinstance(setting, str) and setting.strip() else DEFAULT_LOG
    target = (project_dir / name).resolve()
    try:
        target.relative_to(project_dir)
    except ValueError:
        return None, f'"{CONFIG_LOG}": "{name}" in gates.json is not a file inside the project'
    if target == project_dir or target.is_dir():
        return None, f'"{CONFIG_LOG}": "{name}" in gates.json must name a file'
    return target, ""


def _clean(value: object, limit: int = MAX_CHANGE_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --- What the script fills in ---------------------------------------------------------------


def _name_at(lines: List[str], index: int, python: bool) -> str:
    """The name of the test that starts on this line; "" when no test starts here."""
    line = lines[index]
    if python:
        found = requirements.PYTHON_TEST.match(line)
        return found.group(2) if found else ""
    quoted = QUOTED.search(line)
    if quoted:
        return quoted.group(1)
    # An annotation (@Test, [Fact], #[test]) names nothing itself: the name is on the line below.
    for look in (line, lines[index + 1] if index + 1 < len(lines) else ""):
        for found in NAMED.finditer(look):
            name = found.group(1) or found.group(2)
            if name and name not in ("it", "test", "Test", "Fact", "Theory", "TestMethod", "ParameterizedTest"):
                return name
    return ""


def tests_added(project_dir: Path) -> List[str]:
    """Names of the tests whose first line is among the lines added since the last commit."""
    import pilot_assist_code_check as code_check

    project_dir = Path(project_dir)
    names: List[str] = []
    for relative, added in sorted(code_check.added_lines(project_dir).items()):
        if not requirements.is_test_code(relative):
            continue
        try:
            lines = (project_dir / relative).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        python = relative.endswith(".py")
        starts = None if python else requirements._test_start(relative)
        for number in sorted(added):
            if number > len(lines) or not (python or (starts is not None and starts.search(lines[number - 1]))):
                continue
            name = _name_at(lines, number - 1, python)
            if python and not name:
                continue
            name = name or f"{relative}:{number}"
            if name not in names:
                names.append(name)
    return names


def _feature(project_dir: Path) -> str:
    listed, feature, _problem = requirements.read_agent_list(project_dir)
    if feature:
        return feature
    run = work_record._read_run(project_dir) or {}
    return _clean(run.get("task", "")) or "no feature named"


def _suite(result: Result) -> str:
    from gate.attest import not_run

    passed, detail = result
    if passed and not_run(detail):
        return f"not run ({detail})"
    counts = ", ".join(f"{number} {what}" for number, what in COUNTS.findall(detail))
    return ("passed" if passed else "failed") + (f" ({counts})" if counts else "")


def read_entries(project_dir: Path) -> List[dict]:
    path, _why = log_path(project_dir)
    if path is None or not path.is_file():
        return []
    entries = []
    # Lines as git counts them (ended by a line feed only), so that each entry keeps the number git blames.
    for line in path.read_bytes().decode("utf-8", errors="replace").split("\n"):
        try:
            entry = json.loads(line)
        except ValueError:
            entry = None
        entries.append(entry if isinstance(entry, dict) else {})  # one per line, so that line numbers still match
    return entries


def line_of(entry: dict) -> str:
    """The one line the user sees."""
    who = entry.get("requirement") or f"step {entry.get('stage', '?')}"
    added = entry.get("tests_added") or []
    if added:
        tests = "tests added: " + ", ".join(added[:MAX_TESTS_LISTED])
        if len(added) > MAX_TESTS_LISTED:
            tests += f" and {len(added) - MAX_TESTS_LISTED} more"
    else:
        covered = entry.get("covered_by") or []
        tests = "tests added: none" + (f" (covered by: {', '.join(covered[:MAX_TESTS_LISTED])})" if covered else "")
    return f"{who} · {entry.get('change', '')} · {tests} · suite {entry.get('suite', '?')}"


def _run_the_suite(project_dir: Path, config: dict) -> Tuple[bool, str]:
    """The project's tests, once, as precommit runs them (the test check's shorter time does not count here)."""
    from gate.attest import detect_and_run_tests

    result = detect_and_run_tests(Path(project_dir), config)
    return result.passed, result.detail


def add_entry(
    project_dir: Path, change: str, requirement: str = "", stage: str = "", run_tests: Optional[Callable[[], Result]] = None,
) -> Tuple[bool, str]:
    """Build one entry, append it to the log and return (written, the line for the user or why not)."""
    from pilot_assist_decisions import _stage

    project_dir = Path(project_dir)
    change, requirement = _clean(change), _clean(requirement, 40)
    if not change:
        return False, "nothing logged: say in one sentence what changed (--change)"
    path, why_not = log_path(project_dir)
    if path is None:
        return False, f"nothing logged: {why_not}"
    text = ""
    if requirement:
        listed = requirements.read_agent_list(project_dir)[0] or {}
        row = requirements.read_kept(project_dir).get(requirement, {})
        text = listed.get(requirement) or ("" if row.get("removed_at") else str(row.get("text", "")))
        if not text:
            return False, f"nothing logged: {requirement} is not in this run's requirement list"
    stage = _stage(project_dir, _clean(stage, 40))
    if not stage and not requirement:
        return False, "nothing logged: name the requirement (--requirement REQ-1) or the step (--stage)"
    run = (work_record._read_run(project_dir) or {}).get("number", 0)
    feature = _feature(project_dir)
    earlier = read_entries(project_dir)
    already = {str(name) for entry in earlier if entry.get("run") == run and entry.get("feature") == feature
               for name in (entry.get("tests_added") if isinstance(entry.get("tests_added"), list) else [])}
    added = [name for name in tests_added(project_dir) if name not in already]
    covered: List[str] = []
    if not added and requirement:
        covered = requirements.find_tests(project_dir, [requirement]).get(requirement, [])
    result = run_tests() if run_tests else _run_the_suite(project_dir, _config(project_dir))
    entry: Dict[str, object] = {
        "date": time.strftime("%Y-%m-%d", time.localtime()), "feature": feature, "run": run, "stage": stage,
        "requirement": requirement, "requirement_text": text, "change": change,
        "tests_added": added, "covered_by": covered, "suite": _suite(result),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
    except OSError as exc:
        return False, f"nothing logged: {path} could not be written ({exc})"
    work_record.record(project_dir, "summary", requirement=requirement, stage=stage)
    return True, line_of(entry)


# --- Markdown, on demand --------------------------------------------------------------------


def _commits(project_dir: Path, path: Path) -> Dict[int, str]:
    """Line number of the log -> the commit that added that line, as git tells it."""
    try:
        done = subprocess.run(
            ["git", "blame", "--line-porcelain", "--", str(path)], cwd=str(project_dir), capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if done.returncode != 0:
        return {}
    commits: Dict[int, str] = {}
    for line in done.stdout.splitlines():
        found = re.match(r"^([0-9a-f]{40}) \d+ (\d+)", line)
        if found:
            commits[int(found.group(2))] = "" if set(found.group(1)) == {"0"} else found.group(1)[:7]
    return commits


def _cell(value: object) -> str:
    """Text that stays inside one table cell and cannot open a comment that hides the rest of the page."""
    return str(value or "").replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;")


RENDER_TITLE = "# Feature log\n"
KEPT_OUT = (".git", ".session", ".gates", ".scratch")


def write_markdown(project_dir: Path, out: str, feature: str = "") -> Tuple[bool, str]:
    """Write the rendered log to a file in the project. It replaces only a file this command wrote before."""
    project_dir = Path(project_dir).resolve()
    target = (project_dir / out).resolve()
    try:
        relative = target.relative_to(project_dir)
    except ValueError:
        return False, f"not written: {out} is not inside the project"
    if any(part.lower() in KEPT_OUT for part in relative.parts) or target.suffix.lower() != ".md":
        return False, f"not written: {out} must be a .md file outside {', '.join(KEPT_OUT)}"
    try:
        if target.exists() and not (target.is_file() and target.read_text(encoding="utf-8", errors="replace").startswith(RENDER_TITLE)):
            return False, f"not written: {out} is there already and is not a feature log this command wrote"
        target.parent.mkdir(parents=True, exist_ok=True)
        text = render(project_dir, feature)
        target.write_text(text if text.startswith(RENDER_TITLE) else RENDER_TITLE + "\n" + text, encoding="utf-8")
    except OSError as exc:
        return False, f"not written: {exc}"
    return True, f"the feature log is written to {relative.as_posix()}"


def render(project_dir: Path, feature: str = "") -> str:
    """The log as Markdown, one section per feature. ``feature`` keeps only the sections whose name holds that text."""
    project_dir = Path(project_dir)
    path, why_not = log_path(project_dir)
    if path is None:
        return f"No feature log: {why_not}.\n"
    entries = read_entries(project_dir)
    commits = _commits(project_dir, path)
    by_feature: Dict[str, List[Tuple[dict, str]]] = {}
    for number, entry in enumerate(entries, start=1):
        if not entry.get("change"):
            continue
        name = str(entry.get("feature") or "no feature named")
        if feature and feature.lower() not in name.lower():
            continue
        by_feature.setdefault(name, []).append((entry, commits.get(number) or NOT_COMMITTED))
    if not by_feature:
        return "No entries in the feature log" + (f' for "{feature}"' if feature else "") + ".\n"
    out = [RENDER_TITLE]
    for name, rows in by_feature.items():
        out.append(f"\n## {name}\n\n| Date | Requirement | What changed | Tests | Suite | Commit |\n|---|---|---|---|---|---|")
        for entry, commit in rows:
            who = entry.get("requirement") or f"step {entry.get('stage', '?')}"
            if entry.get("requirement_text"):
                who = f"{who}: {entry['requirement_text']}"
            added = entry.get("tests_added") if isinstance(entry.get("tests_added"), list) else []
            covered = entry.get("covered_by") if isinstance(entry.get("covered_by"), list) else []
            tests = ", ".join(f"`{test}`" for test in added) if added else (
                "none added; covered by " + ", ".join(f"`{test}`" for test in covered) if covered else "none added")
            out.append(
                f"| {_cell(entry.get('date'))} | {_cell(who)} | {_cell(entry.get('change'))} | {_cell(tests)} "
                f"| {_cell(entry.get('suite'))} | {commit} |"
            )
    return "\n".join(out) + "\n"
