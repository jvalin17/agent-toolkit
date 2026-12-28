"""A folder with its own gates.json inside a repository that is a project too.

A commit takes what is staged anywhere in the repository, also when the session
is in such a folder. The folder's own pass speaks for the folder only: files
outside it are the surrounding project's, and need that project's pass.
Standard library only.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from git_command import _segments, _tokens
from project_root import _find_gates_json_ancestor, _git_toplevel

MAX_NAMED = 3
READS_ONLY = frozenset({"status", "log", "diff", "show", "rev-parse", "branch", "push", "fetch"})
CHANGES_THE_FOLDER = ("cd", "pushd", "popd")
COMMITS_MORE_LONG = ("--all", "--include", "--only", "--interactive", "--patch", "--pathspec-from-file")


def project_around(project_dir: Path) -> Optional[Path]:
    """The project of the repository this folder is a part of; None when the folder is the whole project."""
    project = Path(project_dir).resolve()
    top = _git_toplevel(project)
    if top is None or top == project or top not in project.parents or not (project / "gates.json").is_file():
        return None
    between = _find_gates_json_ancestor(project.parent)
    if between is not None and (between == top or top in between.parents):
        return between
    from gate_hook import load_gate_config

    return None if load_gate_config(top).get("_no_config") else top


def _git_names(top: Path, *words: str) -> List[str]:
    done = subprocess.run(["git", *words], cwd=top, capture_output=True, text=True, errors="surrogateescape", timeout=20)
    if done.returncode != 0:
        raise OSError(f"git {words[0]} ended with {done.returncode}: {done.stderr.strip()[:200]}")
    return [name for name in done.stdout.split("\0") if name]


def _is_inside(word: str, cwd: Path, project: Path) -> bool:
    if word.startswith(":") or any(char in word for char in "$`"):
        return False
    full = Path(os.path.realpath(cwd / word))
    return full == project or project in full.parents


def _only_what_is_staged(command: str, cwd: Path, project: Path) -> bool:
    """True when the command plainly commits what is staged now, and stages nothing outside the folder itself."""
    for segment in _segments(command):
        tokens = _tokens(segment)
        if tokens is None:
            return False
        if tokens and tokens[0] in CHANGES_THE_FOLDER:
            return False
        if "git" not in segment:
            continue
        if not tokens or tokens[0] != "git" or len(tokens) < 2 or tokens[1].startswith("-"):
            return False  # behind another program, or with options that name another folder
        action, words = tokens[1], tokens[2:]
        if action in READS_ONLY:
            continue
        paths = [word for word in words if not word.startswith("-")]
        if action in ("add", "stage"):
            if not paths or any(word.startswith("--pathspec") for word in words) or not all(_is_inside(word, cwd, project) for word in paths):
                return False
        elif action == "commit":
            for at, word in enumerate(words):
                if word.startswith("--"):
                    if word.split("=")[0] in COMMITS_MORE_LONG:
                        return False
                elif word.startswith("-") and set(word[1:].split("m")[0].split("F")[0]) & set("aiop"):
                    return False
                elif not word.startswith("-") and not _is_inside(word, cwd, project) and (words[at - 1] if at else "") not in ("-m", "--message"):
                    return False
        else:
            return False
    return True


def files_outside(project_dir: Path, command: str, cwd: Path) -> List[str]:
    """Files outside the folder that this commit takes, or could take."""
    project = Path(project_dir).resolve()
    top = _git_toplevel(project)
    own = project.relative_to(top).as_posix() + "/"
    names = _git_names(top, "diff", "--cached", "--name-only", "--no-renames", "-z")
    if not _only_what_is_staged(command, Path(cwd).resolve(), project):
        names += _git_names(top, "diff", "--name-only", "--no-renames", "-z")
        names += _git_names(top, "ls-files", "--others", "--exclude-standard", "--directory", "-z")
        # A folder nobody added yet is named as a whole: the one this project lies in says nothing of files beside it.
        names = [name for name in names if not (name.endswith("/") and own.startswith(name) and name != own)]
    return sorted({name for name in names if not name.startswith(own)})


def held_by_the_project_around(project_dir: Path, action: str, command: str, cwd: Path) -> str:
    """Why this commit or push needs more than the folder's own pass; "" when it does not."""
    around = project_around(project_dir)
    if around is None:
        return ""
    from gate_hook import _check_stale_precommit, _required_skills_for_action, _verify_signed_gate, check_gate_flags, load_gate_config

    outside: List[str] = []
    if action == "commit":
        try:
            outside = files_outside(project_dir, command, cwd)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            sys.stderr.write(f"gate_around: could not see what is staged: {exc}\n")
            outside = ["(git did not say which files)"]
        if not outside:
            return ""
    config = load_gate_config(around)
    if config.get("gate_mode") == "signed":
        missing = _verify_signed_gate(around, action) or ""
    else:
        missing = " ".join(check_gate_flags(_required_skills_for_action(config, action, around), around, config.get("eval_threshold", 95)))
        missing = missing or (_check_stale_precommit(around, config) or "" if action == "commit" else "")
    if not missing:
        return ""
    if action == "push":
        return (
            f"git push is held: it sends the whole repository, and the project around this folder ({around}) asks for a pass of its own: {missing}. "
            f"What to do: run what is missing in {around}, then push."
        )
    named = ", ".join(outside[:MAX_NAMED]) + (f" and {len(outside) - MAX_NAMED} more" if len(outside) > MAX_NAMED else "")
    return (
        f"git commit is held: {Path(project_dir).name} is a project of its own, and this commit takes, or could take, files outside it: {named}. "
        f"They belong to {around}, which has no pass for them: {missing}. What to do: stage only this folder's files, in a command of its own "
        "(`git add .` in this folder; `git restore --staged <file>` takes one out), then commit without -a. If the other files belong in the commit, run /precommit in that project first."
    )


__all__ = ["files_outside", "held_by_the_project_around", "project_around"]
