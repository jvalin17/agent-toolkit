#!/usr/bin/env python3
"""Doc guard — decide whether a Write, Edit or NotebookEdit target is inside the project.

Run by ``check_doc_write.sh`` with the hook payload on stdin. Prints a block
decision as JSON, or nothing when the write may go ahead. Standard library only.

The target is compared by its real location: ``..`` segments and links are
resolved first, whether or not the parent folder exists yet. "Inside" is
decided by asking the file system whether a folder above the target *is* one
of the allowed folders, so another letter case or Unicode spelling of the same
folder counts as that folder.

Allowed: the working folder, the git repository it is in, the folder the host
was launched in, and ``~/.claude``. Anything the guard cannot read or resolve
is refused (fail closed).
"""

import json
import os
import subprocess
import sys

LAUNCH_DIR_VARIABLE = "CLAUDE_PROJECT_DIR"
GIT_TIMEOUT_SECONDS = 3
NEXT_STEP = (
    "What to do: write the file inside the project instead (for scratch work, a folder such as "
    ".scratch/ in the project). If the user asked for this exact location, tell them the toolkit "
    "refused the write and ask the user to make the change themselves, or to start the session in that folder."
)


def _git_root(cwd):
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
            check=False, timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _same_folder(one, other):
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def is_inside(target, root):
    """True when ``target`` (already resolved) is strictly below the folder ``root``."""
    if not root:
        return False
    if not os.path.isdir(root):
        # An allowed folder that does not exist yet (~/.claude on a new machine):
        # nothing on disk to compare with, so compare the resolved paths.
        return target.startswith(root.rstrip(os.sep) + os.sep)
    folder = os.path.dirname(target)
    while True:
        if os.path.exists(folder) and _same_folder(folder, root):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


def allowed_roots(cwd, environ):
    home = environ.get("HOME") or os.path.expanduser("~")
    roots = [cwd, _git_root(cwd), environ.get(LAUNCH_DIR_VARIABLE, ""), os.path.join(home, ".claude")]
    resolved = [os.path.realpath(root) for root in roots if root]
    # The top of the file system is nobody's project: it would allow every path.
    return [root for root in resolved if os.path.dirname(root) != root]


def decide(payload_text, cwd, environ):
    """The reason to block, or "" when the write may go ahead."""
    try:
        tool_input = json.loads(payload_text).get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    except (ValueError, AttributeError):
        return (
            "Write outside project directory: the hook input could not be read, so the target "
            "cannot be shown to be inside the current project. What to do: try the write once more; "
            "if this message comes back, stop and tell the user, because the host is sending the "
            "toolkit something it does not understand."
        )
    if not file_path or not isinstance(file_path, str):
        return ""
    target = os.path.realpath(os.path.join(cwd, os.path.expanduser(file_path)))
    if any(is_inside(target, root) for root in allowed_roots(cwd, environ)):
        return ""
    return (
        f"Write outside project directory: {file_path} -- this file is outside the current "
        f"project ({cwd}), so the write was refused. {NEXT_STEP}"
    )


FAULT = (
    "Write outside project directory: the write guard itself failed ({fault}), so the target cannot "
    "be shown to be inside the current project and the write was refused. What to do: try once "
    "more; if this message comes back, stop and tell the user, because this is a fault in the "
    "toolkit or the machine and not in your work."
)


def _read_stdin():
    return sys.stdin.buffer.read().decode("utf-8", errors="replace")


def main(read=_read_stdin, getcwd=os.getcwd, emit=print):
    """Print a block decision or nothing. Any failure in here is a block, never silence."""
    try:
        reason = decide(read(), os.path.realpath(getcwd()), os.environ)
    except BaseException as exc:  # noqa: BLE001 — an exception would let the write through
        reason = FAULT.format(fault=f"{type(exc).__name__}: {exc}")
    if reason:
        emit(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
