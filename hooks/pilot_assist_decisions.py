#!/usr/bin/env python3
"""The decision log of a /pilot-assist run: what the agent decided without asking, and why.

In a run the agent makes choices the user never sees: how to read an unclear
requirement, which of two designs to take, what to leave out. Each one is
written to a file the user can read afterwards, with four things:

- the requirement it belongs to (its ID and text, or the agent's own words);
- the stage of the flow it was taken in (requirements, implementation, ...);
- what was decided;
- the reason.

The agent does not edit the file. It calls
``atk.py pilot-assist decide --decision "..." --reason "..."`` and this script
writes the entry, so every entry has the same shape and a time. The file is
for the user to read and is never committed: the script tells git to leave it
alone.

The setting ``"pilot_assist_logs"`` in gates.json decides where: left out or
``true`` is the folder ``pilot-assist-logs`` in the project, a text is another
folder in the project, ``false`` switches the log off.

Standard library only.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import List, Optional, Tuple

import pilot_assist_record as work_record

CONFIG_LOGS = "pilot_assist_logs"
DEFAULT_FOLDER = "pilot-assist-logs"
LOG_NAME = "decisions.md"
MAX_TEXT_CHARS = 1000
NO_REQUIREMENT = "none (a choice about the work as a whole)"
TITLE = (
    "# Decisions the agent took\n\n"
    "Every choice the agent made in a /pilot-assist run without asking: the requirement it belongs to, "
    "the stage of the flow, what was decided and why. Newest at the bottom.\n"
)


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001 — an unreadable policy file must not switch the log off
        return {}


def log_path(project_dir: Path, config: Optional[dict] = None) -> Tuple[Optional[Path], str]:
    """(the log file, why there is none). The file is None when the log is switched off or the folder is not usable."""
    project_dir = Path(project_dir).resolve()
    setting = (_config(project_dir) if config is None else config).get(CONFIG_LOGS)
    if setting is False:
        return None, f'the decision log is switched off for this project ("{CONFIG_LOGS}": false in gates.json)'
    folder = setting.strip() if isinstance(setting, str) and setting.strip() else DEFAULT_FOLDER
    target = (project_dir / folder).resolve()
    try:
        target.relative_to(project_dir)
    except ValueError:
        return None, f'"{CONFIG_LOGS}": "{folder}" in gates.json is not a folder inside the project'
    if target == project_dir:
        return None, f'"{CONFIG_LOGS}": "{folder}" in gates.json must name a folder, not the project itself'
    return target / LOG_NAME, ""


def _clean(value: object) -> str:
    text = " ".join(str(value or "").split()).replace("<!--", "&lt;!--")  # a comment opener would hide the rest of the log
    return text if len(text) <= MAX_TEXT_CHARS else text[: MAX_TEXT_CHARS - 1] + "…"


def _stage(project_dir: Path, given: str) -> str:
    if given:
        return given
    try:
        from pilot_assist_state import current_step, read_state

        state = read_state(project_dir)
        if state and state.get("steps"):
            return current_step(state)[2]
    except Exception:  # noqa: BLE001 — a plan that cannot be read names no stage
        pass
    return ""


def _requirement(project_dir: Path, given: str) -> str:
    """The requirement as the user knows it: its ID with its text when the ID is in the run's list."""
    if not given:
        return NO_REQUIREMENT
    try:
        from pilot_assist_requirements import read_agent_list, read_kept

        listed = read_agent_list(project_dir)[0] or {}
        text = listed.get(given) or str(read_kept(project_dir).get(given, {}).get("text", ""))
    except Exception:  # noqa: BLE001
        text = ""
    return f"{given}: {text}" if text else given


def _run_heading(project_dir: Path) -> str:
    run = work_record._read_run(project_dir) or {}
    if run.get("status") != work_record.STATUS_OPEN:
        return ""
    task = _clean(run.get("task", "")) or "no task given"
    return f"## Run {run.get('number', 1)}: {task} (started {run.get('started_at', '')})"


def log_decision(
    project_dir: Path, decision: str, reason: str, stage: str = "", requirement: str = "",
) -> Tuple[bool, str]:
    """Write one decision to the log. Returns (written, what to tell the caller)."""
    project_dir = Path(project_dir)
    decision, reason = _clean(decision), _clean(reason)
    stage, requirement = _clean(stage), _clean(requirement)
    if not decision:
        return False, "nothing logged: say what was decided (--decision)"
    if not reason:
        return False, "nothing logged: say why (--reason). A decision without its reason is of no use to the user"
    path, why_not = log_path(project_dir)
    if path is None:
        return False, f"nothing logged: {why_not}"
    stage = _stage(project_dir, stage)
    if not stage:
        return False, "nothing logged: no plan says which stage this is; name it (--stage requirements, implementation, ...)"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        work_record.keep_out_of_git(path.parent, (LOG_NAME,))
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
        parts: List[str] = [] if existing else [TITLE]
        heading = _run_heading(project_dir)
        if heading and heading not in existing:
            parts.append(f"\n{heading}\n")
        parts.append(
            f"\n### {time.strftime('%Y-%m-%d %H:%M', time.localtime())} · stage: {stage}\n\n"
            f"- **Requirement:** {_requirement(project_dir, requirement)}\n"
            f"- **Decided:** {decision}\n"
            f"- **Reason:** {reason}\n"
        )
        with path.open("a", encoding="utf-8") as handle:
            handle.write("".join(parts))
    except OSError as exc:
        return False, f"nothing logged: {path} could not be written ({exc})"
    work_record.record(project_dir, "decision", stage=stage, requirement=requirement)
    return True, f"logged in {path.relative_to(project_dir.resolve()).as_posix()}"


def logged_in_this_run(project_dir: Path) -> int:
    return sum(1 for entry in work_record.read_record(project_dir) if entry["event"] == "decision")


def precommit_notes(project_dir: Path) -> List[str]:
    """What precommit says about the log. It never blocks: nothing can tell a run with no decisions from one that hid them."""
    try:
        from pilot_assist_state import run_is_going

        project_dir = Path(project_dir)
        if not run_is_going(project_dir):
            return []
        path, why_not = log_path(project_dir)
        if path is None:
            return [f"DECISIONS (non-blocking): {why_not}"]
        count = logged_in_this_run(project_dir)
        where = path.relative_to(project_dir.resolve()).as_posix()
        if count:
            what = "1 decision taken without asking in this run is" if count == 1 else f"{count} decisions taken without asking in this run are"
            return [f"DECISIONS (non-blocking): {what} in {where}; tell the user"]
        return [
            "DECISIONS (non-blocking): no decision is logged in this run. If you chose anything without asking the user, "
            'log it now: atk.py pilot-assist decide --decision "..." --reason "..."'
        ]
    except Exception as exc:  # noqa: BLE001 — a note must never stop precommit
        return [f"DECISIONS (non-blocking): the decision log could not be looked at ({type(exc).__name__}: {exc})"]
