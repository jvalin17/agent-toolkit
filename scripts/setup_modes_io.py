"""Config load/save and display helpers for setup_modes."""

from __future__ import annotations

import json
from pathlib import Path

from setup_modes_data import PRESETS, SETTINGS

COMMAND_FLAGS = {"test_command": "--test-command", "lint_command": "--lint-command"}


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
    }


def apply_preset(preset_name: str, project_dir: Path) -> dict:
    """Apply a named preset to gates.json. Returns the config."""
    config = build_full_config(PRESETS[preset_name])
    # A preset sets the mode, not what the gate runs: the project's commands stay.
    current = load_current_config(project_dir)
    for key in COMMAND_FLAGS:
        if current.get(key):
            config[key] = current[key]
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
    if key == "max_session_minutes":
        return "none" if value == 0 else f"{value}m"
    return str(value)


def show_status(project_dir: Path) -> None:
    """Print current configuration."""
    config = load_current_config(project_dir)
    if not config:
        print(f"No gates.json found in {project_dir}")
        return

    print(f"\n=== Current Configuration ({project_dir / 'gates.json'}) ===\n")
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
