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
MARKUP = (
    ".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".erb", ".hbs", ".ejs", ".jinja", ".jinja2", ".j2", ".twig", ".php",
    ".cshtml", ".razor", ".astro", ".tmpl", ".liquid", ".njk", ".mdx", ".heex", ".eex", ".js", ".mjs", ".cjs", ".ts",
)
INDENTED = (".pug", ".jade", ".haml", ".slim")  # a tag is the first word of its line
NATIVE = (".dart", ".swift", ".kt")  # a control is a call
UI_FILES = MARKUP + INDENTED + NATIVE
NOT_THE_APP = re.compile(
    r"(?:^|/)(?:docs?|documentation|emails?|mail|mailers?|newsletters?|stories|storybook|__stories__|\.storybook)/|\.stories\.", re.IGNORECASE
)
REMARK = re.compile(r"<!--.*?-->|\{/\*.*?\*/\}|^\s*(?://|\*|/\*).*$")
# A capital-letter tag is a component only where a tag can stand: Promise<Link> is a type, not a link.
COMPONENT = r"(?<![\w.])<(?:%s)\b"
PRESSED = re.compile(
    r"<button\b|<a(?=\s|>|$)|<input\b[^>]*\btype\s*=\s*[\"']?(?:submit|button|image)\b|role\s*=\s*[\"']button[\"']|"
    r"<router-link\b|<nuxt-link\b|<[a-z][a-z0-9]*-(?:button|btn|link)\b|"
    + COMPONENT % "Button|Link|IconButton|MenuItem|NavLink|RouterLink|Pressable|TouchableOpacity|Fab|Chip"
)
FILLED = re.compile(
    r"<form\b|<select\b|<textarea\b|<input\b(?![^>]*\btype\s*=\s*[\"']?(?:hidden|submit|button|image)\b)|"
    + COMPONENT % "Form|Select|TextField|Checkbox|Switch|Radio|RadioGroup|Input|Textarea|TextArea|Dropdown|Toggle|Slider|Autocomplete|DatePicker"
)
HANDLER = re.compile(
    r"\bon(?:Click|click|Submit|submit|Change|Press|Tap)\s*=|@(?:click|submit|change)\b|\b(?:v-)?on:(?:click|submit|change)\b|"
    r"\((?:click|submit|change|ngSubmit)\)\s*="
)
INDENTED_PRESSED = re.compile(r"^\s*%?(?:button|a)\b(?=[(.#\s{]|$)")
INDENTED_FILLED = re.compile(r"^\s*%?(?:form|select|textarea|input)\b(?=[(.#\s{]|$)")
NATIVE_PRESSED = re.compile(r"\b(?:Button|ElevatedButton|TextButton|OutlinedButton|IconButton|FloatingActionButton|NavigationLink|GestureDetector|InkWell)\s*[({]")
NATIVE_FILLED = re.compile(r"\b(?:TextField|TextFormField|SecureField|Toggle|Picker|Checkbox|Switch|Slider|DropdownButton)\s*[({]")
MIN_WORDS = 3
SAYS_NOTHING = ("nothing", "none", "na", "n/a", "tbd", "todo", "")
ENDPOINT = re.compile(
    r"@\w+\.(?:route|get|post|put|patch|delete)\(|\b(?:app|router|server)\.(?:get|post|put|patch|delete|all)\(\s*[\"'`/]|"
    r"\bhttp\.HandleFunc\(|\.(?:GET|POST|PUT|PATCH|DELETE)\(\s*\"|@(?:Get|Post|Put|Patch|Delete|Request)Mapping\b|"
    r"\[Http(?:Get|Post|Put|Patch|Delete)\b|\bRoute::(?:get|post|put|patch|delete)\(|^\s*(?:get|post|put|patch|delete)\s+['\"]/|\bpath\(\s*[\"']"
)
ROW_KEYS = ("element", "does", "must_not", "requirement")
MAX_LISTED = 8


def _is_ui_file(relative: str) -> bool:
    return (
        relative.endswith(UI_FILES) and not NOT_THE_APP.search(relative)
        and not requirements.is_test_code(relative) and not code_check.TEST_PATH.search(relative)
    )


def _on_line(relative: str, text: str) -> Tuple[int, int]:
    """(buttons and links, fields and forms) this line holds. A control with its handler on the same line is one control."""
    if relative.endswith(INDENTED):
        return (1 if INDENTED_PRESSED.match(text) else 0), (1 if INDENTED_FILLED.match(text) else 0)
    if relative.endswith(NATIVE):
        return len(NATIVE_PRESSED.findall(text)), len(NATIVE_FILLED.findall(text))
    text = REMARK.sub("", text)
    pressed, filled = len(PRESSED.findall(text)), len(FILLED.findall(text))
    if not pressed and not filled and HANDLER.search(text):
        pressed = 1  # something that is pressed, though its tag is on another line or is the project's own
    return pressed, filled


def _moved_lines(project_dir: Path) -> Dict[str, int]:
    """Lines the work took away, by their text: the same line added elsewhere was moved or indented again, not added."""
    diff = code_check._git(
        Path(project_dir), "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", "--relative", code_check._base(Path(project_dir)),
    )
    gone: Dict[str, int] = {}
    for line in (diff or "").split("\n"):
        if line.startswith("-") and not line.startswith("---"):
            text = " ".join(line[1:].split())
            if text:
                gone[text] = gone.get(text, 0) + 1
    return gone


def _counted(project_dir: Path) -> Dict[str, Tuple[int, int]]:
    """File -> (buttons and links, fields and forms) the run added there."""
    gone = _moved_lines(project_dir)
    found: Dict[str, Tuple[int, int]] = {}
    for relative, lines in sorted(code_check.added_lines(Path(project_dir)).items()):
        if not _is_ui_file(relative):
            continue
        pressed = filled = 0
        for _number, text in sorted(lines.items()):
            one_pressed, one_filled = _on_line(relative, text)
            if not one_pressed and not one_filled:
                continue
            same = " ".join(text.split())
            if gone.get(same):
                gone[same] -= 1
                continue
            pressed, filled = pressed + one_pressed, filled + one_filled
        if pressed or filled:
            found[relative] = (pressed, filled)
    return found


def controls_added(project_dir: Path) -> Dict[str, int]:
    """File -> how many buttons, links and form controls the run added there."""
    return {name: pressed + filled for name, (pressed, filled) in _counted(project_dir).items()}


def endpoints_added(project_dir: Path) -> Dict[str, int]:
    found: Dict[str, int] = {}
    for relative, lines in sorted(code_check.added_lines(Path(project_dir)).items()):
        if code_check._is_source(relative):
            hash_remarks = relative.endswith(code_check.HASH_COMMENTS)
            count = sum(
                1 for text in lines.values()
                if ENDPOINT.search(text) and not code_check.COMMENT_LINE.match(text)
                and not (hash_remarks and code_check.HASH_COMMENT_LINE.match(text))
            )
            if count:
                found[relative] = count
    return found


def _older_than_the_last_commit(project_dir: Path, path: Path) -> bool:
    """Where no hook wrote down when the run started: a table older than the last commit was left by earlier work."""
    import pilot_assist_record as work_record

    if (work_record._read_run(project_dir) or {}).get("started_at"):
        return False
    try:
        committed = int((code_check._git(project_dir, "log", "-1", "--format=%ct") or "").strip() or 0)
        return bool(committed) and path.stat().st_mtime < committed - 2
    except (ValueError, OSError):
        return False


def _plain(text: str) -> str:
    return re.sub(r"[^\w/ ]", "", text).strip().lower()


def table_problems(project_dir: Path) -> Tuple[List[str], int]:
    """(what is wrong with the table, rows it holds)."""
    from pilot_assist_exam import _written_in_this_run

    project_dir = Path(project_dir)
    path = project_dir / TABLE_RELATIVE
    if not path.is_file() or not _written_in_this_run(project_dir, TABLE_RELATIVE) or _older_than_the_last_commit(project_dir, path):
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
        elif _plain(text["does"]) == _plain(text["must_not"]) or _plain(text["must_not"]) in SAYS_NOTHING:
            problems.append(f"{label} says nothing it must not do")
        elif len(text["does"].split()) < MIN_WORDS:
            problems.append(f"{label} does not say in a sentence what it does")
        elif len(text["must_not"].split()) < MIN_WORDS:
            problems.append(f"{label} does not say in a sentence what it must not do")
        elif not active:
            problems.append(f"{label} names {text['requirement']}, and this run has no requirement list; run /requirements")
        elif text["requirement"] not in active:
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
    pressed = sum(one for one, _filled in _counted(project_dir).values())
    if rows < pressed:
        return [f"ui elements: {pressed} buttons and links were added and the table describes {rows}; add a row for each one"], notes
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
