"""Small things several hooks need about a project's folder and session. Standard library only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

UNATTENDED_ENV = "AGENT_TOOLKIT_UNATTENDED"  # set by agent-toolkit-continue --headless


def nobody_is_there() -> bool:
    return os.environ.get(UNATTENDED_ENV) == "1"


def main_worktree_of(folder: Path) -> Optional[Path]:
    """The repository's first folder when this one is a second worktree of it, else None. Reads a file; runs nothing."""
    try:
        pointer = (Path(folder) / ".git").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):  # a folder: the main worktree itself, or no repository
        return None
    if not pointer.startswith("gitdir:"):
        return None
    own = (Path(folder) / pointer[len("gitdir:"):].strip()).resolve()
    if own.parent.name != "worktrees" or own.parent.parent.name != ".git":
        return None  # a submodule, or a bare repository
    return own.parent.parent.parent


def project_home(folder: Path) -> Path:
    """The project a session in ``folder`` works on: the folder itself when it has a gates.json, else its root.

    A session can be in a subfolder; the settings, the passes and the records are
    the project's. The home folder is never taken for the root of a project below it.
    """
    from project_root import resolve_project_root

    folder = Path(folder)
    if (folder / "gates.json").is_file():
        return folder
    root = resolve_project_root(folder)
    return folder if root == Path.home().resolve() else root


def settings_home(folder: Path) -> Path:
    """The folder whose gates.json counts for work in ``folder``, or where a new one belongs: the project's, or its main worktree's."""
    root = project_home(folder)
    main = main_worktree_of(root)
    if main and not (root / "gates.json").is_file() and (main / "gates.json").is_file():
        return main
    return root


def keep_out_of_git(folder: Path, names: tuple = ("*",)) -> None:
    """Make git leave what the toolkit writes here alone: these files are for the user to read, not to commit.

    A ``.gitignore`` inside the folder does it in every project, whatever the
    project's own ignore rules say. An ignore file that is already there keeps
    every line it has, in the line endings it has; only what is missing is
    added at its end, so that it also wins over an earlier ``!name``.
    """
    try:
        path = Path(folder) / ".gitignore"
        ours = not path.is_file()
        raw = b"" if ours else path.read_bytes()
        ending = b"\r\n" if b"\r\n" in raw else b"\n"
        have = [line.strip() for line in raw.decode("utf-8", errors="replace").splitlines()]
        wanted = list(names) + ([".gitignore"] if ours else [])  # a user's own ignore file is theirs to commit
        last_word = {}
        for line in have:  # the last line that names a file decides
            last_word[line.lstrip("!/")] = not line.startswith("!")
        missing = [name for name in wanted if not last_word.get(name, False) and not (name != "*" and last_word.get("*") and name not in last_word)]
        if missing:
            body = raw if not raw or raw.endswith(b"\n") else raw + ending
            path.write_bytes(body + ending.join(name.encode("utf-8") for name in missing) + ending)
    except OSError:
        pass
