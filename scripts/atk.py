#!/usr/bin/env python3
"""atk — foolproof CLI gates for hosts without structural hooks (Phase C).

Usage:
  python3 scripts/atk.py doctor [--project DIR]   # what is installed, what is enforced here, what to fix
  python3 scripts/atk.py status [--project DIR]
  python3 scripts/atk.py commit -m "msg" [--project DIR]
  python3 scripts/atk.py push [--project DIR] [--] [git push args...]
  python3 scripts/atk.py git [--project DIR] -- <git args...>

`commit` / `push` refuse unless required .gates/*-passed flags contain READY.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLKIT_ROOT / "hooks"))

from pilot_assist_state import push_requires  # noqa: E402
from gate_hook import check_gate_flags, load_gate_config  # noqa: E402
from mode_resolver import resolve_mode_from_config  # noqa: E402


def _required_for(project_dir: Path, action: str) -> list:
    config = load_gate_config(project_dir)
    mode = resolve_mode_from_config(config)
    if action == "commit":
        return list(mode.commit_requires)
    return push_requires(mode.push_requires, project_dir)


def gate_ready(project_dir: Path, action: str) -> tuple:
    config = load_gate_config(project_dir)
    if config.get("_no_config"):
        return False, ["no gates.json — not a toolkit project"]
    if config.get("_config_error"):
        return False, [f"gates.json unreadable — {config['_config_error']} (gates fail closed)"]
    required = _required_for(project_dir, action)
    if not required:
        return True, []
    threshold = config.get("eval_threshold", 95)
    missing = check_gate_flags(required, project_dir, threshold)
    return (len(missing) == 0), missing


def cmd_status(project_dir: Path) -> int:
    for action in ("commit", "push"):
        ok, missing = gate_ready(project_dir, action)
        print(f"{action}: {'READY' if ok else 'BLOCKED'}")
        if missing:
            print(f"  missing: {', '.join(missing)}")
    return 0


def cmd_doctor(project_dir: Path) -> int:
    """Print the one status report. Exit 1 when it holds a problem."""
    sys.path.insert(0, str(TOOLKIT_ROOT / "scripts"))
    import doctor

    sections = doctor.run(project_dir, gate_ready)
    print(doctor.render(sections))
    return doctor.exit_code(sections)


def cmd_commit(project_dir: Path, message: str, extra: list) -> int:
    ok, missing = gate_ready(project_dir, "commit")
    if not ok:
        print(
            f"atk: commit blocked — run missing skills first: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 1
    args = ["git", "commit", "-m", message] + extra
    code = subprocess.call(args, cwd=str(project_dir))
    if code == 0:
        _note_commit_for_pilot_assist(project_dir)
    return code


def _note_commit_for_pilot_assist(project_dir: Path) -> None:
    """On a tool with no hooks this command is where a commit is seen: record it, and end the run as a hook would."""
    try:
        import gate_cleanup

        gate_cleanup._record_commit(project_dir)
        gate_cleanup._close_work_record(project_dir)
    except Exception as exc:  # noqa: BLE001 — bookkeeping must not fail a commit that was made
        print(f"atk: could not write the pilot-assist record: {exc}", file=sys.stderr)


def cmd_exam(project_dir: Path, action: str, slab: str) -> int:
    """The sealed exam: seal a draft, show what may be known, and the user's two decisions."""
    import pilot_assist_exam as exam
    from pilot_assist_seal import SealBroken

    try:
        if action == "seal":
            sealed, message = exam.seal_draft(project_dir)
            print(message)
            return 0 if sealed else 1
        if action == "retry":
            print(exam.retry(project_dir))
            return 0
        if action == "retire":
            print(exam.retire(project_dir, slab))
            return 0
        if action == "clear":
            print(exam.clear_draft(project_dir))
            return 0
        if action == "discard":
            print(exam.discard(project_dir))
            return 0
        print(json.dumps(exam.status(project_dir), indent=2))
        return 0
    except SealBroken as exc:
        print(f"exam seal broken: {exc}. Stop and tell the user.", file=sys.stderr)
        return 1


def cmd_pilot_assist(project_dir: Path, action: str, exam_action: str = "", slab: str = "") -> int:
    """For the user: end the open /pilot-assist run where no hook sees what they type."""
    import pilot_assist_record as work_record

    if action == "exam":
        return cmd_exam(project_dir, exam_action or "status", slab)
    if action == "stop":
        ended = work_record.close_run(project_dir, "the user ended it")
        print("pilot-assist: the run is ended." if ended else "pilot-assist: no run is open.")
        return 0
    print(json.dumps(work_record.summary(project_dir), indent=2))
    return 0


def cmd_push(project_dir: Path, extra: list) -> int:
    ok, missing = gate_ready(project_dir, "push")
    if not ok:
        print(
            f"atk: push blocked — run missing skills first: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 1
    args = ["git", "push"] + extra
    return subprocess.call(args, cwd=str(project_dir))


def cmd_git(project_dir: Path, git_args: list) -> int:
    """Proxy git; intercept commit/push."""
    joined = " ".join(git_args)
    if "commit" in git_args:
        ok, missing = gate_ready(project_dir, "commit")
        if not ok:
            print(f"atk-git: commit blocked — {', '.join(missing)}", file=sys.stderr)
            return 1
    if "push" in git_args:
        ok, missing = gate_ready(project_dir, "push")
        if not ok:
            print(f"atk-git: push blocked — {', '.join(missing)}", file=sys.stderr)
            return 1
    return subprocess.call(["git"] + git_args, cwd=str(project_dir))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="atk")
    parser.add_argument("--project", default=".", help="Project directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor")
    sub.add_parser("status")

    p_run = sub.add_parser("pilot-assist", help="show or end the open /pilot-assist run; `exam seal|status|clear`, and for the user `exam retry|retire|discard`")
    p_run.add_argument("action", choices=("status", "stop", "exam"))
    p_run.add_argument("exam_action", nargs="?", default="", choices=("", "seal", "status", "clear", "retry", "retire", "discard"))
    p_run.add_argument("slab", nargs="?", default="", help="the part to retire")

    p_commit = sub.add_parser("commit")
    p_commit.add_argument("-m", "--message", required=True)
    p_commit.add_argument("extra", nargs="*", default=[])

    p_push = sub.add_parser("push")
    p_push.add_argument("extra", nargs="*", default=[])

    p_git = sub.add_parser("git")
    p_git.add_argument("git_args", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    project = Path(args.project).resolve()

    if args.cmd == "doctor":
        return cmd_doctor(project)
    if args.cmd == "status":
        return cmd_status(project)
    if args.cmd == "pilot-assist":
        return cmd_pilot_assist(project, args.action, args.exam_action, args.slab)
    if args.cmd == "commit":
        return cmd_commit(project, args.message, args.extra)
    if args.cmd == "push":
        return cmd_push(project, args.extra)
    if args.cmd == "git":
        git_args = args.git_args
        if git_args and git_args[0] == "--":
            git_args = git_args[1:]
        return cmd_git(project, git_args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
