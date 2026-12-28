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
import os
import subprocess
import sys
from pathlib import Path

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLKIT_ROOT / "hooks"))

import pilot_door  # noqa: E402
from pilot_door import push_requires  # noqa: E402
from gate_hook import _verify_signed_gate, check_gate_flags, load_gate_config  # noqa: E402
from mode_resolver import resolve_mode_from_config  # noqa: E402
from project_files import project_home, work_in  # noqa: E402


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
    if config.get("gate_mode") == "signed":
        # Signed gates are decided by the token and the profile, as in the hook; flag files say nothing.
        error = _verify_signed_gate(project_dir, action)
        return error is None, ([error] if error else [])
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


def cmd_commit(project_dir: Path, message: str, extra: list, folder: Path) -> int:
    ok, missing = gate_ready(project_dir, "commit")
    if not ok:
        print(
            f"atk: commit blocked — run missing skills first: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 1
    args = ["git", "commit", "-m", message] + extra
    code = subprocess.call(args, cwd=str(folder))
    if code == 0:
        _note_commit_for_pilot_assist(project_dir)
    return code


def _note_commit_for_pilot_assist(project_dir: Path) -> None:
    """On a tool with no hooks this command is where a commit is seen: record it, and end the run as a hook would."""
    try:
        pilot_door.commit_made(project_dir)
        pilot_door.commit_was_clean(project_dir)
    except Exception as exc:  # noqa: BLE001 — bookkeeping must not fail a commit that was made
        print(f"atk: could not write the pilot-assist record: {exc}", file=sys.stderr)


def cmd_push(project_dir: Path, extra: list, folder: Path) -> int:
    ok, missing = gate_ready(project_dir, "push")
    if not ok:
        print(
            f"atk: push blocked — run missing skills first: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 1
    args = ["git", "push"] + extra
    return subprocess.call(args, cwd=str(folder))


def cmd_git(project_dir: Path, git_args: list, folder: Path) -> int:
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
    return subprocess.call(["git"] + git_args, cwd=str(folder))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="atk")
    parser.add_argument("--project", default=".", help="Project directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor")
    sub.add_parser("status")

    pilot_door.add_command(sub)

    p_commit = sub.add_parser("commit")
    p_commit.add_argument("-m", "--message", required=True)
    p_commit.add_argument("extra", nargs="*", default=[])

    p_push = sub.add_parser("push")
    p_push.add_argument("extra", nargs="*", default=[])

    p_git = sub.add_parser("git")
    p_git.add_argument("git_args", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    # Settings, passes and records are the project's, as for the hooks; git and file names go by the folder that was named.
    folder = Path(args.project).resolve()
    project = project_home(folder)
    work_in(folder)
    if getattr(args, "file", "") and project != folder:
        args.file = os.path.relpath(folder / args.file, Path(project).resolve())

    if args.cmd == "doctor":
        return cmd_doctor(project)
    if args.cmd == "status":
        return cmd_status(project)
    if args.cmd == "pilot-assist":
        return pilot_door.run_command(project, args)
    if args.cmd == "commit":
        return cmd_commit(project, args.message, args.extra, folder)
    if args.cmd == "push":
        return cmd_push(project, args.extra, folder)
    if args.cmd == "git":
        git_args = args.git_args
        if git_args and git_args[0] == "--":
            git_args = git_args[1:]
        return cmd_git(project, git_args, folder)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
