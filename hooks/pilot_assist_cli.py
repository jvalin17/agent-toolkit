"""`atk.py pilot-assist …`: the commands of a run. Reached through pilot_door.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def add_command(sub) -> None:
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


def run_command(project_dir: Path, args) -> int:
    return cmd_pilot_assist(project_dir, args.action, args.exam_action, args)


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


def _at_a_terminal() -> bool:
    """True in the user's own terminal: an agent's shell has none."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _says_yes() -> bool:
    from pilot_assist_cleanup import YES

    try:
        return bool(YES.match(input("Delete the files on the list you were shown? Type yes: ")))
    except EOFError:
        return False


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
        done, message = cleanup.delete(project_dir, confirmed=_at_a_terminal() and _says_yes())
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
        ended = work_record.end_by_user(project_dir)
        print("pilot-assist: the run is ended." if ended else "pilot-assist: no run is open.")
        return 0
    print(json.dumps(work_record.summary(project_dir), indent=2))
    return 0
