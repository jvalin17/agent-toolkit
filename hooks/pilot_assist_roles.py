#!/usr/bin/env python3
"""Role agents in a /pilot-assist run: who reviews, in how many agents, and was every role answered?

Any of the toolkit's roles may be active in a run. Two things are decided by
a script, not by the agent:

**How many agents.** ``role_agent_cap`` in gates.json (4 when left out) is
the most reviewer agents a run spawns, however many roles are active. Roles
are put together into that many agents; a role in ``dedicated_roles``
(``["security"]`` when left out) always gets an agent to itself. Role agents
are spawned only once the scripted review reports no gap.

**Was every role answered.** ``.scratch/pilot-assist/role-checks.json`` has
one entry for each active role: what the role asked for at the requirements
stage (``input``) and what it found at the reviewer stage (``verdict``).

    {"roles": [{"role": "security", "input": "Refunds need the same login as payments",
                "verdict": "pass: refund endpoint checks the session, test_refund_needs_login"}]}

An input with no verdict blocks /reviewer: something a role asked for was
never looked at again.

Standard library only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

CONFIG_CAP = "role_agent_cap"
CONFIG_DEDICATED = "dedicated_roles"
DEFAULT_CAP = 4
DEFAULT_DEDICATED = ("security",)
CHECKS_RELATIVE = Path(".scratch") / "pilot-assist" / "role-checks.json"
MAX_LISTED = 10
ALL_ROLES_AT_MOST = 19


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001
        return {}


def read_checks(project_dir: Path) -> Tuple[List[dict], str]:
    """(entries as {"role", "input", "verdict"}, problem). No entries and no problem when there is no file."""
    path = Path(project_dir) / CHECKS_RELATIVE
    if not path.is_file():
        return [], ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"{CHECKS_RELATIVE} cannot be read as JSON ({exc})"
    rows = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return [], f'{CHECKS_RELATIVE} must be an object with a list "roles"'
    entries: List[dict] = []
    seen: set = set()
    for position, row in enumerate(rows, start=1):
        role = " ".join(str(row.get("role") or "").split()).lower() if isinstance(row, dict) else ""
        if not role:
            return [], f"{CHECKS_RELATIVE}: entry {position} names no role"
        if role in seen:
            return [], f"{CHECKS_RELATIVE}: the role {role} has two entries; one entry for a role"
        seen.add(role)
        entries.append({
            "role": role, "input": " ".join(str(row.get("input") or "").split()), "verdict": " ".join(str(row.get("verdict") or "").split()),
        })
    return entries, ""


def detected_roles(project_dir: Path) -> List[str]:
    """Roles the project's files point to, when the run's own list names none."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "roles"))
        from detect_role import detect_roles

        return [str(found["name"]) for found in detect_roles(Path(project_dir), max_roles=ALL_ROLES_AT_MOST)]
    except Exception:  # noqa: BLE001 — no detection is no roles, not a crash
        return []


def active_roles(project_dir: Path) -> List[str]:
    entries, _problem = read_checks(project_dir)
    return [entry["role"] for entry in entries] or detected_roles(project_dir)


def clusters(roles: List[str], cap: int = DEFAULT_CAP, dedicated: Tuple[str, ...] = DEFAULT_DEDICATED) -> List[List[str]]:
    """Roles put into at most ``cap`` agents. A dedicated role is alone in its agent, even when that goes over the cap."""
    roles = list(dict.fromkeys(roles))
    alone = [[role] for role in roles if role in dedicated]
    shared = [role for role in roles if role not in dedicated]
    if not shared:
        return alone
    agents = max(1, min(max(cap, 1) - len(alone), len(shared)))
    groups: List[List[str]] = [[] for _ in range(agents)]
    for position, role in enumerate(shared):
        groups[position % agents].append(role)
    return alone + groups


def plan(project_dir: Path) -> dict:
    """What `atk.py pilot-assist roles` prints: the agents to spawn, or why none may be spawned yet."""
    from pilot_assist_review import _guarded

    project_dir = Path(project_dir)
    config = _config(project_dir)
    try:
        cap = int(config.get(CONFIG_CAP) or DEFAULT_CAP)
    except (TypeError, ValueError):
        cap = DEFAULT_CAP
    dedicated = config.get(CONFIG_DEDICATED)
    dedicated = tuple(str(role).lower() for role in dedicated) if isinstance(dedicated, list) else DEFAULT_DEDICATED
    roles = active_roles(project_dir)
    gaps = _guarded(project_dir, True, "the role plan")[0]
    return {
        "may_spawn": not gaps, "gaps": gaps, "cap": cap, "dedicated": list(dedicated), "roles": roles,
        "agents": [] if gaps else clusters(roles, cap, dedicated),
    }


def reviewer_gaps(project_dir: Path) -> List[str]:
    """What blocks /reviewer in a run: a role's input that got no verdict, or a role file that cannot be used."""
    try:
        from pilot_assist_state import run_is_going

        project_dir = Path(project_dir)
        if not run_is_going(project_dir):
            return []
        entries, problem = read_checks(project_dir)
        if problem:
            return [f"role checks: {problem}"]
        unanswered = [f"{entry['role']} ({entry['input'][:120]})" for entry in entries if entry["input"] and not entry["verdict"]]
        if unanswered:
            return [
                f"role checks: {len(unanswered)} of {len(entries)} roles asked for something at the requirements stage and gave "
                f"no verdict at review — {'; '.join(unanswered[:MAX_LISTED])}"
            ]
        return []
    except Exception as exc:  # noqa: BLE001 — a crash must read as "not checked", never as "answered"
        return [
            f"The role checks could not be looked at ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ]
