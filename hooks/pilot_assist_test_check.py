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

import base64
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
from gate.attest import not_run

CONFIG_SWITCH = "pilot_assist_test_check"
CONFIG_BREAKS = "test_check_breaks"
CONFIG_SECONDS = "test_check_seconds"
DEFAULT_BREAKS = 5
DEFAULT_SECONDS = 300
RESTORE_RELATIVE = work_record.RECORD_DIR / "test-check-restore.json"
MAX_LISTED = 8
RESTORED_NOTE = "TEST CHECK (non-blocking): a file an earlier check was stopped on was put back as it was"

# (what to find, what it becomes). Each is tried only outside quotes.
BREAKS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"==="), "!=="), (re.compile(r"!=="), "==="),
    (re.compile(r"(?<![=!<>])==(?!=)"), "!="), (re.compile(r"!=(?!=)"), "=="),
    (re.compile(r"(?<![<=])<=(?!=)"), ">"), (re.compile(r"(?<![>=\-])>=(?!=)"), "<"),
    (re.compile(r"(?<=\s)<(?=\s)"), ">="), (re.compile(r"(?<=\s)>(?=\s)"), "<="),
    (re.compile(r"(?<=\s)\+(?=\s)"), "-"), (re.compile(r"(?<=\s)-(?=\s)"), "+"), (re.compile(r"(?<=\s)\*(?=\s)"), "/"),
    (re.compile(r"(?<=\s)/(?=\s)"), "*"), (re.compile(r"(?<=\s)\*\*(?=\s)"), "*"),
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

FLAG_BEFORE = re.compile(r"\w=$|\w:\s*$")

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
            if hit.group(0).lower() in ("true", "false") and FLAG_BEFORE.search(line[:hit.start()]):
                continue  # a flag handed to a call (`exist_ok=True`, `{ recursive: true }`): rarely what a test is about
            if not _in_quotes(line, hit.start()):
                changed = line[:hit.start()] + becomes + line[hit.end():]
                found.append((relative, number, changed, hit.group(0), becomes))
                break
    return found


def choose(project_dir: Path, count: int, rng: random.Random) -> List[Break]:
    """Up to ``count`` breaks drawn at random from the lines the run added, at most one for a line."""
    project_dir = Path(project_dir)
    per_line: List[List[Break]] = []
    for relative, lines in sorted(code_check.added_lines(project_dir).items()):
        if not code_check._is_source(relative):
            continue
        text = code_check._lines(_read_bytes(project_dir / relative).decode("utf-8", errors="replace"))
        prose = code_check.in_long_strings(text, relative)
        per_line += [
            found for found in (breaks_of(relative, number, line) for number, line in sorted(lines.items()) if number not in prose)
            if found
        ]
    rng.shuffle(per_line)
    return [rng.choice(options) for options in per_line[:count]]


# --- Breaking a line and putting it back ----------------------------------------------------
#
# Files are read and written as bytes: the check changes one line and nothing else, so line
# endings and letters that are not UTF-8 come back exactly as they were.


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _write_note(note: Path, relative: str, original: bytes, broken: bytes, mtime: float) -> None:
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(json.dumps({
        "file": relative, "mtime": mtime,
        "original": base64.b64encode(original).decode("ascii"), "broken": base64.b64encode(broken).decode("ascii"),
    }), encoding="utf-8")


def restore_leftover(project_dir: Path) -> bool:
    """Put back a file that a killed check left broken. True when something was put back.

    Only what the check changed is undone. A file that was worked on since
    keeps that work: only the broken line is put back in it.
    """
    note = Path(project_dir) / RESTORE_RELATIVE
    try:
        kept = json.loads(note.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    restored = False
    try:
        target = Path(project_dir) / kept["file"]
        original, broken = base64.b64decode(kept["original"]), base64.b64decode(kept["broken"])
        current = target.read_bytes()
        if current == broken:
            target.write_bytes(original)
            if kept.get("mtime"):
                os.utime(target, (kept["mtime"], kept["mtime"]))
            restored = True
        elif current != original:
            before, after = original.split(b"\n"), broken.split(b"\n")
            changed = [index for index in range(min(len(before), len(after))) if before[index] != after[index]]
            lines = current.split(b"\n")
            if len(changed) == 1:
                # The broken line may have moved and its text may be in the file more than once: the one
                # nearest to where it was, counted from the lines around it, is the one to put back.
                at = changed[0]
                around = (before[at - 1] if at else None, before[at + 1] if at + 1 < len(before) else None)
                places = [index for index, line in enumerate(lines) if line == after[at]]
                fitting = [
                    index for index in places
                    if (lines[index - 1] if index else None, lines[index + 1] if index + 1 < len(lines) else None) == around
                ]
                chosen = fitting or (places if len(places) == 1 else [])
                if chosen:
                    lines[min(chosen, key=lambda index: abs(index - at))] = before[at]
                    target.write_bytes(b"\n".join(lines))
                    restored = True
    except OSError:
        return False  # the note stays: the next call tries again
    except (KeyError, TypeError, ValueError):
        pass  # a note that cannot be used says nothing; the file is left as it is
    note.unlink(missing_ok=True)
    return restored


def _stop_cleanly(signum, frame):  # noqa: ARG001 — the signature a signal handler has
    raise SystemExit(143)


def _broken_copy(original: bytes, chosen: Break) -> Optional[bytes]:
    """The file with this one line broken. None when the line is no longer the one the break was chosen for."""
    _relative, number, changed, found, becomes = chosen
    lines = original.split(b"\n")  # as git counts lines; a form feed does not start a new one
    if number > len(lines):
        return None
    raw = lines[number - 1]
    ending = b"\r" if raw.endswith(b"\r") else b""
    try:
        line = raw[: len(raw) - len(ending)].decode("utf-8")
    except UnicodeDecodeError:
        return None
    for hit in re.finditer(re.escape(found), line):
        if line[:hit.start()] + becomes + line[hit.end():] == changed:
            lines[number - 1] = changed.encode("utf-8") + ending
            return b"\n".join(lines)
    return None


def _tests_with(project_dir: Path, chosen: Break, run_tests: Callable[[], Result]) -> Optional[Result]:
    """Run the tests with this one line broken, then put the file back. None when the line is no longer there."""
    target = Path(project_dir) / chosen[0]
    try:
        original = target.read_bytes()
    except OSError:
        return None
    broken = _broken_copy(original, chosen)
    if broken is None:
        return None
    mtime = target.stat().st_mtime
    _write_note(Path(project_dir) / RESTORE_RELATIVE, chosen[0], original, broken, mtime)
    try:
        previous = signal.signal(signal.SIGTERM, _stop_cleanly)
    except ValueError:  # not the main thread
        previous = None
    try:
        target.write_bytes(broken)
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
        if passed and not_run(detail):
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
    notes = [RESTORED_NOTE] if restored else []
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
