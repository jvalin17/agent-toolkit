"""The one way from the toolkit into pilot-assist.

Pilot-assist uses the toolkit's skills and gates; the toolkit must not need
pilot-assist. So shared code imports only this file. Each function answers
"nothing to do" when pilot-assist is not installed, and otherwise hands the
question to pilot-assist's own files (hooks/pilot_assist_*.py). When no run is
going those answer "nothing to do" themselves.

An installed file that fails is not swallowed here: a gate that asks must not
take a crash for a pass. Hooks that only keep records catch it themselves.

Standard library only.
"""

from __future__ import annotations

import sys
from importlib import import_module
from pathlib import Path
from typing import Any, List, Optional

HOOKS = Path(__file__).resolve().parent
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))


def installed() -> bool:
    return (HOOKS / "pilot_assist_state.py").is_file()


def _ask(module: str, function: str, nothing: Any, *args: Any, **named: Any) -> Any:
    if not installed():
        return nothing
    return getattr(import_module(f"pilot_assist_{module}"), function)(*args, **named)


# --- Gates ---


def run_is_going(project_dir: Path) -> bool:
    return bool(_ask("state", "run_is_going", False, project_dir))


def push_requires(required: List[str], project_dir: Path) -> List[str]:
    """The skills a push needs: during a run a fresh precommit is added, nothing is ever taken away."""
    return _ask("state", "push_requires", list(required), required, project_dir)


def precommit_reasons(project_dir: Path, tests_passed: bool, ready_so_far: bool) -> tuple:
    """(what blocks precommit, notes) from the checks of a run."""
    return _ask("precommit", "reasons", ([], []), project_dir, tests_passed, ready_so_far)


def reviewer_reasons(project_dir: Path) -> List[str]:
    return _ask("precommit", "reviewer_reasons", [], project_dir)


def skills_of_the_run(project_dir: Path) -> List[str]:
    """The skills the hooks saw in the run that is going, in all its sessions."""
    return _ask("seen", "skills_of_the_run", [], project_dir)


def put_back_leftovers(project_dir: Path) -> List[str]:
    """A file that a killed check left broken is put back. Returns what to say about it."""
    return _ask("precommit", "put_back_leftovers", [], project_dir)


def decision_log(project_dir: Path) -> Optional[Path]:
    """The log the agent may not edit; None when there is none."""
    return _ask("decisions", "log_path", (None,), project_dir)[0]


# --- What the hooks saw ---


def on_prompt(prompt: str, project_dir: Path) -> str:
    """The user typed something. Returns what the agent is told when it was about a run."""
    return _ask("prompt", "on_prompt", "", prompt, project_dir)


def resume(project_dir: Path) -> str:
    """During a run: the step the agent goes back to."""
    return _ask("prompt", "resume", "", project_dir)


def hint(intent: str, config: dict) -> str:
    """For a task pilot-assist could take: that it is there. "" when the user switched it off."""
    return _ask("prompt", "hint", "", intent, config)


def skill_ran(project_dir: Path, skill: str, tool_input: object) -> str:
    return _ask("seen", "skill_ran", "", project_dir, skill, tool_input)


def skill_stamped(project_dir: Path, skill: str) -> None:
    _ask("seen", "skill_stamped", None, project_dir, skill)


def work_done(project_dir: Path, tool_name: str, file_path: str, command: str) -> str:
    """After a tool call. Returns the text that sends the agent back to its step, or ""."""
    return _ask("seen", "work_done", "", project_dir, tool_name, file_path, command)


def write_handoff(project_dir: Path) -> None:
    _ask("handoff", "update", None, project_dir)


def session_handoff(project_dir: Path, stop_reason: str) -> bool:
    """The session ends. True when a run is going and its own HANDOFF.md was written."""
    return _ask("seen", "session_handoff", False, project_dir, stop_reason)


def handoff_message(project_dir: Path, goal: str) -> str:
    """What a new session is told when the HANDOFF.md it finds is a run's; "" when it is not."""
    return _ask("seen", "handoff_message", "", project_dir, goal)


def commit_made(project_dir: Path) -> None:
    _ask("seen", "commit_made", None, project_dir)


def commit_was_clean(project_dir: Path) -> None:
    _ask("seen", "commit_was_clean", None, project_dir)


# --- Commands and settings ---


def add_command(subparsers: Any) -> None:
    """`atk.py pilot-assist …`"""
    _ask("cli", "add_command", None, subparsers)


def run_command(project_dir: Path, args: Any) -> int:
    return _ask("cli", "run_command", 1, project_dir, args)


def start_questions() -> tuple:
    return _ask("settings", "start_questions", ())


def expectations(config: dict) -> List[str]:
    return _ask("settings", "expectations", [], config)
