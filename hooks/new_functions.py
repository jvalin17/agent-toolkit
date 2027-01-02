"""New functions that no test names, found while the code is written and not only at the commit.

The rule is the one /precommit has (compliance_diff): what is refused here would
be refused there too. Here every test of the project counts, not only those of
the same change. Standard library only.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Collection, Dict, Iterable, List, Tuple

from compliance_diff import NOT_A_WORD, untested_functions
from languages import is_test_path, language_for, read_code

MAX_FILE_BYTES = 1_000_000
MAX_WALKED = 20_000
GIT_SECONDS = 10
MAX_NAMED = 8
NOT_THE_PROJECTS = frozenset({"node_modules", "venv", "env", "site-packages", "vendor", "target", "build", "dist", "__pycache__"})

Found = List[Tuple[str, str]]  # (file, function)


def text_after(before: str, edits: Iterable[dict]) -> str:
    """The file as these edits leave it. An edit whose old text is not there counts as text at the end."""
    text = before
    for edit in edits:
        old = next((edit[key] for key in ("old_string", "old_str", "oldString") if isinstance(edit.get(key), str)), "")
        new = next((edit[key] for key in ("new_string", "new_str", "newString") if isinstance(edit.get(key), str)), "")
        if old and old in text:
            text = text.replace(old, new, -1 if edit.get("replace_all") or edit.get("replaceAll") else 1)
        else:
            text += "\n" + new
    return text


def _as_diff(relative: str, before: str, after: str) -> str:
    """A whole file as a change: a function that was there before is then not a new one."""
    lines = [f"diff --git a/{relative} b/{relative}"]
    lines += ["-" + line for line in before.splitlines()]
    lines += ["+" + line for line in after.splitlines()]
    return "\n".join(lines) + "\n"


def _git(project: Path, *words: str) -> str:
    """What git says; "" when there is no repository, no commit yet, or no answer in time."""
    try:
        done = subprocess.run(["git", "-c", "core.quotePath=false", *words], cwd=project, capture_output=True, timeout=GIT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def _files_of(project: Path) -> List[str]:
    listed = _git(project, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    return sorted({name for name in listed.split("\0") if name}) or _walked(project)


def _walked(project: Path) -> List[str]:
    """Every file on disk but those of installed packages: no git, tests git ignores, a repository inside this one."""
    found: List[str] = []
    for folder, below, names in os.walk(project):
        below[:] = [name for name in below if name not in NOT_THE_PROJECTS and not name.startswith(".")]
        found += [(Path(folder) / name).relative_to(project).as_posix() for name in names]
        if len(found) > MAX_WALKED:
            break
    return found


def _read(path: Path) -> str:
    try:
        return (read_code(path) or "") if path.stat().st_size <= MAX_FILE_BYTES else ""
    except OSError:
        return ""


def _squashed(text: str) -> str:
    return NOT_A_WORD.sub("", text).lower()


def _tests_that_may_name(names: Iterable[str], project: Path, but_not: str, files: Iterable[str]) -> str:
    """The project's tests in which one of these names stands, as a change that adds them."""
    wanted = [_squashed(name) for name in names]
    parts = []
    for relative in files:
        language = language_for(relative)
        if relative == but_not or not (is_test_path(relative) or (language is not None and language.inline_tests is not None)):
            continue
        text = _read(project / relative)
        squashed = _squashed(text)
        if any(name in squashed for name in wanted):
            parts.append(_as_diff(relative, "", text))
    return "".join(parts)


def without_a_test(diff: str, project: Path, but_not: str = "", known: Collection[str] = ()) -> Found:
    """The new functions of this change that no test names, in it or in the project; those ``known`` are left out."""
    found = [one for one in untested_functions(diff) if key(one) not in known]
    if not found:
        return []
    for files in (_files_of, _walked):  # the slow look at the whole disk only before a function is named
        tests = _tests_that_may_name({name for _file, name in found}, project, but_not, files(project))
        found = list(dict.fromkeys(untested_functions(diff + tests, among=set(found))))
        if not found:
            break
    return found


def key(one: Tuple[str, str]) -> str:
    return f"{one[0]}:{one[1]}"


def adds_functions(relative: str, before: str, after: str) -> bool:
    return bool(untested_functions(_as_diff(relative, before, after)))


def in_an_edit(relative: str, before: str, after: str, project: Path) -> Found:
    return without_a_test(_as_diff(relative, before, after), project, but_not=relative)


def _repositories(project: Path) -> List[str]:
    """Where to ask git: the project ("") and each repository right inside it ("code/"), ignored or not."""
    inside = _git(project, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    inside += _git(project, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z")
    names = {name.rstrip("/") for name in inside.split("\0") if name}
    return ["", *(f"{name}/" for name in sorted(names) if Path(name).name not in NOT_THE_PROJECTS and (project / name / ".git").exists())]


def _uncommitted(project: Path) -> str:
    return "".join(_uncommitted_in(project, inside) for inside in _repositories(project))


def _uncommitted_in(project: Path, inside: str) -> str:
    folder = project / inside
    diff = _git(folder, "diff", "HEAD", "--unified=0", "--relative", "--no-ext-diff", "--no-color", f"--src-prefix=a/{inside}", f"--dst-prefix=b/{inside}")
    new = _git(folder, "ls-files", "--others", "--exclude-standard", "-z")
    if not diff and not _git(folder, "rev-parse", "--verify", "-q", "HEAD"):  # no commit yet: every file is new
        new = _git(folder, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    for relative in sorted({name for name in new.split("\0") if name}):
        if language_for(relative) is not None:
            diff += _as_diff(inside + relative, "", _read(folder / relative))
    return diff


def already_there(project: Path) -> List[str]:
    """Uncommitted functions without a test beside them, to be left out later: this session did not write them."""
    return [key(one) for one in untested_functions(_uncommitted(project))]


def in_the_working_tree(project: Path, known: Collection[str] = ()) -> Found:
    """The same for everything that is not committed yet, whatever wrote it."""
    return without_a_test(_uncommitted(project), project, known=known)


def named(found: Found) -> str:
    """`total` and `add_tax` in app/prices.py, for a message."""
    by_file: Dict[str, List[str]] = {}
    for relative, name in found[:MAX_NAMED]:
        by_file.setdefault(relative, []).append(f"`{name}`")
    more = f" and {len(found) - MAX_NAMED} more" if len(found) > MAX_NAMED else ""
    return "; ".join(f"{', '.join(names)} in {relative}" for relative, names in by_file.items()) + more
