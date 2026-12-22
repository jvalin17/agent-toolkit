#!/usr/bin/env python3
"""The pilot-assist exam: optional end-to-end tests, written new for every precommit.

After the requirements are settled the user is asked whether they want an exam.
If they do, the agent proposes end-to-end workflows for the whole app (the new
work and every feature already there), the user picks, and the answer is
written to ``.scratch/pilot-assist/exam-choice.json``.

Nothing of an exam is kept. At each precommit, once everything else is green,
a separate agent writes a new exam into ``.scratch/pilot-assist/exam-draft/``
(``/exam``); precommit's finalize step runs it (``checked_at_precommit``),
removes it and checks the results: every workflow passes, or the precommit is
blocked and names the workflows that failed with the error each gave. The next
precommit needs a new exam.
"""

from __future__ import annotations

import calendar
import json
import re
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_exam_run as runner
import pilot_assist_record as work_record

DRAFT_RELATIVE = Path(".scratch") / "pilot-assist" / "exam-draft"
CHOICE_RELATIVE = Path(".scratch") / "pilot-assist" / "exam-choice.json"
KEPT_CHOICE_RELATIVE = work_record.RECORD_DIR / "exam-choice.json"
PLAN_NAME = "plan.json"
REPORT_DIR = "pilot-assist-reports"
CASE_KEYS = ("id", "workflow", "test_file", "test_name", "description")
TEST_FILE_NAME = re.compile(r"test_[A-Za-z0-9_]+\.py\Z")
WORKFLOW_ID = re.compile(r"WF-\d{1,4}\Z")
MAX_DRAFT_BYTES = 2_000_000
MAX_CASES = 400
MAX_WORKFLOWS = 100
MAX_TEXT_CHARS = 300
MAX_ERROR_CHARS = 240
CONFIG_SWITCH = "pilot_assist_exam"
CONFIG_TIMEOUT = "exam_timeout_seconds"
CONFIG_PYTHON = "exam_python"
USER_COMMAND = "atk pilot-assist exam"
PART_NAME = "exam"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _clip(value: object) -> str:
    return " ".join(str(value).split())[:MAX_TEXT_CHARS]


def _run_number(project_dir: Path) -> int:
    run = work_record._read_run(project_dir) or {}
    return int(run.get("number", 0) or 0)


# --- The user's choice ------------------------------------------------------------------


def read_choice(project_dir: Path) -> Tuple[Optional[dict], str]:
    """(the choice, problem). Both empty when the question has not been answered yet.

    The choice is ``{"wanted": bool, "workflows": {id: name}}``.
    """
    path = Path(project_dir) / CHOICE_RELATIVE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError) as exc:
        return None, f"{CHOICE_RELATIVE} cannot be read as JSON ({exc})"
    if not isinstance(raw, dict) or not isinstance(raw.get("wanted"), bool):
        return None, f'{CHOICE_RELATIVE} must be an object with "wanted": true or false'
    if not raw["wanted"]:
        return {"wanted": False, "workflows": {}}, ""
    rows = raw.get("workflows")
    if not isinstance(rows, list) or not rows:
        return None, f'{CHOICE_RELATIVE} says an exam is wanted and lists no "workflows"'
    if len(rows) > MAX_WORKFLOWS:
        return None, f"{CHOICE_RELATIVE} lists more than {MAX_WORKFLOWS} workflows"
    workflows: Dict[str, str] = {}
    for row in rows:
        key = str(row.get("id") or "") if isinstance(row, dict) else ""
        name = _clip(row.get("name") or "") if isinstance(row, dict) else ""
        if not WORKFLOW_ID.match(key) or not name:
            return None, f'{CHOICE_RELATIVE}: every workflow needs an "id" such as WF-1 and a "name"'
        if key in workflows:
            return None, f"{CHOICE_RELATIVE}: {key} is listed twice"
        workflows[key] = name
    return {"wanted": True, "workflows": workflows}, ""


def _changed_since_first_answer(project_dir: Path, choice: dict, run_number: int) -> str:
    """Keep the first answer of the run; say what differs when the choice now on file is another one."""
    path = Path(project_dir) / KEPT_CHOICE_RELATIVE
    try:
        first = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        first = None
    if not isinstance(first, dict) or first.get("run") != run_number:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"run": run_number, "at": _now(), **choice}), encoding="utf-8")
        except OSError:
            pass
        return ""
    if first.get("wanted") and not choice["wanted"]:
        return "the exam was first asked for and later declined"
    dropped = sorted(set(first.get("workflows", {})) - set(choice["workflows"]))
    if dropped:
        return "workflows taken off the exam: " + "; ".join(f"{key} ({first['workflows'][key]})" for key in dropped)
    return ""


# --- The draft ------------------------------------------------------------------------


def _read_plan(draft: Path) -> Tuple[Optional[dict], List[str]]:
    try:
        plan = json.loads((draft / PLAN_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, [f"{DRAFT_RELATIVE / PLAN_NAME} is missing"]
    except (OSError, ValueError) as exc:
        return None, [f"{PLAN_NAME} cannot be read as JSON ({exc})"]
    if not isinstance(plan, dict) or not isinstance(plan.get("cases"), list):
        return None, [f'{PLAN_NAME} must be an object with a "cases" list']
    return plan, []


def _read_test_files(draft: Path) -> Tuple[Dict[str, str], Dict[str, List[str]], List[str]]:
    """(source per file, test names per file, problems)."""
    files: Dict[str, str] = {}
    tests: Dict[str, List[str]] = {}
    problems: List[str] = []
    total = 0
    for path in sorted(draft.iterdir()):
        if path.name == PLAN_NAME:
            continue
        if not path.is_file() or not TEST_FILE_NAME.match(path.name):
            problems.append(f"{path.name}: only {PLAN_NAME} and files named test_<name>.py belong in the draft")
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(f"{path.name}: cannot be read ({exc})")
            continue
        total += len(source)
        try:
            names = runner.tests_in(source)
            outside = runner.tests_outside_the_plan(source)
        except SyntaxError as exc:
            problems.append(f"{path.name}: line {exc.lineno}: {exc.msg}")
            continue
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            problems.append(f"{path.name}: test names used twice in the file: {', '.join(repeated)}")
        if outside:
            problems.append(
                f"{path.name}: tests must be plain functions or methods of a class named Test...; "
                f"not under an if, inside a function or in another class: {', '.join(outside)}"
            )
        files[path.name] = source
        tests[path.name] = names
    if total > MAX_DRAFT_BYTES:
        problems.append(f"the draft is larger than {MAX_DRAFT_BYTES} characters")
    if not files and not problems:
        problems.append("the draft holds no test file")
    return files, tests, problems


def _check_cases(plan: dict, tests: Dict[str, List[str]], workflows: Dict[str, str]) -> List[str]:
    problems: List[str] = []
    cases = plan["cases"]
    if len(cases) > MAX_CASES:
        return [f"the plan lists more than {MAX_CASES} cases"]
    seen_ids: set = set()
    planned: Dict[str, set] = {name: set() for name in tests}
    for index, case in enumerate(cases):
        label = str(case.get("id") or f"case {index + 1}") if isinstance(case, dict) else f"case {index + 1}"
        if not isinstance(case, dict):
            problems.append(f"{label}: must be an object")
            continue
        missing = [key for key in CASE_KEYS if not str(case.get(key) or "").strip()]
        if missing:
            problems.append(f"{label}: missing {', '.join(missing)}")
            continue
        if label in seen_ids:
            problems.append(f"{label}: this id is used twice")
        seen_ids.add(label)
        if not WORKFLOW_ID.match(str(case["workflow"])):
            problems.append(f"{label}: workflow must be an id such as WF-1")
        elif workflows and case["workflow"] not in workflows:
            problems.append(f"{label}: {case['workflow']} is not a workflow the user chose")
        name = runner.function_name(case["test_name"])
        if case["test_file"] not in tests:
            problems.append(f"{label}: test file {case['test_file']} is not in the draft")
        elif name not in tests[case["test_file"]]:
            problems.append(f"{label}: no test named {name} in {case['test_file']}")
        elif name in planned[case["test_file"]]:
            problems.append(f"{label}: {name} in {case['test_file']} already belongs to another case")
        else:
            planned[case["test_file"]].add(name)
    for file_name, names in tests.items():
        unplanned = [name for name in names if name not in planned[file_name]]
        if unplanned:
            problems.append(f"{file_name}: tests with no case in the plan: {', '.join(unplanned)}")
    return problems


def validate_draft(project_dir: Path, workflows: Dict[str, str]) -> Tuple[Optional[dict], List[str]]:
    """(the exam ready to run, problems). The exam is None when there is any problem."""
    draft = Path(project_dir) / DRAFT_RELATIVE
    if not draft.is_dir():
        return None, [f"there is no draft at {DRAFT_RELATIVE}"]
    plan, problems = _read_plan(draft)
    files, tests, file_problems = _read_test_files(draft)
    problems += file_problems
    if plan is None:
        return None, problems
    problems += _check_cases(plan, tests, workflows)
    examined = {case.get("workflow") for case in plan["cases"] if isinstance(case, dict)}
    for key in sorted(set(workflows) - examined):
        problems.append(f"no test for workflow {key} ({workflows[key]})")
    if problems:
        return None, problems
    cases = [{key: _clip(case[key]) for key in CASE_KEYS} for case in plan["cases"]]
    return {"slab": PART_NAME, "feature": _clip(plan.get("feature") or ""), "files": files, "plan": {"cases": cases}}, []


def draft_waiting(project_dir: Path) -> bool:
    return (Path(project_dir) / DRAFT_RELATIVE / PLAN_NAME).is_file()


def check_draft(project_dir: Path) -> Tuple[bool, str]:
    """For the exam's author: is the draft one precommit can run? Mistakes are given by file and line."""
    choice, problem = read_choice(project_dir)
    if choice is not None and not choice["wanted"]:
        problem = "the user chose to have no exam on this work"
    exam, problems = validate_draft(project_dir, (choice or {}).get("workflows", {}))
    if problem:
        problems = [problem] + problems
    if exam is None or problem:
        return False, (
            "exam not ready:\n" + "\n".join(f"- {found}" for found in problems)
            + f"\nWrite the corrected files again, or start over with `{USER_COMMAND} clear`, which empties the draft."
        )
    covered = sorted({case["workflow"] for case in exam["plan"]["cases"]})
    return True, (
        f"exam ready: {len(exam['plan']['cases'])} tests for {len(covered)} workflows ({', '.join(covered)}). "
        "Precommit runs it once and removes it."
    )


def clear_draft(project_dir: Path) -> str:
    """Empty the draft. The author cannot delete a file in it any other way: no command may name the folder."""
    shutil.rmtree(Path(project_dir) / DRAFT_RELATIVE, ignore_errors=True)
    return "exam: the draft is empty."


# --- Running it and checking the results ------------------------------------------------------


def _error(detail: str) -> str:
    """The error a failing test gave, without the test's own lines."""
    loaded = runner.load_error_line(detail)
    if loaded:
        return f"its test file could not be loaded: {loaded}"
    if "Skipped:" in detail and "\n" not in detail.strip():
        return "the test was skipped"
    errors = [line.strip()[1:].strip() for line in detail.splitlines() if line.strip().startswith("E ")]
    if errors:
        return _clip(" ".join(errors[:3]))[:MAX_ERROR_CHARS]
    return _clip(detail.strip().splitlines()[-1] if detail.strip() else "no error text")[:MAX_ERROR_CHARS]


def check(
    project_dir: Path, exam: dict, names: Dict[str, str], home: Optional[Path] = None,
    timeout: int = runner.DEFAULT_TIMEOUT_SECONDS, python: str = "",
) -> dict:
    """Run this exam once, remove it and say what failed. Returns {"blocking", "notes", "report"}.

    The draft stays only when the exam could not be run at all (``ExamNotRun``):
    nothing about the code was learned, so the same exam is run next time.
    """
    project_dir = Path(project_dir)
    outcomes, details = runner.run_parts(project_dir, [exam], home, timeout, python)
    shutil.rmtree(project_dir / DRAFT_RELATIVE, ignore_errors=True)
    failed: Dict[str, str] = {}
    for case in exam["plan"]["cases"]:
        key = runner.case_key(exam["slab"], case)
        if outcomes[key] != runner.PASSED and case["workflow"] not in failed:
            failed[case["workflow"]] = f"{case['description']}: {_error(details.get(key, ''))}"
    workflows = sorted({case["workflow"] for case in exam["plan"]["cases"]})
    report = _write_report(project_dir, exam, names, workflows, failed)
    work_record.record(project_dir, "exam_run", passed=len(workflows) - len(failed), failed=len(failed))
    blocking = []
    if failed:
        told = "; ".join(f"{key} {names.get(key, '')}".strip() + f" ({failed[key]})" for key in sorted(failed))
        blocking = [f"exam: {len(failed)} of {len(workflows)} workflows failed — {told}"]
    notes = [f"EXAM (non-blocking): {len(workflows) - len(failed)} of {len(workflows)} workflows passed; report: {report}"]
    return {"blocking": blocking, "notes": notes, "report": report}


def _write_report(project_dir: Path, exam: dict, names: Dict[str, str], workflows: List[str], failed: Dict[str, str]) -> str:
    """Write the result of this run: each workflow, passed or failed, and the error each failure gave."""
    title = exam["feature"] or "exam"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "exam"
    lines = [
        f"# Pilot-assist exam: {title}", "", f"Written by the toolkit at {_now()}.",
        f"{len(exam['plan']['cases'])} tests, written for this precommit and removed after the run.", "",
        "| Workflow | Result |", "|---|---|",
    ]
    for key in workflows:
        result = f"failed: {failed[key]}" if key in failed else "passed"
        lines.append(f"| {key} {names.get(key, '')} | {result.replace('|', '/')} |")
    folder = project_dir / REPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y-%m-%d')}_{slug}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path.relative_to(project_dir))


# --- What the agent can ask for ------------------------------------------------------------


def status(project_dir: Path) -> dict:
    """What may be known about the exam: the user's choice and whether a new exam is waiting. Never a test."""
    choice, problem = read_choice(project_dir)
    return {"choice": choice, "choice_problem": problem, "exam_waiting": draft_waiting(project_dir)}


# --- Precommit ------------------------------------------------------------------------------


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001 — an unreadable policy file must not switch the exam off
        return {}


def _builds_a_feature(project_dir: Path) -> bool:
    """True when this run has requirements, ran /requirements, or its plan says "build"."""
    import pilot_assist_requirements as requirements

    if any(not row.get("removed") for row in requirements.read_kept(project_dir).values()):
        return True
    skills = work_record.summary(project_dir).get("skills_run", [])
    if "requirements" in skills:
        return True
    from pilot_assist_state import read_state as read_plan

    plan = read_plan(project_dir) or {}
    return "implementation" in skills and plan.get("kind") == "build"


def _written_in_this_run(project_dir: Path, relative: Path) -> bool:
    """False when this file was written before this run started."""
    run = work_record._read_run(project_dir) or {}
    try:
        started = calendar.timegm(time.strptime(str(run.get("started_at", "")), "%Y-%m-%dT%H:%M:%SZ"))  # UTC
        return (Path(project_dir) / relative).stat().st_mtime >= started - 2
    except (ValueError, OSError, OverflowError):
        return True


def precommit_reasons(project_dir: Path, ready_so_far: bool, home: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """(what blocks this precommit, notes that block nothing). Both empty when no run is going."""
    from pilot_assist_state import run_is_going

    project_dir = Path(project_dir)
    runner.clear_leftovers(project_dir, home)
    if not run_is_going(project_dir):
        return [], []
    config = _config(project_dir)
    if config.get(CONFIG_SWITCH) is False:
        return [], [f'EXAM (non-blocking): the exam is switched off for this project ("{CONFIG_SWITCH}": false in gates.json)']
    choice, problem = read_choice(project_dir)
    if problem:
        return [f"exam choice: {problem}"], []
    if choice is not None and not _written_in_this_run(project_dir, CHOICE_RELATIVE):
        choice = None  # an answer left over from an earlier task: the question is asked again
    if choice is None:
        if _builds_a_feature(project_dir):
            return ["exam choice missing: the user has not been asked whether they want an exam on this work"], []
        return [], []
    notes: List[str] = []
    changed = _changed_since_first_answer(project_dir, choice, _run_number(project_dir))
    if changed:
        notes.append(f"EXAM (non-blocking): {changed}; tell the user")
    if not choice["wanted"]:
        return [], notes + ["EXAM (non-blocking): the user chose to have no exam on this work"]
    if draft_waiting(project_dir) and not _written_in_this_run(project_dir, DRAFT_RELATIVE / PLAN_NAME):
        clear_draft(project_dir)  # left over from an earlier task
    if not ready_so_far:
        return [], notes + [
            "EXAM (non-blocking): not written or run this time, because other reasons already block; "
            "it is written and run once they are fixed"
        ]
    if not draft_waiting(project_dir):
        return ["exam missing: the user asked for an exam and no new one is written for this precommit"], notes
    exam, problems = validate_draft(project_dir, choice["workflows"])
    if exam is None:
        return ["exam not usable: " + "; ".join(problems)], notes
    try:
        timeout = int(config.get(CONFIG_TIMEOUT) or runner.DEFAULT_TIMEOUT_SECONDS)
        result = check(project_dir, exam, choice["workflows"], home, timeout, str(config.get(CONFIG_PYTHON) or ""))
    except runner.ExamNotRun as exc:
        return [f"exam could not run: {exc}"], notes
    return result["blocking"], notes + result["notes"]


def checked_at_precommit(project_dir: Path, ready_so_far: bool, home: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls. A crash here must read as "not checked", never as "passed"."""
    try:
        return precommit_reasons(project_dir, ready_so_far, home)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The exam could not be checked ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []
