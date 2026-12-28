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

Each parallel agent works in its own git worktree on its own branch, which
starts from the project as it is now, uncommitted work included. When a slab
is done the script commits it there (``finish``), and ``merge`` brings the
finished slabs in, in plan order, as changes that are not committed: they go
through precommit, the commit gate and the user's own yes like every other
line of the run, and the script never commits on the user's branch. A branch
that changed a file outside the slab's list is refused, and a conflict stops
the merging and leaves everything as it was. A slab whose tests fail is returned: it
goes back to the main implementer and is never handed to a cheap agent
again.

The plan shows a rough token estimate for each slab and in total. It is a
size-based guess to plan with, not a budget: nothing is enforced on it.

A host that cannot spawn agents builds the same schedule one slab at a time.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from project_files import agents_file
import pilot_assist_record as work_record

PLAN_RELATIVE = Path(".scratch") / "execution-plan.json"
STATE_RELATIVE = work_record.RECORD_DIR / "slabs.json"
WORKTREES_RELATIVE = Path(".scratch") / "pilot-assist" / "slabs"
BRANCH_PREFIX = "pilot-assist-slab/"
BASE_PREFIX = "refs/pilot-assist/slab-base/"  # what each slab started from
# The script's own commits are only a place to keep a slab: the project's git hooks and signing belong to the real commit.
OWN_COMMIT = (
    "-c", "user.name=pilot-assist", "-c", "user.email=pilot-assist@localhost", "-c", "commit.gpgsign=false",
    "-c", f"core.hooksPath={os.devnull}",
)
NOT_THE_PROJECTS = (".scratch", ".session", ".gates")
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


def _git(project_dir: Path, *args: str, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", *args], cwd=str(project_dir), capture_output=True, text=True, errors="replace", timeout=120,
            env={**os.environ, **env} if env else None,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50] or "slab"


def read_slabs(project_dir: Path) -> Tuple[List[dict], str]:
    path = agents_file(project_dir, PLAN_RELATIVE)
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
    for slab in slabs:
        if slab.get("depends_on") is not None and not isinstance(slab["depends_on"], list):
            return [], f'{PLAN_RELATIVE}: "depends_on" of {slab["name"]} must be a list of slab names'
        if isinstance(slab.get("files"), list):  # "./cart/total.py" and "cart/total.py" are one file
            slab["files"] = [re.sub(r"^(?:\./+)+", "", one) if isinstance(one, str) else one for one in slab["files"]]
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


def _work_so_far(project_dir: Path) -> Tuple[str, str]:
    """(a commit holding the project as it is now, why there is none). It is on no branch and the user's index is not touched.

    A slab that builds on an earlier one must see it, and what was merged or written since the last commit is not in HEAD.
    """
    code, head = _git(project_dir, "rev-parse", "--verify", "-q", "HEAD")
    if code != 0:
        return "", "the project has no commit yet; make the first commit before slabs are built side by side"
    with tempfile.TemporaryDirectory() as folder:
        own_index = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        code, output = _git(project_dir, "read-tree", "HEAD", env=own_index)
        if code == 0:
            code, output = _git(project_dir, "add", "-A", "--", ":/", env=own_index)
        if code == 0:  # the toolkit's own folders go back to what HEAD holds of them, usually nothing
            code, output = _git(project_dir, "reset", "-q", "HEAD", "--", *NOT_THE_PROJECTS, env=own_index)
        if code == 0:
            code, output = _git(project_dir, "write-tree", env=own_index)
    if code != 0:
        return "", output.splitlines()[-1] if output else "git failed"
    tree = output.splitlines()[-1]
    if tree == _git(project_dir, "rev-parse", "HEAD^{tree}")[1]:
        return head, ""
    code, commit = _git(project_dir, *OWN_COMMIT, "commit-tree", tree, "-p", "HEAD", "-m", "The project when the slab was started")
    return (commit, "") if code == 0 else ("", commit)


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
    base, problem = _work_so_far(project_dir)
    if not base:
        return False, f"the worktree could not be made ({problem})"
    place.parent.mkdir(parents=True, exist_ok=True)
    code, output = _git(project_dir, "worktree", "add", "-q", "-b", BRANCH_PREFIX + slug, str(place), base)
    if code == 0:
        code, output = _git(project_dir, "update-ref", BASE_PREFIX + slug, base)
    if code != 0:
        return False, f"the worktree could not be made ({output.splitlines()[-1] if output else 'git failed'})"
    work_record.record(project_dir, "slab_started", slab=str(slab["name"]))
    try:
        import pilot_assist_review

        pilot_assist_review.freeze_if_due(project_dir)  # the first source is about to be written, in the worktree
    except Exception:  # noqa: BLE001 — the first edit in the project freezes it then
        pass
    return True, place.relative_to(project_dir).as_posix()


def _is_its_worktree(place: Path, branch: str) -> bool:
    """Whether this folder is the slab's own worktree. In any other folder git would answer for the project around it."""
    code, top = _git(place, "rev-parse", "--show-toplevel")
    return code == 0 and os.path.realpath(top) == os.path.realpath(place) and _git(place, "symbolic-ref", "--short", "-q", "HEAD")[1] == branch


def _ignored(project_dir: Path, place: Path, slab: dict) -> List[str]:
    """Files on the slab's list that are there and that git ignores: a commit would leave them out and removing the worktree lose them."""
    prefix = _git(project_dir, "rev-parse", "--show-prefix")[1].strip()
    names = [prefix + str(one) for one in slab.get("files") or []]
    return [
        name[len(prefix):] for name in names
        if (place / name).exists() and _git(place, "ls-files", "--error-unmatch", "--", name)[0] != 0
        and _git(place, "check-ignore", "-q", "--", name)[0] == 0
    ]


def _in_the_worktree(project_dir: Path, place: Path, slab: dict) -> Tuple[List[str], List[str], List[str]]:
    """What was changed in a slab's worktree: (files on its list, code off it, anything else off it), from the repository's top."""
    prefix = _git(project_dir, "rev-parse", "--show-prefix")[1].strip()
    listed = {prefix + str(one) for one in slab.get("files") or []}
    from pilot_assist_code_check import CODE

    try:
        done = subprocess.run(
            ["git", "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"], cwd=str(place), capture_output=True, timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return [], [], []
    ours: List[str] = []
    code: List[str] = []
    rest: List[str] = []
    for row in done.stdout.decode("utf-8", errors="replace").split("\0"):
        state, name = row[:2], row[3:]
        if not name or name[len(prefix):].split("/")[0] in NOT_THE_PROJECTS or name.split("/")[0] in NOT_THE_PROJECTS:
            continue
        # A file git knows was changed by somebody; a new one that is no code is what a test run leaves behind.
        (ours if name in listed else code if state != "??" or name.endswith(CODE) else rest).append(name)
    return ours, code, rest


def _names(names: List[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def drop_empty(project_dir: Path) -> None:
    """At the end of a run: remove the worktrees nothing was done in. One that holds anything at all stays."""
    project_dir = Path(project_dir)
    folder = project_dir / WORKTREES_RELATIVE
    for place in sorted(folder.iterdir()) if folder.is_dir() else []:
        slug = place.name
        if not place.is_dir() or not _is_its_worktree(place, BRANCH_PREFIX + slug):
            continue
        clean = _git(place, "status", "--porcelain", "--ignored") == (0, "")
        if clean and _git(place, "rev-list", "--count", f"{BASE_PREFIX}{slug}..HEAD") == (0, "0"):
            _remove(project_dir, slug)


def never_brought_in(project_dir: Path) -> List[str]:
    """Slabs whose work is still on its own branch."""
    code, output = _git(project_dir, "for-each-ref", "--format=%(refname:short)", "refs/heads/" + BRANCH_PREFIX)
    return [line[len(BRANCH_PREFIX):] for line in output.splitlines() if line.startswith(BRANCH_PREFIX)] if code == 0 else []


def finish(project_dir: Path, name: str) -> Tuple[bool, str]:
    """Commit a slab's work in its worktree. The script does it, so a cheap agent never runs git commit (the commit gate would hold it)."""
    project_dir = Path(project_dir)
    slab, problem = _slab(project_dir, name)
    if slab is None:
        return False, problem
    slug = _slug(str(slab["name"]))
    place = project_dir / WORKTREES_RELATIVE / slug
    if not place.is_dir():
        return False, f"{slab['name']} has no worktree; start it first (slabs start)"
    if not _is_its_worktree(place, BRANCH_PREFIX + slug):
        return False, f"{place.relative_to(project_dir).as_posix()} is not the slab's own worktree; nothing was committed. Run slabs return, then build the slab yourself"
    left_out = _ignored(project_dir, place, slab)
    if left_out:
        return False, (
            f"{slab['name']}: git ignores {', '.join(left_out[:5])}, so it would not come across; nothing was committed. "
            "Such a slab is for the main implementer (slabs return)"
        )
    changed, off_list, left_behind = _in_the_worktree(project_dir, place, slab)
    if off_list:
        return False, (
            f"{slab['name']}: {_names(off_list)} {'is' if len(off_list) == 1 else 'are'} not on the slab's list; nothing was committed. "
            "Undo that change in the worktree and run this again, or build the slab yourself (slabs return)"
        )
    if not changed:
        if _git(place, "rev-list", "--count", f"{BASE_PREFIX}{slug}..HEAD")[1] not in ("", "0"):
            return True, f"{slab['name']} is already committed in its worktree; merge it with slabs merge"
        return False, f"{slab['name']}: nothing was changed in its worktree"
    code, output = _git(place, "--literal-pathspecs", "add", "-A", "--", *changed)
    if code == 0:
        code, output = _git(place, *OWN_COMMIT, "commit", "-q", "-m", f"Slab: {slab['name']}")
    if code != 0:
        said = next((line.strip() for line in output.splitlines() if line.strip()), "git gave no reason")
        return False, f"{slab['name']}: its work could not be committed ({said})"
    work_record.record(project_dir, "slab_finished", slab=str(slab["name"]))
    files = "1 file" if len(changed) == 1 else f"{len(changed)} files"
    left = f". Not on its list and left out: {_names(left_behind)}" if left_behind else ""
    return True, f"{slab['name']} is committed in its worktree ({files}); merge it with slabs merge{left}"


def _remove(project_dir: Path, slug: str) -> None:
    place = project_dir / WORKTREES_RELATIVE / slug
    if place.exists():
        _git(project_dir, "worktree", "remove", "--force", str(place))
    _git(project_dir, "worktree", "prune")  # a folder deleted by hand is still listed, and its branch could not be deleted
    _git(project_dir, "branch", "-D", BRANCH_PREFIX + slug)
    _git(project_dir, "update-ref", "-d", BASE_PREFIX + slug)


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


def _bring_in(project_dir: Path, base: str, branch: str) -> Tuple[bool, str]:
    """Put what the branch changed since ``base`` into the project's files, all of it or nothing. The index and HEAD stay as they are."""
    top = Path(_git(project_dir, "rev-parse", "--show-toplevel")[1])
    with tempfile.TemporaryDirectory() as folder:
        patch = str(Path(folder) / "slab.patch")
        code, output = _git(
            project_dir, "diff", "--binary", "--full-index", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv",
            "--src-prefix=a/", "--dst-prefix=b/", f"--output={patch}", base, branch,
        )
        if code != 0:
            return False, output
        apply = ("apply", "--whitespace=nowarn", "-p1")
        code, output = _git(top, *apply, patch)
        if code != 0 and _git(top, *apply, "--check", "-R", patch)[0] == 0:
            return True, ""  # it is in already: an earlier merge was stopped before it could clean up
    return code == 0, output


def _carry_seen_edits(project_dir: Path, place: Path, names: List[str], prefix: str) -> None:
    """The hooks saw the slab's edits in its worktree; note them for the same files in the project.

    Only a file that still is what the hooks saw is noted, so one changed through the shell stays unseen.
    """
    try:
        import gate_integrity

        seen = gate_integrity.seen_file_hashes(project_dir)
        for name in names:
            there, here = place / name, project_dir / name[len(prefix):]
            known = seen.get(os.path.realpath(there))
            if known and known == gate_integrity._file_hash(there):
                gate_integrity.record_seen_file(project_dir, str(here.resolve()))
    except Exception:  # noqa: BLE001 — not noted is the stricter outcome: the gate check then names the file
        pass


def merge(project_dir: Path) -> dict:
    """Bring the finished slabs into the project, in plan order, as uncommitted changes. Stops at the first that does not fit and changes nothing for it.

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
        branch, base = BRANCH_PREFIX + slug, BASE_PREFIX + slug
        if _git(project_dir, "rev-parse", "--verify", "-q", branch)[0] != 0:
            continue
        place = project_dir / WORKTREES_RELATIVE / slug
        if place.exists() and any(_in_the_worktree(project_dir, place, slab)[:2]):
            waiting.append(str(slab["name"]))  # still being built: `slabs finish` commits it when its agent is done
            continue
        # Without rename detection: a rename shows both names, so a file moved away is seen as changed.
        code, changed = _git(project_dir, "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", base, branch)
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
        fits, output = _bring_in(project_dir, base, branch)
        if not fits:
            said = next((line.strip() for line in output.splitlines() if line.strip()), "git gave no reason")
            return stop(
                f"{slab['name']}: its branch conflicts with what is in the project now ({said}); nothing was changed and the slab's work "
                "is kept on its branch. Stop and tell the user, or hand the slab to the main implementer (slabs return)"
            )
        _carry_seen_edits(project_dir, place, names, prefix)
        for one in names:  # written in the worktree, where no hook counts it as work on the project
            work_record.record_edit(project_dir, str(project_dir / one[len(prefix):]))
        work_record.record(project_dir, "slab_merged", slab=str(slab["name"]))
        _remove(project_dir, slug)
        merged.append(str(slab["name"]))
    return {"merged": merged, "stopped": "", "waiting": waiting}
