"""HANDOFF.md of a /pilot-assist run: where it stands, for whoever comes back to it.

The hooks write it after every tool call that changed something it says, so it
is there however the session ended: a closed window, a full context, a crash.
It is built from the agent's plan and the hooks' own record; nobody has to
remember to write it.

It is never part of a commit (``.git/info/exclude``, which changes no file of
the project). A HANDOFF.md the toolkit did not write is left alone: the
handoff then goes to ``pilot-assist-logs/HANDOFF.md``, and when that one is
not the toolkit's either, to ``pilot-assist-logs/HANDOFF.pilot-assist.md``.

Bookkeeping: nothing here raises into a hook.

Standard library only.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional

import pilot_assist_record as work_record

NAME = "HANDOFF.md"
ELSEWHERE = Path("pilot-assist-logs") / NAME
THIRD_CHOICE = Path("pilot-assist-logs") / "HANDOFF.pilot-assist.md"  # when both of the others are the user's own
MARKER = "<!-- Written by the toolkit after every step of a /pilot-assist run. Do not edit: it is written again. -->"
# What the toolkit writes into HANDOFF.md at other times: the session limit, and agent-toolkit-continue when it starts.
OURS = (MARKER, "This handoff was written automatically by the session_monitor hook.", "Session 1 — starting.")
MAX_LISTED = 10


def _is_ours(path: Path) -> bool:
    if path.is_symlink():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return any(mark in text for mark in OURS)


def where(project_dir: Path) -> Path:
    """The handoff's place, from the project folder."""
    return next((one for one in (Path(NAME), ELSEWHERE) if _is_ours(Path(project_dir) / one)), THIRD_CHOICE)


def _keep_out_of_git(project_dir: Path) -> None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--git-path", "info/exclude"], cwd=str(project_dir), capture_output=True, text=True, timeout=5, check=False,
        )
        if done.returncode != 0:
            return
        path = Path(project_dir) / done.stdout.strip()
        have = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if NAME not in have.splitlines():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(("" if not have or have.endswith("\n") else "\n") + NAME + "\n")
    except (OSError, subprocess.SubprocessError):
        pass


def _bullets(rows: List[str]) -> List[str]:
    if len(rows) > MAX_LISTED:
        rows = [f"({len(rows) - MAX_LISTED} earlier ones left out)"] + rows[-MAX_LISTED:]
    return [f"- {row}" for row in rows] or ["- nothing yet"]


def compose(project_dir: Path, session: int = 1, stop_reason: str = "") -> str:
    import pilot_assist_slabs as slabs
    from pilot_assist_state import UNPROVEN, checked_state, current_step

    state = checked_state(project_dir) or {}
    run = work_record._read_run(project_dir) or {}
    events = work_record.read_record(project_dir)
    clip = work_record._clip
    steps = [step for step in state.get("steps", []) if isinstance(step, dict)]
    task = clip(state.get("task") or run.get("task") or "(not named yet)")
    is_complete = finished(project_dir)

    if is_complete:
        stands = "The run is finished."
    elif steps:
        index, total, name = current_step(state)
        stands = f"Step {index} of {total}: {clip(name)}."
    else:
        stands = "The plan is not written yet."
    lines = [MARKER, "# HANDOFF", "", "## Goal", "", task, "", "## Where it stands", "", stands]
    if not is_complete and state.get("status") == "paused":
        lines += ["", f"Waiting for you: {clip(state.get('reason') or 'no reason was written down')}"]
    if not is_complete and run.get("status") == work_record.STATUS_CLOSED:
        ended = [str(entry.get("reason", "")) for entry in events if entry["event"] == "run_closed"]
        lines += ["", "You ended this run." if ended and ended[-1] == work_record.ENDED_BY_USER else "No session is working on this run."]
    if stop_reason:
        lines += ["", f"The last session stopped: {clip(stop_reason)}"]

    done, left, doubtful = [], [], []
    for step in steps:
        name, status = clip(step.get("name", "?")), step.get("status")
        if status == "done":
            done.append(name)
        elif status == "skipped":
            done.append(f"{name} (skipped: {clip(step.get('reason') or 'no reason given')})")
        elif step.get(UNPROVEN) and is_complete:
            doubtful.append(name)
        else:
            left.append(f"{name} (was marked done, but nothing shows it ran)" if step.get(UNPROVEN) else name)
    lines += ["", "## Done", "", *_bullets(done)]
    if doubtful:
        lines += ["", f"Marked done, but nothing shows they ran: {', '.join(doubtful)}"]
    lines += ["", "## Next", "", *([f"- {name}" for name in left] or ["- nothing" if steps else "- write the plan"])]

    commits = [f"{str(entry.get('commit', ''))[:7]} {clip(entry.get('subject', ''))}".strip() for entry in events if entry["event"] == "commit"]
    lines += ["", "## Work", "", "Commits: " + ("; ".join(commits[-MAX_LISTED:]) if commits else "none yet")]
    last_commit = max((at for at, entry in enumerate(events) if entry["event"] == "commit"), default=-1)
    edited = work_record._unique([str(entry.get("file", "")) for entry in events[last_commit + 1:] if entry["event"] == "edit"])
    if edited:
        more = f" and {len(edited) - MAX_LISTED} more" if len(edited) > MAX_LISTED else ""
        lines.append(f"Not committed yet: {', '.join(edited[:MAX_LISTED])}{more}")
    if (Path(project_dir) / slabs.WORKTREES_RELATIVE).is_dir() and run.get("status") == work_record.STATUS_CLOSED:
        never = slabs.never_brought_in(Path(project_dir))
        if never:
            lines.append(
                f"Never brought in: {', '.join(never)}. The work is still in {slabs.WORKTREES_RELATIVE.as_posix()}/ on the branches "
                f"{slabs.BRANCH_PREFIX}<name>; bring it in or delete it yourself."
            )
    suites = [entry for entry in events if entry["event"] == "suite"]
    if suites:
        lines.append(f"Tests at the last precommit: {'passed' if suites[-1].get('passed') else 'failed'}")
    if (Path(project_dir) / "pilot-assist-logs" / "decisions.md").is_file():
        lines.append("Decisions taken without asking you: pilot-assist-logs/decisions.md")

    lines += ["", "## Session", "", f"Number: {session}"]
    if is_complete:
        lines += ["", "## COMPLETE", "", "Nothing is left to continue."]
    else:
        lines += ["", "## To continue", "", "Open Claude Code in this folder and type `/pilot-assist`. It carries on from the step above."]
    return "\n".join(lines) + "\n"


def finished(project_dir: Path) -> bool:
    from pilot_assist_state import is_active, read_state, run_is_going

    if (read_state(project_dir) or {}).get("status") == "complete":
        return True
    return not run_is_going(project_dir) and not is_active(project_dir)


def update(project_dir: Path, stop_reason: str = "", new_session: bool = False) -> Optional[Path]:
    """Write the handoff when what it says has changed. Returns its path from the project folder, or None."""
    from auto_handoff import parse_handoff_header
    from pilot_assist_state import read_state

    try:
        project_dir = Path(project_dir)
        if work_record._read_run(project_dir) is None:
            return None
        relative = where(project_dir)
        path = project_dir / relative
        if not _is_ours(path):
            return None  # every place is taken by a file of the user's
        is_new = not path.is_file()
        if is_new and finished(project_dir):
            return None  # the user deleted it when the work was done
        before = "" if is_new else path.read_text(encoding="utf-8", errors="replace")
        state, run = read_state(project_dir) or {}, work_record._read_run(project_dir) or {}
        if not state.get("steps") and not run.get("task"):
            return None  # nothing to say yet
        goal, number = parse_handoff_header(before)
        if "\n## COMPLETE\n" in before or goal != work_record._clip(state.get("task") or run.get("task") or ""):
            before_this_run, number = True, 1
        else:
            before_this_run = False
        if finished(project_dir) and not before_this_run:
            before_this_run = True  # a finished run has no last stop to explain
        session = number + (1 if new_session else 0)
        if not stop_reason and not before_this_run:
            kept = [line for line in before.splitlines() if line.startswith("The last session stopped: ")]
            stop_reason = kept[0].split(": ", 1)[1] if kept else ""
        text = compose(project_dir, session, stop_reason)
        if text != before:
            if is_new or MARKER not in before:
                path.parent.mkdir(parents=True, exist_ok=True)
                if relative != Path(NAME):
                    work_record.keep_out_of_git(path.parent, ("*",) if relative == ELSEWHERE else (path.name,))
                else:
                    _keep_out_of_git(project_dir)
            path.write_text(text, encoding="utf-8")
        return relative
    except Exception:  # noqa: BLE001 — the handoff must never break the hook that writes it
        return None
