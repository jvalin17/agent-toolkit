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


def _block(reason):
    print(json.dumps({"decision": "block", "reason": reason}))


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
    if not root or not os.path.isdir(root):
        return False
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
    return [os.path.realpath(root) for root in roots if root]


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


def main():
    reason = decide(sys.stdin.read(), os.path.realpath(os.getcwd()), os.environ)
    if reason:
        _block(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
