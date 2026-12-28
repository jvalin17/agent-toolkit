#!/usr/bin/env python3
"""The pilot-assist exam: optional end-to-end tests, written new for every precommit.

After the requirements are settled the user is asked whether they want an exam.
If they do, the agent proposes end-to-end workflows for the whole app (the new
work and every feature already there), the user picks, and the answer is
written to ``.scratch/pilot-assist/exam-choice.json``.

Nothing of an exam is kept. At each precommit, once everything else is green,
a separate agent writes a new exam into ``.scratch/pilot-assist/exam-draft/``
(``/exam``), in whatever language and test tool the project uses: each case is
one command, and it passed when the command ended with exit code 0.
Precommit's finalize step runs it (``checked_at_precommit``),
removes it and checks the results: every workflow passes, or the precommit is
blocked and names the workflows that failed with the error each gave. The next
precommit needs a new exam.
"""

from __future__ import annotations

import calendar
import json
import re
import shlex
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from project_files import agents_file, work_folders
import pilot_assist_exam_honesty as honesty
import pilot_assist_exam_run as runner
import pilot_assist_record as work_record

DRAFT_RELATIVE = Path(".scratch") / "pilot-assist" / "exam-draft"
CHOICE_RELATIVE = Path(".scratch") / "pilot-assist" / "exam-choice.json"
KEPT_CHOICE_RELATIVE = work_record.RECORD_DIR / "exam-choice.json"
PLAN_NAME = "plan.json"
REPORT_DIR = "pilot-assist-reports"
CASE_KEYS = ("id", "workflow", "run", "description")
WORKFLOW_ID = re.compile(r"WF-\d{1,4}\Z")
MAX_DRAFT_BYTES = 2_000_000
MAX_CASES = 400
MAX_FILES = 200
MAX_WORKFLOWS = 100
MAX_TEXT_CHARS = 300
MAX_ERROR_CHARS = 240
CONFIG_SWITCH = "pilot_assist_exam"
CONFIG_TIMEOUT = "exam_timeout_seconds"
CONFIG_PYTHON = "exam_python"
USER_COMMAND = "atk pilot-assist exam"
PROGRESS_LINE = re.compile(r"^[.EFsxX]+\s+\[\s*\d+%\]$")  # pytest's progress, not an error


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _clip(value: object) -> str:
    return " ".join(str(value).split())[:MAX_TEXT_CHARS]


def _run_number(project_dir: Path) -> int:
    run = work_record._read_run(project_dir) or {}
    return int(run.get("number", 0) or 0)


# --- The user's choice ------------------------------------------------------------------


NOT_ASKED = "EXAM (non-blocking): the user has not said they want an exam on this work, so there is none; ask them if they were never asked"


def read_choice(project_dir: Path) -> Tuple[Optional[dict], str]:
    """(the choice, problem). Both empty when the question has not been answered yet.

    The choice is ``{"wanted": bool, "workflows": {id: name}}``.
    """
    path = agents_file(project_dir, CHOICE_RELATIVE)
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


def _read_files(draft: Path) -> Tuple[Dict[str, bytes], List[str]]:
    """(content per file, by its path inside the draft; problems). Any language, any layout."""
    files: Dict[str, bytes] = {}
    problems: List[str] = []
    total = 0
    for path in sorted(draft.rglob("*")):
        relative = path.relative_to(draft).as_posix()
        if path.is_symlink():
            problems.append(f"{relative}: a link does not belong in the draft")
        elif path.is_file() and relative != PLAN_NAME:
            try:
                files[relative] = path.read_bytes()
            except OSError as exc:
                problems.append(f"{relative}: cannot be read ({exc})")
                continue
            total += len(files[relative])
    if total > MAX_DRAFT_BYTES:
        problems.append(f"the draft is larger than {MAX_DRAFT_BYTES} bytes")
    if len(files) > MAX_FILES:
        problems.append(f"the draft holds more than {MAX_FILES} files")
    if not files and not problems:
        problems.append("the draft holds no test file")
    return files, problems


INTERPRETER = re.compile(
    r"^(sh|bash|zsh|dash|ksh|fish|cmd|powershell|pwsh|python|pypy|node|deno|bun|ruby|perl|php)[\d.]*(?:\.exe)?$"
)
# -c, -e, also joined with other letters (-ec, -xc, -pe), --eval, --print, cmd's /c, PowerShell's -Command.
INLINE_CODE = re.compile(r"^(?:-[A-Za-z]*[cep]|--eval(?:=.*)?|--print(?:=.*)?|--command(?:=.*)?|/c|-[Cc]ommand)$")


# Options that take the next word as their value: what follows them is not yet the thing that is run.
TAKES_A_VALUE = frozenset({"-W", "-X", "-r", "--require", "--import", "--loader", "-I", "-o", "+o", "--rcfile", "--init-file"})


def _command_problem(run: str, files: Dict[str, bytes]) -> str:
    """Why this command cannot be the command of a case, or ""."""
    try:
        words = shlex.split(run)
    except ValueError as exc:
        return f"its command cannot be read ({exc})"
    named = [word.split(runner.EXAM_PLACE, 1)[1].lstrip("/").split("::", 1)[0] for word in words if runner.EXAM_PLACE in word]
    if not words or not named:
        return f"its command does not run a file of the exam; name it as {runner.EXAM_PLACE}/<file>"
    # The test must be in the exam's files, where it is read for rigging: not written into the command itself.
    for index, word in enumerate(words):
        program = INTERPRETER.match(Path(word).name.lower())
        if not program and word != runner.PYTHON_PLACE:
            continue
        rest, at = words[index + 1:], -1
        while at + 1 < len(rest):
            at += 1
            option = rest[at]
            if not option.startswith(("-", "/c")) or option == "-m":
                break  # the first thing that is not an option of the interpreter is what it runs
            if INLINE_CODE.match(option) or (program and program.group(1) == "php" and option == "-r"):
                return "its command carries its own code (-c, -e); put the test in a file of the exam and run that file"
            at += option in TAKES_A_VALUE
    for name in named:
        if ".." in Path(name).parts:
            return f"its command names {runner.EXAM_PLACE}/{name}, which points outside the exam"
        folder = name.rstrip("./") + "/"
        if name and name not in files and not any(known.startswith(folder) for known in files) and name.strip("./"):
            return f"its command names {runner.EXAM_PLACE}/{name}, which is not in the draft"
    return ""


def _check_cases(plan: dict, files: Dict[str, bytes], workflows: Dict[str, str]) -> List[str]:
    problems: List[str] = []
    cases = plan["cases"]
    if len(cases) > MAX_CASES:
        return [f"the plan lists more than {MAX_CASES} cases"]
    seen_ids: set = set()
    for index, case in enumerate(cases):
        label = _clip(case.get("id") or f"case {index + 1}") if isinstance(case, dict) else f"case {index + 1}"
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
        elif workflows and str(case["workflow"]) not in workflows:
            problems.append(f"{label}: {case['workflow']} is not a workflow the user chose")
        wrong = _command_problem(str(case["run"]), files)
        if wrong:
            problems.append(f"{label}: {wrong}")
    return problems


def validate_draft(project_dir: Path, workflows: Dict[str, str]) -> Tuple[Optional[dict], List[str]]:
    """(the exam ready to run, problems). The exam is None when there is any problem."""
    draft = agents_file(project_dir, DRAFT_RELATIVE)
    if not draft.is_dir():
        return None, [f"there is no draft at {DRAFT_RELATIVE}"]
    plan, problems = _read_plan(draft)
    files, file_problems = _read_files(draft)
    problems += file_problems
    if plan is None:
        return None, problems
    problems += _check_cases(plan, files, workflows)
    settings = runner.settings_problem(plan.get("env"))
    if settings:
        problems.append(settings)
    examined = {case.get("workflow") for case in plan["cases"] if isinstance(case, dict) and isinstance(case.get("workflow"), str)}
    for key in sorted(set(workflows) - examined):
        problems.append(f"no test for workflow {key} ({workflows[key]})")
    problems += honesty.rigged(Path(project_dir), files)
    if problems:
        return None, problems
    cases = [{key: (str(case[key]).strip() if key == "run" else _clip(case[key])) for key in CASE_KEYS} for case in plan["cases"]]
    return {"feature": _clip(plan.get("feature") or ""), "files": files, "cases": cases, "env": plan.get("env") or {}}, []


def draft_waiting(project_dir: Path) -> bool:
    return agents_file(project_dir, DRAFT_RELATIVE / PLAN_NAME).is_file()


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
    covered = sorted({case["workflow"] for case in exam["cases"]})
    return True, (
        f"exam ready: {len(exam['cases'])} tests for {len(covered)} workflows ({', '.join(covered)}). "
        "Precommit runs it once and removes it."
    )


def _remove_draft(project_dir: Path) -> None:
    for folder in work_folders(project_dir):
        shutil.rmtree(folder / DRAFT_RELATIVE, ignore_errors=True)


def clear_draft(project_dir: Path) -> str:
    """Empty the draft. The author cannot delete a file in it any other way: no command may name the folder."""
    _remove_draft(project_dir)
    return "exam: the draft is empty."


# --- Running it and checking the results ------------------------------------------------------


def _error(printed: str) -> str:
    """The error a failing command gave: its assertion lines when it marks them, else what it printed last."""
    lines = [line.strip() for line in printed.splitlines() if line.strip()]
    marked = [line[1:].strip() for line in lines if line.startswith("E ") and not PROGRESS_LINE.match(line)]
    chosen = marked[:3] if marked else lines[-2:]
    return _clip(" ".join(chosen))[:MAX_ERROR_CHARS] if chosen else "the command failed and printed nothing"


def check(
    project_dir: Path, exam: dict, names: Dict[str, str], home: Optional[Path] = None,
    timeout: int = runner.DEFAULT_TIMEOUT_SECONDS, python: str = "",
) -> dict:
    """Run this exam once, remove it and say what failed. Returns {"blocking", "notes", "report"}.

    The draft stays only when the exam could not be run at all (``ExamNotRun``):
    nothing about the code was learned, so the same exam is run next time.
    An exam that passes is then asked to prove it tests something
    (``honesty.proves_nothing``): it must fail where there is no app, and
    where there is an earlier version of the code, not all of it may pass there.
    """
    project_dir = Path(project_dir)
    passed, printed = runner.run_cases(project_dir, exam, home, timeout, python)
    _remove_draft(project_dir)
    failed: Dict[str, str] = {}
    for case in exam["cases"]:
        if not passed[case["id"]] and case["workflow"] not in failed:
            failed[case["workflow"]] = f"{case['description']}: {_error(printed.get(case['id'], ''))}"
    workflows = sorted({case["workflow"] for case in exam["cases"]})
    empty, checks = ([], []) if failed else honesty.proves_nothing(project_dir, exam, home, timeout, python)
    report = _write_report(project_dir, exam, names, workflows, failed, empty + checks)
    work_record.record(project_dir, "exam_run", passed=len(workflows) - len(failed), failed=len(failed), proved_nothing=bool(empty))
    blocking = []
    if failed:
        told = "; ".join(f"{key} {names.get(key, '')}".strip() + f" ({failed[key]})" for key in sorted(failed))
        blocking = [f"exam: {len(failed)} of {len(workflows)} workflows failed — {told}"]
    elif empty:
        blocking = ["exam proves nothing: " + "; ".join(empty)]
    notes = [f"EXAM (non-blocking): {len(workflows) - len(failed)} of {len(workflows)} workflows passed; report: {report}"]
    handed_on = runner.named_settings(exam.get("env"))[1]
    if handed_on:
        notes.append(f"EXAM (non-blocking): tell the user: the exam was given {', '.join(handed_on)} from their own settings")
    missed = runner.what_was_held_back(exam.get("env"), f'"env" in {PLAN_NAME}') if failed else ""
    if missed:
        notes.append(f"EXAM (non-blocking): {missed}")
    return {"blocking": blocking, "notes": notes + [f"EXAM (non-blocking): {line}" for line in checks], "report": report}


def _write_report(
    project_dir: Path, exam: dict, names: Dict[str, str], workflows: List[str], failed: Dict[str, str], remarks: List[str],
) -> str:
    """Write the result of this run: each workflow, passed or failed, and the error each failure gave."""
    title = exam["feature"] or "exam"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "exam"
    lines = [
        f"# Pilot-assist exam: {title}", "", f"Written by the toolkit at {_now()}.",
        f"{len(exam['cases'])} tests, written for this precommit and removed after the run.", "",
        "| Workflow | Result |", "|---|---|",
    ]
    for key in workflows:
        result = f"failed: {failed[key]}" if key in failed else "passed"
        lines.append(f"| {key} {names.get(key, '')} | {result.replace('|', '/')} |")
    if remarks:
        lines += ["", "## Does the exam test anything", ""] + [f"- {line}" for line in remarks]
    folder = project_dir / REPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    work_record.keep_out_of_git(folder)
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

    if any(not row.get("removed_at") for row in requirements.read_kept(project_dir).values()):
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
        return agents_file(project_dir, relative).stat().st_mtime >= started - 2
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
            return [], [NOT_ASKED]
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
