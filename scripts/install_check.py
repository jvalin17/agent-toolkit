#!/usr/bin/env python3
"""Checks install.sh runs before it links anything.

Two things make the toolkit heavy without adding any checking:

  * a second copy. When the plugin copy is enabled and install.sh has also
    linked the toolkit into ~/.claude, every hook runs twice and every prompt
    carries the toolkit's context twice.
  * links left by an earlier version, pointing at skills or agents that are gone.

And one thing makes it check less than it says: an earlier version registered the
session monitor for fewer tools, so reads never reached it.

Usage:
  install_check.py plugin [--claude-home DIR]      exit 3 when the plugin copy is enabled
  install_check.py links --toolkit DIR [--remove] FOLDER...
  install_check.py matcher --settings FILE         add the tools the session monitor must see
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

PLUGIN_NAME = "agent-toolkit"
ABSENT, DISABLED, ENABLED = "absent", "disabled", "enabled"
EXIT_DOUBLE_INSTALL = 3
# The tools the session monitor is registered for (install.sh, hooks/hooks.json).
MONITOR_MATCHER = "Bash|Write|Edit|Read|Skill|mcp__agent-toolkit__stamp_skill"
MATCHES_EVERY_TOOL = ("", "*")


def _read_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _plugin_keys(claude_home: Path) -> list[str]:
    plugins = _read_object(claude_home / "plugins" / "installed_plugins.json").get("plugins")
    if not isinstance(plugins, dict):
        return []
    return sorted(key for key in plugins if key.split("@", 1)[0] == PLUGIN_NAME)


def plugin_copy(claude_home: Path) -> str:
    """Whether Claude Code also has the toolkit as a plugin: absent, disabled or enabled."""
    keys = _plugin_keys(claude_home)
    if not keys:
        return ABSENT
    enabled = _read_object(claude_home / "settings.json").get("enabledPlugins")
    if isinstance(enabled, dict) and any(enabled.get(key) is True for key in keys):
        return ENABLED
    return DISABLED


def double_install_message(claude_home: Path) -> str:
    key = next(iter(_plugin_keys(claude_home)), f"{PLUGIN_NAME}@{PLUGIN_NAME}")
    return (
        "agent-toolkit is already installed as a Claude Code plugin, and that copy is enabled.\n"
        "Installing this copy as well would run every hook twice and load every skill twice.\n"
        "Keep one:\n"
        f"  - to use this copy:    claude plugin disable {key}   then run ./install.sh again\n"
        "  - to use the plugin:   stop here, nothing else to do\n"
        "To install both anyway: ./install.sh --allow-double-install"
    )


def double_install_warning(claude_home: Path, toolkit: Path) -> str:
    """For session start: "" unless this copy and an enabled plugin copy are both installed."""
    if "plugins" in toolkit.resolve().parts or plugin_copy(claude_home) != ENABLED:
        return ""
    key = next(iter(_plugin_keys(claude_home)), f"{PLUGIN_NAME}@{PLUGIN_NAME}")
    return (
        "agent-toolkit is installed twice: this copy and an enabled Claude Code plugin copy. Every hook runs "
        "twice and every skill loads twice. Tell the user now; to keep this copy they run: "
        f"claude plugin disable {key}"
    )


@dataclass
class Links:
    dangling: list[Path] = field(default_factory=list)      # target gone, and it was inside this toolkit
    other_copy: list[Path] = field(default_factory=list)    # target is in, or was in, another copy


def _target(link: Path) -> Path:
    target = Path(link.readlink())
    return target if target.is_absolute() else link.parent / target


def sort_links(folder: Path, toolkit: Path) -> Links:
    """Links in `folder` that point into a toolkit copy and are no use to this one.

    dangling: the target is gone and its path is inside this toolkit, so this
    toolkit made the link and no longer has the file. other_copy: the path is
    inside some other folder named agent-toolkit, whether or not the target is
    still there. Links to anything else, and real files, are not listed.
    """
    found = Links()
    if not folder.is_dir():
        return found
    toolkit = toolkit.resolve()
    for link in sorted(folder.iterdir()):
        if not link.is_symlink():
            continue
        target = Path(os.path.normpath(_target(link)))
        if PLUGIN_NAME not in target.parts:
            continue
        inside = toolkit in target.parents or toolkit in Path(os.path.realpath(target)).parents
        if not inside:
            found.other_copy.append(link)
        elif not target.exists():
            found.dangling.append(link)
    return found


def _check_plugin(claude_home: Path) -> int:
    if plugin_copy(claude_home) != ENABLED:
        return 0
    print(double_install_message(claude_home), file=sys.stderr)
    return EXIT_DOUBLE_INSTALL


def _check_links(folders: list[Path], toolkit: Path, remove: bool) -> int:
    for folder in folders:
        found = sort_links(folder, toolkit)
        for link in found.dangling:
            if remove:
                link.unlink()
            print(f"  [{'cleaned' if remove else 'stale'}] {link.name} (its target is gone)")
        for link in found.other_copy:
            print(f"  [other copy] {link.name} -> {_target(link)} (left as it is)")
    return 0


def widen_monitor_matcher(settings: Path) -> bool:
    """Add the tools an older install left out of the session monitor's matcher. True when the file changed."""
    try:
        text = settings.read_text()
        data = json.loads(text)
        entries = data["hooks"]["PreToolUse"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if not isinstance(entries, list):
        return False
    changed = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("matcher"), str):
            continue
        commands = [hook.get("command", "") for hook in entry.get("hooks") or [] if isinstance(hook, dict)]
        if not any("session_monitor" in str(command) for command in commands):
            continue
        if entry["matcher"] in MATCHES_EVERY_TOOL:
            continue
        tools = entry["matcher"].split("|")
        missing = [tool for tool in MONITOR_MATCHER.split("|") if tool not in tools]
        if missing:
            entry["matcher"] = "|".join(tools + missing)
            changed = True
    if changed:
        settings.write_text(json.dumps(data, indent=2) + "\n")
    return changed


def _widen_matcher(settings: Path) -> int:
    if widen_monitor_matcher(settings):
        print("  [updated] session monitor hook now also sees Read (secret files, .session/)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    plugin = commands.add_parser("plugin")
    plugin.add_argument("--claude-home", type=Path, default=Path.home() / ".claude")
    links = commands.add_parser("links")
    links.add_argument("--toolkit", type=Path, required=True)
    links.add_argument("--remove", action="store_true")
    links.add_argument("folders", type=Path, nargs="+")
    matcher = commands.add_parser("matcher")
    matcher.add_argument("--settings", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "plugin":
        return _check_plugin(args.claude_home)
    if args.command == "matcher":
        return _widen_matcher(args.settings)
    return _check_links(args.folders, args.toolkit, args.remove)


if __name__ == "__main__":
    sys.exit(main())
