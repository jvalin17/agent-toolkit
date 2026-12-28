"""State of a running /pilot-assist pipeline — shared by hooks and CLI gates.

/pilot-assist keeps its progress in ``.scratch/pilot-assist/state.json`` so a new
session, a compaction, or a distracted agent lands back on the current step
instead of starting over or drifting into ad-hoc edits. The file is agent
written by design (it lives under .scratch, which is never a protected path):
it can only make the gates stricter, never looser.

While the pipeline is active, pushing additionally requires a fresh
``precommit`` flag, on every host (Claude hook and ``scripts/atk.py``).

The skill was called /autopilot until 2026-12-09. A state file left under that
name is moved to the new place the first time it is read, so a run that was
going before the rename carries on.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Tuple

from project_files import agents_file, nobody_is_there  # noqa: E402,F401

STATE_RELATIVE = Path(".scratch") / "pilot-assist" / "state.json"
LEGACY_STATE_RELATIVE = Path(".scratch") / "autopilot" / "state.json"
ACTIVE_STATUSES = frozenset({"running", "paused"})
PUSH_EXTRA_SKILL = "precommit"
NOBODY_THERE = (
    "Nobody is there to answer in this session. Where /pilot-assist says to ask the user, take the plainest choice that fits "
    "the task and log it (`atk.py pilot-assist decide`); have no exam. Where it says to pause, set `status` to `paused` with "
    "the reason and end the session. Never push and never run the clean-up."
)


def state_path(project_dir: Path) -> Path:
    return agents_file(project_dir, STATE_RELATIVE)


def _parse(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        return None
    if not isinstance(data.get("status", ""), str):
        data["status"] = ""  # written by hand: a status that is no word says nothing
    return data


def _modified(path: Path) -> float:
    """When the file was last written; 0 when it is not there or cannot be looked at."""
    try:
        return path.stat().st_mtime if path.is_file() else 0.0
    except OSError:
        return 0.0


def _move_legacy_state(project_dir: Path) -> None:
    """Move a state file written under the old skill name to where it is read now.

    The old file replaces the new one only when it is the one written last, or
    when the new one is not a readable state. An agent that still has the old
    skill text loaded keeps writing the old place; its updates must count, or
    its run could never be marked complete.
    """
    new = state_path(project_dir)
    old = Path(project_dir) / LEGACY_STATE_RELATIVE
    try:
        if old.is_symlink() or _parse(old) is None:
            return
        if _parse(new) is not None and _modified(new) >= _modified(old):
            return
        new.parent.mkdir(parents=True, exist_ok=True)
        old.replace(new)
    except OSError:
        return
    try:
        old.parent.rmdir()  # only when the move left it empty
    except OSError:
        pass


def read_state(project_dir: Path) -> Optional[dict]:
    """The parsed state file, or None when absent, malformed, or not a pipeline. Never raises."""
    _move_legacy_state(project_dir)
    state = _parse(state_path(project_dir))
    if state is None:
        # The move could not be made (a read-only folder): still read the old file.
        state = _parse(Path(project_dir) / LEGACY_STATE_RELATIVE)
    return state


def is_active(project_dir: Path) -> bool:
    """True when the agent's own plan says a run is going."""
    state = read_state(project_dir)
    return bool(state) and state.get("status") in ACTIVE_STATUSES


def run_is_going(project_dir: Path) -> bool:
    """True when a run is going by the hooks' record or by the agent's plan.

    The record is opened by the hook that sees /pilot-assist invoked, so an
    agent that never writes its plan file is still checked. A run the user
    ended is over, whatever the plan still says.
    """
    try:
        from pilot_assist_record import run_is_open, user_ended_it

        if run_is_open(project_dir):
            return True
        if user_ended_it(project_dir):
            return False
    except Exception:  # noqa: BLE001 — an unreadable record claims nothing; the plan is still asked
        pass
    return is_active(project_dir)


def current_step(state: dict) -> Tuple[int, int, str]:
    """(1-based index, total, name) of the first step that is not done or skipped."""
    steps = state["steps"]
    for index, step in enumerate(steps, start=1):
        if isinstance(step, dict) and step.get("status") not in ("done", "skipped"):
            return index, len(steps), str(step.get("name", "?"))
    return len(steps), len(steps), str(steps[-1].get("name", "?")) if isinstance(steps[-1], dict) else "?"


def sends_agent_back(project_dir: Path) -> bool:
    """True in the strictest mode only: there an agent that leaves the planned order is told to return.

    In every other mode leaving the order is recorded and nothing more, because
    sending the agent back costs a turn each time (the user, 2026-12-09).
    """
    try:
        from gate_hook import load_gate_config
        from mode_resolver import resolve_mode_from_config
        from toolkit_names import STRICTEST_MODE

        return resolve_mode_from_config(load_gate_config(project_dir) or {}).name == STRICTEST_MODE
    except Exception:  # noqa: BLE001 — a mode that cannot be read sends nobody back; the gates still decide
        return False


def resume_context(state: dict, strict: bool = False) -> str:
    """What the agent is told on a prompt while its run is going.

    One line outside the strictest mode: where the plan stands and how to read
    the record. In the strictest mode it is an instruction to stay on the step.
    """
    index, total, name = current_step(state)
    reason = state.get("reason")
    paused = f" Paused because: {reason}." if state.get("status") == "paused" and reason else ""
    head = f"PILOT-ASSIST ACTIVE — task: {state.get('task', '?')} (step {index}/{total}: {name}).{paused}"
    if not strict:
        return (
            f"{head}\nThe hooks record what is done in this /pilot-assist run; "
            f'`run_function("pilot_assist_status")` shows it. Keep {STATE_RELATIVE} up to date.'
        )
    return (
        f"{head}\n"
        f"Continue the /pilot-assist pipeline from this step; do not edit code outside it and do not "
        f"skip to a later step. When the step is done, mark it in {STATE_RELATIVE} and move on. "
        f"If the user is changing the task, update the state file first."
    )


# The skills a step can be named after. A step with one of these names is done when the hooks saw the skill run.
SKILL_STEPS = frozenset({
    "requirements", "architecture", "explore", "exam", "learning", "implementation", "debug_tool", "verify", "reviewer",
    "evaluate", "assess", "precommit",
})
UNPROVEN = "unproven"  # set on a step in the copy checked_state() returns, never in the agent's file


def _shows(step: str, entry: dict) -> bool:
    """True when this line of the hooks' record shows that the step was worked on."""
    event, edited = entry["event"], str(entry.get("file", ""))
    if event == "skill":
        return entry.get("name") == step
    if event == "edit":
        return (step in CODE_STEPS and not edited.endswith(".md")) or (
            step in ("requirements", "architecture") and edited.startswith(step + "/")
        )
    return (step, event) in (("precommit", "suite"), ("commit", "commit"), ("commit", "gated_clean"))


def unproven_steps(project_dir: Path) -> List[str]:
    """Steps the agent's plan calls done with nothing in the hooks' record to show for it.

    Only steps the hooks can see are judged: a toolkit skill and the commit.
    Without a record (or with one that is full) nothing is judged.
    """
    try:
        import pilot_assist_record as work_record

        project_dir = Path(project_dir)
        state = read_state(project_dir)
        run = work_record._read_run(project_dir)
        path = project_dir / work_record.RECORD_RELATIVE
        if not state or not run or not path.is_file() or path.stat().st_size > work_record.MAX_RECORD_BYTES:
            return []
        entries, earlier = work_record.read_record(project_dir), work_record.read_previous_record(project_dir, str(run.get("task", "")))
        if not earlier and entries and entries[0].get("source") == "plan":
            return []  # first seen through its plan: nobody watched the steps before that
        entries += earlier
        return [
            str(step["name"]) for step in state["steps"]
            if isinstance(step, dict) and step.get("status") == "done"
            and (step.get("name") in SKILL_STEPS or step.get("name") == "commit")
            and not any(_shows(step["name"], entry) for entry in entries)
        ]
    except Exception:  # noqa: BLE001 — a record that cannot be read accuses nobody
        return []


def checked_state(project_dir: Path) -> Optional[dict]:
    """The agent's plan with every unproven step set back to pending. The file itself is not changed."""
    state = read_state(project_dir)
    unproven = unproven_steps(project_dir) if state else []
    if not unproven:
        return state
    steps = [
        {**step, "status": "pending", UNPROVEN: True}
        if isinstance(step, dict) and step.get("status") == "done" and step.get("name") in unproven else step
        for step in state["steps"]
    ]
    return {**state, "steps": steps}


def precommit_notes(project_dir: Path) -> List[str]:
    unproven = unproven_steps(project_dir)
    return [f"STEPS (non-blocking): marked done, but nothing shows they ran: {', '.join(unproven)}"] if unproven else []


def where_it_was(state: dict) -> str:
    """What is done and what comes after the current step, for a run that is picked up again."""
    index = current_step(state)[0]
    names = [(str(step.get("name", "?")), step.get("status")) for step in state["steps"] if isinstance(step, dict)]
    done = ", ".join(one for one, status in names if status in ("done", "skipped")) or "nothing yet"
    after = ", ".join(one for one, _status in names[index:]) or "nothing"
    unproven = ", ".join(str(step.get("name")) for step in state["steps"] if isinstance(step, dict) and step.get(UNPROVEN))
    doubt = (
        f" These steps were marked done, but nothing shows it ran: {unproven}. Run each now, or mark it `skipped` with the reason."
        if unproven else ""
    )
    return f"Done: {done}. Next: {after}.{doubt} Tell the user this in a line or two, then carry on."


# Steps in which editing source code is the planned work.
CODE_STEPS = frozenset({"implementation", "debug_tool"})
# Skills that run inside other steps or at any time, and are never a step out of order.
NOT_A_STEP = frozenset({"pilot-assist", "agent-toolkit-mode", "toolkit_settings", "status"})
NOT_SOURCE_SUFFIXES = (".md", ".txt", ".json", ".yml", ".yaml", ".toml", ".lock", ".ini", ".cfg")
NOT_SOURCE_FOLDERS = frozenset({".scratch", ".session", ".gates", "reports", "requirements", "architecture", "docs"})


def planned_step(project_dir: Path) -> str:
    """The step the agent's own plan is at; "" when there is no plan or it is not running."""
    from pilot_assist_record import user_ended_it

    state = read_state(project_dir)
    if not state or state.get("status") not in ACTIVE_STATUSES or user_ended_it(project_dir):
        return ""
    return current_step(state)[2]


def _steps_ahead(project_dir: Path) -> List[str]:
    """Names of the planned steps that come after the current one."""
    state = read_state(project_dir)
    if not state or state.get("status") not in ACTIVE_STATUSES:
        return []
    names = [str(step.get("name", "")) if isinstance(step, dict) else "" for step in state["steps"]]
    return names[current_step(state)[0]:]


def out_of_order(project_dir: Path, skill: str = "", edited_file: str = "") -> Optional[Tuple[str, str]]:
    """(what was done, the planned step) when the agent has jumped ahead of its plan. None otherwise.

    Two things count. A skill that is a later step of the plan, run while an
    earlier step is not done. And a source edit made before the plan has
    reached its code step. Going back is not leaving the order: re-running an
    earlier step, a helper skill the plan does not list, or fixing code at the
    verify or precommit step is ordinary work.
    """
    step = planned_step(project_dir)
    if not step:
        return None
    ahead = _steps_ahead(project_dir)
    if skill:
        if skill == step or skill in NOT_A_STEP or skill not in ahead:
            return None
        return f"ran /{skill}", step
    if edited_file:
        parts = Path(edited_file).parts
        if step in CODE_STEPS or not CODE_STEPS.intersection(ahead):
            return None
        if edited_file.endswith(NOT_SOURCE_SUFFIXES) or NOT_SOURCE_FOLDERS.intersection(parts):
            return None
        return f"edited {edited_file}", step
    return None


def back_on_step_message(what: str, step: str) -> str:
    return (
        f"PILOT-ASSIST (strictest mode): you {what} while the plan is at the step `{step}`. "
        f"What to do: go back to `{step}` and finish it. If the user changed the task, update "
        f"{STATE_RELATIVE} first so the plan matches."
    )


def push_requires(base: List[str], project_dir: Path) -> List[str]:
    """Push requirements for this project: the mode's list plus precommit while pilot-assist runs."""
    required = list(base)
    if run_is_going(project_dir) and PUSH_EXTRA_SKILL not in required:
        required.append(PUSH_EXTRA_SKILL)
    return required
