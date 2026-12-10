#!/usr/bin/env python3
"""The pilot-assist exam: tests the implementer cannot read, graded at precommit.

A separate agent writes the exam from the requirements before the code exists
(``/exam``). It writes a draft; ``seal_draft`` checks it, encrypts it and
removes the draft. Precommit's finalize step runs it (``checked_at_precommit``)
once everything else is green, and what the agent is told depends on how many
graded runs have failed for that part of the exam:

- no failed run yet: counts only;
- one failed run: the failing tests' names and the plan's description of each;
- two failed runs: the failing tests themselves, copied into the project's tests;
- three failed runs: the exam is paused and the user decides.

A test that passed in an earlier run and fails now is a regression: its name
is shown at any level and it does not use up a graded run.

Nothing is ever removed from the exam. A part can only be added, and the user
can retire one (it stays in the file and is no longer run).
"""

from __future__ import annotations

import hashlib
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
PLAN_NAME = "plan.json"
REPORT_DIR = "pilot-assist-reports"
REVEALED_DIR = Path("tests") / "exam_revealed"
CATEGORIES = ("reaches", "sound", "safe", "unhappy")
CASE_KEYS = ("id", "requirement", "category", "test_file", "test_name", "description")
SLAB_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,40}\Z")
TEST_FILE_NAME = re.compile(r"test_[A-Za-z0-9_]+\.py\Z")
REQUIREMENT_ID = re.compile(r"REQ-[A-Z]{0,3}\d{1,4}\Z")
MAX_DRAFT_BYTES = 2_000_000
MAX_CASES = 400
MAX_TEXT_CHARS = 300
LEVEL_NAMES, LEVEL_SOURCE = 1, 2
MAX_GRADED_RUNS = 3
CONFIG_SWITCH = "pilot_assist_exam"
CONFIG_TIMEOUT = "exam_timeout_seconds"
USER_COMMAND = "atk pilot-assist exam"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _clip(value: object) -> str:
    return " ".join(str(value).split())[:MAX_TEXT_CHARS]


def _hidden(key: str) -> str:
    """A case's key in a form that does not give its test's name away (the state file can be printed)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


def _run_number(project_dir: Path) -> int:
    run = work_record._read_run(project_dir) or {}
    return int(run.get("number", 0) or 0)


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
        except SyntaxError as exc:
            problems.append(f"{path.name}: line {exc.lineno}: {exc.msg}")
            continue
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            problems.append(f"{path.name}: test names used twice in the file: {', '.join(repeated)}")
        files[path.name] = source
        tests[path.name] = names
    if total > MAX_DRAFT_BYTES:
        problems.append(f"the draft is larger than {MAX_DRAFT_BYTES} characters")
    if not files and not problems:
        problems.append("the draft holds no test file")
    return files, tests, problems


def _check_cases(plan: dict, tests: Dict[str, List[str]], known_requirements: List[str]) -> List[str]:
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
        if case["category"] not in CATEGORIES:
            problems.append(f"{label}: category must be one of {', '.join(CATEGORIES)}")
        if not REQUIREMENT_ID.match(str(case["requirement"])):
            problems.append(f"{label}: requirement must be an id such as REQ-1")
        elif known_requirements and case["requirement"] not in known_requirements:
            problems.append(f"{label}: {case['requirement']} is not on the requirement list")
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
    present = {case.get("category") for case in cases if isinstance(case, dict)}
    absent = [category for category in CATEGORIES if category not in present]
    if absent:
        problems.append(f"the plan has no case in: {', '.join(absent)} (every part needs all four categories)")
    return problems


def validate_draft(project_dir: Path, known_requirements: List[str]) -> Tuple[Optional[dict], List[str]]:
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
    problems += _check_cases(plan, tests, known_requirements)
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
    import pilot_assist_requirements as requirements

    requirements.sync(project_dir)
    part, problems = validate_draft(project_dir, sorted(requirements.read_kept(project_dir)))
    if part is None:
        return False, "exam not sealed:\n" + "\n".join(f"- {problem}" for problem in problems)
    state = seal.read_state(project_dir, home)
    exam = seal.read_exam(project_dir, home)
    part["slab"] = part["slab"] or f"part-{len(exam['parts']) + 1}"
    if part["slab"] in state["parts"]:
        return False, (
            f"exam not sealed: a part named {part['slab']} is already sealed, and nothing is removed from "
            'the exam. Give this draft another "slab" name in plan.json and seal again.'
        )
    part["run"] = _run_number(project_dir)
    part["sealed_at"] = _now()
    exam["parts"].append(part)
    counts = {category: sum(1 for case in part["plan"]["cases"] if case["category"] == category)
              for category in CATEGORIES}
    state["parts"][part["slab"]] = {
        "feature": part["feature"], "run": part["run"], "sealed_at": part["sealed_at"],
        "cases": len(part["plan"]["cases"]), "categories": counts, "level": 0, "graded_runs": 0,
        "cleared": False, "cleared_at_level": None, "paused": False, "retired": False, "hints": [],
    }
    state["interface"] = list(dict.fromkeys(state["interface"] + part["plan"]["interface"]))
    seal.write_exam(project_dir, exam, state, home)
    shutil.rmtree(project_dir / DRAFT_RELATIVE, ignore_errors=True)
    work_record.record(project_dir, "exam_sealed", slab=part["slab"], cases=len(part["plan"]["cases"]))
    spread = ", ".join(f"{category} {count}" for category, count in counts.items())
    return True, f"exam sealed: {len(part['plan']['cases'])} cases in part {part['slab']} ({spread}). The draft is removed."


# --- Grading ----------------------------------------------------------------------------


def _label(case: dict) -> str:
    return f"{runner.function_name(case['test_name'])} ({case['description']}; {case['requirement']})"


def _hand_over(project_dir: Path, part: dict, failing: List[dict]) -> List[str]:
    """Copy the failing tests of one part into the project's tests. Returns the files written."""
    written: List[str] = []
    slab = re.sub(r"\W", "_", part["slab"])
    for file_name, source in part["files"].items():
        keep = {
            runner.function_name(case["test_name"]): f"{case['requirement']} — exam case {case['id']}: {case['description']}"
            for case in failing if case["test_file"] == file_name
        }
        if not keep:
            continue
        header = (
            f"# Handed over by the pilot-assist exam after two failed runs (part {part['slab']}).\n"
            "# These exam tests fail against the code as it is. They are part of the project's tests now.\n"
            "# Remove one only if a test of yours already proves the same thing; the exam keeps its own copy.\n\n"
        )
        target = project_dir / REVEALED_DIR / f"test_exam_{slab}_{file_name[len('test_'):]}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(header + runner.only_these_tests(source, keep), encoding="utf-8")
        written.append(str(target.relative_to(project_dir)))
    return written


def _grade_part(project_dir: Path, part: dict, entry: dict, outcomes: dict, details: dict, passed_before: set) -> dict:
    """Update one part's state from a run and say what the agent may be told about it."""
    cases = part["plan"]["cases"]
    failing = [case for case in cases if outcomes[runner.case_key(part["slab"], case)] != runner.PASSED]
    regressions = [case for case in failing if _hidden(runner.case_key(part["slab"], case)) in passed_before]
    fresh = [case for case in failing if case not in regressions]
    result = {"slab": part["slab"], "total": len(cases), "failed": len(failing), "blocking": [], "output": ""}
    if regressions:
        names = ", ".join(runner.function_name(case["test_name"]) for case in regressions)
        result["blocking"].append(f"exam regression: in part {part['slab']} these passed before and fail now — {names}")
    if not failing and not entry["cleared"]:
        entry.update(cleared=True, cleared_at_level=entry["level"], hints=[])
    if not fresh:
        return result

    entry["graded_runs"] += 1
    entry["level"] = min(entry["graded_runs"], LEVEL_SOURCE)
    entry["paused"] = entry["graded_runs"] >= MAX_GRADED_RUNS
    hints = [_label(case) for case in fresh]
    load_errors = sorted({
        runner.load_error_line(details.get(runner.case_key(part["slab"], case), "")) for case in fresh
    } - {""})
    entry["hints"] = hints + [f"a test file could not be loaded: {line}" for line in load_errors]
    counts = f"{len(fresh)} of {len(cases)} failed in part {part['slab']}"
    told = "; ".join(entry["hints"])
    if entry["level"] >= LEVEL_SOURCE:
        files = _hand_over(project_dir, part, fresh)
        entry["handed_over"] = files
        result["output"] = "\n\n".join(
            f"### {runner.function_name(case['test_name'])}\n\n```\n{details.get(runner.case_key(part['slab'], case), '')}\n```"
            for case in fresh
        )
    if entry["paused"]:
        result["blocking"].append(
            f"exam paused: {counts} after {entry['graded_runs']} graded runs — {told}. "
            f"The failing tests are in {', '.join(entry.get('handed_over', []))}"
        )
    elif entry["level"] >= LEVEL_SOURCE:
        result["blocking"].append(
            f"exam: {counts} (failed graded run {entry['graded_runs']} of {MAX_GRADED_RUNS}; one run is left) — "
            f"the failing tests are now in {', '.join(entry['handed_over'])}: {told}"
        )
    else:
        result["blocking"].append(
            f"exam: {counts} (failed graded run {entry['graded_runs']} of {MAX_GRADED_RUNS}) — {told}"
        )
    return result


def _parts_to_run(exam: dict, state: dict, run_number: int) -> List[dict]:
    """Parts of this run, and parts that cleared earlier (they guard against regressions)."""
    chosen = []
    for part in exam["parts"]:
        entry = state["parts"].get(part["slab"], {})
        if entry.get("retired"):
            continue
        if entry.get("cleared") or entry.get("run") == run_number:
            chosen.append(part)
    return chosen


def grade(project_dir: Path, home: Optional[Path] = None, timeout: int = runner.DEFAULT_TIMEOUT_SECONDS) -> dict:
    """Run the exam once and record the result. Returns {"blocking", "notes", "report"}."""
    project_dir = Path(project_dir)
    state = seal.read_state(project_dir, home)
    exam = seal.read_exam(project_dir, home)
    parts = _parts_to_run(exam, state, _run_number(project_dir))
    outcomes, details = runner.run_parts(project_dir, parts, home, timeout)
    passed_before = set(state["passed_before"])
    results = [
        _grade_part(project_dir, part, state["parts"][part["slab"]], outcomes, details, passed_before)
        for part in parts
    ]
    state["passed_before"] = sorted(
        passed_before | {_hidden(key) for key, outcome in outcomes.items() if outcome == runner.PASSED}
    )
    total = sum(result["total"] for result in results)
    failed = sum(result["failed"] for result in results)
    state["history"] = (state["history"] + [{
        "at": _now(), "passed": total - failed, "failed": failed,
        "levels": {result["slab"]: state["parts"][result["slab"]]["level"] for result in results},
    }])[-50:]
    seal.write_state(project_dir, state, home)
    report = _write_report(project_dir, state, results)
    work_record.record(project_dir, "exam_run", passed=total - failed, failed=failed)
    blocking = [reason for result in results for reason in result["blocking"]]
    notes = []
    if not blocking:
        levels = ", ".join(
            f"{result['slab']} cleared at level {state['parts'][result['slab']]['cleared_at_level']}"
            for result in results
        )
        notes.append(f"EXAM (non-blocking): {total} of {total} passed — {levels}; report: {report}")
    else:
        notes.append(f"EXAM (non-blocking): {total - failed} of {total} passed; report: {report}")
    return {"blocking": blocking, "notes": notes, "report": report}


# --- The report ---------------------------------------------------------------------------


def _write_report(project_dir: Path, state: dict, results: List[dict]) -> str:
    """Write the exam's report. It shows no more of a part than the part's level allows."""
    newest = max(state["parts"].values(), key=lambda entry: entry.get("sealed_at", ""), default={})
    feature = re.sub(r"[^a-z0-9]+", "-", str(newest.get("feature", "exam")).lower()).strip("-")[:60] or "exam"
    lines = [
        f"# Pilot-assist exam: {newest.get('feature', '')}", "", f"Written by the toolkit at {_now()}.", "",
        "| Part | Cases | Failed graded runs | Level | State |", "|---|---|---|---|---|",
    ]
    for slab, entry in state["parts"].items():
        if entry["retired"]:
            status = "retired by the user"
        elif entry["paused"]:
            status = "paused: the user decides"
        elif entry["cleared"]:
            status = f"cleared at level {entry['cleared_at_level']}"
        else:
            status = "not cleared"
        lines.append(f"| {slab} | {entry['cases']} | {entry['graded_runs']} | {entry['level']} | {status} |")
    lines += ["", "Level 0 shows counts, level 1 the failing tests' names, level 2 the failing tests themselves.", ""]
    lines += ["## Runs", ""] + [
        f"- {run['at']}: {run['passed']} passed, {run['failed']} failed" for run in state["history"][-10:]
    ]
    for result in results:
        entry = state["parts"][result["slab"]]
        if not result["blocking"]:
            continue
        lines += ["", f"## Part {result['slab']}", ""] + [f"- {reason}" for reason in result["blocking"]]
        if entry["level"] >= LEVEL_SOURCE and result["output"]:
            lines += ["", result["output"]]
    folder = project_dir / REPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y-%m-%d')}_{feature}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path.relative_to(project_dir))


# --- What the agent and the user can ask for -------------------------------------------


def status(project_dir: Path, home: Optional[Path] = None) -> dict:
    """What may be known about the exam at each part's level. Never a test's source."""
    try:
        state = seal.read_state(project_dir, home)
    except seal.SealBroken as exc:
        return {"sealed": False, "problem": str(exc)}
    parts = {
        slab: {key: entry.get(key) for key in (
            "feature", "cases", "categories", "level", "graded_runs", "cleared", "cleared_at_level", "paused",
            "retired", "hints", "handed_over",
        )}
        for slab, entry in state["parts"].items()
    }
    return {
        "sealed": bool(parts), "parts": parts, "interface": state["interface"],
        "last_run": state["history"][-1] if state["history"] else None,
    }


def retry(project_dir: Path, home: Optional[Path] = None) -> str:
    """For the user: let a paused exam be graded once more."""
    state = seal.read_state(project_dir, home)
    paused = [slab for slab, entry in state["parts"].items() if entry["paused"]]
    for slab in paused:
        state["parts"][slab]["paused"] = False
    if not paused:
        return "exam: no part is paused."
    seal.write_state(project_dir, state, home)
    work_record.record(project_dir, "exam_retry_granted", parts=", ".join(paused))
    return f"exam: one more graded run granted for {', '.join(paused)}."


def retire(project_dir: Path, slab: str, home: Optional[Path] = None) -> str:
    """For the user: stop running one part. It stays in the sealed file."""
    state = seal.read_state(project_dir, home)
    if slab not in state["parts"]:
        return f"exam: there is no part named {slab or '(none given)'}. Parts: {', '.join(state['parts']) or 'none'}."
    state["parts"][slab].update(retired=True, paused=False)
    seal.write_state(project_dir, state, home)
    work_record.record(project_dir, "exam_part_retired", slab=slab)
    return f"exam: part {slab} is retired. It stays in the sealed file and is no longer run."


# --- Precommit ------------------------------------------------------------------------------


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001 — an unreadable policy file must not switch the exam off
        return {}


def precommit_reasons(project_dir: Path, ready_so_far: bool, home: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """(what blocks this precommit, notes that block nothing). Both empty when no run is going."""
    from pilot_assist_state import run_is_going

    project_dir = Path(project_dir)
    if not run_is_going(project_dir):
        return [], []
    config = _config(project_dir)
    if config.get(CONFIG_SWITCH) is False:
        return [], [f'EXAM (non-blocking): the exam is switched off for this project ("{CONFIG_SWITCH}": false in gates.json)']
    try:
        state = seal.read_state(project_dir, home)
        exam = seal.read_exam(project_dir, home)
    except seal.SealBroken as exc:
        return [f"exam seal broken: {exc}"], []
    run_number = _run_number(project_dir)
    for_this_run = [
        slab for slab, entry in state["parts"].items() if entry["run"] == run_number and not entry["retired"]
    ]
    if not for_this_run:
        import pilot_assist_requirements as requirements

        if requirements.read_kept(project_dir):
            return [
                "exam missing: this pilot-assist run has a requirement list and no sealed exam, so nothing "
                "independent has tested the work"
            ], []
        if not _parts_to_run(exam, state, run_number):
            return [], []
    paused = [slab for slab in for_this_run if state["parts"][slab]["paused"]]
    if paused:
        told = "; ".join(hint for slab in paused for hint in state["parts"][slab]["hints"])
        return [f"exam paused: part {', '.join(paused)} failed {MAX_GRADED_RUNS} graded runs and was not run again — {told}"], []
    if not ready_so_far:
        return [], ["EXAM (non-blocking): not run this time, because other reasons already block; it is graded once they are fixed"]
    try:
        timeout = int(config.get(CONFIG_TIMEOUT) or runner.DEFAULT_TIMEOUT_SECONDS)
        result = grade(project_dir, home, timeout)
    except runner.ExamNotRun as exc:
        return [f"exam could not run: {exc}. No graded run was used"], []
    return result["blocking"], result["notes"]


def checked_at_precommit(project_dir: Path, ready_so_far: bool, home: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls. A crash here must read as "not graded", never as "passed"."""
    try:
        return precommit_reasons(project_dir, ready_so_far, home)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The exam could not be graded ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []

