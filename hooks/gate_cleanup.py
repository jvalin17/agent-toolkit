#!/usr/bin/env python3
"""gate_cleanup.py — Selective gate flag cleanup after git commit/push.

Commit consumes commit-scoped gates (precommit). Push-scoped gates
(evaluate, reviewer, assess) survive commit so you can finalize once
then commit → push without re-running every skill.

Runs as PostToolUse hook on Bash tool.

Replaces gate-cleanup.sh.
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

import re
import sys
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

COMMIT_GATE_FLAGS = frozenset({"precommit-passed"})
PUSH_GATE_FLAGS = frozenset(
    {"evaluate-passed", "reviewer-passed", "assess-passed"}
)


def _strip_quoted(command: str) -> str:
    stripped = re.sub(r"'[^']*'", "", command)
    return re.sub(r'"[^"]*"', "", stripped)


def _command_segments(command: str) -> list[str]:
    return [
        seg.strip()
        for seg in re.split(r"&&|;|\|", _strip_quoted(command))
        if seg.strip()
    ]


def is_git_commit(command: str) -> bool:
    """Check if a command contains git commit (not inside quotes)."""
    for segment in _command_segments(command):
        if re.search(r"^git\s+commit", segment):
            return True
    return False


def is_git_push(command: str) -> bool:
    """Check if a command contains git push (not inside quotes)."""
    for segment in _command_segments(command):
        if re.search(r"^git\s+.*\s+push|^git\s+push", segment):
            return True
    return False


def _remove_gate_flags(gates_dir: Path, flag_names: frozenset[str]) -> None:
    if not gates_dir.is_dir():
        return
    for name in flag_names:
        flag = gates_dir / name
        if flag.is_file():
            flag.unlink()


def _clear_stamps(gates_dir: Path) -> None:
    """Remove all skill stamps from .gates/stamps/ on commit."""
    stamps_dir = gates_dir / "stamps"
    if not stamps_dir.is_dir():
        return
    for stamp in stamps_dir.iterdir():
        if stamp.is_file():
            stamp.unlink()


def _clear_signed_gate_files(project_dir: Path) -> None:
    gate_dir = project_dir / ".gate"
    for filename in ("gate-token.jwt", "attestation.json"):
        token_file = gate_dir / filename
        if token_file.is_file():
            token_file.unlink()


def _record_commit(project_dir: Path) -> None:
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


def _close_work_record(project_dir: Path) -> None:
    import pilot_assist_record as work_record
    from pilot_assist_state import is_active

    # While the agent's plan still has steps to do, the same run carries on after the commit. It ends when the
    # plan is marked complete with nothing edited since (pilot_assist_record._is_finished).
    if is_active(project_dir):
        work_record.record(project_dir, "gated_clean")
    else:
        work_record.close_run(project_dir, "a commit went through the gate with nothing found")


def _note_gated_commit(project_dir: Path) -> None:
    """During a pilot-assist run: record that this commit came through the gate.

    The commit gate notes where HEAD was when it let the command through; the
    commits made since then are the gated ones. A command that made no commit
    passes nothing and ends nothing. The
    run ends here when the gate integrity check finds nothing (decided by the
    user 2026-12-07); while a finding stands it stays open. The agent's own run
    state is not read: it could be edited to end the checking. If the agent is
    still working, the next tool call starts a new record from this commit.
    Bookkeeping only: a failure is written to stderr and blocks nothing.
    """
    try:
        import gate_integrity
        from gate_integrity_checks import detect

        made_commits = gate_integrity.record_gate_pass(project_dir)
        if made_commits:
            _record_commit(project_dir)
        clean = True
        if gate_integrity.run_is_active(project_dir):
            clean = not detect(project_dir)
            if made_commits and clean:
                gate_integrity.close_baseline(project_dir)
        if made_commits and clean:
            _close_work_record(project_dir)
    except Exception as exc:  # noqa: BLE001 — bookkeeping must not break the cleanup hook
        sys.stderr.write(f"gate_cleanup: could not record the gated commit: {exc}\n")


def run_gate_cleanup(
    stdin_input: str,
    project_dir: Path,
) -> Tuple[int, str]:
    """Main cleanup logic. Returns (exit_code, output)."""
    from hook_io import parse_hook_stdin

    _agent, canonical = parse_hook_stdin(stdin_input)
    command = canonical.get("command") or ""

    if not command:
        return 0, ""

    has_commit = is_git_commit(command)
    has_push = is_git_push(command)
    if not has_commit and not has_push:
        return 0, ""

    gates_dir = project_dir / ".gates"

    if has_commit:
        _remove_gate_flags(gates_dir, COMMIT_GATE_FLAGS)
        _clear_stamps(gates_dir)
        _clear_signed_gate_files(project_dir)
        _note_gated_commit(project_dir)

    if has_push:
        _remove_gate_flags(gates_dir, PUSH_GATE_FLAGS)
        _remove_gate_flags(gates_dir, COMMIT_GATE_FLAGS)  # Full cleanup post-push
        _clear_stamps(gates_dir)
        _clear_signed_gate_files(project_dir)

    return 0, ""


def main() -> int:
    """Entry point — reads hook input from stdin."""
    stdin_input = sys.stdin.read()
    project_dir = Path.cwd()
    exit_code, output = run_gate_cleanup(stdin_input, project_dir)
    if output:
        print(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
