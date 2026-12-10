#!/usr/bin/env python3
"""skill_passed.py — Informs Claude about gate status after a gated skill runs.

This hook does NOT set gate flags. Only `hooks/finalize_report.py` writes
`.gates/*-passed` when `gate_protect` is on (precommit, evaluate, reviewer,
assess). This hook only tells Claude what gates are still needed.

Runs as PostToolUse hook on Skill tool.
Replaces skill-passed.sh.
"""

if __name__ == "__main__":  # developer mode: first, before any other import (dev_mode.py)
    import os

    if os.environ.get("AGENT_TOOLKIT_DEV") == "1":
        try:
            from dev_mode import exit_if_on

            exit_if_on(__file__)
        except Exception as exc:  # noqa: BLE001 — a fault in the check means "not on": enforce as normal
            import sys

            sys.stderr.write(f"developer mode check failed, so hooks stay on: {exc!r}\n")

import json
import sys
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

TOOLKIT_ROOT = Path(__file__).resolve().parent.parent

from toolkit_names import CODE_CHANGE_SKILLS, GATED_SKILLS, bare_skill_name  # noqa: E402


def make_hook_response(message: str, agent: str = "claude-code") -> str:
    """Build a host-aware PostToolUse hook JSON response."""
    from hook_io import make_context_json

    return make_context_json(message, agent=agent, event="PostToolUse")


def _write_stamp(project_dir: Path, skill: str) -> None:
    """Write a tamper-proof stamp to .gates/stamps/<skill>.

    .gates/ is protected by path_protection.py (G-GATE-1) — the agent
    cannot write, edit, or delete files there. Only hooks can.
    """
    try:
        from datetime import datetime, timezone

        stamps_dir = project_dir / ".gates" / "stamps"
        stamps_dir.mkdir(parents=True, exist_ok=True)
        stamp_data = json.dumps({
            "skill": skill,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        (stamps_dir / skill).write_text(stamp_data)
    except OSError:
        pass


def _invalidate_precommit(project_dir: Path) -> None:
    """Clear precommit-passed flag when a code-change skill starts.

    A prior precommit pass is stale once new work begins. The agent
    must re-run /precommit before the next commit.
    """
    try:
        flag = project_dir / ".gates" / "precommit-passed"
        if flag.is_file():
            flag.unlink()
    except OSError:
        pass


def _track_skill_state(project_dir: Path, skill: str) -> None:
    """Write skill_state.json so skill_enforce.py can authorize edits.

    Called for code-change skills invoked via slash commands.
    Gated skills (precommit, evaluate, etc.) do NOT overwrite — they
    don't authorize code edits.
    """
    try:
        scratch_dir = project_dir / ".scratch"
        scratch_dir.mkdir(exist_ok=True)
        state_file = scratch_dir / "skill_state.json"
        state_file.write_text(json.dumps({"last_skill_routed": skill}))
    except OSError:
        pass


def _record_for_pilot_assist(project_dir: Path, skill: str, tool_input: object) -> str:
    """Open the work record when /pilot-assist is invoked, and note every skill run during a run."""
    try:
        import pilot_assist_record as work_record

        if skill == "pilot-assist":
            task = tool_input.get("args", "") if isinstance(tool_input, dict) else ""
            work_record.start_run(project_dir, str(task or ""), source="skill")
        work_record.record_skill(project_dir, skill)
        return _left_planned_order(project_dir, skill=skill)
    except Exception as exc:  # noqa: BLE001 — bookkeeping must not break the hook
        sys.stderr.write(f"skill_passed: could not write the pilot-assist record: {exc}\n")
        return ""


def _left_planned_order(project_dir: Path, skill: str) -> str:
    """Record a skill run that is not the planned step. Returns the send-back text in the strictest mode."""
    import pilot_assist_record as work_record
    from pilot_assist_state import back_on_step_message, out_of_order, sends_agent_back

    found = out_of_order(project_dir, skill=skill)
    if not found or not work_record.run_is_open(project_dir):
        return ""
    newly = work_record.record_out_of_order(project_dir, *found)
    return back_on_step_message(*found) if newly and sends_agent_back(project_dir) else ""


def run_skill_passed(
    stdin_input: str,
    project_dir: Path,
) -> Tuple[int, str]:
    """Check gate status after a skill runs. Returns (exit_code, output)."""
    from hook_io import parse_hook_stdin

    agent, canonical = parse_hook_stdin(stdin_input)
    tool_input = (canonical.get("raw") or {}).get("tool_input") or {}
    skill = tool_input.get("skill", "") if isinstance(tool_input, dict) else ""
    # Installed as a plugin the skill arrives as "agent-toolkit:reviewer"; gates
    # and stamps are keyed by the bare name. The name becomes a file name under
    # .gates/stamps/: anything that is not a plain lowercase skill name (a path,
    # "..", a NUL, a case variant that would land on another skill's stamp) is
    # ignored, never written.
    skill = bare_skill_name(skill)
    if not skill:
        return 0, ""

    # Write tamper-proof stamp for every skill invocation
    _write_stamp(project_dir, skill)
    send_back = _record_for_pilot_assist(project_dir, skill, tool_input)
    code, output = _after_skill(project_dir, skill, agent)
    if not send_back:
        return code, output
    said = ""
    if output:
        try:
            said = json.loads(output).get("hookSpecificOutput", {}).get("additionalContext", "") or ""
        except (ValueError, AttributeError):
            said = ""
    return code, make_hook_response((said + "\n\n" if said else "") + send_back, agent=agent)


def _after_skill(project_dir: Path, skill: str, agent: str) -> Tuple[int, str]:
    """What the hook does for every skill run: stale precommit cleared, gate status reported."""

    # Code-change skills invalidate prior precommit — changes are coming,
    # so any previous precommit pass is stale.
    if skill in CODE_CHANGE_SKILLS:
        _track_skill_state(project_dir, skill)
        _invalidate_precommit(project_dir)

    # F3.2: After /implementation, inject demo prompt (new features only)
    if skill == "implementation":
        message = (
            "If this was a new feature (not a fix or refactor): "
            "DEMO with real data before committing. "
            "Ask the user for sample data if you don't have any. "
            "Skip this for bug fixes and refactors."
        )
        return 0, make_hook_response(message, agent=agent)

    if skill not in GATED_SKILLS:
        return 0, ""

    gates_dir = project_dir / ".gates"
    flag_file = gates_dir / f"{skill}-passed"

    if flag_file.is_file():
        # Skill set its own flag — it passed. Report remaining gates.
        missing = [
            f"/{gated}"
            for gated in GATED_SKILLS
            if not (gates_dir / f"{gated}-passed").is_file()
        ]

        if missing:
            message = f"/{skill} PASSED — gate unlocked. Still needed: {' '.join(missing)}"
        else:
            message = f"/{skill} PASSED — all gates unlocked. git commit/push is allowed."
    else:
        # No flag yet. This hook runs when the skill is launched, before it can
        # have a result, so "no flag" means "not finished", not "failed".
        message = (
            f"/{skill} was started. Its pass flag is not there yet, so the gate stays locked. "
            "What to do: finish the skill's steps, ending with its finalize_report.py step; the gate "
            "unlocks when that ends with a pass. If it ends BLOCKED, fix the reasons it lists and "
            f"run /{skill} again. <toolkit> in the skill's instructions is {TOOLKIT_ROOT}, so the last step is: "
            f"python3 {TOOLKIT_ROOT}/hooks/finalize_report.py {skill} .scratch/{skill}_<slug>/findings.json"
        )

    return 0, make_hook_response(message, agent=agent)


def main() -> int:
    """Entry point — reads hook input from stdin."""
    stdin_input = sys.stdin.read()
    project_dir = Path.cwd()
    exit_code, output = run_skill_passed(stdin_input, project_dir)
    if output:
        print(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
