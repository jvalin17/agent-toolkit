#!/usr/bin/env python3
"""Parallel cheap slabs in /pilot-assist: which slabs may be built side by side, and merging them back.

Implementation only; never architecture, review, evaluation or planning. A
script reads the execution plan and decides, so that "this one is simple
enough" is not the agent's own call:

A slab may be handed to a cheap parallel agent only when its plan entry

- lists its exact ``files`` (no folder, no pattern);
- says ``"new_public_interface": false``;
- touches nothing in security, login, the data model or migrations.

Slabs run together only when their file lists do not overlap and none
depends on another (``depends_on``), at most five at a time. Every other
slab is built by the main implementer, one at a time, in plan order.

Each parallel agent works in its own git worktree on its own branch. When a
slab is done the script commits it there (``finish``) and its branch is merged, in plan order; a branch that changed a
file outside the slab's list is refused, and a conflict stops the merging
and leaves everything as it was. A slab whose tests fail is returned: it
goes back to the main implementer and is never handed to a cheap agent
again.

The plan shows a rough token estimate for each slab and in total. It is a
size-based guess to plan with, not a budget: nothing is enforced on it.

A host that cannot spawn agents builds the same schedule one slab at a time.

Standard library only.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_record as work_record

PLAN_RELATIVE = Path(".scratch") / "execution-plan.json"
STATE_RELATIVE = work_record.RECORD_DIR / "slabs.json"
WORKTREES_RELATIVE = Path(".scratch") / "pilot-assist" / "slabs"
BRANCH_PREFIX = "pilot-assist-slab/"
MAX_TOGETHER = 5
CHEAP_MODEL = "cheapest"
MAIN_MODEL = "the main implementer"
# Whole words of a path, where LoginController and login_controller both hold the word "login".
SENSITIVE_WORDS = frozenset(
    "auth authn authz authentication authorization authorisation security login logout session sessions permission "
    "permissions role roles acl crypto cryptography secret secrets password passwords token tokens oauth jwt migration "
    "migrations migrate model models schema schemas entities entity alembic flyway liquibase changelog".split()
)
WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+")
SENSITIVE_SHAPE = re.compile(r"\.sql$|\.prisma$|(?:^|/)[VUR]\d+(?:[._]\d+)*__", re.IGNORECASE)  # the second is a Flyway migration name


def is_sensitive(name: str) -> bool:
    """Whether a file's path says security, login, the data model or migrations."""
    return bool(SENSITIVE_SHAPE.search(name)) or any(word.lower() in SENSITIVE_WORDS for word in WORD.findall(name))
# A guess to plan with: tokens to read a file (about four bytes each), to write a new one, and what every agent spends before it starts.
BYTES_PER_TOKEN = 4
NEW_FILE_TOKENS = 1500
PER_SLAB_TOKENS = 4000
READ_AND_REWRITE = 3


def _git(project_dir: Path, *args: str) -> Tuple[int, str]:
    try:
        done = subprocess.run(["git", *args], cwd=str(project_dir), capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50] or "slab"


def read_slabs(project_dir: Path) -> Tuple[List[dict], str]:
    path = Path(project_dir) / PLAN_RELATIVE
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return [], f"there is no {PLAN_RELATIVE}"
    except ValueError as exc:
        return [], f"{PLAN_RELATIVE} cannot be read as JSON ({exc})"
    slabs = plan.get("slabs") if isinstance(plan, dict) else None
    if not isinstance(slabs, list) or not all(isinstance(slab, dict) and slab.get("name") for slab in slabs):
        return [], f'{PLAN_RELATIVE} must hold a list "slabs" of named slabs'
    names = [str(slab["name"]) for slab in slabs]
    if len(set(_slug(name) for name in names)) != len(names):
        return [], f"{PLAN_RELATIVE}: two slabs have the same name"
    return slabs, ""


def _returned(project_dir: Path) -> List[str]:
    try:
        data = json.loads((Path(project_dir) / STATE_RELATIVE).read_text(encoding="utf-8"))
        run = (work_record._read_run(project_dir) or {}).get("number", 0)
        return [str(name) for name in data.get("returned", [])] if data.get("run") == run else []
    except (OSError, ValueError, AttributeError):
        return []


def why_not_cheap(project_dir: Path, slab: dict) -> List[str]:
    """Why this slab must be built by the main implementer. Empty when a cheap parallel agent may take it."""
    reasons: List[str] = []
    files = slab.get("files")
    if not isinstance(files, list) or not files or not all(isinstance(name, str) and name.strip() for name in files):
        return ["it does not list its exact files"]
    vague = [name for name in files if name.endswith("/") or any(mark in name for mark in "*?[") or (Path(project_dir) / name).is_dir()]
    if vague:
        reasons.append(f"it names a folder or a pattern, not exact files ({', '.join(vague[:3])})")
    if any(Path(name).is_absolute() or ".." in Path(name).parts for name in files):
        reasons.append("it names a file outside the project")
    if slab.get("new_public_interface") is not False:
        reasons.append('it does not say "new_public_interface": false')
    sensitive = [name for name in files if is_sensitive(name)]
    if sensitive:
        reasons.append(f"it touches security, login, the data model or migrations ({', '.join(sensitive[:3])})")
    if str(slab["name"]) in _returned(project_dir):
        reasons.append("a cheap agent already failed its tests on it")
    return reasons


def estimate(project_dir: Path, slab: dict) -> int:
    """A rough count of tokens to build this slab, from the size of the files it names."""
    total = PER_SLAB_TOKENS
    for name in slab.get("files") if isinstance(slab.get("files"), list) else []:
        try:
            total += READ_AND_REWRITE * (Path(project_dir) / str(name)).stat().st_size // BYTES_PER_TOKEN
        except OSError:
            total += NEW_FILE_TOKENS
    return int(total)


def schedule(project_dir: Path) -> dict:
    """The plan's slabs in the order they are built: waves of cheap parallel slabs and single slabs for the main implementer."""
    project_dir = Path(project_dir)
    slabs, problem = read_slabs(project_dir)
    if problem:
        return {"problem": problem, "steps": [], "estimated_tokens": 0}
    names = [str(slab["name"]) for slab in slabs]
    for position, slab in enumerate(slabs):
        for need in slab.get("depends_on") if isinstance(slab.get("depends_on"), list) else []:
            if str(need) not in names:
                return {"problem": f"{PLAN_RELATIVE}: {slab['name']} depends on {need}, which is not a slab of the plan", "steps": [], "estimated_tokens": 0}
            if names.index(str(need)) >= position:
                return {
                    "problem": f"{PLAN_RELATIVE}: {slab['name']} depends on {need}, which comes after it in the plan; put it first",
                    "steps": [], "estimated_tokens": 0,
                }
    steps: List[dict] = []
    wave: List[dict] = []
    built: set = set()

    def close_wave() -> None:
        if wave:
            steps.append({
                "kind": "parallel", "model": CHEAP_MODEL, "slabs": [str(slab["name"]) for slab in wave],
                "estimated_tokens": sum(estimate(project_dir, slab) for slab in wave),
            })
            built.update(str(slab["name"]) for slab in wave)
            wave.clear()

    for slab in slabs:
        name = str(slab["name"])
        reasons = why_not_cheap(project_dir, slab)
        needs = [str(one) for one in slab.get("depends_on", [])] if isinstance(slab.get("depends_on"), list) else []
        if reasons:
            close_wave()
            steps.append({"kind": "main", "model": MAIN_MODEL, "slabs": [name], "why": reasons, "estimated_tokens": estimate(project_dir, slab)})
            built.add(name)
            continue
        files = set(slab["files"])
        clashes = any(files & set(other["files"]) for other in wave) or any(need not in built for need in needs) or len(wave) >= MAX_TOGETHER
        if clashes:
            close_wave()
        wave.append(slab)
    close_wave()
    return {"problem": "", "steps": steps, "estimated_tokens": sum(step["estimated_tokens"] for step in steps), "at_most_together": MAX_TOGETHER}


def _slab(project_dir: Path, name: str) -> Tuple[Optional[dict], str]:
    slabs, problem = read_slabs(project_dir)
    if problem:
        return None, problem
    for slab in slabs:
        if str(slab["name"]) == name or _slug(str(slab["name"])) == _slug(name):
            return slab, ""
    return None, f"the plan has no slab called {name}"


def start(project_dir: Path, name: str) -> Tuple[bool, str]:
    """Give a cheap slab its own worktree and branch. Returns (started, the worktree's path or why not)."""
    project_dir = Path(project_dir)
    slab, problem = _slab(project_dir, name)
    if slab is None:
        return False, problem
    reasons = why_not_cheap(project_dir, slab)
    if reasons:
        return False, f"{slab['name']} is for the main implementer: " + "; ".join(reasons)
    slug = _slug(str(slab["name"]))
    place = project_dir / WORKTREES_RELATIVE / slug
    if place.exists():
        return False, f"{slab['name']} already has a worktree at {place.relative_to(project_dir).as_posix()}"
    place.parent.mkdir(parents=True, exist_ok=True)
    code, output = _git(project_dir, "worktree", "add", "-q", "-b", BRANCH_PREFIX + slug, str(place), "HEAD")
    if code != 0:
        return False, f"the worktree could not be made ({output.splitlines()[-1] if output else 'git failed'})"
    work_record.record(project_dir, "slab_started", slab=str(slab["name"]))
    return True, place.relative_to(project_dir).as_posix()


def finish(project_dir: Path, name: str) -> Tuple[bool, str]:
    """Commit a slab's work in its worktree. The script does it, so a cheap agent never runs git commit (the commit gate would hold it)."""
    project_dir = Path(project_dir)
    slab, problem = _slab(project_dir, name)
    if slab is None:
        return False, problem
    place = project_dir / WORKTREES_RELATIVE / _slug(str(slab["name"]))
    if not place.is_dir():
        return False, f"{slab['name']} has no worktree; start it first (slabs start)"
    changed = [line for line in _git(place, "status", "--porcelain")[1].splitlines() if line]
    if not changed:
        return False, f"{slab['name']}: nothing was changed in its worktree"
    code, output = _git(place, "add", "-A")
    if code == 0:
        code, output = _git(
            place, "-c", "user.name=pilot-assist", "-c", "user.email=pilot-assist@localhost",
            "commit", "-q", "-m", f"Slab: {slab['name']}",
        )
    if code != 0:
        said = next((line.strip() for line in output.splitlines() if line.strip()), "git gave no reason")
        return False, f"{slab['name']}: its work could not be committed ({said})"
    work_record.record(project_dir, "slab_finished", slab=str(slab["name"]))
    files = "1 file" if len(changed) == 1 else f"{len(changed)} files"
    return True, f"{slab['name']} is committed in its worktree ({files}); merge it with slabs merge"


def _remove(project_dir: Path, slug: str) -> None:
    place = project_dir / WORKTREES_RELATIVE / slug
    if place.exists():
        _git(project_dir, "worktree", "remove", "--force", str(place))
    _git(project_dir, "worktree", "prune")  # a folder deleted by hand is still listed, and its branch could not be deleted
    _git(project_dir, "branch", "-D", BRANCH_PREFIX + slug)


def give_back(project_dir: Path, name: str) -> Tuple[bool, str]:
    """A cheap agent failed this slab's tests: drop its work and hand the slab to the main implementer for good."""
    project_dir = Path(project_dir)
    slab, problem = _slab(project_dir, name)
    if slab is None:
        return False, problem
    _remove(project_dir, _slug(str(slab["name"])))
    returned = sorted(set(_returned(project_dir)) | {str(slab["name"])})
    path = project_dir / STATE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"run": (work_record._read_run(project_dir) or {}).get("number", 0), "returned": returned}), encoding="utf-8")
    work_record.record(project_dir, "slab_returned", slab=str(slab["name"]))
    return True, f"{slab['name']} goes back to the main implementer; its worktree and branch are removed"


def merge(project_dir: Path) -> dict:
    """Merge the finished slab branches in plan order. Stops at the first that cannot be merged and changes nothing for it.

    A slab whose branch holds no commit yet is still being built: it waits and holds up no other.
    """
    project_dir = Path(project_dir)
    slabs, problem = read_slabs(project_dir)
    merged: List[str] = []
    waiting: List[str] = []
    if problem:
        return {"merged": merged, "stopped": problem, "waiting": waiting}
    prefix = _git(project_dir, "rev-parse", "--show-prefix")[1].strip()  # "shop/" when the project is a folder of its repository

    def stop(why: str) -> dict:
        return {"merged": merged, "stopped": why, "waiting": waiting}

    for slab in slabs:
        slug = _slug(str(slab["name"]))
        branch = BRANCH_PREFIX + slug
        if _git(project_dir, "rev-parse", "--verify", "-q", branch)[0] != 0:
            continue
        place = project_dir / WORKTREES_RELATIVE / slug
        if place.exists() and _git(place, "status", "--porcelain")[1]:
            waiting.append(str(slab["name"]))  # still being built: `slabs finish` commits it when its agent is done
            continue
        # Without rename detection: a rename shows both names, so a file moved away is seen as changed.
        code, changed = _git(project_dir, "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", f"HEAD...{branch}")
        if code != 0:
            return stop(f"{slab['name']}: its branch cannot be compared ({changed})")
        names = [line for line in changed.splitlines() if line]
        if not names:
            waiting.append(str(slab["name"]))
            continue
        listed = {prefix + str(one) for one in slab.get("files") or []}
        outside = [one[len(prefix):] if one.startswith(prefix) else f"{one} (outside the project)" for one in names if one not in listed]
        if outside:
            return stop(
                f"{slab['name']}: its branch changed files that are not on the slab's list ({', '.join(outside[:5])}); "
                "the slab goes back to the main implementer (slabs return)"
            )
        before = _git(project_dir, "rev-parse", "HEAD")[1].strip()
        code, output = _git(
            project_dir, "-c", "user.name=pilot-assist", "-c", "user.email=pilot-assist@localhost",
            "merge", "--no-ff", "--no-edit", "-m", f"Merge slab: {slab['name']}", branch,
        )
        if code != 0:
            conflict = bool(_git(project_dir, "diff", "--name-only", "--diff-filter=U")[1])
            if _git(project_dir, "rev-parse", "-q", "--verify", "MERGE_HEAD")[0] == 0:
                _git(project_dir, "merge", "--abort")
            if conflict:
                return stop(
                    f"{slab['name']}: its branch conflicts with what is already merged; nothing was changed. "
                    "Stop and tell the user, or hand the slab to the main implementer (slabs return)"
                )
            said = next((line.strip() for line in output.splitlines() if line.strip()), "git gave no reason")
            return stop(
                f"{slab['name']}: git would not merge its branch ({said}). Nothing was changed and the slab's work is kept on its branch. "
                "Changes in the project that are not committed are the usual cause: commit them or put them aside, then merge again"
            )
        _remove(project_dir, slug)
        merged.append(str(slab["name"]))
        work_record.record(project_dir, "slab_merged", slab=str(slab["name"]), before=before)  # the code check counts from here
    return {"merged": merged, "stopped": "", "waiting": waiting}
