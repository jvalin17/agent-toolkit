"""What the hooks saw during a pilot-assist run, written to its record. Reached through pilot_door.py."""

from __future__ import annotations

import os
from pathlib import Path

EDIT_TOOLS = ("Edit", "Write")


def skill_ran(project_dir: Path, skill: str, tool_input: object) -> str:
    """Open the work record when /pilot-assist is invoked, and note every skill run during a run."""
    import pilot_assist_record as work_record

    if skill == "pilot-assist":
        task = tool_input.get("args", "") if isinstance(tool_input, dict) else ""
        work_record.start_run(project_dir, str(task or ""), source="skill")
    work_record.record_skill(project_dir, skill)
    return _left_planned_order(project_dir, skill=skill)


def _left_planned_order(project_dir: Path, skill: str) -> str:
    """Record a skill run that is not the planned step. Returns the send-back text in the strictest mode."""
    import pilot_assist_record as work_record
    from pilot_assist_state import back_on_step_message, out_of_order, sends_agent_back

    found = out_of_order(project_dir, skill=skill)
    if not found or not work_record.run_is_open(project_dir):
        return ""
    newly = work_record.record_out_of_order(project_dir, *found)
    return back_on_step_message(*found) if newly and sends_agent_back(project_dir) else ""


def skill_stamped(project_dir: Path, skill: str) -> None:
    """On a tool with no Skill hook, the stamp call is where a skill run is seen."""
    import pilot_assist_record as work_record

    if skill == "pilot-assist":
        work_record.start_run(project_dir, "", source="stamp")
    work_record.record_skill(project_dir, skill, source="cli")


def work_done(project_dir: Path, tool_name: str, file_path: str, command: str) -> str:
    """Add the edit or the test command to the work record.

    A source edit made while the plan is at another step is recorded as leaving
    the planned order; in the strictest mode the text that sends the agent back
    is returned.
    """
    import pilot_assist_record as work_record
    from pilot_assist_state import back_on_step_message, out_of_order, sends_agent_back

    if tool_name in EDIT_TOOLS and file_path:
        if not work_record.record_edit(project_dir, file_path):
            return ""
        found = out_of_order(project_dir, edited_file=work_record.relative_path(project_dir, file_path))
        # Told once: the same thing done again right after is neither recorded nor repeated.
        if found and work_record.record_out_of_order(project_dir, *found) and sends_agent_back(project_dir):
            return back_on_step_message(*found)
    elif tool_name == "Bash" and command:
        work_record.record_command(project_dir, command)
    return ""


def skills_of_the_run(project_dir: Path) -> list:
    import pilot_assist_record as work_record
    from pilot_assist_state import run_is_going

    return list(work_record.summary(project_dir).get("skills_run", [])) if run_is_going(project_dir) else []


def session_handoff(project_dir: Path, stop_reason: str) -> bool:
    import pilot_assist_handoff
    from pilot_assist_state import run_is_going

    return run_is_going(project_dir) and pilot_assist_handoff.update(
        project_dir, stop_reason, new_session=not stop_reason.startswith("[BREADCRUMB]"),
    ) == Path(pilot_assist_handoff.NAME)


def handoff_message(project_dir: Path, goal: str) -> str:
    from pilot_assist_handoff import MARKER

    try:
        of_a_run = MARKER in (project_dir / "HANDOFF.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if not of_a_run or os.environ.get("AGENT_TOOLKIT_CONTINUE") == "true":
        return ""
    return (
        f"There is an unfinished /pilot-assist run in this project: {goal}. HANDOFF.md says where it stands. "
        "Do not carry on with it by yourself: tell the user in one line that it is there and that typing "
        "`/pilot-assist` continues it, then do what they ask."
    )


def commit_made(project_dir: Path) -> None:
    """Add the commit just made to the pilot-assist work record."""
    import subprocess

    import pilot_assist_record as work_record

    try:
        done = subprocess.run(
            ["git", "log", "-1", "--format=%H%x09%s"], cwd=project_dir,
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    commit, _tab, subject = done.stdout.strip().partition("\t")
    if done.returncode == 0 and commit:
        work_record.record_commit(project_dir, commit, subject)


def commit_was_clean(project_dir: Path) -> None:
    """The commit came through the gate and nothing stands against it."""
    import pilot_assist_record as work_record
    from pilot_assist_state import is_active

    # While the agent's plan still has steps to do, the same run carries on after the commit. It ends when the
    # plan is marked complete with nothing edited since (pilot_assist_record._is_finished).
    if is_active(project_dir):
        work_record.record(project_dir, "gated_clean")
    else:
        work_record.close_run(project_dir, "a commit went through the gate with nothing found")
