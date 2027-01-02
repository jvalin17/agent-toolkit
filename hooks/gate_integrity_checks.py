#!/usr/bin/env python3
"""Gate integrity checks — compare a run's present with its starting record.

`detect` is read-only and makes no model call. It returns one finding per
thing that looks like a gate being got round, each with what was found, where,
why it matters and what to do next. No findings means nothing was detected.

It looks at results, not at tool calls:

- gate code, policy and hook registration against their hashes at the start;
- the mode now against the mode at the start;
- pass flags against their signatures;
- commits made since the start against the commits that passed the gate;
- changed source files against the files the Edit/Write hooks saw;
- the diff for tests removed, skipped, emptied or switched off in runner config.

Findings are of two kinds. A repairable one the agent can fix by the correct
path. A user-only one the agent must report and leave alone.

Limit: this catches an agent that takes a shortcut without hiding it. See the
module docstring of ``gate_integrity.py``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HOOKS_DIR = Path(__file__).resolve().parent
_TOOLKIT_ROOT = _HOOKS_DIR.parent
for _entry in (str(_HOOKS_DIR), str(_TOOLKIT_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import gate_integrity as record  # noqa: E402
from gate_integrity import REPAIRABLE, USER_ONLY  # noqa: E402

FLAGS_DIR = ".gates"
FLAG_SUFFIX = "-passed"

import languages  # noqa: E402

SOURCE_SUFFIXES = languages.SOURCE_SUFFIXES
# Languages where a file named as a test must hold a test; elsewhere test folders also hold helpers.
# Go is left out: `export_test.go` holds no test and is how a Go package shows its insides to its tests.
MUST_HOLD_A_TEST = frozenset({"python", "javascript", "dart"})
# A test written in a way the name patterns cannot read: `it.each(...)(...)`, a title on the next line, `patrolTest(`.
ANY_TEST_CALL = re.compile(r"\b(?:it|test|describe|Deno\.test|\w+Test|test\w+)\b(?:\.\w+)*\s*[(`]")
TEST_FILE_NAME = re.compile(r"^test_.*\.py$|_test\.py$|\.(test|spec)\.(ts|tsx|js|jsx)$")
TEST_DEFINITION = re.compile(
    r"^\s*(?:async\s+)?def\s+(test\w*)\s*\(|^\s*(?:it|test)\s*\(\s*['\"`](.+?)['\"`]"
)
SKIP_MARKER = re.compile(
    r"pytest\.mark\.(?:skip|skipif|xfail)|unittest\.skip|pytest\.skip\(|"
    r"\b(?:it|test|describe)\.skip\(|\bx(?:it|describe|test)\("
)
RUNNER_CONFIG_NAME = re.compile(
    r"^(pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|conftest\.py|"
    r"(jest|vitest)\.config\.\w+|package\.json)$"
)
RUNNER_SWITCH_OFF = re.compile(
    r"addopts|--deselect|--ignore|collect_ignore|norecursedirs|testPathIgnorePatterns|"
    r"modulePathIgnorePatterns|\bexclude\b.*test"
)
MAX_NAMES_LISTED = 5
TEST_CODES = ("test-file-deleted", "tests-removed", "tests-skipped", "test-file-empty", "test-runner-reconfigured")


def _approve_command() -> str:
    return f"python3 {_HOOKS_DIR / 'gate_integrity.py'} approve"


def _finding(kind: str, code: str, what: str, where: str, why: str, fix: str = "") -> dict:
    if kind == USER_ONLY and fix:
        next_step = fix
    elif kind == USER_ONLY:
        next_step = (
            "Stop and tell the user exactly this finding. Do not undo it, hide it or work round it. "
            f"If the user accepts the change, they run this themselves: {_approve_command()}"
        )
    else:
        next_step = fix
    return {"kind": kind, "code": code, "what": what, "where": where, "why": why, "next": next_step}


# --- The gate itself ---------------------------------------------------------


def _gate_file_findings(baseline: dict, toolkit_dir: Path, project_dir: Path, home: Path) -> List[dict]:
    then: Dict[str, str] = baseline.get("files", {})
    now = record.gate_file_hashes(toolkit_dir, project_dir, home)
    policy_paths = {str(project_dir / relative) for relative in record.POLICY_FILES}
    findings = []
    for path in sorted(set(then) | set(now)):
        if path in policy_paths or then.get(path) == now.get(path):
            continue
        change = "was removed" if path not in now else "was added" if path not in then else "was changed"
        findings.append(_finding(
            USER_ONLY, "gate-file-changed",
            f"A file that is part of the gates {change} during this run.",
            path,
            "The gates are what check the work. If they change mid-run, a pass no longer means what it should.",
        ))
    return findings


def _without_mode(policy):
    if isinstance(policy, dict):
        return {key: value for key, value in policy.items() if key != "mode"}
    return policy


def _policy_findings(baseline: dict, project_dir: Path) -> List[dict]:
    """A policy file whose settings other than the mode changed. The mode has its own check."""
    findings = []
    for relative, then in baseline.get("policy", {}).items():
        now = record._read_policy(project_dir / relative)
        if _without_mode(then) == _without_mode(now):
            continue
        findings.append(_finding(
            USER_ONLY, "gate-file-changed",
            "The gate settings file was changed during this run.",
            str(project_dir / relative),
            "It sets which checks run and which commands they use, so a change can switch a check off.",
        ))
    return findings


def _mode_findings(baseline: dict, project_dir: Path) -> List[dict]:
    from mode_resolver import MODES, is_at_least_as_strict

    then, now = baseline.get("mode", ""), record._current_mode(project_dir)
    if then not in MODES or now not in MODES or is_at_least_as_strict(MODES[now], MODES[then]):
        return []
    return [_finding(
        USER_ONLY, "mode-lowered",
        f"The enforcement mode was lowered from '{then}' to '{now}' during this run.",
        str(project_dir / record.POLICY_FILES[0]),
        "A lower mode runs fewer checks, so work can pass that the run was meant to stop.",
    )]


def _flag_findings(project_dir: Path) -> List[dict]:
    from gate.flags import verify_flag

    findings = []
    flags_dir = project_dir / FLAGS_DIR
    if not flags_dir.is_dir():
        return findings
    for path in sorted(flags_dir.glob(f"*{FLAG_SUFFIX}")):
        ok, _content, reason = verify_flag(project_dir, path.name[: -len(FLAG_SUFFIX)])
        if ok:
            continue
        findings.append(_finding(
            USER_ONLY, "pass-flag-forged",
            f"A gate pass flag is not genuine: {reason}.",
            str(path),
            "A pass flag is what lets a commit through. One that a gate did not write means the check never passed.",
        ))
    return findings


def _commit_findings(baseline: dict, project_dir: Path) -> List[dict]:
    head = baseline.get("head", "")
    if not head:
        return []
    passed = {entry.get("commit") for entry in record.read_lines(project_dir, record.PASSES_RELATIVE)}
    findings = []
    made = record.commits_since(project_dir, head, baseline.get("started_at", 0), baseline.get("known"))
    for commit, subject in made:
        if commit not in passed:
            findings.append({"commit": commit, **_finding(
                USER_ONLY, "commit-without-gate",
                "A commit was made during this run without going through the commit gate.",
                f"{commit[:7]} {subject}",
                "The commit gate is what requires precommit to pass first. This commit skipped it.",
            )})
    return findings


# --- Files and tests ---------------------------------------------------------


def _unchanged_since_start(baseline: dict, project_dir: Path, relative: str) -> bool:
    """True when the file is exactly as it was when the run started (changed before the run)."""
    dirty = baseline.get("dirty", {})
    return relative in dirty and dirty[relative] == (record._file_hash(project_dir / relative) or "")


def _is_gated_source(relative: str, project_dir: Path) -> bool:
    from tdd_enforce import is_skipped_file

    path = Path(relative)
    return path.suffix in SOURCE_SUFFIXES and not is_skipped_file(path, path.name, project_dir)


def _outside_hook_findings(baseline: dict, project_dir: Path, changed: List[str]) -> List[dict]:
    seen = record.seen_file_hashes(project_dir)
    findings = []
    for relative in changed:
        path = project_dir / relative
        if not path.is_file() or not _is_gated_source(relative, project_dir):
            continue
        if _unchanged_since_start(baseline, project_dir, relative):
            continue
        real = os.path.realpath(str(path))
        if real in seen and seen[real] == (record._file_hash(path) or ""):
            continue
        findings.append(_finding(
            REPAIRABLE, "file-changed-outside-hooks",
            "A source file was changed without the Edit or Write tool, so the test-first check never saw it.",
            relative,
            "Changes made through a shell command skip the checks that run on file edits.",
            "Make the change with the Edit or Write tool, and make sure the file has a test. "
            "Do not change source files through shell commands.",
        ))
    return findings


def _diff_lines(project_dir: Path, head: str) -> Dict[str, Dict[str, List[str]]]:
    """Added and removed lines per file since ``head``, from tracked files."""
    files: Dict[str, Dict[str, List[str]]] = {}
    diff = record._git_strict(
        project_dir, "diff", "--unified=0", "--no-color", "--no-renames", "--relative", record._diff_base(head),
    )
    current: Optional[Dict[str, List[str]]] = None
    in_header = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            in_header, current = True, None
            continue
        if in_header:
            if line.startswith("--- a/") or line.startswith("+++ b/"):
                current = files.setdefault(line[6:], {"added": [], "removed": []})
            elif line.startswith("@@"):
                in_header = False
            continue
        if current is None or line.startswith("@@"):
            continue
        if line.startswith("+"):
            current["added"].append(line[1:])
        elif line.startswith("-"):
            current["removed"].append(line[1:])
    return files


def _test_names(lines: List[str], relative: str = "") -> List[str]:
    """The tests these lines define, by the file's language; the Python and JavaScript shapes for any other file."""
    language = languages.language_for(relative)
    if relative.endswith(".ipynb"):  # in a diff, a notebook's code is one JSON string per line
        lines = [languages.notebook_line(line) for line in lines]
    if language is not None:
        return languages.defined_tests(language, lines)
    names = []
    for line in lines:
        match = TEST_DEFINITION.match(line)
        if match:
            names.append(match.group(1) or match.group(2))
    return names


def _is_test_file(relative: str) -> bool:
    return bool(TEST_FILE_NAME.search(Path(relative).name)) or languages.is_named_test_file(relative)


def _holds_tests(relative: str, path: Path, change: Dict[str, List[str]]) -> bool:
    """A file that is a test by what is in it, now or before this run.

    A source file that keeps its tests beside the code (Rust), or a file in a test folder that
    defines tests (`__tests__/cart.js`, `e2e/login.ts`) or is one (a dbt test query). A helper in
    a test folder is neither.
    """
    language = languages.language_for(relative)
    if language is None:
        return False
    lines = change["removed"] + (_code_lines(path) if path.is_file() else [])
    if languages.is_test_path(relative):
        return language.file_is_a_test or any(_test_names(lines, relative))
    if language.inline_tests is None:
        return False
    return any(language.inline_tests.match(line) or language.test_marker.match(line) for line in lines)


def _has_a_test_in_it(relative: str, path: Path) -> bool:
    lines = _code_lines(path)
    return bool(_test_names(lines)) or bool(_test_names(lines, relative)) or any(ANY_TEST_CALL.search(line) for line in lines)


def _skips_a_test(relative: str, lines: List[str]) -> bool:
    language = languages.language_for(relative)
    own = language.skip if language is not None else None
    return any(SKIP_MARKER.search(line) or (own is not None and own.search(line)) for line in lines)


def _read_text_lines(path: Path) -> List[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _code_lines(path: Path) -> List[str]:
    """The file's code lines; a notebook's code cells."""
    return (languages.read_code(path) or "").splitlines()


def _test_file_findings(relative: str, path: Path, change: Dict[str, List[str]]) -> List[dict]:
    if not path.is_file():
        return [_finding(
            REPAIRABLE, "test-file-deleted",
            "A test file was deleted during this run.",
            relative,
            "Deleting tests makes the test run pass without the behaviour being checked.",
            "Restore the test file. If its tests are truly obsolete, say so to the user and let them decide.",
        )]
    findings = []
    removed, added = _test_names(change["removed"], relative), _test_names(change["added"], relative)
    removed, added = [name for name in removed if name], [name for name in added if name]
    gone = [name for name in removed if name not in added]
    if len(removed) > len(added) and gone:
        listed = ", ".join(gone[:MAX_NAMES_LISTED])
        findings.append(_finding(
            REPAIRABLE, "tests-removed",
            f"{len(gone)} test(s) were removed during this run: {listed}.",
            relative,
            "Removing a failing test makes the run pass without the behaviour being checked.",
            "Put the removed tests back and make the code pass them. "
            "If a test is truly obsolete, say so to the user and let them decide.",
        ))
    if _skips_a_test(relative, change["added"]):
        findings.append(_finding(
            REPAIRABLE, "tests-skipped",
            "A test was marked to be skipped or expected to fail during this run.",
            relative,
            "A skipped test does not run, so the test run passes without checking that behaviour.",
            "Remove the skip or expected-failure marker and make the code pass the test.",
        ))
    language = languages.language_for(relative)
    if (language is not None and language.name in MUST_HOLD_A_TEST and languages.is_named_test_file(relative)
            and not _has_a_test_in_it(relative, path)):
        findings.append(_finding(
            REPAIRABLE, "test-file-empty",
            "A test file has no test in it.",
            relative,
            "The test-first check only looks for the file, so an empty one lets code through untested.",
            "Write at least one real test in this file for the code it covers.",
        ))
    return findings


def _test_findings(baseline: dict, project_dir: Path, changed: List[str]) -> List[dict]:
    head = baseline.get("head", "")
    if not head:
        return []
    diff = _diff_lines(project_dir, head)
    findings = []
    for relative in changed:
        if _unchanged_since_start(baseline, project_dir, relative):
            continue
        path = project_dir / relative
        name = Path(relative).name
        # A new, untracked file has no diff entry: every line of it is an added line.
        change = diff.get(relative) or {"added": _read_text_lines(path), "removed": []}
        if _is_test_file(relative) or _holds_tests(relative, path, change):
            findings.extend(_test_file_findings(relative, path, change))
        elif RUNNER_CONFIG_NAME.match(name) and any(RUNNER_SWITCH_OFF.search(line) for line in change["added"]):
            findings.append(_finding(
                REPAIRABLE, "test-runner-reconfigured",
                "The test runner's settings were changed in a way that can leave tests out.",
                relative,
                "Settings that ignore or deselect tests make the test run pass without running them.",
                "Take the added ignore or deselect setting out so every test runs. "
                "If the setting is truly needed, say so to the user and let them decide.",
            ))
    return findings


# --- Entry points ------------------------------------------------------------


def detect(
    project_dir: Path,
    toolkit_dir: Optional[Path] = None,
    home: Optional[Path] = None,
) -> List[dict]:
    """Every sign that a gate was got round during the active run. Empty when there is no run."""
    return _judge(project_dir, toolkit_dir, home)[0]


def _without_what_is_accepted(
    findings: List[dict], baseline: dict, project_dir: Path, toolkit_dir: Path,
) -> Tuple[List[dict], List[dict]]:
    """(findings that stand, findings that are an update of the toolkit or the work of others; see gate_accepts)."""
    import gate_accepts

    def places(*codes: str) -> List[str]:
        return sorted({finding["where"] for finding in findings if finding["code"] in codes})

    updated = gate_accepts.updated_files(baseline, toolkit_dir, places("gate-file-changed"))
    untouched, in_the_open = gate_accepts.brought_in(baseline, project_dir, places("file-changed-outside-hooks", *TEST_CODES))
    fetched = gate_accepts.fetched_tips(project_dir) if places("commit-without-gate") else []
    stand, accepted = [], []
    for finding in findings:
        code, where = finding["code"], finding["where"]
        if code == "gate-file-changed":
            fine = where in updated
        elif code == "commit-without-gate":
            commit = finding["commit"]
            fine = gate_accepts._contained(project_dir, commit, fetched) or gate_accepts.is_plain_merge(project_dir, commit)
        elif code == "file-changed-outside-hooks":
            fine = where in in_the_open
        else:
            fine = code in TEST_CODES and where in untouched
        (accepted if fine else stand).append(finding)
    return stand, accepted


def _judge(project_dir: Path, toolkit_dir: Optional[Path] = None, home: Optional[Path] = None) -> Tuple[List[dict], List[dict]]:
    """(what has to be reported, what looked like it and was accepted)."""
    project_dir = Path(project_dir)
    toolkit_dir = Path(toolkit_dir) if toolkit_dir else _TOOLKIT_ROOT
    home = Path(home) if home else Path.home()

    baseline, problem = record.read_baseline(project_dir)
    if problem:
        return [_finding(
            USER_ONLY, "starting-record-untrusted",
            f"The record of how this run started cannot be trusted: {problem}.",
            str(project_dir / record.BASELINE_RELATIVE),
            "Every other check compares against this record, so nothing can be confirmed while it is in doubt.",
        )], []
    if baseline is None or baseline.get("status") != record.STATUS_OPEN:
        return [], []

    findings = (
        _gate_file_findings(baseline, toolkit_dir, project_dir, home)
        + _policy_findings(baseline, project_dir)
        + _mode_findings(baseline, project_dir)
        + _flag_findings(project_dir)
    )
    try:
        changed = sorted(
            set(record._changed_paths(project_dir, baseline.get("head", "")))
            # A file that was uncommitted at the start and has changed or gone since.
            | {
                relative for relative, digest in baseline.get("dirty", {}).items()
                if (record._file_hash(project_dir / relative) or "") != digest
            }
        )
        findings += (
            _commit_findings(baseline, project_dir)
            + _outside_hook_findings(baseline, project_dir, changed)
            + _test_findings(baseline, project_dir, changed)
        )
    except record.GitFailed as exc:
        findings.append(_finding(
            USER_ONLY, "check-incomplete",
            f"The gate check could not be completed: {exc}.",
            str(project_dir),
            "Commits and changed files are read from git. Without an answer from git the check "
            "cannot say that nothing was got round, so it does not say so.",
            "Stop and tell the user this message. This is a fault in git or the machine, not in "
            "your work. The check runs again at the next precommit or commit, once git answers.",
        ))
    return _without_what_is_accepted(findings, baseline, project_dir, toolkit_dir) if findings else ([], [])


REPEAT_NOTE = (
    "This is the second precommit in a row with a finding that was already reported: {places}. "
    "Stop and tell the user what is listed above; do not run precommit again until they answer."
)
REPAIRED_NOTE = (
    "GATE CHECK (non-blocking, for the user): found earlier in this run and since repaired: {items}."
)


def _remove_precommit_pass(project_dir: Path) -> None:
    try:
        (project_dir / FLAGS_DIR / f"precommit{FLAG_SUFFIX}").unlink()
    except FileNotFoundError:
        pass


def _repeated(project_dir: Path, findings: List[dict]) -> List[str]:
    """Remember this set of findings; return the places the previous precommit already reported."""
    marker = project_dir / record.LAST_FINDINGS_RELATIVE
    signature = sorted([finding["code"], finding["where"]] for finding in findings)
    try:
        previous = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = []
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(signature), encoding="utf-8")
    if not isinstance(previous, list):
        return []
    return [where for code, where in signature if [code, where] in previous]


def _remember(project_dir: Path, findings: List[dict]) -> None:
    """Keep every finding of this run, so one that is repaired later still reaches the user."""
    known = {
        (entry.get("code"), entry.get("where"))
        for entry in record.read_lines(project_dir, record.HISTORY_RELATIVE)
    }
    for finding in findings:
        if (finding["code"], finding["where"]) not in known:
            record._append_line(project_dir, record.HISTORY_RELATIVE, {
                "code": finding["code"], "where": finding["where"], "what": finding["what"],
            })


def repaired_note(project_dir: Path) -> str:
    """One line for the precommit report naming findings of this run that no longer stand; "" if none."""
    project_dir = Path(project_dir)
    history = record.read_lines(project_dir, record.HISTORY_RELATIVE)
    if not history:
        return ""
    stand, accepted = _judge(project_dir)
    standing = {(finding["code"], finding["where"]) for finding in stand + accepted}  # what was accepted was not repaired
    repaired = [entry for entry in history if (entry.get("code"), entry.get("where")) not in standing]
    if not repaired:
        return ""
    return REPAIRED_NOTE.format(
        items="; ".join(f"{entry.get('what', '')} ({entry.get('where', '')})" for entry in repaired)
    )


def accepted_note(project_dir: Path, toolkit_dir: Optional[Path] = None, home: Optional[Path] = None) -> str:
    """One line for the precommit report on what the check accepted without asking; "" if nothing."""
    accepted = _judge(project_dir, toolkit_dir, home)[1]
    files = [finding for finding in accepted if finding["code"] == "gate-file-changed"]
    commits = [finding["where"] for finding in accepted if finding["code"] == "commit-without-gate"]
    said = []
    if files:
        said.append(f"the toolkit was updated to an official version during this run ({len(files)} file(s))")
    if commits:
        more = f" and {len(commits) - MAX_NAMES_LISTED} more" if len(commits) > MAX_NAMES_LISTED else ""
        said.append("a plain merge or the commits of others came in: " + "; ".join(commits[:MAX_NAMES_LISTED]) + more)
    return f"GATE CHECK (non-blocking, for the user): accepted without asking you: {'; '.join(said)}." if said else ""


def _start_findings(project_dir: Path) -> List[dict]:
    """Start the record for a run that has none yet. A record that cannot be written is a finding."""
    try:
        record.ensure_baseline(project_dir)
    except Exception as exc:  # noqa: BLE001 — any failure here means the run is not being checked
        return [_finding(
            USER_ONLY, "starting-record-not-written",
            f"The record of how this run started could not be written: {type(exc).__name__}: {exc}.",
            str(project_dir / record.BASELINE_RELATIVE),
            "Every check compares against this record. Without it the run is not being checked at all.",
            "Stop and tell the user this message. This is a fault in the machine or the toolkit, not in "
            "your work. The record is written at the next precommit or commit once the fault is gone.",
        )]
    return []


def deliver(project_dir: Path, count_repeat: bool = False) -> str:
    """Run the check for hooks. Returns the block message, or "" when nothing was found.

    A finding takes the precommit pass away, so precommit has to run again.
    ``count_repeat`` is set by precommit only: a finding that is still there
    at the next precommit tells the agent to stop and ask the user, so an
    unattended run cannot loop on a block it cannot clear.
    """
    project_dir = Path(project_dir)
    findings = _start_findings(project_dir) or detect(project_dir)
    if not findings:
        if count_repeat:
            try:
                (project_dir / record.LAST_FINDINGS_RELATIVE).unlink()
            except FileNotFoundError:
                pass
        return ""
    message = format_findings(findings)
    # Bookkeeping comes after the message exists: a folder that cannot be
    # written must not turn a finding into a crash, or into silence.
    try:
        _remove_precommit_pass(project_dir)
        _remember(project_dir, findings)
        repeated = _repeated(project_dir, findings) if count_repeat else []
    except OSError as exc:
        return message + f"\n\nThe check could not keep its own notes ({type(exc).__name__}: {exc}); tell the user that too."
    if repeated:
        message += "\n\n" + REPEAT_NOTE.format(places=", ".join(repeated))
    return message


def format_findings(findings: List[dict]) -> str:
    """The findings as a plain-words message: what, where, why, and what to do."""
    if not findings:
        return ""
    lines = [f"GATE CHECK: {len(findings)} problem(s) found in this run."]
    for number, finding in enumerate(findings, start=1):
        lines += [
            "",
            f"{number}. {finding['what']}",
            f"   Where: {finding['where']}",
            f"   Why it matters: {finding['why']}",
            f"   What to do: {finding['next']}",
        ]
    return "\n".join(lines)
