#!/usr/bin/env python3
"""The optional clean-up at the end of a /pilot-assist run: delete the project's Markdown files, keep the project state.

A run leaves notes behind: requirement and architecture documents, plans,
reports, decision logs, handoffs. When the user wants a clean project, this
deletes every ``.md`` file in it except ``project-state.md``, ``README.md``,
``CLAUDE.md`` and ``AGENTS.md``.

It is the user's choice each time, never the agent's:

- with no ``--yes`` it only lists what would be deleted and what is kept;
- it deletes only after the user has seen that list and said yes;
- a hands-off run never deletes.

What is left alone: the files named in ``"cleanup_keep"`` in gates.json
(the four above when left out; a file name, kept wherever it is, or a path), hidden
folders (``.git``, ``.claude``, ``.github``, ``.scratch`` ...: tool
settings live there), dependency and build folders, and links. It refuses
to run in the toolkit's own repository, whose skills are Markdown files.

A file git tracks can be brought back from git until the deletion is
committed. A file git never tracked is gone for good; the list says which
is which.

Standard library only.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import List, Tuple

import pilot_assist_record as work_record

CONFIG_KEEP = "cleanup_keep"
STATE_FILE = "project-state.md"
# The project state, the page people read first, and the rules the coding tools read.
DEFAULT_KEEP = (STATE_FILE, "README.md", "CLAUDE.md", "AGENTS.md")
SKIPPED_FOLDERS = frozenset({"node_modules", "vendor", "venv", "env", "dist", "build", "target", "__pycache__", "site-packages", "Pods"})
MAX_LISTED = 200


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


def is_the_toolkit(project_dir: Path) -> bool:
    project_dir = Path(project_dir)
    return (project_dir / "skills" / "pilot-assist" / "SKILL.md").is_file() and (project_dir / "hooks" / "finalize_report.py").is_file()


def _tracked(project_dir: Path) -> set:
    try:
        done = subprocess.run(
            ["git", "-c", "core.quotepath=off", "ls-files", "-z"], cwd=str(project_dir), capture_output=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    return {name for name in done.stdout.decode("utf-8", errors="replace").split("\0") if name} if done.returncode == 0 else set()


def plan(project_dir: Path) -> dict:
    """What the clean-up would delete and what it keeps. Nothing is changed."""
    project_dir = Path(project_dir).resolve()
    if is_the_toolkit(project_dir):
        return {"refused": "this is the toolkit's own repository: its skills are Markdown files", "delete": [], "keep": [], "untracked": []}
    keep = _kept_names(project_dir)
    delete: List[str] = []
    kept: List[str] = []
    for folder, folders, files in os.walk(project_dir, followlinks=False):
        folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in SKIPPED_FOLDERS)
        for name in sorted(files):
            path = Path(folder) / name
            if not name.lower().endswith(".md") or path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(project_dir).as_posix()
            if any(relative == one or name == one for one in keep):
                kept.append(relative)
            else:
                delete.append(relative)
    tracked = _tracked(project_dir)
    return {"refused": "", "delete": delete, "keep": kept, "untracked": [name for name in delete if name not in tracked]}


def describe(found: dict) -> str:
    """The list the user sees before they say yes."""
    if found["refused"]:
        return f"Nothing is deleted: {found['refused']}.\n"
    if not found["delete"]:
        return "Nothing to delete: the project has no .md file besides what is kept.\n"
    gone_for_good = set(found["untracked"])
    lines = [f"The clean-up would delete {len(found['delete'])} .md files:"]
    lines += [f"  {name}" + ("   (not in git: gone for good)" if name in gone_for_good else "") for name in found["delete"][:MAX_LISTED]]
    if len(found["delete"]) > MAX_LISTED:
        lines.append(f"  and {len(found['delete']) - MAX_LISTED} more")
    lines.append(f"Kept: {', '.join(found['keep']) or 'nothing'}")
    lines.append(
        f"{len(found['delete']) - len(gone_for_good)} are in git and can be brought back until the deletion is committed; "
        f"{len(gone_for_good)} are not in git and cannot."
    )
    lines.append("Nothing is deleted yet. Delete them only after the user says yes: atk.py pilot-assist cleanup --yes")
    return "\n".join(lines) + "\n"


def delete(project_dir: Path) -> Tuple[bool, str]:
    """Delete what ``plan`` lists. Returns (done, what happened)."""
    project_dir = Path(project_dir).resolve()
    found = plan(project_dir)
    if found["refused"]:
        return False, f"nothing deleted: {found['refused']}"
    try:
        from pilot_assist_state import read_state

        if (read_state(project_dir) or {}).get("auto") is True:
            return False, "nothing deleted: this run is hands-off, and the clean-up needs the user's yes"
    except Exception:  # noqa: BLE001
        pass
    gone: List[str] = []
    failed: List[str] = []
    for relative in found["delete"]:
        path = project_dir / relative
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
    return not failed, message
