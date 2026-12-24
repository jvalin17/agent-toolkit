"""The requirement list of a /pilot-assist run, and whether each requirement has a test.

Two files. The agent writes the list, ``.scratch/pilot-assist/requirements.json``::

    {"feature": "invoice-export",
     "requirements": [{"id": "REQ-1", "text": "Export the visible invoices as CSV"}]}

The hooks keep their own copy under ``.session/`` (which the agent cannot
write) and merge the agent's list into it: an ID that disappears from the
agent's list is not forgotten, it is marked removed and shown to the user.

At precommit every requirement still on the list must have at least one test
that carries its ID: a comment or marker such as ``# REQ-1`` inside the test.
A requirement with no such test blocks. Whether the tests pass is decided by
precommit's own run of the test command, not here.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_record as work_record

AGENT_LIST_RELATIVE = Path(".scratch") / "pilot-assist" / "requirements.json"
KEPT_LIST_RELATIVE = work_record.KEPT_REQUIREMENTS_RELATIVE
# One fixed shape, so a string that happens to look like an ID ("UTF-8") can never be one.
REQUIREMENT_ID = re.compile(r"REQ-[A-Z]{0,3}\d{1,4}")
MAX_REQUIREMENTS = 300
MAX_TEXT_CHARS = 300
MAX_TEST_FILE_BYTES = 1_000_000
GIT_TIMEOUT_SECONDS = 10
# Never searched, whatever git says: the toolkit's own folders and installed packages.
SKIPPED_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", ".tox", ".session", ".gates", ".scratch", "reports"})
PYTHON_TEST = re.compile(r"^(\s*)(?:async\s+)?def\s+(test\w*)\s*\(")
PYTHON_TEST_CLASS = re.compile(r"^(\s*)class\s+(Test\w*)\b")
PYTHON_DEF_OR_CLASS = re.compile(r"^(\s*)(?:(?:async\s+)?def|class)\s+\w+")
PYTHON_TEST_FILE = re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$")
# How far above a test a comment or decorator may start and still belong to it.
LINES_ABOVE_A_TEST = 12
# Where a test starts in the other languages, by file ending. A tag counts on
# that line, in the comment lines just above it, or after it (inside the test).
TEST_STARTS = {
    (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"): re.compile(r"(?<![\w.])(?:it|test)(?:\.\w+)*\s*\("),
    (".go",): re.compile(r"^\s*func\s+Test\w*\s*\("),
    (".rs",): re.compile(r"#\[(?:\w+::)?test\b|^\s*(?:async\s+)?fn\s+test\w*"),
    (".java", ".kt", ".scala"): re.compile(r"@(?:Test|ParameterizedTest)\b"),
    (".cs",): re.compile(r"\[(?:Fact|Theory|Test|TestMethod)\b"),
    (".rb",): re.compile(r"^\s*(?:it|specify|test)\s+['\"]|^\s*def\s+test_\w+"),
    (".php",): re.compile(r"function\s+test\w*\s*\(|@test\b"),
    (".swift",): re.compile(r"func\s+test\w*\s*\("),
}
# Test file names of the other languages that ``strict_mode.is_test_file`` does not know.
OTHER_TEST_FILE = re.compile(
    r"(?:_test\.(?:go|rb|rs)|_spec\.rb|\.(?:test|spec)\.[cm]?[jt]sx?|Tests?\.(?:java|kt|scala|cs|php|swift))$|(?:^|/)spec/"
)
COMMENT_STARTS = ("//", "#", "/*", "*", "--", "@", "[")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clip(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_TEXT_CHARS else text[: MAX_TEXT_CHARS - 1] + "…"


def read_agent_list(project_dir: Path) -> Tuple[Optional[Dict[str, str]], str, str]:
    """(id -> text, feature, problem). The list is None when the file is not there or cannot be used."""
    path = Path(project_dir) / AGENT_LIST_RELATIVE
    if not path.is_file():
        return None, "", ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, "", f"{AGENT_LIST_RELATIVE} cannot be read as JSON ({exc})"
    rows = data.get("requirements") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None, "", f'{AGENT_LIST_RELATIVE} must be an object with a "requirements" list'
    if len(rows) > MAX_REQUIREMENTS:
        return None, "", f"{AGENT_LIST_RELATIVE} lists {len(rows)} requirements; the limit is {MAX_REQUIREMENTS}"
    listed: Dict[str, str] = {}
    for position, row in enumerate(rows, start=1):
        identifier = row.get("id") if isinstance(row, dict) else None
        text = row.get("text") if isinstance(row, dict) else None
        if not isinstance(identifier, str) or not REQUIREMENT_ID.fullmatch(identifier):
            return None, "", (
                f"{AGENT_LIST_RELATIVE}: requirement {position} has no usable id "
                '(REQ- then a number, such as "REQ-1" or "REQ-12")'
            )
        if not isinstance(text, str) or not text.strip():
            return None, "", f"{AGENT_LIST_RELATIVE}: requirement {identifier} has no text"
        if identifier in listed:
            return None, "", f"{AGENT_LIST_RELATIVE}: the id {identifier} is used twice"
        listed[identifier] = _clip(text)
    return listed, _clip(data.get("feature", "")), ""


def read_kept(project_dir: Path) -> Dict[str, dict]:
    """The hooks' own copy: id -> {text, added_at, removed_at}. Empty when there is none."""
    try:
        data = json.loads((Path(project_dir) / KEPT_LIST_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("requirements") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {key: value for key, value in rows.items() if isinstance(key, str) and isinstance(value, dict)}


def _write_kept(project_dir: Path, kept: Dict[str, dict], feature: str) -> None:
    path = Path(project_dir) / KEPT_LIST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"feature": feature, "requirements": kept}, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def sync(project_dir: Path) -> Tuple[Dict[str, dict], str]:
    """Merge the agent's list into the hooks' copy. Returns (the copy, a problem with the agent's file or "").

    Nothing is ever dropped from the copy: an ID missing from the agent's list
    is marked removed, a changed text keeps the first wording beside the new one.
    A list that cannot be used changes nothing.
    """
    kept = read_kept(project_dir)
    listed, feature, problem = read_agent_list(project_dir)
    if listed is None:
        return kept, problem
    changed = False
    for identifier, text in listed.items():
        row = kept.get(identifier)
        if row is None:
            kept[identifier] = {"text": text, "added_at": _now(), "removed_at": None}
            work_record.record(project_dir, "requirement_added", id=identifier, text=text)
            changed = True
            continue
        if row.get("removed_at"):
            row["removed_at"] = None
            work_record.record(project_dir, "requirement_restored", id=identifier)
            changed = True
        if row.get("text") != text:
            row.setdefault("first_text", row.get("text", ""))
            row["text"] = text
            work_record.record(project_dir, "requirement_changed", id=identifier, text=text)
            changed = True
    for identifier, row in kept.items():
        if identifier not in listed and not row.get("removed_at"):
            row["removed_at"] = _now()
            work_record.record(project_dir, "requirement_removed", id=identifier, text=row.get("text", ""))
            changed = True
    if changed:
        try:
            _write_kept(project_dir, kept, feature)
        except OSError as exc:
            return kept, f"the hooks' copy of the requirement list could not be written ({exc})"
    return kept, ""


def _git_files(project_dir: Path, *options: str) -> Optional[List[str]]:
    try:
        done = subprocess.run(
            ["git", "ls-files", "-z", *options], cwd=project_dir,
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return [name for name in done.stdout.split("\0") if name] if done.returncode == 0 else None


def _candidate_files(project_dir: Path) -> Tuple[List[str], List[str]]:
    """(files git tracks or would track, those among them not yet added to git). Walks the folder without git."""
    tracked = _git_files(project_dir)
    untracked = _git_files(project_dir, "-o", "--exclude-standard")
    if tracked is not None and untracked is not None:
        return tracked + untracked, untracked
    found = []
    for folder, dirs, files in os.walk(project_dir):
        dirs[:] = [name for name in dirs if name not in SKIPPED_DIRS]
        for name in files:
            found.append((Path(folder) / name).relative_to(project_dir).as_posix())
    return found, []


def _test_start(name: str) -> "Optional[re.Pattern[str]]":
    for endings, pattern in TEST_STARTS.items():
        if name.endswith(endings):
            return pattern
    return None


def is_test_code(name: str) -> bool:
    """True for a file the test runner would run: test code, not a note or data file kept beside the tests."""
    from strict_mode import is_test_file

    if SKIPPED_DIRS.intersection(Path(name).parts):
        return False
    if name.endswith(".py"):
        return bool(PYTHON_TEST_FILE.search(name))  # the names pytest and unittest collect
    return _test_start(name) is not None and bool(is_test_file("/" + name) or OTHER_TEST_FILE.search(name))


def test_files(project_dir: Path) -> List[str]:
    return sorted(name for name in _candidate_files(project_dir)[0] if is_test_code(name))


def _python_test_at(lines: List[str], index: int) -> str:
    """The test a tag on this line belongs to; "" when it belongs to none.

    Inside a test's body (also in a helper defined inside the test), inside a
    ``Test…`` class, or in the comment and decorator lines directly above a
    test or test class. A tag in a module docstring, a constant or a helper
    outside any test covers nothing: one line could otherwise claim every
    requirement.
    """
    # A comment or decorator directly above a test belongs to that test, before anything that encloses it.
    if lines[index].lstrip().startswith(("#", "@")):
        depth = 0
        for below in range(index, min(index + 1 + LINES_ABOVE_A_TEST, len(lines))):
            line = lines[below]
            if below > index and depth <= 0:
                test = PYTHON_TEST.match(line) or PYTHON_TEST_CLASS.match(line)
                if test:
                    return test.group(2)
                if not line.lstrip().startswith(("#", "@")):
                    break  # a blank line or code ends the block above the test
            depth += line.count("(") + line.count("[") - line.count(")") - line.count("]")  # a decorator over several lines
    indent = len(lines[index]) - len(lines[index].lstrip())
    for above in range(index, -1, -1):
        match = PYTHON_DEF_OR_CLASS.match(lines[above])
        if not match or (above != index and len(match.group(1)) >= indent):
            continue  # not a definition, or a sibling: keep looking for what encloses the tag
        test = PYTHON_TEST.match(lines[above]) or PYTHON_TEST_CLASS.match(lines[above])
        if test:
            return test.group(2)
        indent = len(match.group(1))  # a helper or a plain class: look at what encloses that
        if indent == 0:
            break
    return ""


def _other_test_at(lines: List[str], index: int, starts: "re.Pattern[str]") -> bool:
    """True when the tag on this line is at a test: on its first line, just above it, or after it has started."""
    if any(starts.search(lines[above]) for above in range(index, -1, -1)):
        return True
    for below in range(index + 1, min(index + 1 + LINES_ABOVE_A_TEST, len(lines))):
        if starts.search(lines[below]):
            return True
        if not lines[below].lstrip().startswith(COMMENT_STARTS):
            break
    return False


def _start_line_of(lines: List[str], index: int, starts: "re.Pattern[str]") -> str:
    """The first line of the test a tag belongs to, in a language other than Python: what tells the test apart when lines move."""
    if lines[index].lstrip().startswith(COMMENT_STARTS):
        for below in range(index, min(index + 1 + LINES_ABOVE_A_TEST, len(lines))):
            if starts.search(lines[below]):
                return lines[below].strip()
            if not lines[below].lstrip().startswith(COMMENT_STARTS):
                break
    return next((lines[above].strip() for above in range(index, -1, -1) if starts.search(lines[above])), "")


def _tagged(name: str, text: str, tags: "re.Pattern[str]") -> List[Tuple[str, str, str]]:
    """(id, where it is shown to be, which test that is) for every tag that belongs to a test in this file."""
    found: List[Tuple[str, str, str]] = []
    lines = text.splitlines()
    starts = None if name.endswith(".py") else _test_start(name)
    for index, line in enumerate(lines):
        if "REQ-" not in line:
            continue
        for identifier in set(tags.findall(line)):
            if starts is None:
                test = _python_test_at(lines, index)
                if test:
                    found.append((identifier, f"{name}::{test}", test))
            elif _other_test_at(lines, index, starts):
                found.append((identifier, f"{name}:{index + 1}", _start_line_of(lines, index, starts)))
    return found


def _at_the_start(project_dir: Path, name: str) -> str:
    """This file as it was in git when the run started; "" when it was not there."""
    head = str((work_record._read_run(project_dir) or {}).get("head") or "")
    if not re.fullmatch(r"[0-9a-f]{7,64}", head):
        return ""
    try:
        done = subprocess.run(
            ["git", "show", f"{head}:./{name}"], cwd=project_dir, capture_output=True, timeout=GIT_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else ""


def _all_tests(project_dir: Path, identifiers: List[str]) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """(id -> tests that carry it, id -> those of them that carried it before this run started)."""
    found: Dict[str, List[str]] = {identifier: [] for identifier in identifiers}
    older: Dict[str, List[str]] = {identifier: [] for identifier in identifiers}
    if not identifiers:
        return found, older
    # One pattern for every ID: the cost of a line does not grow with the length of the list.
    tags = re.compile(
        r"(?<![A-Za-z0-9_-])(" + "|".join(re.escape(identifier) for identifier in sorted(identifiers, key=len, reverse=True))
        + r")(?![A-Za-z0-9_-])"
    )
    for name in test_files(project_dir):
        path = Path(project_dir) / name
        try:
            if path.stat().st_size > MAX_TEST_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "REQ-" not in text:
            continue
        here = _tagged(name, text, tags)
        before = {(identifier, test) for identifier, _where, test in _tagged(name, _at_the_start(project_dir, name), tags)} if here else set()
        for identifier, where, test in here:
            if where not in found[identifier]:
                found[identifier].append(where)
                if (identifier, test) in before:
                    older[identifier].append(where)
    return found, older


def find_tests(project_dir: Path, identifiers: List[str]) -> Dict[str, List[str]]:
    """id -> where a test carries it: ``file::test_name`` for Python, ``file:line`` elsewhere."""
    return _all_tests(project_dir, identifiers)[0]


def next_free_number(project_dir: Path) -> int:
    """One above the highest REQ number any test or this run's list uses, so a new requirement never borrows an old test."""
    highest = 0
    for name in test_files(project_dir):
        try:
            text = (Path(project_dir) / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        highest = max([highest, *(int(number) for number in re.findall(r"(?<![A-Za-z0-9_-])REQ-(\d{1,4})(?!\d)", text))])
    for key in read_kept(project_dir):
        highest = max(highest, int(re.sub(r"\D", "", key) or 0))
    return highest + 1


def not_in_git(project_dir: Path, places: List[str]) -> List[str]:
    """Among the files these tests are in, those git does not track yet: they would be left out of the commit."""
    untracked = set(_candidate_files(project_dir)[1])
    files = sorted({place.split("::")[0] if "::" in place else place.rsplit(":", 1)[0] for place in places})
    return [name for name in files if name in untracked]


def compare(project_dir: Path) -> dict:
    """The requirement list set against the tests. Nothing here blocks; ``precommit_reasons`` decides."""
    kept, problem = sync(project_dir)
    active = {key: row for key, row in kept.items() if not row.get("removed_at")}
    tests, older = _all_tests(project_dir, sorted(active))
    earlier = work_record.earlier_requirements(project_dir)
    borrowed: Dict[str, List[str]] = {}
    for key, places in older.items():
        # A number used again for something else: the earlier task's tests say nothing about it.
        if places and active[key].get("text", "") not in earlier.get(key, []):
            tests[key] = [place for place in tests[key] if place not in places]
            if not tests[key]:
                borrowed[key] = places
    return {
        "borrowed": borrowed,
        "problem": problem,
        "covered": {key: tests[key] for key in sorted(active) if tests[key]},
        "uncovered": {key: active[key].get("text", "") for key in sorted(active) if not tests[key]},
        "removed": {key: row.get("text", "") for key, row in sorted(kept.items()) if row.get("removed_at")},
        "changed": {key: row["first_text"] for key, row in sorted(active.items()) if row.get("first_text")},
    }


def precommit_reasons(project_dir: Path) -> Tuple[List[str], List[str]]:
    """(what blocks this precommit, notes that block nothing). Both empty when no run is going."""
    from pilot_assist_state import run_is_going

    if not run_is_going(project_dir):
        return [], []
    result = compare(project_dir)
    blocking: List[str] = []
    notes: List[str] = []
    if result["problem"]:
        blocking.append(f"requirement list: {result['problem']}")
    listed = len(result["covered"]) + len(result["uncovered"])
    if not listed and not result["problem"]:
        ran_requirements = "requirements" in work_record.summary(project_dir).get("skills_run", [])
        if ran_requirements:
            blocking.append(
                f"requirement list missing: /requirements ran in this pilot-assist run but {AGENT_LIST_RELATIVE} "
                "lists no requirement, so the work cannot be compared with what was asked for"
            )
        else:
            notes.append(
                "REQUIREMENTS (non-blocking): this pilot-assist run has no requirement list, so nothing was "
                "compared with what was asked for"
            )
    if result["uncovered"]:
        names = "; ".join(f"{key} ({text})" for key, text in result["uncovered"].items())
        for key, places in result["borrowed"].items():
            names += f"; {key} is already used by tests from before this run ({', '.join(places[:3])}), and they do not count for it"
        if result["borrowed"]:
            names += f"; the next free number is REQ-{next_free_number(project_dir)}"
        blocking.append(f"requirements without a test: {len(result['uncovered'])} of {listed} — {names}")
    if result["covered"]:
        names = "; ".join(f"{key} → {', '.join(where[:3])}" for key, where in result["covered"].items())
        notes.append(f"REQUIREMENTS (non-blocking): {len(result['covered'])} of {listed} have a test — {names}")
    waiting = not_in_git(project_dir, [place for places in result["covered"].values() for place in places])
    if waiting:
        notes.append(
            "REQUIREMENTS (non-blocking): these test files are not in git yet, add them to the commit — "
            + ", ".join(waiting)
        )
    if result["removed"]:
        names = "; ".join(f"{key} ({text})" for key, text in result["removed"].items())
        notes.append(f"REQUIREMENTS (non-blocking): taken off the list during the run, tell the user — {names}")
    if result["changed"]:
        names = "; ".join(f"{key} (first written as: {text})" for key, text in result["changed"].items())
        notes.append(f"REQUIREMENTS (non-blocking): reworded during the run, tell the user — {names}")
    left = work_record.summary(project_dir).get("left_planned_order", [])
    if left:
        names = "; ".join(f"{entry['what']} (plan was at {entry['planned']})" for entry in left[:10])
        notes.append(f"PILOT-ASSIST (non-blocking): left the planned order {len(left)} time(s) — {names}")
    work_record.record(
        project_dir, "requirements_compared", covered=len(result["covered"]), uncovered=len(result["uncovered"]),
        removed=len(result["removed"]),
    )
    return blocking, notes


def checked_at_precommit(project_dir: Path, tests_passed: bool) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls: notes the suite result in the work record, then compares.

    A crash here must read as "not compared", never as "all covered".
    """
    try:
        work_record.record_suite(project_dir, tests_passed, "precommit's own run of the test command")
        return precommit_reasons(project_dir)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The requirement comparison could not run ({type(exc).__name__}: {exc}). This is a fault in "
            "the toolkit, not in your work. What to do: stop and tell the user this message."
        ], []
