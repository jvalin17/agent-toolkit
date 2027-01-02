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
import re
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
# Written by the commit gate when it lets a commit command through: where HEAD was then.
ATTEMPT_RELATIVE = Path(".session") / "gate-commit-attempt.json"
SESSION_STATE_RELATIVE = Path(".session") / "state.json"
# The starting commit of a project that has no commit yet.
UNBORN = "unborn"
# What git compares with when there is no commit to compare with.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# Branch tips that existed when the run started; commits reachable from them are not the run's.
MAX_KNOWN_TIPS = 500
# What one run leaves behind beside its starting record. A new run starts without them.
RUN_RECORDS = (PASSES_RELATIVE, SEEN_RELATIVE, LAST_FINDINGS_RELATIVE, HISTORY_RELATIVE, ATTEMPT_RELATIVE)
# A git command that takes longer than this is stopped and reported, not waited for.
GIT_TIMEOUT_SECONDS = 10
# Moving HEAD to a commit that already exists makes no new commit.
REFLOG_MOVES_ONLY = ("checkout:", "reset:")

# A finding the agent may fix itself; it still shows in the precommit report.
REPAIRABLE = "repairable"
# A finding only the user can clear. The agent is told to stop and report it.
USER_ONLY = "user_only"

# Folders of the toolkit whose files are the gates themselves: every file in
# them, at any depth, whatever its name (a rules file or a script with no
# extension changes what a hook does as much as a .py file).
GATE_CODE_DIRS = ("hooks", "gate", "hosts")
# Modules at the top of the toolkit are imported by the hooks ahead of anything else.
GATE_ROOT_PATTERN = "*.py"
# Written by the interpreter, not part of the gates.
SKIPPED_GATE_DIR = "__pycache__"
SKIPPED_GATE_SUFFIXES = frozenset({".pyc", ".pyo", ".swp", ".swo", ".log", ".orig", ".rej", ".tmp"})
REFLOG_LINE = re.compile(r"^[0-9a-f]+ ([0-9a-f]+) .*> (\d+) [+-]\d{4}\t?(.*)$")
# Policy files, hashed whole. Relative to the project.
POLICY_FILES = ("gates.json", ".claude/gates.json")
# Host settings files. Only the part that registers hooks is hashed, because
# the host rewrites the rest in normal use (a permission the user approves).
SETTINGS_FILES = (".claude/settings.json", ".claude/settings.local.json", ".gemini/settings.json")
REGISTRATION_KEYS = ("hooks", "disableAllHooks")
# Other hosts' hook registration files, hashed whole. Relative to project and home.
HOST_REGISTRATION_FILES = (
    ".cursor/hooks.json", ".grok/hooks.json", ".windsurf/hooks.json", ".codex/config.toml", ".codex/hooks.json",
    ".grok/hooks/agent-toolkit.json", ".devin/hooks.v1.json",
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

    toolkit_dir = Path(toolkit_dir)
    candidates = sorted(toolkit_dir.glob(GATE_ROOT_PATTERN)) if toolkit_dir.is_dir() else []
    for folder in GATE_CODE_DIRS:
        directory = toolkit_dir / folder
        if directory.is_dir():
            candidates += sorted(directory.rglob("*"))
    for path in candidates:
        inside = path.relative_to(toolkit_dir).parts
        # Caches, editor swap files and folder metadata are left by tools, not part of the gates.
        if SKIPPED_GATE_DIR in inside or any(part.startswith(".") for part in inside):
            continue
        if path.suffix in SKIPPED_GATE_SUFFIXES or path.name.endswith("~"):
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
    """The commit HEAD is at.

    "" for a project that is not in git; ``UNBORN`` for a repository with no
    commit yet. A git that hangs, or a branch that cannot be read, is neither:
    it raises GitFailed, so a starting record is never written with an empty
    commit by accident.
    """
    try:
        inside = _run_git(project_dir, "rev-parse", "--is-inside-work-tree")
    except GitFailed as exc:
        if "could not be started" in str(exc):
            return ""
        raise
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return ""
    done = _run_git(project_dir, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if done.returncode == 0 and done.stdout.strip():
        return done.stdout.strip()
    branch = _run_git(project_dir, "symbolic-ref", "-q", "HEAD")
    if branch.returncode == 0 and branch.stdout.strip():
        listed = _run_git(project_dir, "for-each-ref", branch.stdout.strip())
        if listed.returncode == 0 and not listed.stdout.strip() and not listed.stderr.strip():
            return UNBORN
    raise GitFailed("git rev-parse could not read the current commit")


def _reflog(project_dir: Path) -> List[Tuple[str, int, str]]:
    """(commit, when, what moved HEAD there) for every move of HEAD git has logged.

    Read from the log file, so it also works on a branch that has no commit yet.
    """
    where = _git_strict(project_dir, "rev-parse", "--git-path", "logs/HEAD").strip()
    try:
        lines = (Path(project_dir) / where).read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise GitFailed(f"the reflog could not be read ({exc})") from exc
    entries = []
    for line in lines:
        match = REFLOG_LINE.match(line)
        if match:
            entries.append((match.group(1), int(match.group(2)), match.group(3)))
    return entries


def _diff_base(head: str) -> str:
    return EMPTY_TREE if head == UNBORN else head


def _changed_paths(project_dir: Path, since_commit: str) -> List[str]:
    """Project files that differ from ``since_commit``, committed or not, plus new files.

    Paths are relative to the project folder, also when it sits below the top
    of its repository. A moved file counts as removed in one place and new in
    the other, so a test file moved out of the way is seen as gone.
    """
    if not since_commit:
        return []
    tracked = _git_strict(
        project_dir, "diff", "--name-only", "--no-renames", "--relative", _diff_base(since_commit),
    )
    untracked = _git_strict(project_dir, "ls-files", "--others", "--exclude-standard")
    return sorted({line for line in (tracked + "\n" + untracked).splitlines() if line.strip()})


def _known_tips(project_dir: Path) -> List[str]:
    """Commits the branches and tags pointed at when the run started."""
    listed = _git(
        project_dir, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/remotes", "refs/tags",
    ) or ""
    return list(dict.fromkeys(line.strip() for line in listed.splitlines() if line.strip()))[:MAX_KNOWN_TIPS]


def commits_since(
    project_dir: Path, head: str, started_at: int, known: Optional[List[str]] = None,
) -> List[Tuple[str, str]]:
    """(commit, subject) of every commit made since the run started, oldest first.

    Read from the reflog as well as the log, so a commit that was reset or
    amended away afterwards is still listed. Reflog entries that only move
    HEAD to an existing commit (checkout, reset) add nothing, and commits
    already on a branch when the run started (``known``) are not the run's.
    """
    if not head:
        return []
    current = _current_commit(project_dir)
    if current == "":
        return []
    # On a branch with no commit yet there is no HEAD to walk from, but the
    # reflog still holds what was committed before the switch.
    tips = [] if current == UNBORN else ["HEAD"]
    for commit, moment, action in _reflog(project_dir):
        if moment >= int(started_at or 0) and not action.startswith(REFLOG_MOVES_ONLY):
            tips.append(commit)
    if not tips:
        return []
    excluded = [] if head == UNBORN else [head]
    excluded += [tip for tip in (known or []) if tip != head]
    log = _git_strict(
        project_dir, "log", "--reverse", "--format=%H%x09%s",
        *dict.fromkeys(tips), *(f"^{commit}" for commit in excluded),
    )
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


def _session_started_at(project_dir: Path) -> Optional[int]:
    """When the current session started, from hook-owned session state; None if not known."""
    try:
        state = json.loads((Path(project_dir) / SESSION_STATE_RELATIVE).read_text(encoding="utf-8"))
        return int(state["session_start"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _continues(closed: Optional[dict], project_dir: Path) -> bool:
    """True when a new record must carry on from the last one instead of starting from now.

    A run ends at a clean gated commit. If the next run starts in the same
    session, it starts from that commit: the agent's own state file decides
    when checking resumes, and it must not be able to hide what was done in
    between. In a later session the gap is the owner's own work, and the
    record starts from the present. When the session's start is not known,
    the record carries on (the stricter reading).
    """
    if not closed or closed.get("status") != STATUS_CLOSED or "closed_head" not in closed:
        return False
    session_start = _session_started_at(project_dir)
    return session_start is None or int(closed.get("closed_at", 0)) >= session_start


def _dirty_now(project_dir: Path, head: str) -> Dict[str, str]:
    return {
        relative: _file_hash(Path(project_dir) / relative) or ""
        for relative in _changed_paths(project_dir, head)
    }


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
    if _continues(existing, project_dir):
        body = {key: value for key, value in existing.items() if not key.startswith("closed_")}
        body.update(
            status=STATUS_OPEN, started_at=existing["closed_at"],
            head=existing["closed_head"], dirty=existing.get("closed_dirty", {}),
        )
        # Gate passes and seen files were still being recorded while the run
        # was closed, so gated work done in between is not held against it.
        _forget(project_dir, (LAST_FINDINGS_RELATIVE, HISTORY_RELATIVE))
    else:
        _forget(project_dir, RUN_RECORDS)
        head = _current_commit(project_dir)
        from gate_accepts import toolkit_commit

        body = {
            "status": STATUS_OPEN,
            "toolkit": toolkit_commit(Path(toolkit_dir) if toolkit_dir else _TOOLKIT_ROOT),
            "started_at": int(time.time()),
            "head": head,
            "known": _known_tips(project_dir) if head else [],
            "mode": _current_mode(project_dir),
            "policy": {relative: _read_policy(project_dir / relative) for relative in POLICY_FILES},
            # Files already changed when the run started are not the run's doing.
            "dirty": _dirty_now(project_dir, head),
            "files": gate_file_hashes(
                Path(toolkit_dir) if toolkit_dir else _TOOLKIT_ROOT,
                Path(project_dir),
                Path(home) if home else Path.home(),
            ),
        }
    _write(project_dir, body)
    return body


def is_recording(project_dir: Path) -> bool:
    """True while gate passes and seen files are kept: during a run, and after one that may carry on."""
    baseline, problem = read_baseline(project_dir)
    if problem:
        return True
    if baseline is None:
        return False
    return baseline.get("status") == STATUS_OPEN or _continues(baseline, Path(project_dir))


def _forget(project_dir: Path, records: tuple) -> None:
    """Drop what the last run recorded, so a new run is judged on its own."""
    for relative in records:
        try:
            (Path(project_dir) / relative).unlink()
        except FileNotFoundError:
            pass


def close_baseline(project_dir: Path) -> None:
    """End the run. Does nothing when there is no trusted open record.

    The commit and the uncommitted changes at this moment are kept, so a run
    that resumes in the same session is compared with them.
    """
    baseline, problem = read_baseline(project_dir)
    if problem or baseline is None or baseline.get("status") != STATUS_OPEN:
        return
    head = _current_commit(project_dir)
    _write(project_dir, dict(
        baseline, status=STATUS_CLOSED, closed_at=int(time.time()),
        closed_head=head, closed_dirty=_dirty_now(project_dir, head),
    ))


def _append_line(project_dir: Path, relative: Path, entry: dict) -> None:
    path = Path(project_dir) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def read_lines(project_dir: Path, relative: Path) -> List[dict]:
    """Entries of a hook-owned record; a missing file or a bad line reads as nothing."""
    try:
        lines = (Path(project_dir) / relative).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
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


def note_commit_attempt(project_dir: Path) -> None:
    """The commit gate let a commit command through: remember where HEAD is now. Only while recording."""
    if not is_recording(project_dir):
        return
    path = Path(project_dir) / ATTEMPT_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"head": _current_commit(project_dir)}), encoding="utf-8")


def record_gate_pass(project_dir: Path) -> bool:
    """Note every commit the gated command just made. True when it made at least one.

    Only during a run, and only for a command the commit gate noted first: the
    commits between where HEAD was then and where it is now. A command that
    made no commit passes nothing, so an earlier commit made past the gate is
    not cleared by a later `git commit` that had nothing to do.
    """
    if not is_recording(project_dir):
        return False
    path = Path(project_dir) / ATTEMPT_RELATIVE
    try:
        before = json.loads(path.read_text(encoding="utf-8"))["head"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        path.unlink()
    except OSError:
        pass
    now = _current_commit(project_dir)
    if now in ("", UNBORN) or now == before:
        return False
    made = _git_strict(
        project_dir, "rev-list", now, *([] if before in ("", UNBORN) else [f"^{before}"]),
    ).split()
    for commit in made:
        _append_line(project_dir, PASSES_RELATIVE, {"commit": commit, "at": int(time.time())})
    return bool(made)


def record_seen_file(project_dir: Path, file_path: str) -> None:
    """Note that an Edit/Write hook allowed a change to this file, and what it then held.

    Only during a run. The content hash is kept so a later change to the same
    file through the shell does not count as seen.
    """
    if not file_path or not is_recording(project_dir):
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
    _forget(project_dir, RUN_RECORDS)
    return record_baseline(project_dir, toolkit_dir=toolkit_dir, home=home)


def accept_settings(project_dir: Path, before: dict, after: dict) -> None:
    """The user changed settings in the chat during a run: only the keys they changed get a new starting value.

    Anything else that differs in gates.json is still reported. Called by the prompt hook, which alone sees what the user types.
    """
    body, problem = read_baseline(project_dir)
    if problem or not body:
        return
    was = body.get("policy", {}).get("gates.json")
    if was is not None and not isinstance(was, dict):
        return
    policy = dict(was or {})
    for key in {*before, *after}:
        if key != "mode" and before.get(key) != after.get(key):  # the mode has its own check: raising it is fine
            policy.pop(key, None)
            if key in after:
                policy[key] = after[key]
    body["policy"]["gates.json"] = policy
    _write(project_dir, body)
    record_seen_file(project_dir, str(Path(project_dir) / "gates.json"))


def ensure_baseline(project_dir: Path) -> None:
    """Record the starting point the first time a hook sees an active run."""
    from pilot_door import run_is_going

    if not run_is_going(project_dir) or run_is_active(project_dir):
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
