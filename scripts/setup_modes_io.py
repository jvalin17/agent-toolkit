"""Config load/save and display helpers for setup_modes."""

from __future__ import annotations

import json
import time
from pathlib import Path

from setup_modes_data import DEFAULT_SECRET_PATHS, PRESETS, QUESTIONS, SETTINGS
from toolkit_settings import GROUPS, SETTINGS as ALL_SETTINGS

COMMAND_FLAGS = {"test_command": "--test-command", "lint_command": "--lint-command"}
# Settings a preset leaves as the project has them. Everything else is replaced by the
# preset, so a setting that weakens enforcement does not survive `--lockdown`.
PRESET_KEEPS = tuple(one.key for one in ALL_SETTINGS if one.kept)


class UnreadableConfig(ValueError):
    """gates.json exists and cannot be parsed: it is left as it is."""


def load_config_strictly(project_dir: Path) -> dict:
    """The current gates.json, {} when there is none. Raises UnreadableConfig when it cannot be parsed."""
    gates_path = project_dir / "gates.json"
    if not gates_path.is_file():
        return {}
    try:
        config = json.loads(gates_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as error:
        raise UnreadableConfig(f"{gates_path} cannot be read ({error}). Fix or remove it first.") from error
    if not isinstance(config, dict):
        raise UnreadableConfig(f"{gates_path} does not hold a settings object. Fix or remove it first.")
    return config


def refused_commands(config: dict) -> list:
    """(key, reason) for each gate command in ``config`` the gate refuses to run."""
    import sys

    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from gate.command_policy import audit_commands

    return audit_commands(config)


def show_refused_commands(config: dict) -> None:
    for key, reason in refused_commands(config):
        print(f"  WARNING: {key} is refused by the gate — {reason}")
        print("    The check fails on every run until you set a real command:")
        print(f"    agent-toolkit-setup {COMMAND_FLAGS[key]} \"<command>\"")
        print()


def show_mode_problem(config: dict) -> None:
    from setup_modes_data import MODE_NAMES  # noqa: F401 — puts hooks/ on the path
    from mode_resolver import mode_problem

    problem = mode_problem(config)
    if problem:
        print(f"  WARNING: {problem}\n")


def load_current_config(project_dir: Path) -> dict:
    """Load current gates.json or return empty dict."""
    gates_path = project_dir / "gates.json"
    if gates_path.is_file():
        try:
            return json.loads(gates_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def write_config(config: dict, project_dir: Path) -> None:
    """Write config to gates.json."""
    gates_path = project_dir / "gates.json"
    gates_path.write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8"
    )


def build_full_config(settings: dict) -> dict:
    """Build complete gates.json from flat settings dict."""
    return {
        "gate_mode": "legacy",
        "mode": settings.get("mode", "default"),
        "eval_threshold": settings.get("eval_threshold", 95),
        "max_session_minutes": settings.get("max_session_minutes", 0),
        "continue": settings.get("continue", False),
        "skill_routing": settings.get("skill_routing", True),
        "model": settings.get("model", "auto"),
        "gate_protect": settings.get("gate_protect", True),
        "report_protect": settings.get("report_protect", True),
        "secret_protect": settings.get("secret_protect", True),
        "secret_paths": list(settings.get("secret_paths", DEFAULT_SECRET_PATHS)),
    }


def apply_preset(preset_name: str, project_dir: Path) -> dict:
    """Write a named preset to gates.json. Returns the config."""
    config = with_preset(preset_name, load_current_config(project_dir))
    write_config(config, project_dir)
    return config


def with_preset(preset_name: str, current: dict) -> dict:
    """The project's settings with a preset applied; nothing is written.

    The project's gate mode, profile, roles and gate commands stay as they are
    (PRESET_KEEPS). Every other setting is replaced by the preset.
    """
    config = build_full_config(PRESETS[preset_name])
    for key in PRESET_KEEPS:
        if current.get(key) not in (None, [], {}) and (current[key] != "" or key == "canary"):  # an empty canary means off
            config[key] = current[key]
    return config


def set_legacy_gate_mode(project_dir: Path) -> dict:
    """Switch the project to legacy gates. Every other setting is kept."""
    config = load_config_strictly(project_dir) or build_full_config(PRESETS["balanced"])
    config["gate_mode"] = "legacy"
    config.setdefault("mode", "default")
    config.pop("enforcement", None)  # removed setting: gates always block
    write_config(config, project_dir)
    return config


def apply_overrides(overrides: dict, project_dir: Path) -> dict:
    """Merge overrides into existing gates.json (or create from balanced defaults)."""
    current = load_current_config(project_dir)
    if not current:
        current = build_full_config(PRESETS["balanced"])
    current.update(overrides)
    write_config(current, project_dir)
    return current


def format_value(key: str, value) -> str:
    """Format a config value for display."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if key == "max_session_minutes" and isinstance(value, int):
        return "none" if value == 0 else f"{value}m"
    return str(value)


def show_status(project_dir: Path) -> None:
    """Print current configuration."""
    config = load_current_config(project_dir)
    if not config:
        print(f"No gates.json found in {project_dir}")
        return

    print(f"\n=== Current Configuration ({project_dir / 'gates.json'}) ===\n")
    print(f"  Gate mode: {config.get('mode', 'default')}\n")
    for group in GROUPS:
        print(f"  {group}")
        for one in (one for one in ALL_SETTINGS if one.group == group):
            if one.key in config:
                print(f"    {one.key:<36} {format_value(one.key, config[one.key])}")
            else:
                print(f"    {one.key:<36} {one.unset.replace('`', '') or format_value(one.key, one.default)}  (default)")
        print()
    show_mode_problem(config)
    show_refused_commands(config)


def answer_all(choose, config: dict) -> dict:
    """The project's settings with every start question answered. ``choose(question, number)`` gives the number of the case.

    The terminal and the chat both go through this, so the order of the questions and what an answer means are the same.
    """
    waiting = [(str(number), question) for number, question in enumerate(QUESTIONS, 1)]
    while waiting:
        number, question = waiting.pop(0)
        answer = dict(question["cases"][choose(question, number) - 1][3])
        waiting = [(f"{number}.{part}", more) for part, more in enumerate(answer.pop("then", ()), 1)] + waiting
        preset = answer.pop("preset", None)
        if preset:
            config = with_preset(preset, config)
        config = {**config, **answer}
    return {**config, "setup_answered": time.strftime("%Y-%m-%d")}


def expectations(config: dict) -> list:
    """What the user will notice with these settings, in plain sentences. Read from the mode's own rules, not from the preset's name."""
    from mode_resolver import resolve_mode_from_config

    mode = resolve_mode_from_config(config)
    signed = config.get("gate_mode") == "signed"
    says = []
    if mode.tdd:
        says.append("Code is refused until its test has been written.")
    if signed:
        by = f'the profile "{config["profile"]}"' if config.get("profile") else "your mode or your own list"
        says.append(f"Signed gates: {by} decides which skills a commit and a push need.")
    elif mode.precommit:
        says.append("A commit is refused until /precommit passes. It runs your tests and your linter again, so it takes a while.")
    if mode.plan:
        says.append("/precommit passes only when the test plan was written before the code.")
    if not signed and mode.reviewer:
        says.append("A push is refused until /reviewer passes with no serious finding.")
    if not signed and not mode.commit_requires and not mode.push_requires:
        says.append("Nothing stops a commit or a push, except during a /pilot-assist run.")
    if config.get("skill_routing", True):
        says.append("The skill that fits what you type is picked for you.")
    else:
        says.append("You choose the skill yourself, by typing its name.")
    if config.get("pilot_assist") is False:
        says.append("/pilot-assist is off. You use the skills one at a time.")
    else:
        says.append("/pilot-assist asks its questions first. Once you approve its plan it works on and commits without asking; it asks before a push.")
        if config.get("pilot_assist_learning", True) is not False:
            says.append("/pilot-assist explains what it built and waits for you after each slab.")
        else:
            says.append("/pilot-assist builds without stopping to explain.")
        if config.get("pilot_assist_exam", True) is not False:
            says.append("Each /pilot-assist run that builds something asks whether you want an exam.")
    minutes = config.get("max_session_minutes", 200)
    says.append(f"A session stops after {minutes} minutes and leaves a handoff." if minutes else "A session has no time limit.")
    says.append("The checks stop shortcuts and slips. They do not prove that the code is right: read what matters to you.")
    if config.get("gate_protect", True):
        says.append("The agent is not allowed to change these settings on its own. To change them, run agent-toolkit-setup again.")
    says.append("A session that is open now keeps its old limits and protection until it is started again.")
    return says


def show_confirmation(config: dict) -> None:
    """Print config summary for confirmation."""
    print("\n--- Your configuration ---\n")
    for setting in SETTINGS:
        key = setting["key"]
        value = config.get(key, PRESETS["balanced"].get(key))
        label = setting["label"]
        display = format_value(key, value)
        print(f"  {label:<22} {display}")
    print()
