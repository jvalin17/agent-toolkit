#!/usr/bin/env python3
"""The start questions in the chat, for a user who does not want a terminal.

A session that starts in a project nobody has set up tells the agent to show
the questions (``scripts/setup_modes.py --questions`` prints them) and how to
answer. The user answers by typing one line:

    toolkit setup recommended
    toolkit setup 2 1 1 1 1 1 1      (the number chosen for each question)
    toolkit setup later
    toolkit setup here recommended   (the folder of the session becomes a project of its own)

The prompt hook reads that line and writes gates.json; the agent may not. It
is refused a command that would type the line for the user (path_protection),
and since a nested agent could still find a way, the chat never lowers checks
that were chosen before: that takes ``agent-toolkit-setup`` in a terminal.

Standard library only.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Optional

TOOLKIT = Path(__file__).resolve().parent.parent
if str(TOOLKIT / "scripts") not in sys.path:
    sys.path.append(str(TOOLKIT / "scripts"))  # the questions live beside the setup command

ANSWERED = "setup_answered"
OFFERS_RELATIVE = Path(".session") / "setup-offers.json"
MAX_OFFERS = 3  # sessions; then it is quiet: no answer is an answer too
TYPED = re.compile(r"^\s*toolkit[ -]setup\s*:?\s*(?P<here>here\b)?\s*:?\s*(?P<answer>recommended|later|[1-9](?:[\s,]+[1-9])*)?\s*[.!]?\s*$", re.IGNORECASE)


def _show_command() -> str:
    return f'python3 "{TOOLKIT / "scripts" / "setup_modes.py"}" --questions'


def show_the_questions() -> str:
    return (
        f"Run `{_show_command()}` and show the user what it prints, word for word: it says what the toolkit does and what "
        "each answer means. They answer by typing one line that begins with `toolkit setup`. Only they can answer: do not "
        "answer for them, guess, or edit gates.json."
    )


def _offers(project_dir: Path) -> int:
    try:
        return int(json.loads((project_dir / OFFERS_RELATIVE).read_text(encoding="utf-8")).get("offered", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def _note_offers(project_dir: Path, count: int) -> None:
    from project_files import keep_out_of_git

    try:
        path = project_dir / OFFERS_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        keep_out_of_git(path.parent)
        path.write_text(json.dumps({"offered": count}), encoding="utf-8")
    except OSError:
        pass


def offer(project_dir: Path) -> str:
    """What to tell the agent at a session's start, "" when there is nothing to ask."""
    from gate_hook import load_gate_config
    from project_files import nobody_is_there

    project_dir = Path(project_dir)
    config = load_gate_config(project_dir)
    if nobody_is_there() or config.get("_config_error") or config.get(ANSWERED) or config.get("gate_mode") == "signed":
        return ""
    if not (project_dir / "gates.json").is_file() and not (project_dir / ".git").exists():
        return ""  # a folder, not a project
    offered = _offers(project_dir)
    if offered >= MAX_OFFERS:
        return ""
    _note_offers(project_dir, offered + 1)
    return (
        "THE TOOLKIT IS NOT SET UP YET in this project: the user has not been told what it does here, nor chosen how it works. "
        f"Before their first task, offer it. {show_the_questions()} If they would rather start working, go on with the task and tell "
        "them that `toolkit setup later` stops this question."
    )


def _set_by_a_question() -> set:
    """Every setting an answer can stand for: what the user answers replaces what was there."""
    from setup_modes_data import QUESTIONS

    keys, waiting = {"mode", ANSWERED}, list(QUESTIONS)
    while waiting:
        for case in waiting.pop()["cases"]:
            waiting += case[3].get("then", ())
            keys |= set(case[3]) - {"then", "preset"}
    return keys


def _own_choices(project_dir: Path, had: dict, config: dict) -> dict:
    """Settings someone chose by hand that no question asks about, and that ``config`` would lose.

    What the installer or a preset writes is nobody's choice. A value that
    checks less than ``config`` does is left out: answering the questions puts
    a weakened check back, as it always did.
    """
    from settings_in_chat import is_stricter
    from setup_modes_data import PRESETS
    from toolkit_settings import setting

    try:
        installed = json.loads((TOOLKIT / "templates" / "gates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        installed = {}
    chosen = {}
    for key in set(had) - _set_by_a_question():
        one, value = setting(key), had[key]
        if one is None or config.get(key, one.default) == value or value in (one.default, installed.get(key), PRESETS["balanced"].get(key)):
            continue
        if one.chat == "stricter":
            fits = is_stricter(one, value, config, project_dir)
        elif isinstance(one.default, bool):
            fits = one.chat == "any" or value is one.default
        elif isinstance(one.default, int):
            fits = one.chat == "any" or (isinstance(value, int) and value >= one.default)
        else:
            fits = True
        if fits:
            chosen[key] = value
    return dict(sorted(chosen.items()))


OF_ONE_PROJECT = (ANSWERED, "test_command", "lint_command", "migration_check_command", "migration_check_env")


def _folder_of_its_own(project_dir: Path) -> Optional[Path]:
    """The folder the user means by `here`: the session's, when it is inside the project; None when it is the project."""
    folder = Path.cwd().resolve()
    return folder if Path(project_dir).resolve() in folder.parents else None


def answer(project_dir: Path, typed: str, around: Optional[Path] = None) -> str:
    """Save the answers the user typed. Returns what the agent tells them.

    ``around``: the project this folder was part of until now. The folder starts with its settings, and may not check less.
    """
    from mode_resolver import switched_off_by
    from settings_in_chat import accept
    from setup_modes_io import UnreadableConfig, answer_all, expectations, load_config_strictly, write_config

    project_dir = Path(project_dir)
    try:
        had = load_config_strictly(around or project_dir)
    except UnreadableConfig as error:
        return f"TOOLKIT SETUP: {error} Nothing was changed. Tell the user."
    asked_before = bool(had.get(ANSWERED))
    if around:
        had = {key: value for key, value in had.items() if key not in OF_ONE_PROJECT}
    numbers = None if typed.lower() == "recommended" else [int(one) for one in re.findall(r"\d", typed)]

    def choose(question: dict, number: str) -> int:
        chosen = question["recommended"] if numbers is None else (numbers.pop(0) if numbers else 0)
        if not 1 <= chosen <= len(question["cases"]):
            raise ValueError(f"question {number} ({question['ask']}) " + (f"has no answer {chosen}" if chosen else "was not answered"))
        return chosen

    try:
        config = answer_all(choose, had)
        if numbers:
            raise ValueError(f"there are {len(numbers)} numbers too many")
    except ValueError as problem:
        return f"TOOLKIT SETUP: {problem}. Nothing was changed. Tell the user, and: {show_the_questions()}"

    from toolkit_settings import setting

    own = _own_choices(project_dir, had, config)
    config = {**config, **own}
    chosen_before = asked_before or had.get("mode", "default") != "default" or any(setting(key).chat == "stricter" for key in own)
    lost = switched_off_by(config["mode"], around or project_dir)
    if chosen_before and lost:
        by_hand = f' --project-dir "{project_dir}"' if around else ""
        return (
            f"TOOLKIT SETUP: Nothing was changed. This answer switches off checks that were chosen for this project before ({', '.join(lost)}), "
            f"and that cannot be done from the chat. Tell the user: to do it, run `agent-toolkit-setup{by_hand}` in a terminal."
        )
    write_config(config, project_dir)
    accept(project_dir, had, config)
    says = "\n".join(f"- {sentence}" for sentence in expectations(config))
    kept = f"\n\nLeft as you had set them: {', '.join(own)}." if own else ""
    return (
        f"TOOLKIT SETUP: saved in {project_dir / 'gates.json' if around else 'gates.json'}, from what the user typed. Tell them it is saved and show this, word for word:\n\n"
        f"What to expect:\n{says}{kept}\n\nTo change one setting later, type `/toolkit_settings`. To answer all the questions again, type `toolkit setup`."
    )


def handle(project_dir: Path, prompt: str) -> str:
    """What to tell the agent when the user typed a `toolkit setup` line; "" for every other prompt."""
    match = TYPED.match(prompt or "")
    if not match:
        return ""
    from project_files import settings_home

    folder = _folder_of_its_own(Path(project_dir)) if match["here"] else None
    project_dir = settings_home(Path(project_dir))
    typed = (match["answer"] or "").strip()
    if folder and not typed:
        return (
            f"TOOLKIT SETUP: the user wants {folder} to be a project of its own, with its own settings, plans and passes. {show_the_questions()} "
            "Tell them that their line must begin with `toolkit setup here` for this folder, such as `toolkit setup here recommended`."
        )
    if folder and typed.lower() != "later":
        return answer(folder, typed, around=project_dir)
    if not typed:
        return f"TOOLKIT SETUP: the user asks for the start questions. {show_the_questions()}"
    if typed.lower() == "later":
        _note_offers(Path(project_dir), MAX_OFFERS)
        return "TOOLKIT SETUP: the user will do it later. Say in one line that `toolkit setup` brings the questions back, and go on."
    return answer(project_dir, typed)
