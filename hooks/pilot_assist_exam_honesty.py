#!/usr/bin/env python3
"""Is the exam honest? Checks a script can make on tests an agent wrote, in any language.

Before the exam runs (``rigged``), its files are read line by line for ways a
test can be made to pass whatever the app does:

- a part of the app replaced (mock, patch, stub, spy);
- an assertion that cannot fail, a skipped test, a failure that is ignored
  (``|| true``, an ``except``/``catch`` that hides everything);
- the data the test checks written straight into the app's store, instead of
  being created through the app;
- the app's code imported, instead of the app being used from outside.

After an exam passed (``proves_nothing``), it is run twice more:

- in an empty folder: a test that passes with no app there proves nothing;
- on the code as it was before the change, when there is a commit to compare
  with: if every test already passed there, the exam does not test the new
  work.

These catch the usual tricks, not every possible one.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_exam_run as runner

MAX_LISTED = 8
EMPTY_FOLDER_SECONDS = 120
SKIPPED_FOLDERS = {"tests", "test", "node_modules", "venv", "build", "dist", "docs", "scripts", "__pycache__"}
COMMENT_LINE = re.compile(r"^\s*(#|//|/\*|\*|--\s|<!--)")

OUTSIDE = "An end-to-end test uses the real app from outside"
STORE_WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE\s+\S+\s+SET|DELETE\s+FROM|DROP\s+TABLE|TRUNCATE\s+TABLE)\b")
STORE_WRITE_ANY_CASE = re.compile(STORE_WRITE.pattern, re.IGNORECASE)
TALKS_TO_A_STORE = re.compile(r"execute|cursor|\bquery\b|\bsql|sqlite|psql|mysql|mongo|\bdb\b|\bconn|\bseed|\bvalues\s*\(|\bwhere\b", re.IGNORECASE)


def _writes_to_the_store(line: str) -> bool:
    """SQL that changes data: written in capitals, or on a line that talks to a store.

    The words alone are not enough: a button may be called "Delete from cart".
    """
    return bool(STORE_WRITE.search(line) or (STORE_WRITE_ANY_CASE.search(line) and TALKS_TO_A_STORE.search(line)))


RIGGING: List[Tuple[object, str]] = [
    (re.compile(
        r"unittest\.mock|\bMagicMock\b|\bmonkeypatch\b|\bmocker\.|@patch\b|\.patch(?:\.object)?\(\s*[\"'][A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)+[\"']\s*[,)]|(?:(?<![\w.])|\bmock\.)patch(?:\.object|\.dict)?\(|\bjest\.(?:mock|spyOn|fn)\b|"
        r"\bvi\.(?:mock|spyOn|fn)\b|\bsinon\.|\bMockito\b|@Mock(?:Bean)?\b|\bgomock\b|\bmockk\b|\bnock\(|"
        r"\ballow\(.*\)\.to\s+receive|\bstub(?:_const)?\(|\bcreateSpy\b|\bWireMock\b"),
     f"a part of the app is replaced (mock, patch, stub or spy). {OUTSIDE}; remove it"),
    (re.compile(
        r"\bassert\s+True\b|\bassert\s+1\s*(?:#.*)?$|\bassertTrue\(\s*[Tt]rue\s*\)|\bassert(?:\.ok)?\(\s*true\s*\)|"
        r"\bexpect\(\s*true\s*\)\.(?:toBe|toEqual|toBeTruthy)\(|\bexpect\(\s*(\d+|[\"'][^\"']*[\"'])\s*\)\.(?:toBe|toEqual)\(\s*\1\s*\)|"
        r"\bassert(?:Equals?|_equal)\(\s*(\d+|[\"'][^\"']*[\"'])\s*,\s*\2\s*\)|\[\s*1\s+-eq\s+1\s*\]|\btest\s+1\s+-eq\s+1\b"),
     "this assertion cannot fail. Assert what the user ends up seeing or what is stored"),
    (re.compile(
        r"pytest\.mark\.(?:skip|xfail)|\bpytest\.skip\(|unittest\.skip|\b(?:it|test|describe)\.(?:skip|todo|only|fixme)\b|"
        r"\bx(?:it|describe|test)\(|@Ignore\b|@Disabled\b|\bt\.Skip(?:f|Now)?\(|^\s*pending\b\s*[(\"']"),
     "a skipped or half-run test proves nothing. Remove the skip"),
    (re.compile(r"\|\|\s*(?:true|:)\s*(?:#.*)?$|^\s*set\s+\+e\b|\bcontinue-on-error\b"),
     "a failure is ignored here, so the command passes whatever happens. Let it fail"),
    (re.compile(r"^\s*except\s*:|^\s*except\s+(?:Exception|BaseException)\b[^:]*:\s*pass\b|\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}"),
     "an error is hidden here, so a failing step still passes. Let it fail"),
    (_writes_to_the_store,
     "the test writes to the app's store itself. Create the data through the app (its commands, endpoints or pages), so the test "
     "checks what the app did and not what the test wrote"),
    (re.compile(r"(?:\brequire\(|\bfrom\s+|\bimport\s+)[\"']\.\./"),
     f"the app's code is imported from outside the exam. {OUTSIDE}: start it and call its commands, endpoints or pages"),
]


def app_modules(project_dir: Path) -> List[str]:
    """Names under which the project's own Python code can be imported."""
    names = set()
    for base in (Path(project_dir), Path(project_dir) / "src"):
        if not base.is_dir():
            continue
        for path in base.iterdir():
            if path.name.startswith((".", "_")) or path.name in SKIPPED_FOLDERS:
                continue
            if path.is_file() and path.suffix == ".py" and not path.name.startswith("test_") and path.name not in ("conftest.py", "setup.py"):
                names.add(path.stem)
            elif path.is_dir() and (path / "__init__.py").is_file():
                names.add(path.name)
    return sorted(names)


def rigged(project_dir: Path, files: Dict[str, bytes]) -> List[str]:
    """Lines of the exam that make a test pass whatever the app does, as "file: line N: what and what to do"."""
    modules = app_modules(project_dir)
    imports_app = re.compile(r"^\s*(?:from|import)\s+(?:" + "|".join(map(re.escape, modules)) + r")\b") if modules else None
    problems: List[str] = []
    for name, data in sorted(files.items()):
        if b"\0" in data[:2000]:
            continue  # not text
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
            if COMMENT_LINE.match(line):
                continue
            for pattern, message in RIGGING:
                if pattern(line) if callable(pattern) else pattern.search(line):  # type: ignore[union-attr]
                    problems.append(f"{name}: line {number}: {message}")
                    break
            else:
                if imports_app is not None and name.endswith(".py") and imports_app.search(line):
                    problems.append(
                        f"{name}: line {number}: the app's code is imported. {OUTSIDE}: start it and call its commands, "
                        "endpoints or pages"
                    )
    if len(problems) > MAX_LISTED:
        problems = problems[:MAX_LISTED] + [f"and {len(problems) - MAX_LISTED} more lines like these"]
    return problems


# --- After a pass: does the exam test anything? ---------------------------------------------


def _git(project_dir: Path, *args: str) -> Optional[bytes]:
    try:
        done = subprocess.run(["git", *args], cwd=str(project_dir), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _source_changed(project_dir: Path) -> bool:
    import pilot_assist_code_check as code_check

    return any(code_check._is_source(name) and lines for name, lines in code_check.added_lines(project_dir).items())


def code_before(project_dir: Path, folder: Path) -> bool:
    """Put the last commit's files into ``folder``. False when there is no commit to compare with."""
    archive = _git(project_dir, "archive", "--format=tar", "HEAD")
    if not archive:
        return False
    with tarfile.open(fileobj=io.BytesIO(archive)) as packed:
        for member in packed.getmembers():
            inside = not member.name.startswith(("/", "..")) and ".." not in Path(member.name).parts
            if inside and (member.isfile() or member.isdir()):
                packed.extract(member, str(folder))
    return True


def proves_nothing(
    project_dir: Path, exam: dict, home: Optional[Path] = None, timeout: int = runner.DEFAULT_TIMEOUT_SECONDS, python: str = "",
) -> Tuple[List[str], List[str]]:
    """(why this passed exam proves nothing, what was checked). Called only for an exam that passed."""
    project_dir = Path(project_dir)
    interpreter = runner.python_for(project_dir, python)  # the project's own, also when run somewhere else
    reasons: List[str] = []
    checked: List[str] = []
    place = Path(tempfile.mkdtemp(prefix="exam-check-"))
    try:
        empty, before = place / "empty", place / "before"
        empty.mkdir()
        before.mkdir()
        try:
            passed, _ = runner.run_cases(project_dir, exam, home, min(timeout, EMPTY_FOLDER_SECONDS), interpreter, cwd=empty)
            hollow = [case["id"] for case in exam["cases"] if passed[case["id"]]]
            if hollow:
                reasons.append(
                    f"{len(hollow)} of {len(exam['cases'])} tests pass in an empty folder, with no app there at all "
                    f"({', '.join(hollow[:MAX_LISTED])})"
                )
            else:
                checked.append("every test fails where there is no app, as it should")
        except runner.ExamNotRun as exc:
            checked.append(f"not checked without the app ({exc})")
        if not reasons and _source_changed(project_dir) and code_before(project_dir, before):
            try:
                passed, _ = runner.run_cases(project_dir, exam, home, timeout, interpreter, cwd=before)
                if all(passed.values()):
                    reasons.append("every test already passed on the code before this change, so the exam does not test the new work")
                else:
                    failing = sum(1 for ok in passed.values() if not ok)
                    checked.append(f"{failing} of {len(passed)} tests fail on the code before this change, as tests of new work should")
            except runner.ExamNotRun as exc:
                checked.append(f"not checked on the code before this change ({exc})")
    finally:
        shutil.rmtree(place, ignore_errors=True)
    return reasons, checked
