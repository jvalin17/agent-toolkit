#!/usr/bin/env python3
"""/toolkit_settings: the user sees the settings, or changes one, in the middle of the work.

    /toolkit_settings
    /toolkit_settings pilot_assist off
    /toolkit_settings pilot_assist default      (takes it back)

The prompt hook reads the line and writes gates.json; the agent may not. As
with the start questions (setup_in_chat.py) a nested agent might still find a
way to type it, so nothing here weakens a check: `chat` in toolkit_settings.py
says which settings are free, which may only become stricter, and which are
not changed here at all.

Standard library only.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Optional

from toolkit_settings import SETTINGS, Setting, setting

TOOLKIT = Path(__file__).resolve().parent.parent
if str(TOOLKIT / "scripts") not in sys.path:
    sys.path.append(str(TOOLKIT / "scripts"))

TYPED = re.compile(r"^\s*/(?:agent-toolkit:)?toolkit[_-]settings\b[ \t]*([^\n]*?)\s*$", re.IGNORECASE)
ON, OFF = ("on", "true", "yes"), ("off", "false", "no")
AT_LEAST_ONE = ("role_agent_cap", "roles_max")
NEXT_SESSION = ("canary", "continue", "model", "transparent")
ORDER_OF_SKILL_ENFORCE = ("off", "remind", "block")
NOTHING = "Nothing was changed."


def _find(words: list) -> tuple:
    """(the setting, the words left over). A name may be typed with spaces or hyphens, and without `pilot_assist_`."""
    for count in range(len(words), 0, -1):
        name = re.sub(r"[\s-]+", "_", " ".join(words[:count])).lower()
        found = setting(name) or setting(f"pilot_assist_{name}")
        if found:
            return found, words[count:]
    return None, words


def _takes(one: Setting) -> str:
    if one.choices:
        return "one of: " + ", ".join(one.choices)
    if isinstance(one.default, bool):
        return "on or off"
    if isinstance(one.default, int):
        return "a number" + (" from 0 to 100" if one.key == "eval_threshold" else " from 1" if one.key in AT_LEAST_ONE else "")
    return "a word"


def _read(one: Setting, typed: str) -> object:
    """The value in what was typed. Raises ValueError when it is not one this setting takes."""
    low = typed.lower()
    if one.choices:
        if low in one.choices:
            return low
    elif isinstance(one.default, bool):
        if low in ON + OFF:
            return low in ON
    elif isinstance(one.default, int):
        if re.fullmatch(r"\d{1,5}", typed) and int(typed) >= (one.key in AT_LEAST_ONE) and (one.key != "eval_threshold" or int(typed) <= 100):
            return int(typed)
    elif re.fullmatch(r"[\w.\-\[\]]{1,60}", typed):
        return typed
    raise ValueError(typed)


def is_stricter(one: Setting, value: object, had: dict, project_dir: Path) -> bool:
    """True when the new value checks at least as much as the present one."""
    if one.key == "mode":
        from mode_resolver import switched_off_by

        return not switched_off_by(str(value), project_dir)
    now = had.get(one.key, one.default)
    if one.key == "skill_enforce":  # not set: the mode decides, so only the strictest is sure to be no step down
        return value == "block" or (now in ORDER_OF_SKILL_ENFORCE and ORDER_OF_SKILL_ENFORCE.index(str(value)) >= ORDER_OF_SKILL_ENFORCE.index(now))
    if isinstance(one.default, bool):
        return value is True
    return isinstance(value, int) and isinstance(now, int) and value >= now


def _other_way(one: Setting, typed: str) -> str:
    if one.key == "mode":
        return f"type `/agent-toolkit-mode {typed}`"
    if one.asked or one.key in ("test_command", "lint_command"):
        return "run `agent-toolkit-setup` in a terminal"
    return f"edit `{one.key}` in gates.json themselves (docs/configuration.md says what it takes)"


def listing(config: dict) -> str:
    from setup_modes_io import format_value

    def row(one: Setting) -> str:
        value = format_value(one.key, config.get(one.key, one.default)) if one.key in config or one.default is not None else one.unset
        return f"| `{one.key}` | {value} | {one.what} |"

    def table(chat: str) -> str:
        return "| Setting | Now | What it does |\n|---|---|---|\n" + "\n".join(row(one) for one in SETTINGS if one.chat == chat)

    return (
        f"**You can change these here:**\n\n{table('any')}\n\n**These can only be made stricter here:**\n\n{table('stricter')}\n\n"
        "To change one, type for example `/toolkit_settings pilot_assist off`. `default` takes it back: `/toolkit_settings pilot_assist default`.\n"
        "To loosen a check: `/agent-toolkit-mode` for the mode, `agent-toolkit-setup` in a terminal for the rest. "
        "To answer the start questions again: `toolkit setup`."
    )


def _change(project_dir: Path, had: dict, words: list) -> str:
    from setup_modes_io import format_value, write_config

    one, rest = _find(words)
    if one is None:
        return f"there is no setting called `{' '.join(words)}`. {NOTHING} Tell the user, and that `/toolkit_settings` lists them."
    typed = " ".join(rest)
    back = typed.lower() == "default"
    if not one.chat or (back and one.chat != "any"):
        return f"`{one.key}` is not changed that way in the chat. {NOTHING} Tell the user: to change it, {_other_way(one, typed)}."
    try:
        value = one.default if back else _read(one, typed)
    except ValueError:
        return f"`{one.key}` takes {_takes(one)}. {NOTHING} Tell the user, with an example."
    if one.chat == "stricter" and not is_stricter(one, value, had, project_dir):
        return f"`{one.key}` can only be made stricter in the chat. {NOTHING} Tell the user: to loosen it, {_other_way(one, typed)}."
    config = {key: kept for key, kept in had.items() if key != one.key} if back else {**had, one.key: value}
    write_config(config, project_dir)
    accept(project_dir, had, config)
    when = "from the next session" if one.key in NEXT_SESSION else "from now on"
    return f"saved: `{one.key}` is {format_value(one.key, value)} {when}. {one.what} Tell the user in one or two lines, then go on with the work that was going."


def accept(project_dir: Path, before: dict, after: dict) -> None:
    """The user made this change: the integrity check of a run must not report it as tampering."""
    import gate_integrity

    try:
        gate_integrity.accept_settings(project_dir, before, after)
    except Exception as exc:  # noqa: BLE001 — then the change is reported, and the user can approve it
        sys.stderr.write(f"settings_in_chat: could not note the change for the integrity check: {exc}\n")


def handle(project_dir: Path, prompt: str) -> Optional[str]:
    """What to tell the agent when the user typed /toolkit_settings; "" for every other prompt."""
    match = TYPED.match(prompt or "")
    if not match:
        return ""
    from project_files import settings_home
    from setup_in_chat import show_the_questions
    from setup_modes_io import UnreadableConfig, load_config_strictly

    project_dir = settings_home(Path(project_dir))
    try:
        had = load_config_strictly(project_dir)
    except UnreadableConfig as error:
        return f"TOOLKIT SETTINGS: {error} {NOTHING} Tell the user."
    if not had:
        return f"TOOLKIT SETTINGS: the toolkit is not set up in this project, so there is nothing to change yet. {NOTHING} {show_the_questions()}"
    words = match.group(1).replace("=", " ").split()
    if not words:
        return f"TOOLKIT SETTINGS: show the user this, word for word, and change nothing yourself:\n\n{listing(had)}"
    return "TOOLKIT SETTINGS: " + _change(project_dir, had, words)
