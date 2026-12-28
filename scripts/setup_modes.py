#!/usr/bin/env python3
"""Setup wizard for agent-toolkit modes.

With no option it asks a few questions, explains each case, says what to
expect and saves the answers in gates.json. Presets and single settings can
also be given as options, with no questions.

Usage:
    python3 scripts/setup_modes.py                    # the start questions
    python3 scripts/setup_modes.py --quick             # preset, no questions
    python3 scripts/setup_modes.py --tdd off --model NAME  # individual flags
    python3 scripts/setup_modes.py --status            # show current config
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Optional

from setup_modes_data import MODE_NAMES, OPENING, PRESETS, QUESTIONS, SETTINGS
from setup_modes_io import (
    answer_all,
    apply_overrides,
    apply_preset,
    expectations,
    format_value,
    load_config_strictly,
    refused_commands,
    set_legacy_gate_mode,
    UnreadableConfig,
    show_confirmation,
    show_status,
    write_config,
)
from toolkit_settings import SETTINGS as ALL_SETTINGS, Setting

# Re-export for tests
__all__ = [
    "PRESETS",
    "SETTINGS",
    "apply_preset",
    "apply_overrides",
    "show_status",
    "write_config",
    "parse_args",
]


def show_opening() -> None:
    print("\n=== Agent Toolkit: what it does, before you choose ===\n")
    for title, told in OPENING:
        print(textwrap.fill(f"{title}: {told}", width=100, initial_indent="  ", subsequent_indent="    ") + "\n")
    print("=== How should it work in this project? ===")


def show_question(question: dict, number: str) -> None:
    if question.get("part"):
        print(f"\n--- {question['part']} ---")
    print(f"\n{number}. {question['ask']}")
    print(f"   {question['about']}\n" if question.get("about") else "")
    for i, (name, good_for, notice, _settings) in enumerate(question["cases"], 1):
        print(f"  {i}) {name}{'  (recommended)' if i == question['recommended'] else ''}")
        print(f"     Good for: {good_for}")
        print(f"     What you will notice: {notice}\n")


def show_questions() -> None:
    """Everything the user needs to answer in the chat. Changes nothing."""
    show_opening()
    recommended = []

    def show(question: dict, number: str) -> int:
        show_question(question, number)
        recommended.append(str(question["recommended"]))
        return question["recommended"]

    answer_all(show, {})
    top = len(QUESTIONS)
    print("--- How to answer ---\n")
    print("Type one of these in the chat:\n")
    print("  toolkit setup recommended")
    print(f"  toolkit setup {' '.join(recommended)}      (your number for each question, in order)")
    print("  toolkit setup later")
    print("\nIn a subfolder that should be a project of its own, begin with `toolkit setup here` instead.")
    print(f"\nIf your answer to question {top} is No, stop there: {top} numbers. Nothing is saved until you type it.")


def ask_case(question: dict, number: str) -> int:
    """Ask one start question until the answer is one of its cases. Returns the number of the case."""
    count, recommended = len(question["cases"]), question["recommended"]
    show_question(question, number)
    while True:
        raw = input(f"Your choice [{recommended}]: ").strip() or str(recommended)
        if raw in [str(i) for i in range(1, count + 1)]:
            return int(raw)
        print(f"Type a number from 1 to {count}, or press Enter for {recommended}.")


def ask_setting(one: Setting, config: dict) -> None:
    """Ask for one setting. Enter leaves it alone, so an untouched setting keeps following the toolkit's default."""
    now = format_value(one.key, config[one.key]) if one.key in config else one.unset.replace("`", "") or format_value(one.key, one.default)
    takes = "on/off" if isinstance(one.default, bool) else ", ".join(one.choices) or ("a number" if isinstance(one.default, int) else "text")
    print(f"\n  {one.key}: {one.what}")
    raw = input(f"    {takes} [{now}]: ").strip()
    if not raw:
        return
    value: object = raw
    if isinstance(one.default, bool):
        value = {"on": True, "yes": True, "true": True, "off": False, "no": False, "false": False}.get(raw.lower())
    elif one.choices:
        value = raw.lower() if raw.lower() in one.choices else None
    elif isinstance(one.default, int):
        value = int(raw) if raw.isdigit() else None
    if value is None:
        print(f"    That is not one of: {takes}. Left as it was: {now}")
        return
    for _key, reason in refused_commands({one.key: value}):
        print(f"    {one.key} not set: {reason}")
        return
    config[one.key] = value


def interactive_wizard(project_dir: Path) -> Optional[dict]:
    """The start questions: each case explained, then what to expect. Returns the settings, or None when nothing was written."""
    try:
        config = load_config_strictly(project_dir)
    except UnreadableConfig as error:
        print(str(error))
        return None
    show_opening()
    print("\nA few questions. Enter takes the recommended answer. Nothing is saved until you say yes.")
    config = answer_all(ask_case, config)

    if input("\nGo through every other setting as well? Most projects never need to. [y/N]: ").strip().lower() in ("y", "yes"):
        for one in ALL_SETTINGS:
            if one.asked:
                ask_setting(one, config)

    print("\n--- What to expect ---\n")
    for sentence in expectations(config):
        print(f"  - {sentence}")
    if input("\nSave this for the project? [yes/no]: ").strip().lower() not in ("yes", "y"):
        print("Nothing was changed.")
        return None
    write_config(config, project_dir)
    print(f"\nSaved in {project_dir / 'gates.json'}. Every setting: agent-toolkit-setup --status")
    return config


def parse_args(argv=None):
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Agent Toolkit setup wizard — configure modes and settings.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  agent-toolkit-setup                    # interactive wizard\n"
            "  agent-toolkit-setup --quick             # prototype mode\n"
            "  agent-toolkit-setup --balanced          # daily dev mode\n"
            "  agent-toolkit-setup --guarded           # production mode\n"
            "  agent-toolkit-setup --lockdown          # full review mode\n"
            "  agent-toolkit-setup --tdd off           # toggle single setting\n"
            "  agent-toolkit-setup --model NAME      # set model\n"
            "  agent-toolkit-setup --continue on            # restart when context runs out\n"
            "  agent-toolkit-setup --report-protect off  # allow agent report writes (not recommended)\n"
            "  agent-toolkit-setup --lint-command \"ruff check .\"  # command the lint gate runs\n"
            "  agent-toolkit-setup --gate-mode signed  # signed gates (teams, CI)\n"
            "  agent-toolkit-setup --gate-mode legacy  # back to the default gates\n"
            "  agent-toolkit-setup --status            # show current config\n"
        ),
    )

    presets = parser.add_mutually_exclusive_group()
    presets.add_argument("--quick", action="store_true", help="Prototype mode — minimal guardrails")
    presets.add_argument("--balanced", action="store_true", help="Daily dev — TDD + routing + commit gate")
    presets.add_argument("--guarded", action="store_true", help="Production — a test plan before the code, spot checks")
    presets.add_argument("--lockdown", action="store_true", help="Full review — strict mode, all gates")

    parser.add_argument("--mode", choices=list(MODE_NAMES), default=None, help="Enforcement mode")
    parser.add_argument("--skill-routing", choices=["on", "off"], default=None, help="Auto skill routing")
    parser.add_argument("--continue-mode", choices=["on", "off"], default=None, help="Auto-restart sessions")
    parser.add_argument("--time-limit", type=int, default=None, help="Session time limit in minutes (0=none)")
    parser.add_argument("--model", type=str, default=None, help="LLM model: auto, or any name your tool accepts")
    parser.add_argument("--eval-threshold", type=int, default=None, help="Minimum eval score (0-100)")
    parser.add_argument("--gate-protect", choices=["on", "off"], default=None, help="Block agent from writing gate files directly")
    parser.add_argument("--report-protect", choices=["on", "off"], default=None, help="Block agent from writing reports/ directly")
    parser.add_argument("--secret-protect", choices=["on", "off"], default=None, help="Block agent from opening key and password files it did not create")

    parser.add_argument("--test-command", type=str, default=None, help="Command the test gate runs (known test runners only)")
    parser.add_argument("--lint-command", type=str, default=None, help="Command the lint gate runs (known linters only)")

    parser.add_argument("--gate-mode", choices=["legacy", "signed"], default=None,
                        help="legacy: flags written by the finalize hook (default). signed: signed tokens, for teams and CI")
    parser.add_argument("--profile", type=str, default=None, help="With --gate-mode signed: the profile to require")
    parser.add_argument("--upload-github-secret", action="store_true",
                        help="With --gate-mode signed: share the signing key with GitHub Actions")

    parser.add_argument("--questions", action="store_true", help="Print the start questions for the chat; changes nothing")
    parser.add_argument("--status", action="store_true", help="Show current configuration")
    parser.add_argument("--project-dir", type=str, default=".", help="Project directory")

    return parser.parse_args(argv)


def args_to_overrides(args) -> dict:
    """Convert parsed CLI args to override dict."""
    overrides = {}
    if args.mode is not None:
        overrides["mode"] = args.mode
    if args.skill_routing is not None:
        overrides["skill_routing"] = args.skill_routing == "on"
    if args.continue_mode is not None:
        overrides["continue"] = args.continue_mode == "on"
    if args.time_limit is not None:
        overrides["max_session_minutes"] = args.time_limit
    if args.model is not None:
        overrides["model"] = args.model
    if args.eval_threshold is not None:
        overrides["eval_threshold"] = args.eval_threshold
    if args.gate_protect is not None:
        overrides["gate_protect"] = args.gate_protect == "on"
    if args.report_protect is not None:
        overrides["report_protect"] = args.report_protect == "on"
    if args.secret_protect is not None:
        overrides["secret_protect"] = args.secret_protect == "on"
    if args.test_command is not None:
        overrides["test_command"] = args.test_command
    if args.lint_command is not None:
        overrides["lint_command"] = args.lint_command
    return overrides


def set_gate_mode(args, project_dir: Path) -> int:
    """Switch between legacy and signed gates."""
    if args.gate_mode == "legacy":
        try:
            config = set_legacy_gate_mode(project_dir)
        except UnreadableConfig as error:
            print(str(error), file=sys.stderr)
            return 2
        print(f"Gate mode: legacy (mode: {config['mode']})")
        print("Hooks use the pass flags written by hooks/finalize_report.py. Signed tokens are ignored.")
        return 0
    command = ["bash", str(Path(__file__).resolve().parent / "setup-signed-gates.sh")]
    if args.profile:
        command += ["--profile", args.profile]
    if args.upload_github_secret:
        command.append("--upload-github-secret")
    return subprocess.run([*command, str(project_dir)], check=False).returncode


def main(argv=None) -> int:
    """Entry point."""
    args = parse_args(argv)
    project_dir = Path(args.project_dir).resolve()

    if args.status:
        show_status(project_dir)
        return 0
    if args.questions:
        show_questions()
        return 0

    if (args.profile or args.upload_github_secret) and args.gate_mode != "signed":
        print("--profile and --upload-github-secret go with --gate-mode signed", file=sys.stderr)
        return 2
    if args.gate_mode:
        others = args_to_overrides(args) or any(getattr(args, name) for name in PRESETS)
        if others:
            print("--gate-mode is set on its own: run the other settings as a second command", file=sys.stderr)
            return 2
        return set_gate_mode(args, project_dir)

    # A command the gate would refuse is never written: nothing changes.
    refused = refused_commands(args_to_overrides(args))
    if refused:
        for key, reason in refused:
            print(f"{key} not set — {reason}", file=sys.stderr)
        return 2

    for preset_name in ("quick", "balanced", "guarded", "lockdown"):
        if getattr(args, preset_name, False):
            overrides = args_to_overrides(args)
            apply_preset(preset_name, project_dir)
            config = apply_overrides({**overrides, "setup_answered": time.strftime("%Y-%m-%d")}, project_dir)
            print(f"Applied preset: {preset_name}")
            show_confirmation(config)
            if config.get("gate_mode") == "signed":
                print(f"This project uses signed gates: its profile ({config.get('profile', 'standard')}) decides "
                      "which skills a commit or push needs. The preset's mode applies to the hooks only.")
            return 0

    overrides = args_to_overrides(args)
    if overrides:
        config = apply_overrides(overrides, project_dir)
        print("Settings updated:")
        show_confirmation(config)
        return 0

    try:
        return 0 if interactive_wizard(project_dir) else 1
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing was changed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
