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
import re
import time
from pathlib import Path
from typing import Dict, List, Optional

RECORD_DIR = Path(".session") / "pilot-assist"
RECORD_RELATIVE = RECORD_DIR / "work.jsonl"
RUN_RELATIVE = RECORD_DIR / "run.json"
KEPT_REQUIREMENTS_RELATIVE = RECORD_DIR / "requirements.json"
STATUS_OPEN = "open"
STATUS_CLOSED = "closed"
MAX_RECORD_BYTES = 4_000_000
MAX_FIELD_CHARS = 300

# `/pilot-assist <task>` as the user types it, with or without the plugin prefix.
INVOCATION = re.compile(r"^\s*/(?:agent-toolkit:)?pilot-assist(?![\w-])[ \t]*(.*)", re.DOTALL)
TEST_COMMAND = re.compile(
    r"(?<![\w./-])(?:pytest|py\.test|unittest|jest|vitest|mocha|rspec|phpunit|tox|nox"
    r"|(?:npm|yarn|pnpm|bun)\s+(?:run\s+)?test|go\s+test|cargo\s+test|mvn\s+\S*test|gradle\w*\s+\S*test"
    r"|dotnet\s+test|make\s+test)(?![\w.-])"
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clip(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_FIELD_CHARS else text[: MAX_FIELD_CHARS - 1] + "…"


def invoked_task(prompt: str) -> Optional[str]:
    """The task when this prompt invokes /pilot-assist ("" when none is given); None when it does not."""
    match = INVOCATION.match(prompt or "")
    return _clip(match.group(1)) if match else None


def is_test_command(command: str, configured: str = "") -> bool:
    command = command or ""
    if configured and configured.strip() and configured.strip() in command:
        return True
    return bool(TEST_COMMAND.search(command))


def _read_run(project_dir: Path) -> Optional[dict]:
    try:
        data = json.loads((Path(project_dir) / RUN_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def run_is_open(project_dir: Path) -> bool:
    run = _read_run(project_dir)
    return bool(run) and run.get("status") == STATUS_OPEN


def _append(project_dir: Path, entry: dict) -> bool:
    path = Path(project_dir) / RECORD_RELATIVE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > MAX_RECORD_BYTES:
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
        path.write_text(json.dumps(run, sort_keys=True) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def start_run(project_dir: Path, task: str = "", source: str = "prompt") -> bool:
    """Open a run, or note that /pilot-assist was invoked again while one is open.

    ``source`` says which hook saw it: the user's prompt, the Skill tool, a
    stamp from a tool without a Skill hook, or a run carried on after a commit.
    Returns True when the record was written.
    """
    try:
        task = _clip(task)
        run = _read_run(project_dir)
        if run and run.get("status") == STATUS_OPEN:
            if task and task != run.get("task"):
                return _append(project_dir, {"at": _now(), "event": "invoked_again", "task": task, "source": source})
            return True
        number = int((run or {}).get("number", 0)) + 1
        if source != "carried_on":
            # A new invocation is a new piece of work: it starts with an empty requirement list.
            try:
                (Path(project_dir) / KEPT_REQUIREMENTS_RELATIVE).unlink()
            except OSError:
                pass
        if not _write_run(project_dir, {"status": STATUS_OPEN, "task": task, "started_at": _now(), "number": number}):
            return False
        return _append(project_dir, {"at": _now(), "event": "run_started", "task": task, "source": source, "run": number})
    except Exception:  # noqa: BLE001 — recording must never break the hook that calls it
        return False


def close_run(project_dir: Path, reason: str) -> bool:
    try:
        run = _read_run(project_dir)
        if not run or run.get("status") != STATUS_OPEN:
            return False
        run.update(status=STATUS_CLOSED, closed_at=_now())
        _append(project_dir, {"at": _now(), "event": "run_closed", "reason": _clip(reason), "run": run.get("number", 1)})
        return _write_run(project_dir, run)
    except Exception:  # noqa: BLE001
        return False


def _carry_on(project_dir: Path) -> bool:
    """Reopen the record when the agent's own plan says its run is still going after a commit closed it."""
    from pilot_assist_state import is_active, read_state

    if not is_active(project_dir):
        return False
    state = read_state(project_dir) or {}
    return start_run(project_dir, str(state.get("task", "")), source="carried_on")


def record(project_dir: Path, event: str, **fields: object) -> bool:
    """Append one line to the record of the open run. False when there is no run, or it could not be written."""
    try:
        if not run_is_open(project_dir) and not _carry_on(project_dir):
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
    return record(project_dir, "edit", file=relative, test=bool(is_test_file("/" + relative)))


def record_skill(project_dir: Path, skill: str, source: str = "hook") -> bool:
    return record(project_dir, "skill", name=skill, source=source)


def record_command(project_dir: Path, command: str, configured_test_command: str = "") -> bool:
    """Note a test command the agent ran. Its result is not known here: precommit runs the suite itself."""
    if not is_test_command(command, configured_test_command):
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


def read_record(project_dir: Path, current_run_only: bool = True) -> List[dict]:
    """The record's entries, oldest first. Unreadable lines are left out."""
    try:
        lines = (Path(project_dir) / RECORD_RELATIVE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("event"), str):
            entries.append(entry)
    if current_run_only:
        starts = [index for index, entry in enumerate(entries) if entry["event"] == "run_started"]
        entries = entries[starts[-1]:] if starts else []
    return entries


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
