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

What blocks /reviewer in a run: no file at all (an empty list is the stated
choice that no role has a say), an input with no verdict, a verdict that
does not say pass or fail with what shows it, a failing verdict, and an
input that was seen earlier in the run and has since been removed or
reworded. The inputs seen are kept in the hooks' own folder for that.

Standard library only.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from project_files import agents_file

CONFIG_CAP = "role_agent_cap"
CONFIG_DEDICATED = "dedicated_roles"
DEFAULT_CAP = 4
DEFAULT_DEDICATED = ("security",)
CHECKS_RELATIVE = Path(".scratch") / "pilot-assist" / "role-checks.json"
MAX_LISTED = 10
# "pass: …" or "fail: …" (a dash needs a space before it: "pass-through" is a word). A pass names what shows it.
VERDICT = re.compile(r"^(?:fail(?:\s*:|\s+[-\u2013\u2014])\s*\S.{4,}|pass(?:\s*:|\s+[-\u2013\u2014])\s*(?=\S.{4,})(?=.*(?:[\w-]\.[A-Za-z]\w{0,9}\b|\w/\w|\btest\w*[_A-Z]\w|:\d|\blines? \d)).*)$", re.IGNORECASE)
ALL_ROLES_AT_MOST = 19


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001
        return {}


def read_checks(project_dir: Path) -> Tuple[List[dict], str]:
    """(entries as {"role", "input", "verdict"}, problem). No entries and no problem when there is no file."""
    path = agents_file(project_dir, CHECKS_RELATIVE)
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
    """The roles of the run's own list; an empty list is the stated choice that none has a say. With no usable file the project's files decide."""
    entries, problem = read_checks(project_dir)
    if (agents_file(project_dir, CHECKS_RELATIVE)).is_file() and not problem:
        return [entry["role"] for entry in entries]
    return detected_roles(project_dir)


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
    remember_inputs(project_dir)
    roles = active_roles(project_dir)
    gaps = _guarded(project_dir, True, "the role plan")[0]
    return {
        "may_spawn": not gaps, "gaps": gaps, "cap": cap, "dedicated": list(dedicated), "roles": roles,
        "agents": [] if gaps else clusters(roles, cap, dedicated),
    }


def _kept_path(project_dir: Path) -> Path:
    import pilot_assist_record as work_record

    return Path(project_dir) / work_record.RECORD_DIR / "role-inputs.json"


def _kept_inputs(project_dir: Path) -> Dict[str, str]:
    import pilot_assist_record as work_record

    try:
        data = json.loads(_kept_path(project_dir).read_text(encoding="utf-8"))
        run = (work_record._read_run(project_dir) or {}).get("number", 0)
        return {str(role): str(text) for role, text in data["inputs"].items()} if data.get("run") == run else {}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {}


def remember_inputs(project_dir: Path) -> None:
    """Keep what each role asked for the first time it is seen, so it cannot be blanked later to get past the review."""
    try:
        import pilot_assist_record as work_record
        from pilot_assist_state import run_is_going

        if not run_is_going(Path(project_dir)):
            return
        kept = _kept_inputs(project_dir)
        new = {entry["role"]: entry["input"] for entry in read_checks(project_dir)[0] if entry["input"] and entry["role"] not in kept}
        if new:
            path = _kept_path(project_dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            run = (work_record._read_run(project_dir) or {}).get("number", 0)
            path.write_text(json.dumps({"run": run, "inputs": {**kept, **new}}, sort_keys=True), encoding="utf-8")
    except Exception:  # noqa: BLE001 — called beside other checks; it must never break them
        pass


def _listed(entries: List[str]) -> str:
    return "; ".join(entries[:MAX_LISTED])


def reviewer_gaps(project_dir: Path) -> List[str]:
    """What blocks /reviewer in a run: a role's input that got no verdict, or a role file that cannot be used."""
    try:
        from pilot_assist_state import run_is_going

        project_dir = Path(project_dir)
        if not run_is_going(project_dir):
            return []
        if not agents_file(project_dir, CHECKS_RELATIVE).is_file() and not _kept_inputs(project_dir):
            return [
                f"role checks: there is no {CHECKS_RELATIVE}. Write one entry for each role that has a say in this work; "
                'when none has, write {"roles": []} and tell the user that no role reviewed it'
            ]
        entries, problem = read_checks(project_dir)
        if problem:
            return [f"role checks: {problem}"]
        now = {entry["role"]: entry["input"] for entry in entries}
        changed = [f"{role} ({text[:120]})" for role, text in sorted(_kept_inputs(project_dir).items()) if now.get(role) != text]
        if changed:
            return [
                f"role checks: {len(changed)} roles asked for something earlier in this run and the entry was removed or changed — "
                + _listed(changed)
            ]
        remember_inputs(project_dir)
        unanswered = [f"{entry['role']} ({entry['input'][:120]})" for entry in entries if entry["input"] and not entry["verdict"]]
        if unanswered:
            return [
                f"role checks: {len(unanswered)} of {len(entries)} roles asked for something at the requirements stage and gave "
                f"no verdict at review — {_listed(unanswered)}"
            ]
        given = [entry for entry in entries if entry["verdict"]]
        shapeless = [f"{entry['role']} ({entry['verdict'][:120]})" for entry in given if not VERDICT.match(entry["verdict"])]
        if shapeless:
            return [
                f"role checks: {len(shapeless)} of {len(given)} verdicts do not say pass or fail with the file, line or test "
                f"that shows it — {_listed(shapeless)}"
            ]
        failed = [f"{entry['role']} ({entry['verdict'][:120]})" for entry in given if entry["verdict"].lower().startswith("fail")]
        if failed:
            return [f"role checks: {len(failed)} of {len(entries)} roles found a problem — {_listed(failed)}"]
        return []
    except Exception as exc:  # noqa: BLE001 — a crash must read as "not checked", never as "answered"
        return [
            f"The role checks could not be looked at ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ]
