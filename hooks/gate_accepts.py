"""What the gate integrity check accepts by itself, so that the user is asked only about what needs a person.

Two things look like a gate that was got round and are not:

  * the toolkit was updated during the run: its files are those of a commit that
    came from its server, not older than the one the run started with.
  * the work of others came in: commits fetched from a server, and a merge whose
    result is exactly what git makes of its two sides by itself.

Each is checked against git, file by file. Whatever does not fit is reported as
before: a line added to a merge, a merge that drops a side, a gate file changed
by hand, a commit that was pushed from here. When git gives no answer, nothing
is accepted. Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import gate_integrity as record

OUR_PUSH = "update by push"
REFLOG_LINES = "50"


def _lines(text: Optional[str]) -> List[str]:
    return [line for line in (text or "").splitlines() if line.strip()]


def _contained(folder: Path, commit: str, tips: List[str]) -> bool:
    """Every commit up to this one is in the history of these tips."""
    if not commit or not tips:
        return False
    return record._git(folder, "rev-list", "-n", "1", commit, *(f"^{tip}" for tip in tips)) == ""


def fetched_tips(folder: Path, unlogged: bool = False) -> List[str]:
    """Commits that came from a server. A branch there that was last moved by a push from here says nothing about others.

    ``unlogged``: also a branch whose moves git did not log (it is as the clone left it).
    """
    tips: List[str] = []
    for line in _lines(record._git(folder, "for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)", "refs/remotes")):
        name, commit, points_to = (line.split("\t") + ["", ""])[:3]
        if points_to:
            continue
        moves = [move.partition("\t") for move in _lines(record._git(folder, "log", "-g", "-n", REFLOG_LINES, "--format=%H%x09%gs", name, "--"))]
        if not moves and unlogged:
            tips.append(commit)
        tips += [moved_to for moved_to, _tab, how in moves if how and not how.startswith(OUR_PUSH)]
    return list(dict.fromkeys(tips))


def _tree(folder: Path, commit: str) -> Dict[str, str]:
    """path -> blob, for the files below ``folder``."""
    found = {}
    for entry in (record._git(folder, "ls-tree", "-r", "-z", commit) or "").split("\0"):
        kind, _tab, path = entry.partition("\t")
        if path:
            found[path] = kind.split()[2]
    return found


def _blobs_now(folder: Path, paths: List[str]) -> Dict[str, str]:
    """path -> blob of the file as it is on disk; "" when it is not there, no entry when git does not say."""
    there = [path for path in paths if (folder / path).is_file()]
    found = {path: "" for path in paths if not os.path.lexists(folder / path)}
    hashed = _lines(record._git(folder, "hash-object", "--", *there)) if there else []
    if len(hashed) == len(there):
        found.update(zip(there, hashed))
    return found


# --- The toolkit was updated --------------------------------------------------


def toolkit_commit(toolkit_dir: Path) -> str:
    """The commit the toolkit is at; "" when its folder is not a repository of its own."""
    top = (record._git(toolkit_dir, "rev-parse", "--show-toplevel") or "").strip()
    if not top or os.path.realpath(top) != os.path.realpath(str(toolkit_dir)):
        return ""
    return (record._git(toolkit_dir, "rev-parse", "HEAD") or "").strip()


def updated_files(baseline: dict, toolkit_dir: Path, paths: List[str]) -> Set[str]:
    """Those of these changed gate files that are as an official, not older, version of the toolkit has them."""
    inside = {path: os.path.relpath(path, str(toolkit_dir)) for path in paths}
    inside = {path: relative for path, relative in inside.items() if not relative.startswith("..")}
    now = toolkit_commit(toolkit_dir) if inside else ""
    started = baseline.get("toolkit", "")
    if not now or now == started or not _contained(toolkit_dir, now, fetched_tips(toolkit_dir, unlogged=True)):
        return set()
    if started and not _contained(toolkit_dir, started, [now]):
        return set()
    official, on_disk = _tree(toolkit_dir, now), _blobs_now(toolkit_dir, sorted(inside.values()))
    return {path for path, relative in inside.items() if relative in on_disk and on_disk[relative] == official.get(relative, "")}


# --- The work of others came in -----------------------------------------------


def _merged_by_git(folder: Path, first: str, second: str) -> Tuple[str, bool]:
    """(the tree git makes of these two sides by itself, without a conflict). ("", False) when this git cannot say."""
    try:
        done = record._run_git(folder, "merge-tree", "--write-tree", "--no-messages", first, second)
    except record.GitFailed:
        return "", False
    lines = _lines(done.stdout)
    return (lines[0], done.returncode == 0) if done.returncode in (0, 1) and lines else ("", False)


def _parents(folder: Path, commit: str) -> List[str]:
    return (record._git(folder, "rev-list", "--parents", "-n", "1", commit) or "").split()[1:]


def is_plain_merge(folder: Path, commit: str) -> bool:
    """A merge that holds exactly what git makes of its two sides. What is in the sides is judged commit by commit."""
    parents = _parents(folder, commit)
    if len(parents) != 2:
        return False
    tree, clean = _merged_by_git(folder, *parents)
    return clean and tree == (record._git(folder, "rev-parse", f"{commit}^{{tree}}") or "").strip()


def _content_hash(folder: Path, blob: str) -> str:
    if not blob:
        return ""
    try:
        done = subprocess.run(["git", "cat-file", "blob", blob], cwd=folder, capture_output=True, timeout=record.GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return "?"
    return hashlib.sha256(done.stdout).hexdigest() if done.returncode == 0 else "?"


def brought_in(baseline: dict, project: Path, paths: List[str]) -> Tuple[Set[str], Set[str]]:
    """Which of these files are as the work of others left them: (the run did not touch them, the run only edited them in the open).

    The second set is larger: git may have merged their change into a file the
    run had changed with the Edit tool. A file the run had changed in another
    way before the merge is in neither.
    """
    head = baseline.get("head", "")
    if not paths or head in ("", record.UNBORN):
        return set(), set()
    new = set(_lines(record._git(project, "rev-list", "HEAD", f"^{head}")))
    tips = [*fetched_tips(project), *(baseline.get("known") or [])]
    came = [tip for tip in tips if tip in new]
    if not came:
        return set(), set()
    at_start, now = _tree(project, head), _blobs_now(project, paths)
    untouched: Dict[str, Set[str]] = {path: set() for path in paths}
    for tip in came:
        tree = _tree(project, tip)
        for path in paths:
            if tree.get(path, "") != at_start.get(path, ""):
                untouched[path].add(tree.get(path, ""))
    in_the_open = {path: set(blobs) for path, blobs in untouched.items()}
    edited: Dict[str, Set[str]] = {}
    for entry in record.read_lines(project, record.SEEN_RELATIVE):
        edited.setdefault(entry.get("path", ""), set()).add(entry.get("sha", ""))

    for commit in _lines(record._git(project, "rev-list", "--topo-order", "--reverse", "--merges", "HEAD", f"^{head}")):
        parents = _parents(project, commit)
        if len(parents) != 2 or not _contained(project, parents[1], tips):
            continue
        merged, _clean = _merged_by_git(project, *parents)
        if not merged:
            continue
        ours, result = _tree(project, parents[0]), _tree(project, merged)
        for path in paths:
            before, after = ours.get(path, ""), result.get(path, "")
            if before == after:
                continue
            if before == at_start.get(path, "") or before in untouched[path]:
                untouched[path].add(after)
                in_the_open[path].add(after)
            elif before in in_the_open[path] or _content_hash(project, before) in {
                *edited.get(os.path.realpath(str(project / path)), ()), baseline.get("dirty", {}).get(path, "-"),
            }:
                in_the_open[path].add(after)
    return (
        {path for path in paths if path in now and now[path] in untouched[path]},
        {path for path in paths if path in now and now[path] in in_the_open[path]},
    )
