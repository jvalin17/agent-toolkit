#!/usr/bin/env python3
"""The UI precision gate of /pilot-assist, and the infrastructure basics a script can only remind of.

**UI.** A button that "works" is not a requirement. When a run adds buttons,
links or form controls, the requirements must say for each one what it does
and what it must not do, in ``.scratch/pilot-assist/ui-elements.json``:

    {"elements": [{"element": "Score button",
                   "does": "Recomputes the ATS score and updates the candidate row",
                   "must_not": "Re-submit the application or alter earlier scores",
                   "requirement": "REQ-4"}]}

The agent fills the table with its recommendations and the user confirms it.
Precommit blocks when controls were added and the table is missing, a row
leaves "does" or "must not" empty, or a row names no requirement on the list
(the requirement's tagged test is what proves the control works).

**Infrastructure.** Hardcoded secrets, injection, plain http and personal
data in logs are found by the code check. Whether a service stays up and
whether its endpoints refuse a visitor who is not logged in can only be
shown by running it, so when a run adds endpoints precommit says so in a
note and asks for a test or an exam workflow for each.

A script, any language, no model. Standard library only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Tuple

import pilot_assist_code_check as code_check
import pilot_assist_requirements as requirements

CONFIG_SWITCH = "pilot_assist_ui_gate"
TABLE_RELATIVE = Path(".scratch") / "pilot-assist" / "ui-elements.json"
UI_FILES = (
    ".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".erb", ".hbs", ".ejs", ".jinja", ".jinja2", ".j2", ".twig", ".blade.php",
    ".cshtml", ".razor", ".astro",
)
CONTROL = re.compile(
    r"<button\b|<a\s[^>]*\bhref\b|<form\b|<select\b|<textarea\b|<input\b|\bon[Cc]lick\s*=|@click\b|\bon:click\b|\(click\)\s*=|"
    r"role\s*=\s*[\"']button[\"']|<(?:Button|Link|IconButton|MenuItem)\b"
)
ENDPOINT = re.compile(
    r"@\w+\.(?:route|get|post|put|patch|delete)\(|\b(?:app|router|server)\.(?:get|post|put|patch|delete|all)\(\s*[\"'`/]|"
    r"\bhttp\.HandleFunc\(|\.(?:GET|POST|PUT|PATCH|DELETE)\(\s*\"|@(?:Get|Post|Put|Patch|Delete|Request)Mapping\b|"
    r"\[Http(?:Get|Post|Put|Patch|Delete)\b|\bRoute::(?:get|post|put|patch|delete)\(|^\s*(?:get|post|put|patch|delete)\s+['\"]/|\bpath\(\s*[\"']"
)
ROW_KEYS = ("element", "does", "must_not", "requirement")
MAX_LISTED = 8


def _is_ui_file(relative: str) -> bool:
    return relative.endswith(UI_FILES) and not requirements.is_test_code(relative) and not code_check.TEST_PATH.search(relative)


def controls_added(project_dir: Path) -> Dict[str, int]:
    """File -> how many buttons, links and form controls the run added there."""
    found: Dict[str, int] = {}
    for relative, lines in sorted(code_check.added_lines(Path(project_dir)).items()):
        if _is_ui_file(relative):
            count = sum(len(CONTROL.findall(text)) for text in lines.values())
            if count:
                found[relative] = count
    return found


def endpoints_added(project_dir: Path) -> Dict[str, int]:
    found: Dict[str, int] = {}
    for relative, lines in sorted(code_check.added_lines(Path(project_dir)).items()):
        if code_check._is_source(relative):
            count = sum(1 for text in lines.values() if ENDPOINT.search(text) and not code_check.COMMENT_LINE.match(text))
            if count:
                found[relative] = count
    return found


def table_problems(project_dir: Path) -> Tuple[List[str], int]:
    """(what is wrong with the table, rows it holds)."""
    from pilot_assist_exam import _written_in_this_run

    project_dir = Path(project_dir)
    path = project_dir / TABLE_RELATIVE
    if not path.is_file() or not _written_in_this_run(project_dir, TABLE_RELATIVE):
        return [f"there is no {TABLE_RELATIVE} written in this run"], 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{TABLE_RELATIVE} cannot be read as JSON ({exc})"], 0
    rows = data.get("elements") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return [f'{TABLE_RELATIVE} must be an object with a list "elements" that holds a row for each control'], 0
    kept = requirements.read_kept(project_dir)
    active = {key for key, row in kept.items() if not row.get("removed_at")} | set(requirements.read_agent_list(project_dir)[0] or {})
    problems: List[str] = []
    for position, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            problems.append(f"row {position} must be an object")
            continue
        label = f"row {position} ({' '.join(str(row.get('element') or '?').split())[:60]})"
        text = {key: " ".join(str(row.get(key) or "").split()) for key in ROW_KEYS}
        empty = [key.replace("_", " ") for key in ROW_KEYS if not text[key]]
        if empty:
            problems.append(f"{label} does not say: {', '.join(empty)}")
        elif text["does"].lower() == text["must_not"].lower() or text["must_not"].lower() in ("nothing", "none", "n/a", "na", "-", "tbd"):
            problems.append(f"{label} says nothing it must not do")
        elif active and text["requirement"] not in active:
            problems.append(f"{label} names {text['requirement']}, which is not on the requirement list")
    return problems, len(rows)


def precommit_reasons(project_dir: Path) -> Tuple[List[str], List[str]]:
    from pilot_assist_state import run_is_going

    project_dir = Path(project_dir)
    if not run_is_going(project_dir):
        return [], []
    notes: List[str] = []
    endpoints = endpoints_added(project_dir)
    if endpoints:
        where = ", ".join(f"{name} ({count})" for name, count in list(endpoints.items())[:MAX_LISTED])
        notes.append(
            f"INFRA (non-blocking): this run adds {sum(endpoints.values())} endpoints — {where}. A script cannot show that the service "
            "stays up or that an endpoint refuses a visitor who is not logged in: cover each with a test (or an exam workflow) that "
            "sends a simple request and one without a login, and tell the user which endpoints are open to everyone"
        )
    if code_check._config(project_dir).get(CONFIG_SWITCH) is False:
        return [], notes + [f'UI GATE (non-blocking): switched off for this project ("{CONFIG_SWITCH}": false in gates.json)']
    controls = controls_added(project_dir)
    if not controls:
        return [], notes
    total = sum(controls.values())
    where = ", ".join(f"{name} ({count})" for name, count in list(controls.items())[:MAX_LISTED])
    problems, rows = table_problems(project_dir)
    if problems and not rows:
        return [
            f"ui elements not described: {total} buttons, links or form controls were added — {where} — and {problems[0]}"
        ], notes
    if problems:
        return ["ui elements: " + "; ".join(problems[:MAX_LISTED])], notes
    return [], notes + [
        f"UI GATE (non-blocking): {total} controls were added — {where} — and {rows} are described with what they do and must not do; "
        "check that none is missing from the table"
    ]


def checked_at_precommit(project_dir: Path) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls. A crash here must read as "not checked", never as "passed"."""
    try:
        return precommit_reasons(project_dir)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The UI gate could not be done ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []
