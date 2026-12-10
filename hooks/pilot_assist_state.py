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

STATE_RELATIVE = Path(".scratch") / "pilot-assist" / "state.json"
LEGACY_STATE_RELATIVE = Path(".scratch") / "autopilot" / "state.json"
ACTIVE_STATUSES = frozenset({"running", "paused"})
PUSH_EXTRA_SKILL = "precommit"


def state_path(project_dir: Path) -> Path:
    return Path(project_dir) / STATE_RELATIVE


def _parse(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        return None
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
    agent that never writes its plan file is still checked.
    """
    try:
        from pilot_assist_record import run_is_open

        if run_is_open(project_dir):
            return True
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


def resume_context(state: dict) -> str:
    index, total, name = current_step(state)
    reason = state.get("reason")
    paused = f" Paused because: {reason}." if state.get("status") == "paused" and reason else ""
    return (
        f"PILOT-ASSIST ACTIVE — task: {state.get('task', '?')} (step {index}/{total}: {name}).{paused}\n"
        f"Continue the /pilot-assist pipeline from this step; do not edit code outside it and do not "
        f"skip to a later step. When the step is done, mark it in {STATE_RELATIVE} and move on. "
        f"If the user is changing the task, update the state file first."
    )


def push_requires(base: List[str], project_dir: Path) -> List[str]:
    """Push requirements for this project: the mode's list plus precommit while pilot-assist runs."""
    required = list(base)
    if run_is_going(project_dir) and PUSH_EXTRA_SKILL not in required:
        required.append(PUSH_EXTRA_SKILL)
    return required
