"""What the user types, seen by pilot-assist. Reached through pilot_door.py."""

from __future__ import annotations

import sys
from pathlib import Path

PILOT_ASSIST_INTENTS = frozenset({"build", "debug_tool", "quick_fix", "refactor"})
PILOT_ASSIST_HINT = (
    "PILOT-ASSIST: `/pilot-assist <task>` runs the whole toolkit pipeline for this "
    "(plan → TDD → verify → precommit → commit, push behind a fresh precommit) "
    "and keeps you in it. Prefer it over driving the skills by hand."
)

PILOT_ASSIST_OFF = (
    "PILOT-ASSIST IS OFF: it is switched off for this project, by the user (`\"pilot_assist\": false` in gates.json), so no run "
    "was started. Do not follow the pilot-assist skill. What to do: say so in one line, offer to do the task step by step "
    "with the other skills, and say that `agent-toolkit-setup` switches it on again."
)


def _start_pilot_assist_run(prompt: str, project_dir: Path) -> str:
    """Open the work record when the user's prompt invokes /pilot-assist. Returns what the agent is told about it, if anything."""
    try:
        from pilot_assist_cleanup import note_answer
        from pilot_assist_record import handle_prompt, invoked_task

        yes = note_answer(project_dir, prompt)
        told = handle_prompt(project_dir, prompt)
        if told or invoked_task(prompt) is not None:
            import pilot_assist_handoff

            pilot_assist_handoff.update(project_dir)
        return told or yes
    except Exception as exc:  # noqa: BLE001 — a recording failure must not stop the prompt
        sys.stderr.write(f"route_to_skill: could not start the pilot-assist record: {exc}\n")
        return ""


def _about_the_run(prompt: str, project_dir: Path) -> str:
    """For `/pilot-assist`: where the run stands when the command came alone, and that nobody is there when so."""
    try:
        from pilot_assist_record import STOP_WORDS, invoked_task, is_switched_off, run_is_open
        from pilot_assist_state import (
            ACTIVE_STATUSES, NOBODY_THERE, checked_state, nobody_is_there, resume_context, sends_agent_back, where_it_was,
        )

        task = invoked_task(prompt)
        if task is None:
            return ""
        if is_switched_off(project_dir) and not run_is_open(project_dir):
            return "" if task.lower() in STOP_WORDS else PILOT_ASSIST_OFF
        told = [NOBODY_THERE] if nobody_is_there() else []
        state = checked_state(project_dir) if not task else None
        if state and state.get("status") in ACTIVE_STATUSES:
            told.insert(0, resume_context(state, strict=sends_agent_back(project_dir)) + "\n" + where_it_was(state))
        return "\n\n".join(told)
    except Exception as exc:  # noqa: BLE001 — a hint must not stop the prompt
        sys.stderr.write(f"route_to_skill: could not read the pilot-assist plan: {exc}\n")
        return ""


def on_prompt(prompt: str, project_dir: Path) -> str:
    told = _start_pilot_assist_run(prompt, project_dir)
    return "\n\n".join(one for one in (told, _about_the_run(prompt, project_dir)) if one)


def resume(project_dir: Path) -> str:
    from pilot_assist_record import user_ended_it
    from pilot_assist_state import ACTIVE_STATUSES, checked_state, resume_context, sends_agent_back

    if user_ended_it(project_dir):
        return ""
    state = checked_state(project_dir)
    if not state or state.get("status") not in ACTIVE_STATUSES:
        return ""
    return resume_context(state, strict=sends_agent_back(project_dir))


def hint(intent: str, config: dict) -> str:
    return PILOT_ASSIST_HINT if intent in PILOT_ASSIST_INTENTS and config.get("pilot_assist") is not False else ""
