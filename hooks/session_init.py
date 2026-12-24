#!/usr/bin/env python3
"""Session init hook — SessionStart hook.

Runs on SessionStart. Responsibilities:
- Initialize .session/state.json (fresh counters)
- Scan project .md files (priority ordering)
- Hook integrity check
- Clear stale .gates/
- HANDOFF.md → inject continuation context

Single entry point: main() reads stdin JSON, outputs JSON response.
"""

if __name__ == "__main__":  # developer mode: first, before any other import (dev_mode.py)
    import os

    if os.environ.get("AGENT_TOOLKIT_DEV") == "1":
        try:
            from dev_mode import announce_and_exit_if_on

            announce_and_exit_if_on(__file__)
        except Exception as exc:  # noqa: BLE001 — a fault in the check means "not on": enforce as normal
            import sys

            sys.stderr.write(f"developer mode check failed, so hooks stay on: {exc!r}\n")

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Ensure sibling modules are importable regardless of CWD
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
_sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "roles"))

from gate_hook import get_config_value, load_gate_config
from session_monitor import SessionState, save_state

# --- Configuration ---

PRIORITY_FILES = ["HANDOFF.md", "project-state.md", "CLAUDE.md", "DECISIONS.md"]
# A priority file is read at every session start: past this size the model is told to shorten it.
PRIORITY_FILE_MAX_CHARS = 12_000
SCAN_DIRS = ["requirements", "architecture"]
EXCLUDED_ROOT_FILES = {"README.md", "HANDOFF.md", "project-state.md", "CLAUDE.md", "DECISIONS.md"}

REQUIRED_HOOKS = [
    "gate_hook.py", "skill_passed.py", "gate_cleanup.py",
    "route_to_skill.py", "session_init.py", "session_monitor.py",
    "tdd_enforce.py",
]

SETTINGS_CHECKED_HOOKS = ["gate_hook.py", "session_monitor.py", "skill_passed.py"]

from mode_resolver import resolve_mode_from_config, DEFAULT_MODE


# --- Core functions ---


def load_session_config(project_dir: Path) -> dict:
    """Load all session-relevant settings from gates.json with env overrides."""
    config = load_gate_config(project_dir)
    mode = resolve_mode_from_config(config)
    return {
        "mode": mode.name,
        "compact_at_minutes": get_config_value(config, "compact_at_minutes", 70),
        "max_session_minutes": get_config_value(config, "max_session_minutes", 200),
        "skill_routing": get_config_value(config, "skill_routing", True),
        "continue": get_config_value(config, "continue", False),
        "model": get_config_value(config, "model", "auto"),
        "gate_protect": get_config_value(config, "gate_protect", True),
        "report_protect": get_config_value(config, "report_protect", True),
        "canary": get_config_value(config, "canary", "Hey"),
    }


def scan_project_files(project_dir: Path) -> Tuple[List[str], int]:
    """Scan project for .md files with priority ordering.

    Returns (file_entries: list[str], report_count: int).
    Priority files first, then requirements/architecture, then other root .md files.
    README.md is excluded. Reports are counted but not listed.
    """
    files = []

    # Priority files
    for filename in PRIORITY_FILES:
        if (project_dir / filename).is_file():
            entry = f"- {filename} (PRIORITY — read this first)"
            try:
                size = len((project_dir / filename).read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                size = 0
            if size > PRIORITY_FILE_MAX_CHARS:
                entry += (
                    f" — {size:,} characters, read at every session start. Keep current state here "
                    f"and move finished work to a file under archive/."
                )
            files.append(entry)

    # Requirements and architecture directories
    for dirname in SCAN_DIRS:
        dir_path = project_dir / dirname
        if dir_path.is_dir():
            for md_file in sorted(dir_path.glob("*.md")):
                files.append(f"- {dirname}/{md_file.name}")

    # Count reports (don't list individually)
    report_count = 0
    reports_dir = project_dir / "reports"
    if reports_dir.is_dir():
        report_count = len(list(reports_dir.rglob("*.md")))

    # Other root .md files (not priority, not README)
    for md_file in sorted(project_dir.glob("*.md")):
        if md_file.name not in EXCLUDED_ROOT_FILES:
            files.append(f"- {md_file.name}")

    return files, report_count


def init_session_state(
    session_dir: Path,
    mode: str = "normal",
    compact_at_minutes: int = 70,
    max_session_minutes: int = 200,
    gate_protect: bool = True,
    report_protect: bool = True,
    continue_mode: bool = False,
) -> SessionState:
    """Initialize .session/state.json with fresh counters."""
    session_dir.mkdir(parents=True, exist_ok=True)
    state = SessionState(
        session_start=int(time.time()),
        mode=mode,
        compact_at_minutes=compact_at_minutes,
        max_session_minutes=max_session_minutes,
        gate_protect=gate_protect,
        report_protect=report_protect,
        continue_mode=continue_mode,
    )
    state_file = session_dir / "state.json"
    save_state(state, state_file)
    return state


def resolve_toolkit_hooks_dir(project_dir: Path) -> Path:
    """Return the toolkit hooks directory (not project_dir/hooks/).

    Hooks are registered in ~/.claude/settings.json and live in the
    agent-toolkit clone. User projects only have .agent-toolkit/, not hooks/.
    """
    here = Path(__file__).resolve().parent
    if (here / "gate_hook.py").is_file():
        return here

    config_path = project_dir / ".agent-toolkit" / "config.json"
    if config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            toolkit_path = data.get("toolkit_path")
            if toolkit_path:
                candidate = Path(toolkit_path) / "hooks"
                if (candidate / "gate_hook.py").is_file():
                    return candidate
        except (json.JSONDecodeError, OSError, TypeError):
            pass

    return here


def _extract_settings_commands(settings: dict) -> list[str]:
    """Flatten all hook command strings from settings.json."""
    commands: list[str] = []
    hooks_obj = settings.get("hooks")
    if not isinstance(hooks_obj, dict):
        return commands
    for entries in hooks_obj.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for hook in entry.get("hooks", []):
                if isinstance(hook, dict):
                    cmd = hook.get("command", "")
                    if isinstance(cmd, str) and cmd:
                        commands.append(cmd)
    return commands


def check_hook_integrity(
    project_dir: Path,
    settings_path: Optional[Path],
    in_claude_code: bool = True,
) -> List[str]:
    """Check toolkit hooks exist and are registered in ~/.claude/settings.json.

    Another host registers them in its own file, and a hook that runs there is
    the proof: ``in_claude_code=False`` leaves Claude Code's settings out of it.

    Does NOT look for hooks under project_dir/hooks/ — that path is not used
    by the harness. Returns list of warning strings.
    """
    warnings: list[str] = []
    hooks_dir = resolve_toolkit_hooks_dir(project_dir)

    for hook_name in REQUIRED_HOOKS:
        hook_path = hooks_dir / hook_name
        if not hook_path.is_file():
            warnings.append(
                f"MISSING toolkit hook: {hook_name} (expected in {hooks_dir})"
            )
        elif not hook_name.endswith(".py") and not os.access(hook_path, os.X_OK):
            warnings.append(f"NOT EXECUTABLE: {hook_name}")

    if not in_claude_code:
        return warnings

    if settings_path and settings_path.is_file():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            commands = _extract_settings_commands(settings)
            for hook_name in SETTINGS_CHECKED_HOOKS:
                if not any(hook_name in cmd for cmd in commands):
                    warnings.append(
                        f"NOT REGISTERED in ~/.claude/settings.json: {hook_name} "
                        f"(run ./install.sh from agent-toolkit)"
                    )
        except (json.JSONDecodeError, OSError):
            warnings.append(
                "Could not parse ~/.claude/settings.json — run ./install.sh"
            )
    else:
        warnings.append(
            "No ~/.claude/settings.json — hooks not registered (run ./install.sh)"
        )

    return warnings


def detect_continuation(project_dir: Path) -> Tuple[bool, str, int]:
    """Detect if this is a continuation session from HANDOFF.md.

    Returns (is_continuation: bool, goal: str, session_number: int).
    """
    handoff_path = project_dir / "HANDOFF.md"
    if not handoff_path.is_file():
        return False, "", 0

    content = handoff_path.read_text(encoding="utf-8")

    # COMPLETE marker means nothing to continue
    if "## COMPLETE" in content:
        return False, "", 0

    # Extract goal from ## Goal section
    goal = ""
    goal_match = re.search(
        r"## Goal\s*\n\s*\n(.+?)(?:\n\s*\n|\n##|\Z)",
        content,
        re.DOTALL,
    )
    if goal_match:
        goal = goal_match.group(1).strip()

    # Extract session number
    session_number = 0
    number_match = re.search(r"Number:\s*(\d+)", content)
    if number_match:
        session_number = int(number_match.group(1))

    return True, goal, session_number


def continuation_message(project_dir: Path, continuation: dict) -> str:
    """What a new session is told about the HANDOFF.md it finds."""
    import pilot_door

    goal = continuation.get("goal", "")
    of_a_run = pilot_door.handoff_message(project_dir, goal)
    if of_a_run:
        return of_a_run
    message = f"CONTINUATION SESSION: This is session {continuation.get('session_number', 0)} of an auto-continuation run."
    if goal:
        message += f"\nGOAL: {goal}"
    return message + "\nRead HANDOFF.md FIRST and continue from where the previous session left off."


def clear_stale_gates(project_dir: Path) -> List[str]:
    """Clear stale .gates/ files from previous session.

    Returns list of warning strings.
    """
    warnings = []
    gates_dir = project_dir / ".gates"
    if not gates_dir.is_dir():
        return warnings

    gate_files = list(gates_dir.iterdir())
    if gate_files:
        count = len(gate_files)
        warnings.append(
            f"STALE GATE FILES: .gates/ had {count} files from previous session (cleared)"
        )
        shutil.rmtree(gates_dir)

    return warnings


def check_gate_commands(project_dir: Path) -> List[str]:
    """Warnings for gates.json commands the gate refuses to run.

    Never raises: a session must start even when the config or the policy
    module cannot be read.
    """
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in _sys.path:
            _sys.path.insert(0, root)
        from gate.command_policy import audit_commands

        issues = audit_commands(load_gate_config(project_dir))
    except Exception:  # noqa: BLE001 — a warning must never block session start
        return []
    return [
        f"gates.json {key} is refused by the gate ({reason}); that check fails on every "
        "/precommit until it is changed. Agents cannot edit gates.json — tell the user now "
        f"and ask them to run: agent-toolkit-setup --{key.replace('_', '-')} \"<real command>\""
        for key, reason in issues
    ]


def check_mode_name(project_dir: Path) -> List[str]:
    """A warning when the mode in gates.json is not a mode. Never raises."""
    try:
        from mode_resolver import mode_problem

        problem = mode_problem(load_gate_config(project_dir))
    except Exception:  # noqa: BLE001 — a warning must never block session start
        return []
    return [problem + " Agents cannot edit that file — tell the user now."] if problem else []


def check_double_install() -> List[str]:
    """A warning when this copy and an enabled plugin copy are both installed. Never raises."""
    try:
        scripts = str(toolkit_root() / "scripts")
        if scripts not in _sys.path:
            _sys.path.insert(0, scripts)
        from install_check import double_install_warning

        warning = double_install_warning(Path.home() / ".claude", toolkit_root())
    except Exception:  # noqa: BLE001 — a warning must never block session start
        return []
    return [warning] if warning else []


def session_warnings(project_dir: Path) -> List[str]:
    """Settings problems the user should hear about at session start."""
    return check_gate_commands(project_dir) + check_mode_name(project_dir) + check_double_install()


def build_context(
    files: List[str],
    report_count: int,
    warnings: List[str],
    continuation: Optional[Dict[str, object]],
    mode: Optional[str] = None,
    session_config: Optional[Dict[str, object]] = None,
    role_context: Optional[str] = None,
    canary: Optional[str] = None,
) -> str:
    """Build the full context string for SessionStart.

    Args:
        files: List of file entry strings from scan_project_files
        report_count: Number of report .md files
        warnings: List of integrity warning strings
        continuation: Dict with 'goal' and 'session_number', or None
        role_context: Role advisory context string from detect_role.py
        mode: Agent toolkit mode ("normal", "strict", or None for default)
        session_config: Full config dict from load_session_config
    """
    parts = [
        "AGENT TOOLKIT ACTIVE — You must follow skill workflows for all tasks.",
        f"Toolkit folder: <toolkit> = {toolkit_root()}  (skill instructions write <toolkit> for this path)",
    ]

    # Config summary
    if session_config:
        cfg_items = [
            f"mode={session_config.get('mode', DEFAULT_MODE)}",
            f"skill_routing={session_config.get('skill_routing', True)}",
            f"compact_at_minutes={session_config.get('compact_at_minutes', 70)}",
            f"max_session_minutes={session_config.get('max_session_minutes', 200)}",
            f"model={session_config.get('model', 'auto')}",
            f"gate_protect={session_config.get('gate_protect', True)}",
            f"report_protect={session_config.get('report_protect', True)}",
        ]
        parts.append(f"Config: {', '.join(cfg_items)}")

    # Canary context-loss detection
    if canary:
        parts.append("")
        parts.append(
            f"CANARY: Start every response with \"{canary}\". "
            f"This is a context-loss detector — a hook verifies compliance. "
            f"If you forget, the hook will suggest starting a new session."
        )

    # Role context (from detect_role.py)
    if role_context:
        parts.append("")
        parts.append(role_context)

    # Continuation context (prominent, before file list)
    if continuation:
        parts.append("")
        parts.append(continuation_message(get_project_dir(), continuation))

    parts.append("")
    parts.append("SESSION START: Read project context before doing anything.")
    parts.append("")
    parts.append("PROJECT FILES TO READ FIRST:")

    if files:
        for entry in files:
            parts.append(entry)
        if report_count > 0:
            parts.append(
                f"- reports/ directory has {report_count} report(s) "
                f"— read only if relevant to current task"
            )
        parts.append("")
        parts.append(
            "READ THESE FILES NOW before responding to the user. "
            "They contain decisions, feature status, warnings, and context you need. "
            "The user cannot remember all details — these files ARE the memory."
        )
    else:
        parts.append("No project .md files found. This may be a new project or first session.")

    parts.append("")
    parts.append("""MANDATORY RULES:
1. NEVER edit code without following a skill workflow. Read the skill .md file first.
2. For bug fixes: follow /debug_tool (hypothesis-driven, test-first)
3. For new features: follow /implementation (plan, TDD, slabs)
4. For refactors: follow /implementation in refactor mode
5. ALWAYS write a failing test BEFORE fixing or implementing
6. ALWAYS run /precommit before git commit (harness hook blocks without it)
7. Keep responses SHORT. Ask ONE question at a time. Don't dump information.
8. After implementing a feature, update project-state.md — strikethrough completed features
9. Every decision needs evidence. Cite file:line, requirement, or research.

RESPONSE STYLE:
- Ask focused questions, one at a time
- Don't explain what you're going to do — just do it
- Show evidence (file:line) for every claim
- If unsure, ask. Don't assume.

AVAILABLE SKILLS: /requirements /architecture /implementation /debug_tool /verify /precommit /evaluate /reviewer /assess /explore /setup /status /updater

SESSION MONITOR ACTIVE: This session is tracked. Cumulative output bytes and context compaction are the active limits. Warning at 500KB output, hard stop at 700KB or first compaction — you get 10 tool calls to write HANDOFF.md and commit, then all non-handoff operations are blocked. Exchange count is tracked for diagnostics only.

G-SESSION-1: You must NEVER read, write, edit, or delete files in the .session/ directory. Session state is managed exclusively by hooks. Any attempt to modify .session/ will be blocked.""")

    # Integrity warnings
    if warnings:
        parts.append("")
        parts.append("HARNESS INTEGRITY WARNINGS:")
        for warning in warnings:
            parts.append(f"  - {warning}")
        parts.append(
            "Run ./install.sh from the agent-toolkit clone to register hooks in "
            "~/.claude/settings.json. Do NOT proceed until hooks are verified."
        )

    return "\n".join(parts)


# --- Helpers for testability ---


def get_project_dir() -> Path:
    """The project the session works on, also when it starts in a subfolder."""
    from project_files import here

    return here()


def get_settings_path() -> Optional[Path]:
    """Get the settings.json path."""
    settings = Path.home() / ".claude" / "settings.json"
    return settings if settings.is_file() else None


def toolkit_root() -> Path:
    """Directory containing update.sh (parent of hooks/)."""
    return Path(__file__).resolve().parent.parent


def run_toolkit_update() -> None:
    """Pull latest toolkit and sync install state. Never blocks session."""
    update_script = toolkit_root() / "update.sh"
    if not update_script.is_file():
        return
    try:
        result = subprocess.run(
            ["bash", str(update_script)],
            cwd=str(toolkit_root()),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            if detail:
                sys.stderr.write(f"update.sh failed: {detail}\n")
    except (OSError, subprocess.TimeoutExpired) as exc:
        sys.stderr.write(f"update.sh failed: {exc}\n")


# --- Main entry point ---


def main() -> int:
    """Read SessionStart event from stdin, output JSON context response."""
    from hook_io import read_hook_event

    event = read_hook_event(sys.stdin.read())

    project_dir = get_project_dir()
    settings_path = get_settings_path()
    session_dir = project_dir / ".session"

    # 0. Pull + sync toolkit (session load)
    in_claude_code = event.get("asked_by") != "host_hook"
    if in_claude_code:  # the update links into ~/.claude, which is Claude Code's
        run_toolkit_update()

    # 1. Load config from gates.json
    session_config = load_session_config(project_dir)
    mode = session_config["mode"]

    # 2. Initialize session state with config
    init_session_state(
        session_dir,
        mode=mode,
        compact_at_minutes=session_config["compact_at_minutes"],
        max_session_minutes=session_config["max_session_minutes"],
        gate_protect=session_config["gate_protect"],
        report_protect=session_config["report_protect"],
        continue_mode=session_config["continue"],
    )

    # 3. Clear stale gates
    gate_warnings = clear_stale_gates(project_dir)

    # 4. Hook integrity check
    integrity_warnings = check_hook_integrity(project_dir, settings_path, in_claude_code)
    all_warnings = gate_warnings + integrity_warnings + session_warnings(project_dir)

    # 5. Scan project files
    files, report_count = scan_project_files(project_dir)

    # 6. Detect continuation
    continuation = None
    is_continuation, goal, session_number = detect_continuation(project_dir)
    if is_continuation:
        continuation = {"goal": goal, "session_number": session_number}

    # 7. Detect roles (fast — file pattern matching only)
    role_context = None
    try:
        from detect_role import detect_roles, load_role_context
        roles_dir = toolkit_root() / "roles"
        config_roles = get_config_value(
            load_gate_config(project_dir), "roles", None,
        )
        config_add = get_config_value(
            load_gate_config(project_dir), "roles_add", None,
        )
        config_exclude = get_config_value(
            load_gate_config(project_dir), "roles_exclude", None,
        )
        max_roles = get_config_value(
            load_gate_config(project_dir), "roles_max", 4,
        )
        detected = detect_roles(
            project_dir,
            config_roles=config_roles,
            config_add=config_add,
            config_exclude=config_exclude,
            max_roles=max_roles,
        )
        if detected:
            role_names = [r["name"] for r in detected]
            transparent = get_config_value(
                load_gate_config(project_dir), "transparent", False,
            )
            role_context = load_role_context(role_names, roles_dir=roles_dir,
                                             max_roles=max_roles,
                                             transparent=transparent)
    except Exception as exc:
        sys.stderr.write(f"Role detection skipped: {exc}\n")

    # 8. Build context
    canary = session_config.get("canary", "")
    context = build_context(
        files, report_count, all_warnings, continuation,
        mode=mode, session_config=session_config,
        role_context=role_context,
        canary=canary,
    )

    try:
        import pilot_door

        context = "\n".join([*pilot_door.put_back_leftovers(project_dir), context])
    except Exception as exc:  # noqa: BLE001 — said, and the session starts; the next precommit tries again
        sys.stderr.write(f"A file a stopped check left changed could not be put back: {exc}\n")

    if event.get("source") in (None, "", "startup", "clear"):  # not in the middle of a session that goes on
        try:
            from setup_in_chat import offer

            context = "\n\n".join(part for part in (offer(project_dir), context) if part)
        except Exception as exc:  # noqa: BLE001 — an offer must not stop the session from starting
            sys.stderr.write(f"Setup offer skipped: {exc}\n")

    # 8. Output JSON
    output = json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context,
        }
    })
    sys.stdout.write(output)
    sys.stdout.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
