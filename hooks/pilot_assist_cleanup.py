#!/usr/bin/env python3
"""The optional clean-up at the end of a /pilot-assist run: delete the project's Markdown files, keep the project state.

A run leaves notes behind: requirement and architecture documents, plans,
reports, decision logs, handoffs. When the user wants a clean project, this
deletes every ``.md`` file in it except the project state, the README, the
rules the coding tools read (``CLAUDE.md``, ``AGENTS.md``, ``SKILL.md``) and
the files every project keeps (licence, changelog, contributing, code of
conduct, security).

It is the user's choice each time, never the agent's:

- with no ``--yes`` it only lists what would be deleted and what is kept;
- ``--yes`` deletes that list and nothing else: a file that appeared after
  the list was shown stays;
- the yes is the user's own: the prompt hook notes it when the next thing they
  type after the list is a yes; in their own terminal the command asks there;
- a session nobody watches (``agent-toolkit-continue --headless``) never
  deletes, and a state file that cannot be read counts as one.

What is left alone: the files named in ``"cleanup_keep"`` in gates.json (a
file name kept wherever it is, a path, a folder ending in ``/``, or a
pattern; letter case does not matter; the list replaces the default one),
hidden folders, dependency and build folders, links, another repository or
worktree inside the project, and a copy of the toolkit. It refuses to run
in the toolkit's own repository and in a folder that is not in a git
repository.

A file git tracks, as it is in the last commit, can be brought back until
the deletion is committed. A file git never tracked, and edits that were
never committed, are gone for good; the list says which is which.

Standard library only.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import List, Tuple

import pilot_assist_record as work_record

CONFIG_KEEP = "cleanup_keep"
STATE_FILE = "project-state.md"
# The project state, the page people read first, the rules the coding tools read, and the files every project keeps.
DEFAULT_KEEP = (
    STATE_FILE, "README.md", "CLAUDE.md", "AGENTS.md", "SKILL.md", "LICENSE.md", "LICENCE.md", "CHANGELOG.md", "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md", "SECURITY.md",
)
SKIPPED_FOLDERS = frozenset({"node_modules", "vendor", "venv", "env", "dist", "build", "target", "__pycache__", "site-packages", "Pods"})
# What counts as a yes to the list, and what takes it back in the same breath.
YES = re.compile(r"^\s*(?:yes|yep|yeah|y|ok|okay|sure|go ahead|do it|delete (?:them|it|all))\b", re.IGNORECASE)
NOT_A_YES = re.compile(r"\?|\b(?:no|not|don'?t|do not|but|except|keep|wait|later|first)\b", re.IGNORECASE)
SHOWN_RELATIVE = work_record.RECORD_DIR / "cleanup-shown.json"


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001
        return {}


def _kept_names(project_dir: Path) -> List[str]:
    setting = _config(project_dir).get(CONFIG_KEEP)
    names = [str(name).strip() for name in setting if str(name).strip()] if isinstance(setting, list) else list(DEFAULT_KEEP)
    return list(dict.fromkeys(names + [STATE_FILE]))  # the project state is kept whatever the setting says


def _keep_problem(project_dir: Path) -> str:
    """Why the project's keep list cannot be used: a list nobody could read must not be taken for no list."""
    config = _config(project_dir)
    if config.get("_config_error"):
        return "gates.json cannot be read, so the files it says to keep are not known"
    if config.get(CONFIG_KEEP) is not None and not isinstance(config[CONFIG_KEEP], list):
        return f'"{CONFIG_KEEP}" in gates.json must be a list, such as ["README.md", "docs/"]'
    return ""


def _fingerprint(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _keeps(entry: str, relative: str) -> bool:
    """Whether one entry of the keep list covers this file. Letter case does not matter."""
    entry, relative = entry.lower().replace("\\", "/"), relative.lower()
    while entry.startswith("./"):
        entry = entry[2:]
    if entry.endswith("/"):
        return relative.startswith(entry)
    if any(mark in entry for mark in "*?["):
        return fnmatch.fnmatchcase(relative, entry) or fnmatch.fnmatchcase(relative.rsplit("/", 1)[-1], entry)
    return relative == entry or ("/" not in entry and relative.rsplit("/", 1)[-1] == entry)


def is_the_toolkit(project_dir: Path) -> bool:
    project_dir = Path(project_dir)
    return (project_dir / "skills" / "pilot-assist" / "SKILL.md").is_file() and (project_dir / "hooks" / "finalize_report.py").is_file()


def _git_names(project_dir: Path, *args: str) -> set:
    try:
        done = subprocess.run(["git", "-c", "core.quotepath=off", *args, "-z"], cwd=str(project_dir), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {name for name in done.stdout.decode("utf-8", errors="replace").split("\0") if name} if done.returncode == 0 else set()


def _in_git(project_dir: Path) -> bool:
    try:
        done = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=str(project_dir), capture_output=True, text=True, timeout=30)
        return done.returncode == 0 and done.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _refusal(reason: str) -> dict:
    return {"refused": reason, "delete": [], "keep": [], "untracked": [], "changed": [], "unused_keep": []}


def plan(project_dir: Path) -> dict:
    """What the clean-up would delete and what it keeps. Nothing is changed."""
    project_dir = Path(project_dir).resolve()
    if is_the_toolkit(project_dir):
        return _refusal("this is the toolkit's own repository: its skills are Markdown files")
    if not _in_git(project_dir):
        return _refusal("this folder is not in a git repository, so nothing deleted could be brought back")
    problem = _keep_problem(project_dir)
    if problem:
        return _refusal(problem)
    keep = _kept_names(project_dir)
    used: set = set()
    delete: List[str] = []
    kept: List[str] = []
    for folder, folders, files in os.walk(project_dir, followlinks=False):
        here = Path(folder)
        folders[:] = sorted(
            name for name in folders
            if not name.startswith(".") and name not in SKIPPED_FOLDERS
            and not (here / name / ".git").exists()  # another repository or a worktree: not this project's files
            and not is_the_toolkit(here / name)
        )
        for name in sorted(files):
            path = here / name
            if not name.lower().endswith(".md") or path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(project_dir).as_posix()
            matched = [one for one in keep if _keeps(one, relative)]
            used.update(matched)
            (kept if matched else delete).append(relative)
    tracked = _git_names(project_dir, "ls-files")
    # With no commit yet there is nothing a file could be brought back from.
    changed = _git_names(project_dir, "diff", "--name-only", "--relative", "HEAD") if work_record._head(project_dir) else tracked
    asked = _config(project_dir).get(CONFIG_KEEP)
    return {
        "refused": "", "delete": delete, "keep": kept,
        "untracked": [name for name in delete if name not in tracked],
        "changed": [name for name in delete if name in tracked and name in changed],
        "unused_keep": [one for one in keep if one not in used and one != STATE_FILE] if isinstance(asked, list) else [],
    }


def describe(found: dict) -> str:
    """The list the user sees before they say yes."""
    if found["refused"]:
        return f"Nothing is deleted: {found['refused']}.\n"
    if not found["delete"]:
        return "Nothing to delete: the project has no .md file besides what is kept.\n"
    untracked, changed = set(found["untracked"]), set(found.get("changed", []))

    def mark(name: str) -> str:
        if name in untracked:
            return "   (not in git: gone for good)"
        return "   (has changes that are not committed: those are gone for good)" if name in changed else ""

    lines = [f"The clean-up would delete {len(found['delete'])} .md files:"]
    lines += [f"  {name}{mark(name)}" for name in found["delete"]]  # every one: the yes is for this list
    lines.append(f"Kept: {', '.join(found['keep']) or 'nothing'}")
    if found.get("unused_keep"):
        lines.append(f'In "{CONFIG_KEEP}" this matched no file: {", ".join(found["unused_keep"])}')
    lost = len(untracked) + len(changed)
    lines.append(
        f"{len(found['delete']) - lost} are in git as they stand and can be brought back until the deletion is committed; "
        f"{lost} hold work that is not in git and cannot."
    )
    lines.append("Nothing is deleted yet. Delete them only after the user says yes: atk.py pilot-assist cleanup --yes")
    return "\n".join(lines) + "\n"


def show(project_dir: Path) -> str:
    """The list for the user, kept so that ``--yes`` deletes this list and nothing that appeared after it."""
    project_dir = Path(project_dir).resolve()
    found = plan(project_dir)
    try:
        path = project_dir / SHOWN_RELATIVE
        if found["delete"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"delete": {name: _fingerprint(project_dir / name) for name in found["delete"]}}), encoding="utf-8")
        elif path.is_file():
            path.unlink()
    except OSError:
        pass
    return describe(found)


def note_answer(project_dir: Path, prompt: str) -> str:
    """The first thing the user types after the list: a yes is kept for ``--yes``, anything else ends the offer."""
    path = Path(project_dir) / SHOWN_RELATIVE
    if not path.is_file():
        return ""
    try:
        shown = json.loads(path.read_text(encoding="utf-8"))
        if shown.get("yes") or not YES.match(prompt) or NOT_A_YES.search(prompt) or len(prompt) > 200:
            path.unlink()  # answered already, or not with a yes: the next yes will be about something else
            return ""
        path.write_text(json.dumps({**shown, "yes": True}), encoding="utf-8")
    except (OSError, ValueError, AttributeError, TypeError):
        return ""
    return "PILOT-ASSIST: the user said yes to the clean-up list. If it is what you just asked, run `atk.py pilot-assist cleanup --yes` now."


def _hands_off(project_dir: Path) -> bool:
    """True when nobody watches this session, and when the state file cannot be read as saying otherwise.

    ``"auto"`` is what a run marked itself with until 2026-12-23.
    """
    from pilot_assist_state import nobody_is_there

    if nobody_is_there():
        return True
    path = project_dir / ".scratch" / "pilot-assist" / "state.json"
    if not path.is_file():
        return False
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return not isinstance(state, dict) or bool(state.get("auto"))
    except (OSError, ValueError):
        return True


def delete(project_dir: Path, confirmed: bool = False) -> Tuple[bool, str]:
    """Delete the list the user was shown and said yes to. Returns (done, what happened).

    ``confirmed``: they said it in their own terminal just now, where no prompt hook sees it.
    """
    project_dir = Path(project_dir).resolve()
    found = plan(project_dir)
    if found["refused"]:
        return False, f"nothing deleted: {found['refused']}"
    if _hands_off(project_dir):
        return False, "nothing deleted: this run is hands-off, and the clean-up needs the user's yes"
    shown_path = project_dir / SHOWN_RELATIVE
    try:
        kept = json.loads(shown_path.read_text(encoding="utf-8"))
        shown = dict(kept["delete"])
    except (OSError, ValueError, KeyError, TypeError):
        return False, "nothing deleted: show the user the list first (atk.py pilot-assist cleanup)"
    if not confirmed and kept.get("yes") is not True:
        return False, (
            "nothing deleted: the user has not said yes to this list. Show it, ask, and run this after they typed yes; "
            "where no hook sees what they type, they run the command in their own terminal"
        )
    found["delete"] = [name for name in found["delete"] if name in shown]  # what the user saw, and still not kept
    try:
        shown_path.unlink()  # one yes is for one list
    except OSError:
        pass
    gone: List[str] = []
    failed: List[str] = []
    changed: List[str] = []
    for relative in found["delete"]:
        path = project_dir / relative
        if _fingerprint(path) != shown[relative]:
            changed.append(relative)
            continue
        try:
            path.unlink()
            gone.append(relative)
        except OSError as exc:
            failed.append(f"{relative} ({exc})")
            continue
        for parent in path.parents:  # a folder that held nothing else goes too
            if parent == project_dir:
                break
            try:
                parent.rmdir()
            except OSError:
                break
    work_record.record(project_dir, "cleanup", deleted=len(gone), kept=len(found["keep"]))
    message = f"{len(gone)} .md files deleted; kept: {', '.join(found['keep']) or 'nothing'}"
    if failed:
        message += f"; could not delete: {'; '.join(failed[:5])}"
    if changed:
        message += f"; {', '.join(changed)} {'was' if len(changed) == 1 else 'were'} changed after the list was shown, so {'it was' if len(changed) == 1 else 'they were'} kept"
    return not failed and not changed, message
