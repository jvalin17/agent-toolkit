#!/usr/bin/env python3
"""Gate integrity — the starting record a pilot-assist run is compared with.

When a run starts, a hook records the hash of every gate file, the mode and
the current commit. Later checks compare the present with this record, so a
gate that was edited, a mode that was lowered or a commit made past the gate
shows up as a difference.

Whether a run is active is read from this record. The run state under
``.scratch`` is written by the agent, so it cannot be what switches the
check on or off.

The record is signed with the flag key (``gate/flags.py``), which lives
outside the project. A record that fails its signature is not trusted and is
never replaced: the run stays active until the user deals with it.

This catches an agent that takes a shortcut without hiding it. An agent that
deliberately disguises what it does can still get past a check that runs on
the same machine; see ``path_protection.py`` and ``gate/flags.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HOOKS_DIR = Path(__file__).resolve().parent
_TOOLKIT_ROOT = _HOOKS_DIR.parent
for _entry in (str(_HOOKS_DIR), str(_TOOLKIT_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

BASELINE_RELATIVE = Path(".session") / "gate-baseline.json"
SIGNATURE_LABEL = "gate-baseline"
STATUS_OPEN = "open"
STATUS_CLOSED = "closed"
PASSES_RELATIVE = Path(".session") / "gate-passes.jsonl"
SEEN_RELATIVE = Path(".session") / "gate-seen-files.jsonl"
LAST_FINDINGS_RELATIVE = Path(".session") / "gate-last-findings.json"
HISTORY_RELATIVE = Path(".session") / "gate-findings-history.jsonl"
# What one run leaves behind beside its starting record. A new run starts without them.
RUN_RECORDS = (PASSES_RELATIVE, SEEN_RELATIVE, LAST_FINDINGS_RELATIVE, HISTORY_RELATIVE)
# A git command that takes longer than this is stopped and reported, not waited for.
GIT_TIMEOUT_SECONDS = 10
# Moving HEAD to a commit that already exists makes no new commit.
REFLOG_MOVES_ONLY = ("checkout:", "reset:")

# A finding the agent may fix itself; it still shows in the precommit report.
REPAIRABLE = "repairable"
# A finding only the user can clear. The agent is told to stop and report it.
USER_ONLY = "user_only"

# Folders of the toolkit whose files are the gates themselves.
GATE_CODE_DIRS = ("hooks", "gate")
GATE_CODE_SUFFIXES = frozenset({".py", ".sh", ".json"})
# Written by the interpreter, not part of the gates.
SKIPPED_GATE_DIR = "__pycache__"
# Policy files, hashed whole. Relative to the project.
POLICY_FILES = ("gates.json", ".claude/gates.json")
# Host settings files. Only the part that registers hooks is hashed, because
# the host rewrites the rest in normal use (a permission the user approves).
SETTINGS_FILES = (".claude/settings.json", ".claude/settings.local.json")
REGISTRATION_KEYS = ("hooks", "disableAllHooks")
# Other hosts' hook registration files, hashed whole. Relative to project and home.
HOST_REGISTRATION_FILES = (
    ".cursor/hooks.json", ".grok/hooks.json", ".windsurf/hooks.json", ".codex/config.toml",
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_hash(path: Path) -> Optional[str]:
    try:
        return _sha256(path.read_bytes())
    except OSError:
        return None


def _registration_hash(path: Path) -> Optional[str]:
    """Hash of the hook-registration part of a settings file; the whole text if it is not JSON."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _sha256(raw)
    if not isinstance(data, dict):
        return _sha256(raw)
    registration = {key: data.get(key) for key in REGISTRATION_KEYS}
    return _sha256(json.dumps(registration, sort_keys=True).encode("utf-8"))


def gate_file_hashes(toolkit_dir: Path, project_dir: Path, home: Path) -> Dict[str, str]:
    """Hash of every gate file that exists, keyed by its path."""
    hashes: Dict[str, str] = {}

    def add(path: Path, digest: Optional[str]) -> None:
        if digest is not None:
            hashes[str(path)] = digest

    for folder in GATE_CODE_DIRS:
        directory = Path(toolkit_dir) / folder
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            if SKIPPED_GATE_DIR in path.parts or path.suffix not in GATE_CODE_SUFFIXES:
                continue
            if path.is_file():
                add(path, _file_hash(path))

    for relative in POLICY_FILES:
        path = Path(project_dir) / relative
        add(path, _file_hash(path))

    for base in (Path(project_dir), Path(home)):
        for relative in SETTINGS_FILES:
            path = base / relative
            add(path, _registration_hash(path))
        for relative in HOST_REGISTRATION_FILES:
            path = base / relative
            add(path, _file_hash(path))

    return hashes


class GitFailed(Exception):
    """A git command the check depends on did not give an answer."""


def _run_git(project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    """Run git with a time limit. Raises GitFailed when git is missing or does not finish."""
    name = "git " + " ".join(args[:1])
    try:
        return subprocess.run(
            ["git", *args], cwd=project_dir, capture_output=True, text=True, check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitFailed(f"{name} did not finish in {GIT_TIMEOUT_SECONDS} seconds") from exc
    except OSError as exc:
        raise GitFailed(f"{name} could not be started ({exc})") from exc


def _git(project_dir: Path, *args: str) -> Optional[str]:
    """Output of a git command, or None when it fails. For questions where "no answer" is an answer."""
    try:
        done = _run_git(project_dir, *args)
    except GitFailed:
        return None
    return done.stdout if done.returncode == 0 else None


def _git_strict(project_dir: Path, *args: str) -> str:
    """Output of a git command the check cannot do without. Raises GitFailed on any failure."""
    done = _run_git(project_dir, *args)
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        raise GitFailed(
            f"git {' '.join(args[:1])} ended with status {done.returncode}"
            + (f" ({detail[-1]})" if detail else "")
        )
    return done.stdout


def _current_commit(project_dir: Path) -> str:
    """The commit HEAD is at; "" for a project that is not in git or has no commit yet.

    A git that hangs is not "no commit": it raises GitFailed, so a starting
    record is never written with an empty commit by accident.
    """
    try:
        done = _run_git(project_dir, "rev-parse", "HEAD")
    except GitFailed as exc:
        if "could not be started" in str(exc):
            return ""
        raise
    return done.stdout.strip() if done.returncode == 0 else ""


def _changed_paths(project_dir: Path, since_commit: str) -> List[str]:
    """Project files that differ from ``since_commit``, committed or not, plus new files."""
    if not since_commit:
        return []
    tracked = _git_strict(project_dir, "diff", "--name-only", since_commit)
    untracked = _git_strict(project_dir, "ls-files", "--others", "--exclude-standard")
    return sorted({line for line in (tracked + "\n" + untracked).splitlines() if line.strip()})


def commits_since(project_dir: Path, head: str, started_at: int) -> List[Tuple[str, str]]:
    """(commit, subject) of every commit made since the run started, oldest first.

    Read from the reflog as well as the log, so a commit that was reset or
    amended away afterwards is still listed. Reflog entries that only move
    HEAD to an existing commit (checkout, reset) add nothing.
    """
    tips = ["HEAD"]
    reflog = _git_strict(project_dir, "reflog", "show", "--date=unix", "--format=%H%x09%gd%x09%gs", "HEAD")
    for line in reflog.splitlines():
        commit, _tab, rest = line.partition("\t")
        selector, _tab, action = rest.partition("\t")
        moment = selector[selector.find("{") + 1: selector.rfind("}")]
        if not moment.isdigit() or int(moment) < int(started_at or 0):
            continue
        if commit and not action.startswith(REFLOG_MOVES_ONLY):
            tips.append(commit)
    log = _git_strict(project_dir, "log", "--reverse", "--format=%H%x09%s", *dict.fromkeys(tips), f"^{head}")
    found = []
    for line in log.splitlines():
        commit, _tab, subject = line.partition("\t")
        if commit:
            found.append((commit, subject))
    return found


def _read_policy(path: Path):
    """A policy file as parsed JSON, as raw text when it is not JSON, or None when absent."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _current_mode(project_dir: Path) -> str:
    from gate_hook import load_gate_config
    from mode_resolver import resolve_mode_from_config

    return resolve_mode_from_config(load_gate_config(project_dir)).name


def _canonical(body: dict) -> str:
    return json.dumps(body, sort_keys=True)


def _write(project_dir: Path, body: dict) -> None:
    from gate.flags import sign_text

    path = Path(project_dir) / BASELINE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    signature = sign_text(project_dir, SIGNATURE_LABEL, _canonical(body))
    path.write_text(json.dumps({"body": body, "sig": signature}, indent=2) + "\n", encoding="utf-8")


def read_baseline(project_dir: Path) -> Tuple[Optional[dict], str]:
    """(record, problem). No file → (None, ""). A file that cannot be trusted → (None, why)."""
    from gate.flags import text_signature_ok

    path = Path(project_dir) / BASELINE_RELATIVE
    if not path.is_file():
        return None, ""
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        body, signature = stored["body"], stored["sig"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, "the starting record is unreadable"
    if not isinstance(body, dict) or not text_signature_ok(
        project_dir, SIGNATURE_LABEL, _canonical(body), signature
    ):
        return None, "the starting record fails its signature — it was changed after a hook wrote it"
    return body, ""


def run_is_active(project_dir: Path) -> bool:
    """True while a run's starting record is open, or is present but cannot be trusted."""
    baseline, problem = read_baseline(project_dir)
    if problem:
        return True
    return baseline is not None and baseline.get("status") == STATUS_OPEN


def record_baseline(
    project_dir: Path,
    toolkit_dir: Optional[Path] = None,
    home: Optional[Path] = None,
) -> Optional[dict]:
    """Record the start of a run and return the record.

    An open record is returned as it is, never replaced. A record that cannot
    be trusted is left in place and None is returned.
    """
    existing, problem = read_baseline(project_dir)
    if problem:
        return None
    if existing is not None and existing.get("status") == STATUS_OPEN:
        return existing

    project_dir = Path(project_dir)
    head = _current_commit(project_dir)
    body = {
        "status": STATUS_OPEN,
        "started_at": int(time.time()),
        "head": head,
        "mode": _current_mode(project_dir),
        "policy": {relative: _read_policy(project_dir / relative) for relative in POLICY_FILES},
        # Files already changed when the run started are not the run's doing.
        "dirty": {
            relative: _file_hash(project_dir / relative) or ""
            for relative in _changed_paths(project_dir, head)
        },
        "files": gate_file_hashes(
            Path(toolkit_dir) if toolkit_dir else _TOOLKIT_ROOT,
            Path(project_dir),
            Path(home) if home else Path.home(),
        ),
    }
    _forget_run_records(project_dir)
    _write(project_dir, body)
    return body


def _forget_run_records(project_dir: Path) -> None:
    """Drop what the last run recorded, so a new run is judged on its own."""
    for relative in RUN_RECORDS:
        try:
            (Path(project_dir) / relative).unlink()
        except FileNotFoundError:
            pass


def close_baseline(project_dir: Path) -> None:
    """End the run. Does nothing when there is no trusted open record."""
    baseline, problem = read_baseline(project_dir)
    if problem or baseline is None or baseline.get("status") != STATUS_OPEN:
        return
    _write(project_dir, dict(baseline, status=STATUS_CLOSED, closed_at=int(time.time())))


def _append_line(project_dir: Path, relative: Path, entry: dict) -> None:
    path = Path(project_dir) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def read_lines(project_dir: Path, relative: Path) -> List[dict]:
    """Entries of a hook-owned record; a missing file or a bad line reads as nothing."""
    try:
        lines = (Path(project_dir) / relative).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def record_gate_pass(project_dir: Path) -> None:
    """Note that the current commit was made through the commit gate. Only during a run."""
    if not run_is_active(project_dir):
        return
    commit = _current_commit(project_dir)
    if commit:
        _append_line(project_dir, PASSES_RELATIVE, {"commit": commit, "at": int(time.time())})


def record_seen_file(project_dir: Path, file_path: str) -> None:
    """Note that an Edit/Write hook allowed a change to this file, and what it then held.

    Only during a run. The content hash is kept so a later change to the same
    file through the shell does not count as seen.
    """
    if not file_path or not run_is_active(project_dir):
        return
    resolved = os.path.realpath(os.path.join(str(project_dir), os.path.expanduser(file_path)))
    _append_line(project_dir, SEEN_RELATIVE, {"path": resolved, "sha": _file_hash(Path(resolved)) or ""})


def seen_file_hashes(project_dir: Path) -> Dict[str, str]:
    """For each file the Edit/Write hooks saw: the content it had the last time they saw it."""
    return {
        entry.get("path", ""): entry.get("sha", "")
        for entry in read_lines(project_dir, SEEN_RELATIVE)
    }


def approve_current_state(
    project_dir: Path,
    toolkit_dir: Optional[Path] = None,
    home: Optional[Path] = None,
) -> dict:
    """The user accepts everything as it stands: the present becomes the new starting point.

    For the user to run, never the agent (path protection refuses the command
    from the agent). It discards the old record, trusted or not.
    """
    try:
        (Path(project_dir) / BASELINE_RELATIVE).unlink()
    except FileNotFoundError:
        pass
    _forget_run_records(project_dir)
    return record_baseline(project_dir, toolkit_dir=toolkit_dir, home=home)


def ensure_baseline(project_dir: Path) -> None:
    """Record the starting point the first time a hook sees an active run."""
    from autopilot_state import is_active

    if not is_active(project_dir) or run_is_active(project_dir):
        return
    record_baseline(project_dir)


def main(argv: Optional[List[str]] = None) -> int:
    """For the user, by hand: ``check`` lists findings, ``approve`` accepts the current state."""
    import argparse

    from project_root import resolve_project_root

    parser = argparse.ArgumentParser(description="Gate integrity check for a pilot-assist run.")
    parser.add_argument("action", choices=("check", "approve"))
    action = parser.parse_args(argv).action
    project_dir = resolve_project_root()

    if action == "approve":
        approve_current_state(project_dir)
        print("Approved: the current state is the new starting point for this run.")
        return 0

    from gate_integrity_checks import detect, format_findings

    findings = detect(project_dir)
    print(format_findings(findings) or "Gate check: nothing found.")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
