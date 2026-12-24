"""Config load/save and display helpers for setup_modes."""

from __future__ import annotations

import json
from pathlib import Path

from setup_modes_data import DEFAULT_SECRET_PATHS, PRESETS, SETTINGS

COMMAND_FLAGS = {"test_command": "--test-command", "lint_command": "--lint-command"}
# Settings a preset leaves as the project has them. Everything else is replaced by the
# preset, so a switch that weakens enforcement does not survive `--lockdown`. The list of
# secret paths is the project's own and is kept; the switch for it is set by the preset.
PRESET_KEEPS = (
    "gate_mode", "profile", "profiles", "roles", "roles_add", "roles_exclude", "roles_max", "role_context",
    "test_command", "lint_command", "secret_paths",
)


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
        "auto": settings.get("auto", False),
        "continue": settings.get("continue", False),
        "skill_routing": settings.get("skill_routing", True),
        "model": settings.get("model", "auto"),
        "gate_protect": settings.get("gate_protect", True),
        "report_protect": settings.get("report_protect", True),
        "secret_protect": settings.get("secret_protect", True),
        "secret_paths": list(settings.get("secret_paths", DEFAULT_SECRET_PATHS)),
    }


def apply_preset(preset_name: str, project_dir: Path) -> dict:
    """Apply a named preset to gates.json. Returns the config.

    The project's gate mode, profile, roles and gate commands stay as they are
    (PRESET_KEEPS). Every other setting is replaced by the preset.
    """
    config = build_full_config(PRESETS[preset_name])
    current = load_current_config(project_dir)
    for key in PRESET_KEEPS:
        if current.get(key) not in (None, "", [], {}):
            config[key] = current[key]
    write_config(config, project_dir)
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
    print(f"  {'Gate mode':<22} {config.get('gate_mode', 'legacy')}")
    if config.get("profile"):
        print(f"  {'Profile':<22} {config['profile']}")
    for setting in SETTINGS:
        key = setting["key"]
        value = config.get(key, "not set")
        label = setting["label"]
        display = format_value(key, value)
        print(f"  {label:<22} {display}")
    for key in COMMAND_FLAGS:
        if config.get(key):
            print(f"  {key:<22} {config[key]}")
    print()
    show_mode_problem(config)
    show_refused_commands(config)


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
