"""Small things several hooks need about a project's folder and session. Standard library only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

_work_folder: Optional[Path] = None  # see work_in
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

    A session can be in a subfolder; the settings, the passes and the records are the project's.
    """
    from project_root import resolve_project_root

    folder = Path(folder)
    if (folder / "gates.json").is_file():
        return folder
    root = resolve_project_root(folder)
    above = list(folder.resolve().parents)
    if root in above:
        for between in above[:above.index(root)]:
            if (between / "gates.json").is_file():  # a folder of the repository that was set up on its own
                return between
    return root


def here() -> Path:
    """The project this hook runs for."""
    return project_home(Path.cwd())


def work_in(folder: Path) -> None:
    """Say where the work is done, for a script that is told so and may have been started somewhere else."""
    global _work_folder
    _work_folder = Path(folder)


def work_folders(project_dir: Path) -> list:
    """The folders of the project the agent may keep its work files in: from the one it works in up to the project's own.

    An agent in a subfolder writes ``.scratch/`` there, and may not be allowed to write above it.
    """
    project_dir = Path(project_dir)
    root, found = project_dir.resolve(), []
    for start in (_work_folder, Path.cwd()):
        folder = start.resolve() if start else root
        if root in folder.parents:
            found += [one for one in (folder, *folder.parents) if one not in found and root in one.parents]
    return found + [project_dir]


def agents_file(project_dir: Path, relative: Path) -> Path:
    """Where the agent keeps this work file: of those there are, the one written last; the project's place when there is none."""
    folders = work_folders(project_dir)
    if len(folders) == 1:
        return folders[0] / relative
    written = []
    for folder in folders:
        try:
            written.append(((folder / relative).stat().st_mtime, folder / relative))
        except OSError:
            continue
    return max(written, key=lambda one: one[0])[1] if written else Path(project_dir) / relative


def seen_from_the_project(file_path: str, project_dir: Path) -> str:
    """A path given from a subfolder the session is in, made whole; any other path as it is."""
    current = Path.cwd().resolve()
    root = Path(project_dir).resolve()
    if os.path.isabs(file_path) or current == root or root not in current.parents:
        return file_path
    return str(current / file_path)


def enclosing_settings_folder(folder: Path) -> Optional[Path]:
    """The nearest folder above this one with a gates.json (a repository inside a project), never the home folder."""
    from project_root import _find_gates_json_ancestor, _home

    found = _find_gates_json_ancestor(Path(folder).resolve().parent)
    return None if found is None or found == _home() else found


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
