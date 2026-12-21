#!/usr/bin/env python3
"""The pilot-assist exam: optional end-to-end tests the builder cannot read.

After the requirements are settled the user is asked whether they want an exam.
If they do, the agent proposes end-to-end workflows from the requirements, the
user picks, and the answer is written to ``.scratch/pilot-assist/exam-choice.json``.
A separate agent then writes one or more end-to-end tests per workflow
(``/exam``); ``seal_draft`` checks the draft, encrypts it and removes it.

Precommit's finalize step runs the exam (``checked_at_precommit``) once
everything else is green and checks the results: every workflow passes, or the
precommit is blocked and names the workflows that failed with the error each
gave. There are no levels and nothing else is revealed.

A part can only be added to the exam. The user can retire one part or discard
the whole exam.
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
import pilot_assist_seal as seal

DRAFT_RELATIVE = Path(".scratch") / "pilot-assist" / "exam-draft"
CHOICE_RELATIVE = Path(".scratch") / "pilot-assist" / "exam-choice.json"
KEPT_CHOICE_RELATIVE = work_record.RECORD_DIR / "exam-choice.json"
PLAN_NAME = "plan.json"
REPORT_DIR = "pilot-assist-reports"
CASE_KEYS = ("id", "workflow", "test_file", "test_name", "description")
SLAB_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,40}\Z")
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
NOT_YET_IN_A_RUN = -1
USER_COMMAND = "atk pilot-assist exam"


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
    """(the part ready to seal, problems). The part is None when there is any problem."""
    draft = Path(project_dir) / DRAFT_RELATIVE
    if not draft.is_dir():
        return None, [f"there is no draft at {DRAFT_RELATIVE}"]
    plan, problems = _read_plan(draft)
    files, tests, file_problems = _read_test_files(draft)
    problems += file_problems
    if plan is None:
        return None, problems
    slab = str(plan.get("slab") or "").strip()
    if slab and not SLAB_NAME.match(slab):
        problems.append('"slab" must be lowercase letters, digits, "-" or "_"')
    if not str(plan.get("feature") or "").strip():
        problems.append('the plan needs a "feature"')
    interface = plan.get("interface", [])
    if not isinstance(interface, list) or not all(isinstance(line, str) for line in interface):
        problems.append('"interface" must be a list of lines of text')
        interface = []
    problems += _check_cases(plan, tests, workflows)
    if problems:
        return None, problems
    cases = [{key: _clip(case[key]) for key in CASE_KEYS} for case in plan["cases"]]
    return {
        "slab": slab, "feature": _clip(plan["feature"]), "files": files,
        "plan": {"cases": cases, "interface": [_clip(line) for line in interface]},
    }, []


def seal_draft(project_dir: Path, home: Optional[Path] = None) -> Tuple[bool, str]:
    """Check the draft, add it to the sealed exam as a new part and remove the draft."""
    project_dir = Path(project_dir)
    choice, problem = read_choice(project_dir)
    part, problems = validate_draft(project_dir, (choice or {}).get("workflows", {}))
    if problem:
        problems = [problem] + problems
    if part is None or problem:
        return False, (
            "exam not sealed:\n" + "\n".join(f"- {found}" for found in problems)
            + f"\nWrite the corrected files again, or start over with `{USER_COMMAND} clear`, which empties the draft."
        )
    exam = seal.read_exam(project_dir, home)  # first: it settles a seal that was cut short
    state = seal.read_state(project_dir, home)
    part["slab"] = part["slab"] or f"part-{len(exam['parts']) + 1}"
    if part["slab"] in state["parts"]:
        return False, (
            f"exam not sealed: a part named {part['slab']} is already sealed, and a part is only ever added. "
            'Give this draft another "slab" name in plan.json and seal again.'
        )
    # Sealed before the run was opened: it belongs to the run that checks it first.
    part["run"] = _run_number(project_dir) if work_record.run_is_open(project_dir) else NOT_YET_IN_A_RUN
    part["sealed_at"] = _now()
    exam["parts"].append(part)
    covered = sorted({case["workflow"] for case in part["plan"]["cases"]})
    state["parts"][part["slab"]] = {
        "feature": part["feature"], "run": part["run"], "sealed_at": part["sealed_at"],
        "cases": len(part["plan"]["cases"]), "workflows": covered,
        "names": {key: (choice or {}).get("workflows", {}).get(key, "") for key in covered},
        "passed": False, "retired": False, "failed": [],
    }
    state["interface"] = list(dict.fromkeys(state["interface"] + part["plan"]["interface"]))
    seal.write_exam(project_dir, exam, state, home)
    shutil.rmtree(project_dir / DRAFT_RELATIVE, ignore_errors=True)
    work_record.record(project_dir, "exam_sealed", slab=part["slab"], cases=len(part["plan"]["cases"]))
    return True, (
        f"exam sealed: {len(part['plan']['cases'])} tests for {len(covered)} workflows in part {part['slab']} "
        f"({', '.join(covered)}). The draft is removed."
    )


def clear_draft(project_dir: Path) -> str:
    """Empty the draft. The author cannot delete a file in it any other way: no command may name the folder."""
    shutil.rmtree(Path(project_dir) / DRAFT_RELATIVE, ignore_errors=True)
    return "exam: the draft is empty."


# --- Checking the results -----------------------------------------------------------------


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


def _check_part(part: dict, entry: dict, outcomes: dict, details: dict) -> dict:
    """What one part's results say: its failed workflows, each with the error of its first failing test.

    A workflow is named as it was when its part was sealed: WF-1 of an earlier task is not WF-1 of this one.
    """
    names = entry.get("names") or {}
    failed: Dict[str, str] = {}
    for case in part["plan"]["cases"]:
        key = runner.case_key(part["slab"], case)
        if outcomes[key] != runner.PASSED and case["workflow"] not in failed:
            failed[case["workflow"]] = f"{case['description']}: {_error(details.get(key, ''))}"
    workflows = sorted({case["workflow"] for case in part["plan"]["cases"]})
    entry["failed"] = sorted(failed)
    entry["passed"] = entry["passed"] or not failed
    told = "; ".join(f"{key} {names.get(key, '')}".strip() + f" ({failed[key]})" for key in sorted(failed))
    return {"slab": part["slab"], "workflows": len(workflows), "failed": len(failed), "told": told}


def _parts_to_run(exam: dict, state: dict, run_number: int) -> List[dict]:
    """Parts of this run, and parts that passed in an earlier one (they guard what already worked)."""
    chosen = []
    for part in exam["parts"]:
        entry = state["parts"].get(part["slab"], {})
        if entry.get("retired"):
            continue
        if entry.get("passed") or entry.get("run") == run_number:
            chosen.append(part)
    return chosen


def check(
    project_dir: Path, home: Optional[Path] = None, timeout: int = runner.DEFAULT_TIMEOUT_SECONDS, python: str = "",
) -> dict:
    """Run the exam once and record the result. Returns {"blocking", "notes", "report"}."""
    project_dir = Path(project_dir)
    exam = seal.read_exam(project_dir, home)
    state = seal.read_state(project_dir, home)
    parts = _parts_to_run(exam, state, _run_number(project_dir))
    outcomes, details = runner.run_parts(project_dir, parts, home, timeout, python)
    results = [_check_part(part, state["parts"][part["slab"]], outcomes, details) for part in parts]
    total = sum(result["workflows"] for result in results)
    failed = sum(result["failed"] for result in results)
    state["history"] = (state["history"] + [{"at": _now(), "passed": total - failed, "failed": failed}])[-50:]
    seal.write_state(project_dir, state, home)
    report = _write_report(project_dir, state, results)
    work_record.record(project_dir, "exam_run", passed=total - failed, failed=failed)
    blocking = [
        f"exam: {result['failed']} of {result['workflows']} workflows failed in part {result['slab']} — {result['told']}"
        for result in results if result["failed"]
    ]
    notes = [f"EXAM (non-blocking): {total - failed} of {total} workflows passed; report: {report}"]
    return {"blocking": blocking, "notes": notes, "report": report}


def _write_report(project_dir: Path, state: dict, results: List[dict]) -> str:
    """Write the exam's report: what passed, what failed and the error each failure gave."""
    newest = max(state["parts"].values(), key=lambda entry: entry.get("sealed_at", ""), default={})
    feature = re.sub(r"[^a-z0-9]+", "-", str(newest.get("feature", "exam")).lower()).strip("-")[:60] or "exam"
    lines = [
        f"# Pilot-assist exam: {newest.get('feature', '')}", "", f"Written by the toolkit at {_now()}.", "",
        "| Part | Tests | Workflows | State |", "|---|---|---|---|",
    ]
    for slab, entry in state["parts"].items():
        if entry["retired"]:
            status_text = "retired by the user"
        elif entry["failed"]:
            status_text = f"failing: {', '.join(entry['failed'])}"
        else:
            status_text = "passed" if entry["passed"] else "not run yet"
        lines.append(f"| {slab} | {entry['cases']} | {', '.join(entry['workflows'])} | {status_text} |")
    lines += ["", "## Runs", ""] + [
        f"- {run['at']}: {run['passed']} workflows passed, {run['failed']} failed" for run in state["history"][-10:]
    ]
    for result in results:
        if result["failed"]:
            lines += ["", f"## Part {result['slab']}", ""] + [f"- {line}" for line in result["told"].split("; ")]
    folder = project_dir / REPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y-%m-%d')}_{feature}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path.relative_to(project_dir))


# --- What the agent and the user can ask for -------------------------------------------


def status(project_dir: Path, home: Optional[Path] = None) -> dict:
    """What may be known about the exam. Never a test's source."""
    choice, problem = read_choice(project_dir)
    try:
        runner.clear_leftovers(project_dir, home)
        seal.read_exam(project_dir, home)
        state = seal.read_state(project_dir, home)
    except seal.SealBroken as exc:
        return {"choice": choice, "sealed": False, "problem": str(exc)}
    parts = {
        slab: {key: entry.get(key) for key in ("feature", "cases", "workflows", "names", "passed", "failed", "retired")}
        for slab, entry in state["parts"].items()
    }
    return {
        "choice": choice, "choice_problem": problem, "sealed": bool(parts), "parts": parts,
        "interface": state["interface"], "last_run": state["history"][-1] if state["history"] else None,
    }


def retire(project_dir: Path, slab: str, home: Optional[Path] = None) -> str:
    """For the user: stop running one part. It stays in the sealed file."""
    state = seal.read_state(project_dir, home)
    if slab not in state["parts"]:
        return f"exam: there is no part named {slab or '(none given)'}. Parts: {', '.join(state['parts']) or 'none'}."
    state["parts"][slab].update(retired=True, failed=[])
    seal.write_state(project_dir, state, home)
    work_record.record(project_dir, "exam_part_retired", slab=slab)
    return f"exam: part {slab} is retired. It stays in the sealed file and is no longer run."


def discard(project_dir: Path, home: Optional[Path] = None) -> str:
    """For the user: throw the whole exam away. The way out when its seal is broken or the project was moved."""
    seal.discard(project_dir, home)
    work_record.record(project_dir, "exam_discarded")
    return "exam: the sealed exam, its key and its state are removed. Run /exam to have a new one written."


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


def _answered_in_this_run(project_dir: Path) -> bool:
    """False when the choice on file was written before this run started."""
    run = work_record._read_run(project_dir) or {}
    try:
        started = calendar.timegm(time.strptime(str(run.get("started_at", "")), "%Y-%m-%dT%H:%M:%SZ"))  # UTC
        return (Path(project_dir) / CHOICE_RELATIVE).stat().st_mtime >= started - 2
    except (ValueError, OSError, OverflowError):
        return True


def _attach_waiting_parts(project_dir: Path, state: dict, run_number: int, home: Optional[Path]) -> None:
    """A part sealed before the run was opened joins the run that is about to check it."""
    waiting = [entry for entry in state["parts"].values() if entry["run"] == NOT_YET_IN_A_RUN and not entry["retired"]]
    for entry in waiting:
        entry["run"] = run_number
    if waiting:
        seal.write_state(project_dir, state, home)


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
    if choice is not None and not _answered_in_this_run(project_dir):
        choice = None  # an answer left over from an earlier task: the question is asked again
    if choice is None and _builds_a_feature(project_dir):
        return ["exam choice missing: the user has not been asked whether they want an exam on this work"], []
    run_number = _run_number(project_dir)
    wanted = bool(choice and choice["wanted"])
    notes: List[str] = []
    if choice is not None:
        changed = _changed_since_first_answer(project_dir, choice, run_number)
        if changed:
            notes.append(f"EXAM (non-blocking): {changed}; tell the user")
        if not wanted:
            notes.append("EXAM (non-blocking): the user chose to have no exam on this work")
    try:
        exam = seal.read_exam(project_dir, home)
        state = seal.read_state(project_dir, home)
    except seal.SealBroken as exc:
        if wanted:
            return [f"exam seal broken: {exc}"], notes
        return [], notes + [f"EXAM (non-blocking): an earlier exam in this project cannot be opened ({exc}); tell the user"]
    if wanted:
        _attach_waiting_parts(project_dir, state, run_number, home)
        of_this_run = [slab for slab, entry in state["parts"].items() if entry["run"] == run_number]
        if not of_this_run:
            return ["exam missing: the user asked for an exam and none is sealed for this run"], notes
        examined = {key for slab in of_this_run for key in state["parts"][slab]["workflows"]}
        unexamined = sorted(set(choice["workflows"]) - examined)
        if unexamined:
            return [
                f"exam incomplete: no exam test for {len(unexamined)} of {len(choice['workflows'])} workflows — "
                + "; ".join(f"{key} ({choice['workflows'][key]})" for key in unexamined)
            ], notes
    # Without an exam on this work, parts that passed in earlier runs still guard what they covered.
    if not _parts_to_run(exam, state, run_number):
        return [], notes
    if not ready_so_far:
        return [], notes + ["EXAM (non-blocking): not run this time, because other reasons already block; it runs once they are fixed"]
    try:
        timeout = int(config.get(CONFIG_TIMEOUT) or runner.DEFAULT_TIMEOUT_SECONDS)
        result = check(project_dir, home, timeout, str(config.get(CONFIG_PYTHON) or ""))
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
