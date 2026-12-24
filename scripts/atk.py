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
from gate_hook import _verify_signed_gate, check_gate_flags, load_gate_config  # noqa: E402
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


def cmd_exam(project_dir: Path, action: str) -> int:
    """The exam's draft: check it, empty it, or show what may be known."""
    import pilot_assist_exam as exam

    if action == "check":
        ready, message = exam.check_draft(project_dir)
        print(message)
        return 0 if ready else 1
    if action == "clear":
        print(exam.clear_draft(project_dir))
        return 0
    print(json.dumps(exam.status(project_dir), indent=2))
    return 0


def cmd_decide(project_dir: Path, args) -> int:
    """Write one decision the agent took without asking to the decision log."""
    import pilot_assist_decisions as decisions

    written, message = decisions.log_decision(project_dir, args.decision, args.reason, args.stage, args.requirement)
    print(f"pilot-assist: {message}")
    return 0 if written else 1


def cmd_summary(project_dir: Path, args) -> int:
    """One line for a finished step or slab: shown to the user and appended to the feature log."""
    import pilot_assist_feature_log as feature_log

    written, message = feature_log.add_entry(project_dir, args.change, args.requirement, args.stage)
    print(message if written else f"pilot-assist: {message}")
    if written and _a_slab_is_done(project_dir, args.stage):
        print('Learning is on. Now run `atk.py pilot-assist learn explain --item "<slab name>"` and follow the prompt it ends with.', file=sys.stderr)
    return 0 if written else 1


def _a_slab_is_done(project_dir: Path, stage: str) -> bool:
    import pilot_assist_learning as learning
    from pilot_assist_decisions import _stage

    return _stage(project_dir, stage) == "implementation" and learning.is_on(project_dir)


def cmd_review(project_dir: Path) -> int:
    """The scripted review: requirements, plan and tests matched by code. Exit 1 on a gap."""
    import pilot_assist_review as scripted
    from pilot_assist_state import run_is_going

    if not run_is_going(project_dir):
        print("pilot-assist: no run is going, so nothing was reviewed.")
        return 0
    found = scripted.review(project_dir)
    print(json.dumps(found, indent=2))
    print(f"pilot-assist: {len(found['gaps'])} gaps" + ("" if found["gaps"] else "; role agents may be spawned"))
    return 1 if found["gaps"] else 0


def cmd_slabs(project_dir: Path, what: str, args) -> int:
    """Parallel cheap slabs: the schedule, a worktree for one slab, merging the finished ones, handing one back."""
    import pilot_assist_slabs as slabs

    if what == "plan":
        found = slabs.schedule(project_dir)
        print(json.dumps(found, indent=2))
        return 1 if found["problem"] else 0
    if what == "merge":
        found = slabs.merge(project_dir)
        print(json.dumps(found, indent=2))
        return 1 if found["stopped"] else 0
    actions = {"start": slabs.start, "finish": slabs.finish, "return": slabs.give_back}
    if what not in actions or not args.slab:
        print("pilot-assist: use `slabs plan`, `slabs start --slab NAME`, `slabs finish --slab NAME`, `slabs merge` or `slabs return --slab NAME`")
        return 1
    done, message = actions[what](project_dir, args.slab)
    print(f"pilot-assist: {message}")
    return 0 if done else 1


def cmd_learn(project_dir: Path, what: str, args) -> int:
    """Learning mode: note why a method is there, print the explanation, or list notes that no longer match the code."""
    import pilot_assist_learning as learning

    if what == "note":
        written, message = learning.add_note(project_dir, args.file, args.method, args.item, args.why, args.concept, args.pattern)
        print(f"pilot-assist: {message}")
        return 0 if written else 1
    if what == "stale":
        found = learning.stale(project_dir)
        print("\n".join(found) if found else "pilot-assist: every note still matches the code.")
        return 0
    if what == "idea":
        found, message = learning.idea(project_dir, args.name, args.text, args.replace)
        print(message)
        return 0 if found else 1
    print(learning.explain(project_dir, args.item) + learning.after_slab(project_dir), end="")
    return 0


def cmd_feature_log(project_dir: Path, args) -> int:
    """The feature log as Markdown: printed, or written to --out."""
    import pilot_assist_feature_log as feature_log

    if not args.out:
        print(feature_log.render(project_dir, args.feature), end="")
        return 0
    written, message = feature_log.write_markdown(project_dir, args.out, args.feature)
    print(f"pilot-assist: {message}")
    return 0 if written else 1


SECOND_WORDS = {
    "exam": ("check", "status", "clear"),
    "slabs": ("plan", "start", "finish", "merge", "return"),
    "learn": ("note", "explain", "idea", "stale"),
}


def cmd_pilot_assist(project_dir: Path, action: str, exam_action: str = "", args=None) -> int:
    code = _pilot_assist(project_dir, action, exam_action, args)
    if action == "cleanup":
        return code  # it may just have deleted the handoff
    import pilot_assist_handoff

    pilot_assist_handoff.update(project_dir)  # on a tool with no hooks this is where the handoff is kept true
    return code


def _pilot_assist(project_dir: Path, action: str, exam_action: str = "", args=None) -> int:
    """For the user: end the open /pilot-assist run where no hook sees what they type."""
    import pilot_assist_record as work_record

    takes = SECOND_WORDS.get(action, ())
    if exam_action and exam_action not in takes:
        print(f"pilot-assist: `{action}` takes {', '.join(takes) if takes else 'no second word'}, not `{exam_action}`")
        return 1
    if action == "decide":
        return cmd_decide(project_dir, args)
    if action == "summary":
        return cmd_summary(project_dir, args)
    if action == "review":
        return cmd_review(project_dir)
    if action == "slabs":
        return cmd_slabs(project_dir, exam_action or "plan", args)
    if action == "learn":
        return cmd_learn(project_dir, exam_action or "explain", args)
    if action == "cleanup":
        import pilot_assist_cleanup as cleanup

        if not args.yes:
            print(cleanup.show(project_dir), end="")
            return 0
        done, message = cleanup.delete(project_dir)
        print(f"pilot-assist: {message}")
        return 0 if done else 1
    if action == "roles":
        import pilot_assist_roles as role_agents

        found = role_agents.plan(project_dir)
        print(json.dumps(found, indent=2))
        print("pilot-assist: " + (f"spawn {len(found['agents'])} role agents" if found["may_spawn"] else "spawn no role agent yet: the scripted review has gaps"))
        return 0 if found["may_spawn"] else 1
    if action == "feature-log":
        return cmd_feature_log(project_dir, args)

    if action == "exam":
        return cmd_exam(project_dir, exam_action or "status")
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

    p_run = sub.add_parser(
        "pilot-assist",
        help="show or end the open /pilot-assist run; `exam check|status|clear`; `decide` logs a decision; "
             "`summary` logs one line for a finished step or slab; `feature-log` prints the log as Markdown; "
             "`review` matches requirements, plan and tests; `roles` says which role agents to spawn; "
             "`slabs plan|start|finish|merge|return` runs cheap slabs side by side; "
             "`learn note|explain|idea|stale` is learning mode; "
             "`cleanup` lists the .md files an optional clean-up would delete, `cleanup --yes` deletes them",
    )
    p_run.add_argument("action", choices=("status", "stop", "exam", "decide", "summary", "feature-log", "review", "roles", "slabs", "learn", "cleanup"))
    p_run.add_argument("--yes", action="store_true", help="cleanup: delete what the list shows (only after the user said yes)")
    p_run.add_argument("exam_action", nargs="?", default="", choices=("", "check", "status", "clear", "plan", "start", "finish", "merge", "return", "note", "explain", "idea", "stale"))
    p_run.add_argument("--file", default="", help="learn note: the file the method is in")
    p_run.add_argument("--method", default="", help="learn note: the method, class or function")
    p_run.add_argument("--item", default="", help="learn note, learn explain: the plan item (slab) it belongs to")
    p_run.add_argument("--why", default="", help="learn note: one or two plain sentences")
    p_run.add_argument("--concept", default="", help="learn note: an idea the reader may not know, named and explained in a line")
    p_run.add_argument("--pattern", default="", help='learn note: the code or design pattern the method uses, as "Name: what it solves here"')
    p_run.add_argument("--name", default="", help="learn idea: the thing explained; alone, prints what was saved about it")
    p_run.add_argument("--text", default="", help="learn idea: one or two sentences, kept for the whole project")
    p_run.add_argument("--replace", action="store_true", help="learn idea: save it again because the old text is no longer true")
    p_run.add_argument("--slab", default="", help="slabs start, finish, return: the slab's name")
    p_run.add_argument("--decision", default="", help="decide: what was decided")
    p_run.add_argument("--reason", default="", help="decide: why")
    p_run.add_argument("--stage", default="", help="decide, summary: the stage of the flow (default: the plan's current step)")
    p_run.add_argument("--requirement", default="", help="decide, summary: the requirement it belongs to (an ID such as REQ-3)")
    p_run.add_argument("--change", default="", help="summary: one sentence saying what changed")
    p_run.add_argument("--feature", default="", help="feature-log: only the features whose name holds this text")
    p_run.add_argument("--out", default="", help="feature-log: write the Markdown to this file")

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
        return cmd_pilot_assist(project, args.action, args.exam_action, args)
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
