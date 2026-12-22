#!/usr/bin/env python3
"""The pilot-assist test check: are the project's own tests real? A script, no agent, any language.

A test that passes whatever the code does is worth nothing, and reading it
does not always show that. So at precommit, once the tests pass, the script
breaks the new code on purpose, one line at a time, and runs the project's
tests again. A real test notices and fails. If the tests still pass, nothing
tests that line, and precommit is blocked with the file, the line and the
change that went unnoticed.

The breaks are made on the text of the lines the run added, so the language
does not matter: ``==`` becomes ``!=``, ``<`` becomes ``>=``, ``+`` becomes
``-``, ``and`` becomes ``or``, ``true`` becomes ``false``. Which lines are
broken is drawn at random each time, up to a small number, because every
break costs one run of the tests.

The file is always put back. Should the script be killed in between, a note
of what to put back is kept in the session folder and the next call restores
the file before doing anything else.
"""

from __future__ import annotations

import json
import os
import random
import re
import signal
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for gate.attest, which runs the project's tests

import pilot_assist_code_check as code_check
import pilot_assist_record as work_record

CONFIG_SWITCH = "pilot_assist_test_check"
CONFIG_BREAKS = "test_check_breaks"
CONFIG_SECONDS = "test_check_seconds"
DEFAULT_BREAKS = 5
DEFAULT_SECONDS = 300
RESTORE_RELATIVE = work_record.RECORD_DIR / "test-check-restore.json"
MAX_LISTED = 8
NOT_RUN = ("no test runner detected", "skipped inside pytest")

# (what to find, what it becomes). Each is tried only outside quotes.
BREAKS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"==="), "!=="), (re.compile(r"!=="), "==="),
    (re.compile(r"(?<![=!<>])==(?!=)"), "!="), (re.compile(r"!=(?!=)"), "=="),
    (re.compile(r"(?<![<=])<=(?!=)"), ">"), (re.compile(r"(?<![>=\-])>=(?!=)"), "<"),
    (re.compile(r"(?<=\s)<(?=\s)"), ">="), (re.compile(r"(?<=\s)>(?=\s)"), "<="),
    (re.compile(r"(?<=\s)\+(?=\s)"), "-"), (re.compile(r"(?<=\s)-(?=\s)"), "+"), (re.compile(r"(?<=\s)\*(?=\s)"), "/"),
    (re.compile(r"&&"), "||"), (re.compile(r"\|\|"), "&&"),
    (re.compile(r"\band\b"), "or"), (re.compile(r"\bor\b"), "and"),
    (re.compile(r"\btrue\b"), "false"), (re.compile(r"\bfalse\b"), "true"),
    (re.compile(r"\bTrue\b"), "False"), (re.compile(r"\bFalse\b"), "True"),
]
# Lines whose break the tests are not expected to notice, or that are not logic at all.
LEFT_ALONE = re.compile(
    r"^\s*(#|//|/\*|\*|--\s|@|import\b|from\b.*\bimport\b|using\b|package\b|include\b|#include|require\b|use\b)|"
    r"\b(log|logger|logging|console|print|println|printf|puts|echo|fmt\.Print\w*|System\.out|debug|warn|trace)\b[.(]|"
    r"\b(raise|throw|panic)\b",
    re.IGNORECASE,
)

Break = Tuple[str, int, str, str, str]  # file, line number, the line as it becomes, what was found, what it became
Result = Tuple[bool, str]  # tests passed, detail


def _in_quotes(line: str, position: int) -> bool:
    before = re.sub(r"\\.", "", line[:position])
    return any(before.count(mark) % 2 for mark in ("\"", "'", "`"))


def breaks_of(relative: str, number: int, line: str) -> List[Break]:
    """Every single change this line can be broken by."""
    if LEFT_ALONE.search(line) or len(line) > code_check.MAX_LINE_CHARS:
        return []
    found: List[Break] = []
    for pattern, becomes in BREAKS:
        for hit in pattern.finditer(line):
            if not _in_quotes(line, hit.start()):
                changed = line[:hit.start()] + becomes + line[hit.end():]
                found.append((relative, number, changed, hit.group(0), becomes))
                break
    return found


def choose(project_dir: Path, count: int, rng: random.Random) -> List[Break]:
    """Up to ``count`` breaks drawn at random from the lines the run added, at most one for a line."""
    per_line: List[List[Break]] = []
    for relative, lines in sorted(code_check.added_lines(Path(project_dir)).items()):
        if code_check._is_source(relative):
            per_line += [found for found in (breaks_of(relative, number, text) for number, text in sorted(lines.items())) if found]
    rng.shuffle(per_line)
    return [rng.choice(options) for options in per_line[:count]]


# --- Breaking a line and putting it back ----------------------------------------------------


def restore_leftover(project_dir: Path) -> bool:
    """Put back a file that a killed check left broken. True when there was one."""
    note = Path(project_dir) / RESTORE_RELATIVE
    try:
        kept = json.loads(note.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    try:
        target = Path(project_dir) / kept["file"]
        target.write_text(kept["content"], encoding="utf-8")
        os.utime(target, (kept["mtime"], kept["mtime"]))
    except (OSError, KeyError, TypeError):
        return False
    note.unlink(missing_ok=True)
    return True


def _stop_cleanly(signum, frame):  # noqa: ARG001 — the signature a signal handler has
    raise SystemExit(143)


def _tests_with(project_dir: Path, chosen: Break, run_tests: Callable[[], Result]) -> Optional[Result]:
    """Run the tests with this one line broken, then put the file back. None when the line is no longer there."""
    relative, number, changed, _found, _becomes = chosen
    target = Path(project_dir) / relative
    original = target.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)
    if number > len(lines):
        return None
    ending = lines[number - 1][len(lines[number - 1].rstrip("\r\n")):]
    lines[number - 1] = changed + ending
    mtime = target.stat().st_mtime
    note = Path(project_dir) / RESTORE_RELATIVE
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(json.dumps({"file": relative, "content": original, "mtime": mtime}), encoding="utf-8")
    try:
        previous = signal.signal(signal.SIGTERM, _stop_cleanly)
    except ValueError:  # not the main thread
        previous = None
    try:
        target.write_text("".join(lines), encoding="utf-8")
        # A later time, so that nothing takes a compiled copy of the unbroken file for this one.
        os.utime(target, (mtime + 2, mtime + 2))
        return run_tests()
    finally:
        restore_leftover(project_dir)
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def _project_tests(project_dir: Path, config: dict) -> Callable[[], Result]:
    def run() -> Result:
        from gate.attest import detect_and_run_tests

        result = detect_and_run_tests(Path(project_dir), config)
        return result.passed, result.detail

    return run


def check(
    project_dir: Path, config: dict, run_tests: Optional[Callable[[], Result]] = None, rng: Optional[random.Random] = None,
) -> Tuple[List[str], List[str]]:
    """(what blocks, notes). Breaks up to N added lines, one at a time, and expects the tests to fail each time."""
    project_dir = Path(project_dir)
    restore_leftover(project_dir)
    count = int(config.get(CONFIG_BREAKS) or DEFAULT_BREAKS)
    seconds = int(config.get(CONFIG_SECONDS) or DEFAULT_SECONDS)
    chosen = choose(project_dir, count, rng or random.Random())
    if not chosen:
        return [], ["TEST CHECK (non-blocking): the added lines hold nothing the script knows how to break"]
    run_tests = run_tests or _project_tests(project_dir, config)
    unnoticed: List[Break] = []
    done = 0
    started = time.monotonic()
    for one in chosen:
        result = _tests_with(project_dir, one, run_tests)
        if result is None:
            continue
        passed, detail = result
        if passed and detail.startswith(NOT_RUN):
            return [], [f"TEST CHECK (non-blocking): not done, because the project's tests were not run ({detail})"]
        done += 1
        if passed:
            unnoticed.append(one)
        if time.monotonic() - started > seconds:
            break
    work_record.record(project_dir, "test_check", broken=done, unnoticed=len(unnoticed))
    notes = [
        f"TEST CHECK (non-blocking): {done} added lines were broken on purpose, one at a time, and the tests run again; "
        f"they failed {done - len(unnoticed)} times, as real tests do"
    ]
    if not unnoticed:
        return [], notes
    listed = "; ".join(
        f"{relative}:{number} `{found}` became `{becomes}`" for relative, number, _line, found, becomes in unnoticed[:MAX_LISTED]
    )
    return [
        f"tests miss a break: {len(unnoticed)} of {done} changes made to the new code on purpose went unnoticed by the tests — {listed}"
    ], notes


# --- Precommit ------------------------------------------------------------------------------


def precommit_reasons(project_dir: Path, ready_so_far: bool) -> Tuple[List[str], List[str]]:
    """(what blocks this precommit, notes that block nothing). Both empty when no run is going."""
    from pilot_assist_state import run_is_going

    project_dir = Path(project_dir)
    restored = restore_leftover(project_dir)
    notes = ["TEST CHECK (non-blocking): a file an earlier check was stopped on was put back as it was"] if restored else []
    if not run_is_going(project_dir):
        return [], notes
    config = code_check._config(project_dir)
    if config.get(CONFIG_SWITCH) is False:
        return [], notes + [f'TEST CHECK (non-blocking): switched off for this project ("{CONFIG_SWITCH}": false in gates.json)']
    if not ready_so_far:
        return [], notes + ["TEST CHECK (non-blocking): not done this time, because other reasons already block"]
    blocking, more = check(project_dir, config)
    return blocking, notes + more


def checked_at_precommit(project_dir: Path, ready_so_far: bool) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls. A crash here must read as "not checked", never as "passed"."""
    try:
        return precommit_reasons(project_dir, ready_so_far)
    except Exception as exc:  # noqa: BLE001
        restore_leftover(Path(project_dir))
        return [
            f"The test check could not be done ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []
