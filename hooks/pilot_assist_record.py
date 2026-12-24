"""The work record of a /pilot-assist run: what was done, written by hooks.

Hooks append one line per thing that happened in a run (a skill run, a file
edited, a test command run, a commit, a step taken out of the planned order)
to ``.session/pilot-assist/work.jsonl``. The agent does not write it:
``.session/`` is a protected path. The agent reads it through
``run_function("pilot_assist_status")``, so a resumed session can see what was
done, and precommit compares it with the requirement list.

A run starts when a hook sees /pilot-assist invoked, not when the agent says
so. Recording is bookkeeping: nothing here raises into a hook, and a failure
to record never blocks a tool call.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional

from project_files import keep_out_of_git  # also reached through this module

RECORD_DIR = Path(".session") / "pilot-assist"
RECORD_RELATIVE = RECORD_DIR / "work.jsonl"
RUN_RELATIVE = RECORD_DIR / "run.json"
KEPT_REQUIREMENTS_RELATIVE = RECORD_DIR / "requirements.json"
STATUS_OPEN = "open"
STATUS_CLOSED = "closed"
MAX_RECORD_BYTES = 4_000_000
MAX_FIELD_CHARS = 300

# `/pilot-assist <task>` as the user types it, with or without where the skill is from (`/agent-toolkit:`, `/user:`).
# Codex calls a skill with `$name`. `pilot-assist: <task>` works in a tool that refuses a slash command it does not know.
INVOCATION = re.compile(r"^\s*(?:/(?:(?:agent-toolkit|user|local):)?pilot-assist(?![\w-])|\$pilot-assist(?![\w-])|[Pp]ilot-assist:)[ \t]*(.*)", re.DOTALL)
# `learning=off` anywhere in what the user typed: a choice about the run, not part of the task.
LEARNING_WORD = re.compile(r"[\s,;]*(?<![\w-])learning\s*=\s*(on|off)\b[,;]?", re.IGNORECASE)
LEARNING_ALONE = re.compile(r"\s*learning\s*=\s*(on|off)\s*[.!]?\s*", re.IGNORECASE)
ENDED_BY_USER = "the user ended it"
# The answer to "finish the first task or start the new one?", typed alone or after the command.
START_THE_NEW_ONE = re.compile(r"(?:start |do |take )?(?:the )?new(?: one| task)?[.!]?", re.IGNORECASE)
STOP_WORDS = frozenset({"stop", "end", "abandon"})
# `resume`, alone or followed by a colon and instructions: carry on with the run, never a task of its own.
RESUME = re.compile(r"^resume\s*(?:$|[:.,])", re.IGNORECASE)
# A run nothing has been written to for this long is over: it is closed the next time it is looked at.
STALE_AFTER_SECONDS = 7 * 24 * 3600
PREVIOUS_RECORD_RELATIVE = RECORD_DIR / "work.previous.jsonl"
# Requirements of earlier runs, id to the wordings it had: the same requirement carried on keeps its tests.
EARLIER_REQUIREMENTS_RELATIVE = RECORD_DIR / "requirements-earlier.json"
AGENT_NOTES = (".scratch/", ".session/", ".gates/")

TEST_PROGRAMS = frozenset({"pytest", "py.test", "jest", "vitest", "mocha", "rspec", "phpunit", "tox", "nox"})
OPTIONS_WITH_A_VALUE = frozenset({"--prefix", "-C", "--dir", "--cwd", "-w", "--workspace", "--filter", "-F"})
PACKAGE_RUNNERS = frozenset({"npm", "yarn", "pnpm", "bun"})
RUNS_A_PROGRAM = frozenset({"npx", "bunx", "poetry", "pipenv", "uv", "hatch", "pdm", "bundle", "run", "exec", "time", "env"})
PYTHON = re.compile(r"^(?:python|pypy)[\d.]*$")
ENV_ASSIGNMENT = re.compile(r"^\w+=")
COMMAND_SEPARATOR = re.compile(r"&&|\|\||[;|\n]")


def _is_test_segment(segment: str) -> bool:
    words = [word.strip("'\"") for word in segment.split()]
    while words and (ENV_ASSIGNMENT.match(words[0]) or words[0].rsplit("/", 1)[-1] in RUNS_A_PROGRAM):
        words = words[1:]
    if not words:
        return False
    program, rest = words[0].rsplit("/", 1)[-1], words[1:]
    plain = [word for word in rest if not word.startswith("-")]
    if program in TEST_PROGRAMS:
        return True
    if PYTHON.match(program):
        if "-m" in rest:
            module = rest[rest.index("-m") + 1] if rest.index("-m") + 1 < len(rest) else ""
            return module in ("pytest", "unittest", "tox", "nox")
        return len(plain) >= 2 and plain[0].endswith("manage.py") and plain[1] == "test"
    if program in PACKAGE_RUNNERS:
        plain = [word for before, word in zip([""] + rest, rest) if not word.startswith("-") and before not in OPTIONS_WITH_A_VALUE]
        script = plain[1] if plain[:1] == ["run"] and len(plain) > 1 else (plain[0] if plain else "")
        return script == "test" or script.startswith("test:")
    if program in ("cargo", "cypress") and plain[:1] == ["run" if program == "cypress" else "nextest"]:
        return True
    if program in ("playwright", "deno", "go", "cargo", "dotnet", "make", "swift", "mix", "rake", "sbt"):
        return bool(plain) and plain[0] in ("test", "spec")
    if program in ("mvn", "mvnw", "gradle", "gradlew"):
        return any(word in ("test", "verify", "check") or word.endswith(":test") for word in plain)
    return False


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clip(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_FIELD_CHARS else text[: MAX_FIELD_CHARS - 1] + "…"


def invoked_task(prompt: str) -> Optional[str]:
    """The task when this prompt invokes /pilot-assist ("" when none is given); None when it does not."""
    match = INVOCATION.match(prompt or "")
    return _clip(LEARNING_WORD.sub("", match.group(1))) if match else None


def _note_learning(project_dir: Path, prompt: str) -> None:
    """Keep the user's own `learning=on` or `learning=off` with the run. Only a typed prompt can say it."""
    said = LEARNING_WORD.findall(prompt) or LEARNING_ALONE.findall(prompt)
    run = _read_run(project_dir)
    if said and run and run.get("status") == STATUS_OPEN:
        _write_run(project_dir, {**run, "learning": said[-1].lower()})


def is_test_command(command: str, configured: str = "") -> bool:
    """True when the command runs tests: decided by the program run, not by a word in the line.

    ``configured`` is the project's own test command from gates.json.
    """
    command = command or ""
    configured = (configured or "").strip()
    if configured and configured not in ("true", ":") and configured in command:
        return True
    return any(_is_test_segment(segment) for segment in COMMAND_SEPARATOR.split(command))


def _read_run(project_dir: Path) -> Optional[dict]:
    try:
        data = json.loads((Path(project_dir) / RUN_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _run_is_unreadable(project_dir: Path) -> bool:
    """True when there is a run file and nobody can say what is in it: not the same as no run."""
    return _read_run(project_dir) is None and (Path(project_dir) / RUN_RELATIVE).is_file()


def _last_number(project_dir: Path) -> int:
    """The number of the latest run, from its record when the run file cannot be read."""
    run = _read_run(project_dir)
    if run is None:
        run = next((entry for entry in read_record(project_dir) if entry["event"] == "run_started"), {})
        return int(run.get("run", 0) or 0)
    return int(run.get("number", 0) or 0)


def user_ended_it(project_dir: Path) -> bool:
    """True after `/pilot-assist stop`, until a run is started again."""
    run = _read_run(project_dir)
    return bool(run) and run.get("status") == STATUS_CLOSED and run.get("ended_by_user") is True


def _last_activity(project_dir: Path, run: dict) -> float:
    try:
        return (Path(project_dir) / RECORD_RELATIVE).stat().st_mtime
    except OSError:
        pass
    try:
        return time.mktime(time.strptime(str(run.get("started_at", "")), "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except ValueError:
        return 0.0


def run_is_open(project_dir: Path) -> bool:
    """True while a run is open. A run nothing was written to for a week is closed here and is not open."""
    run = _read_run(project_dir)
    if not run or run.get("status") != STATUS_OPEN:
        return False
    if time.time() - _last_activity(project_dir, run) > STALE_AFTER_SECONDS:
        close_run(project_dir, "nothing was recorded for a week")
        return False
    if _is_finished(project_dir):
        close_run(project_dir, "the plan is complete and its last commit went through the gate with nothing found")
        return False
    return True


def _is_finished(project_dir: Path) -> bool:
    """True when the agent's plan says complete and nothing was built since the last clean gated commit.

    The agent marks its plan complete after the commit, so the commit itself cannot end the run.
    Its word alone ends nothing: the commit must be in the hooks' record, with no edit after it.
    """
    try:
        from pilot_assist_state import read_state

        if (read_state(project_dir) or {}).get("status") != "complete":
            return False
        events = [entry["event"] for entry in read_record(project_dir)]
        return "gated_clean" in events and "edit" not in events[len(events) - events[::-1].index("gated_clean"):]
    except Exception:  # noqa: BLE001 — a record that cannot be read ends nothing
        return False


def _append(project_dir: Path, entry: dict) -> bool:
    path = Path(project_dir) / RECORD_RELATIVE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if entry.get("event") != "run_closed" and path.is_file() and path.stat().st_size > MAX_RECORD_BYTES:
            return False
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        return True
    except OSError:
        return False


def _write_run(project_dir: Path, run: dict) -> bool:
    path = Path(project_dir) / RUN_RELATIVE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # In one step: hooks run side by side, and one that read half a file would take it for no run.
        partial = path.with_name(f"{path.name}.{os.getpid()}.part")
        partial.write_text(json.dumps(run, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(partial, path)
        return True
    except OSError:
        return False


def earlier_requirements(project_dir: Path) -> Dict[str, List[str]]:
    try:
        data = json.loads((Path(project_dir) / EARLIER_REQUIREMENTS_RELATIVE).read_text(encoding="utf-8"))
        return {str(key): [str(text) for text in texts] for key, texts in data.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _keep_earlier_requirements(project_dir: Path) -> None:
    try:
        rows = json.loads((Path(project_dir) / KEPT_REQUIREMENTS_RELATIVE).read_text(encoding="utf-8"))["requirements"]
        earlier = earlier_requirements(project_dir)
        for key, row in rows.items():
            if row.get("text") and row["text"] not in earlier.setdefault(key, []):
                earlier[key].append(row["text"])
        (Path(project_dir) / EARLIER_REQUIREMENTS_RELATIVE).write_text(json.dumps(earlier, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        pass


def _head(project_dir: Path) -> str:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=str(project_dir), capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _begin_new_record(project_dir: Path) -> None:
    """A new run starts with an empty requirement list and an empty record; the last record is kept beside it."""
    _keep_earlier_requirements(project_dir)
    for relative in (KEPT_REQUIREMENTS_RELATIVE,):
        try:
            (Path(project_dir) / relative).unlink()
        except OSError:
            pass
    try:
        (Path(project_dir) / RECORD_RELATIVE).replace(Path(project_dir) / PREVIOUS_RECORD_RELATIVE)
    except OSError:
        pass


def is_switched_off(project_dir: Path) -> bool:
    """True when the user wants no pilot-assist in this project: `"pilot_assist": false` in gates.json."""
    from gate_hook import load_gate_config

    return (load_gate_config(Path(project_dir)) or {}).get("pilot_assist") is False


def start_run(project_dir: Path, task: str = "", source: str = "prompt") -> bool:
    """Open a run, or note that /pilot-assist was invoked again while one is open.

    ``source`` says which hook saw it: the user's prompt, the Skill tool, a
    stamp from a tool without a Skill hook, or the agent's own plan. Only the
    user's prompt can replace an open run with a new one: the agent invoking
    the skill again must not be a way to empty the requirement list.
    With pilot-assist switched off for the project no new run is opened; one
    that is going keeps its checks until it ends.
    Returns True when the record was written.
    """
    try:
        task = _clip(task)
        run = _read_run(project_dir)
        if source != "prompt" and _run_is_unreadable(project_dir):
            return False  # it may be open: only the user's own word starts another over it
        if is_switched_off(project_dir) and not (run and run.get("status") == STATUS_OPEN):
            return False
        if run and run.get("status") == STATUS_OPEN and run_is_open(project_dir):
            if not task or task == run.get("task"):
                return True
            if source != "prompt":
                return _append(project_dir, {"at": _now(), "event": "invoked_again", "task": task, "source": source})
            close_run(project_dir, "the user started a new task")
            run = _read_run(project_dir)
        number = _last_number(project_dir) + 1
        _begin_new_record(project_dir)
        (Path(project_dir) / RECORD_DIR.parent).mkdir(parents=True, exist_ok=True)
        keep_out_of_git(Path(project_dir) / RECORD_DIR.parent)  # a project need not ignore .session/ itself
        if not _write_run(project_dir, {"status": STATUS_OPEN, "task": task, "started_at": _now(), "number": number, "head": _head(project_dir)}):
            return False
        return _append(project_dir, {"at": _now(), "event": "run_started", "task": task, "source": source, "run": number})
    except Exception:  # noqa: BLE001 — recording must never break the hook that calls it
        return False


def _next_task(project_dir: Path) -> str:
    """The other task the user typed while this run was unfinished, as long as the question is open."""
    run = _read_run(project_dir) or {}
    return str(run.get("next_task") or "") if run.get("status") == STATUS_OPEN else ""


def _forget_next_task(project_dir: Path) -> None:
    run = _read_run(project_dir)
    if run and "next_task" in run:
        _write_run(project_dir, {key: value for key, value in run.items() if key not in ("next_task", "just_asked")})


def _must_ask_first(project_dir: Path, task: str) -> bool:
    """Another task typed over a run whose plan is unfinished: the user says which one, unless nobody is there."""
    from pilot_assist_state import is_active, nobody_is_there

    if not run_is_open(project_dir) or not is_active(project_dir) or nobody_is_there():
        return False
    return task not in ((_read_run(project_dir) or {}).get("task"), _next_task(project_dir))


def handle_prompt(project_dir: Path, prompt: str) -> str:
    """What the user typed. Returns what the agent is told when it settles or opens the question of which task to do.

    `/pilot-assist <task>` opens a run and `/pilot-assist stop` ends the open one. Another task typed over an unfinished
    run is kept beside it until the user has answered: `/pilot-assist new` (or typing the task again) starts it,
    anything else they type goes on with the run that is there.
    """
    task = invoked_task(prompt)
    waiting = _next_task(project_dir)
    run = _read_run(project_dir) or {}
    if task is not None and START_THE_NEW_ONE.fullmatch(task):
        task = waiting  # with no other task waiting it is the command alone
    elif task is None and waiting and run.get("just_asked") and START_THE_NEW_ONE.fullmatch((prompt or "").strip()):
        task = waiting
    if task is None:
        if run.get("just_asked"):  # a bare "new" answers only right after the question; `/pilot-assist new` always does
            _write_run(project_dir, {**run, "just_asked": False})
        if LEARNING_ALONE.fullmatch(prompt or "") and run_is_open(project_dir):
            _note_learning(project_dir, prompt)
            return f"PILOT-ASSIST: the user switched learning {LEARNING_ALONE.findall(prompt)[0].lower()} for this run. Say so in one line and go on."
        return ""
    told = ""
    if task.lower() in STOP_WORDS:
        end_by_user(project_dir)
    elif not task or RESUME.match(task):  # the command alone carries on with the run that is there
        _forget_next_task(project_dir)
        if not run_is_open(project_dir) and not _open_from_plan(project_dir, asked=True) and not task:
            start_run(project_dir, "", source="prompt")
    elif _must_ask_first(project_dir, task):
        run = _read_run(project_dir) or {}
        _write_run(project_dir, {**run, "next_task": task, "just_asked": True})
        told = (
            f"PILOT-ASSIST: a run is unfinished (task: {run.get('task') or 'not named'}) and the user typed another task: {task}. "
            "Nothing was changed and the first run is still going. What to do: ask in one line whether to finish the first or start the "
            "new one, say that `/pilot-assist new` starts the new one and `/pilot-assist` goes on with the first, and wait for the answer."
        )
    else:
        start_run(project_dir, task, source="prompt")
        if waiting and task == waiting:
            told = f"PILOT-ASSIST: the user chose the new task. Its run is started: {task}. The first one is closed. Write a new plan for it (Step 0)."
    _note_learning(project_dir, prompt)
    return told


def end_by_user(project_dir: Path) -> bool:
    """`/pilot-assist stop`: the run is over and stays over, also when the agent's plan still says it is going."""
    from pilot_assist_state import is_active, read_state

    ended = close_run(project_dir, ENDED_BY_USER)
    run = _read_run(project_dir)
    if ended or is_active(project_dir):
        task = _clip((read_state(project_dir) or {}).get("task", ""))
        _write_run(project_dir, {"task": task, "number": _last_number(project_dir), **(run or {}), "status": STATUS_CLOSED, "ended_by_user": True})
        return True
    return False


def close_run(project_dir: Path, reason: str) -> bool:
    try:
        run = _read_run(project_dir)
        if not run or run.get("status") != STATUS_OPEN:
            return False
        run.pop("next_task", None)
        run.pop("just_asked", None)
        run.update(status=STATUS_CLOSED, closed_at=_now())
        _drop_empty_slabs(project_dir)
        _append(project_dir, {"at": _now(), "event": "run_closed", "reason": _clip(reason), "run": run.get("number", 1)})
        return _write_run(project_dir, run)
    except Exception:  # noqa: BLE001
        return False


def _drop_empty_slabs(project_dir: Path) -> None:
    try:
        import pilot_assist_slabs

        pilot_assist_slabs.drop_empty(project_dir)
    except Exception:  # noqa: BLE001 — a worktree left behind must not keep the run open
        pass


def _open_from_plan(project_dir: Path, asked: bool = False) -> bool:
    """Open a run when the agent's own plan says one is going and no hook saw it start.

    Not after the user ended it, unless they are the one who asks for it now.
    """
    from pilot_assist_state import is_active, read_state

    if not is_active(project_dir) or (user_ended_it(project_dir) and not asked):
        return False
    state = read_state(project_dir) or {}
    return start_run(project_dir, str(state.get("task", "")), source="plan")


def record(project_dir: Path, event: str, **fields: object) -> bool:
    """Append one line to the record of the open run. False when there is no run, or it could not be written."""
    try:
        if not run_is_open(project_dir) and not _open_from_plan(project_dir):
            return False
        entry: Dict[str, object] = {"at": _now(), "event": event}
        for key, value in fields.items():
            entry[key] = value if isinstance(value, (bool, int, float)) or value is None else _clip(value)
        return _append(project_dir, entry)
    except Exception:  # noqa: BLE001
        return False


def relative_path(project_dir: Path, file_path: str) -> str:
    try:
        return Path(file_path).resolve().relative_to(Path(project_dir).resolve()).as_posix()
    except (OSError, ValueError):
        return str(file_path)


def record_edit(project_dir: Path, file_path: str) -> bool:
    if not file_path:
        return False
    from strict_mode import is_test_file

    relative = relative_path(project_dir, file_path)
    if relative.startswith(AGENT_NOTES) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        return False  # a file outside the project, or the agent's own notes (its plan, its lists) are not work on the project
    written = record(project_dir, "edit", file=relative, test=bool(is_test_file("/" + relative)))
    try:
        from pilot_assist_code_check import _is_source

        if written and _is_source(relative):
            from pilot_assist_review import freeze_if_due

            freeze_if_due(project_dir)  # the code is being built against the list from here on
    except Exception:  # noqa: BLE001 — recording must never break the hook that calls it
        pass
    return written


def record_skill(project_dir: Path, skill: str, source: str = "hook") -> bool:
    return record(project_dir, "skill", name=skill, source=source)


def record_command(project_dir: Path, command: str) -> bool:
    """Note a test command the agent ran. Its result is not known here: precommit runs the suite itself."""
    if not run_is_open(project_dir):
        return False
    configured = ""
    try:
        from gate_hook import load_gate_config

        configured = str((load_gate_config(project_dir) or {}).get("test_command") or "")
    except Exception:  # noqa: BLE001 — without the setting the known test programs are still recognised
        pass
    if not is_test_command(command, configured):
        return False
    return record(project_dir, "test_run", command=command)


def record_out_of_order(project_dir: Path, what: str, planned: str) -> bool:
    """Note that the agent left the planned order. The same thing twice in a row is written once."""
    try:
        deviations = [entry for entry in read_record(project_dir) if entry["event"] == "deviation"]
    except Exception:  # noqa: BLE001
        deviations = []
    what = _clip(what)
    if deviations and (deviations[-1].get("what"), deviations[-1].get("planned")) == (what, planned):
        return False
    return record(project_dir, "deviation", what=what, planned=planned)


def record_commit(project_dir: Path, commit: str, subject: str = "") -> bool:
    return record(project_dir, "commit", commit=commit, subject=subject)


def record_suite(project_dir: Path, passed: bool, summary: str = "") -> bool:
    """The suite result from precommit's own run of the test command."""
    return record(project_dir, "suite", passed=bool(passed), summary=summary)


def _parsed(lines: List[str]) -> List[dict]:
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("event"), str):
            entries.append(entry)
    return entries


def read_record(project_dir: Path, current_run_only: bool = True) -> List[dict]:
    """The record's entries, oldest first. Unreadable lines are left out."""
    try:
        lines = (Path(project_dir) / RECORD_RELATIVE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries = _parsed(lines)
    if current_run_only:
        starts = [index for index, entry in enumerate(entries) if entry["event"] == "run_started"]
        entries = entries[starts[-1]:] if starts else []
    return entries


def read_previous_record(project_dir: Path, task: str) -> List[dict]:
    """The last run's entries when it was the same task: a run opened again after a silence carries on from them."""
    path = Path(project_dir) / PREVIOUS_RECORD_RELATIVE
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries = _parsed(lines)
    started = [entry for entry in entries if entry["event"] == "run_started"]
    return entries if task and started and started[-1].get("task") == task else []


def _unique(values: List[str]) -> List[str]:
    seen: Dict[str, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return list(seen)


def summary(project_dir: Path) -> dict:
    """What the record of the latest run holds, in a form small enough to hand to the agent."""
    run = _read_run(project_dir)
    entries = read_record(project_dir)
    if not run or not entries:
        return {"run": None}

    def of(event: str) -> List[dict]:
        return [entry for entry in entries if entry["event"] == event]

    edits = of("edit")
    suites = of("suite")
    return {
        "run": {
            "task": run.get("task", ""), "status": run.get("status", ""),
            "started_at": run.get("started_at", ""), "closed_at": run.get("closed_at", ""),
        },
        "skills_run": [str(entry.get("name", "")) for entry in of("skill")],
        "source_files_edited": _unique([str(entry.get("file", "")) for entry in edits if not entry.get("test")]),
        "test_files_edited": _unique([str(entry.get("file", "")) for entry in edits if entry.get("test")]),
        "test_commands_run": len(of("test_run")),
        "last_suite": ({"passed": suites[-1].get("passed"), "summary": suites[-1].get("summary", ""),
                        "at": suites[-1].get("at", "")} if suites else None),
        "commits": [f"{str(entry.get('commit', ''))[:7]} {entry.get('subject', '')}".strip() for entry in of("commit")],
        "left_planned_order": [
            {"at": entry.get("at", ""), "what": entry.get("what", ""), "planned": entry.get("planned", "")}
            for entry in of("deviation")
        ],
        "last_event_at": entries[-1].get("at", ""),
    }
