#!/usr/bin/env python3
"""Multi-tool config generator — generate hook configs for all supported AI coding tools.

Claude Code gets the toolkit's hooks one by one (settings.json). Every other
tool gets one command, hooks/host_hook.py, which translates the tool's events
for the same hooks. Where each file goes, and its shape, is in HOST_DEST and
host_config_data; both follow the tools' documentation (docs/other-llms.md).

Usage:
    python3 scripts/config_generator.py [--tool TOOL] [--output DIR]

Without --tool, generates all configs. Without --output, prints to stdout.
"""

import argparse
import json
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

SUPPORTED_TOOLS = ["claude-code", "cursor", "codex-cli", "grok-build", "windsurf", "gemini"]

# Hooks that are Claude Code-specific and have no equivalent elsewhere
CLAUDE_ONLY_HOOKS = {"check_doc_write.sh", "check-doc-commit.sh", "check-doc-write.sh"}


@dataclass
class ToolkitHook:
    """A single hook definition from the toolkit."""
    event: str          # PreToolUse, PostToolUse, UserPromptSubmit, etc.
    matcher: str        # Tool name filter (e.g., "Bash", "Edit|Write", "")
    command: str        # Command to run
    timeout: int = 5    # Timeout in seconds
    status_message: str = ""  # Optional status message


# --- Collect hooks from toolkit ---


def collect_toolkit_hooks(toolkit_path: Path) -> List[ToolkitHook]:
    """Scan the toolkit's hook scripts and build the canonical hook list.

    This is the source of truth — all tool-specific generators read from this.
    """
    hooks_dir = toolkit_path / "hooks"
    tp = str(toolkit_path)

    hooks = [
        # --- PreToolUse ---
        ToolkitHook("PreToolUse", "Agent",
                     f"python3 {tp}/hooks/taxonomy_enforce.py", 5),
        ToolkitHook("PreToolUse", "Bash",
                     f"python3 {tp}/hooks/gate_hook.py", 5,
                     "Checking quality gates..."),
        ToolkitHook("PreToolUse", "Bash|Write|Edit|Read|Skill|mcp__agent-toolkit__stamp_skill",
                     f"python3 {tp}/hooks/session_monitor.py", 5,
                     "Session monitor..."),
        ToolkitHook("PreToolUse", "Edit|Write",
                     f"python3 {tp}/hooks/skill_enforce.py", 5,
                     "Checking skill workflow..."),
        ToolkitHook("PreToolUse", "Edit|Write",
                     f"python3 {tp}/hooks/tdd_enforce.py", 5),
        ToolkitHook("PreToolUse", "Skill",
                     f"bash {tp}/update.sh || true", 10,
                     "Checking for toolkit updates..."),

        # --- PostToolUse ---
        ToolkitHook("PostToolUse", "",
                     f"python3 {tp}/hooks/session_monitor.py", 5,
                     "Session monitor (post-tool)..."),
        ToolkitHook("PostToolUse", "Bash",
                     f"python3 {tp}/hooks/gate_cleanup.py", 5),
        ToolkitHook("PostToolUse", "Skill",
                     f"python3 {tp}/hooks/skill_passed.py", 5),

        # --- UserPromptSubmit ---
        ToolkitHook("UserPromptSubmit", "",
                     f"python3 {tp}/hooks/route_to_skill.py", 5),
        ToolkitHook("UserPromptSubmit", "",
                     f"python3 {tp}/hooks/session_monitor.py", 5),
        ToolkitHook("UserPromptSubmit", "",
                     f"python3 {tp}/hooks/deferral_detect.py", 5),

        # --- SessionStart ---
        ToolkitHook("SessionStart", "startup",
                     f"python3 {tp}/hooks/session_init.py", 5),
        ToolkitHook("SessionStart", "compact",
                     f"python3 {tp}/hooks/session_init.py", 5),
        # Compaction detection — canonical event, mapped per host by
        # NATIVE_COMPACTION (Claude Code: SessionStart/compact, Cursor: preCompact, ...).
        ToolkitHook(COMPACTION_EVENT, "",
                     f"python3 {tp}/hooks/session_monitor.py", 5,
                     "Session monitor (compact)..."),
    ]

    return hooks


# --- Compaction (canonical event, per-host native name) ---

# "PostCompact" is not a hook event on any supported host. Each host delivers
# compaction differently; for the others hooks/host_hook.py does the translating.
COMPACTION_EVENT = "Compaction"
NATIVE_COMPACTION: Dict[str, tuple] = {"claude-code": ("SessionStart", "compact")}


def _native_event(h: ToolkitHook, tool: str) -> tuple:
    """(event, matcher) as the host names them; non-compaction hooks pass through."""
    if h.event == COMPACTION_EVENT:
        return NATIVE_COMPACTION[tool]
    return h.event, h.matcher


# --- Claude Code ---


def generate_claude_code(hooks: List[ToolkitHook], toolkit_path: Path) -> str:
    """Generate Claude Code settings.json hooks section."""
    config: Dict[str, list] = {}

    for h in hooks:
        event, matcher = _native_event(h, "claude-code")
        if event not in config:
            config[event] = []

        hook_entry = {"type": "command", "command": h.command, "timeout": h.timeout}
        if h.status_message:
            hook_entry["statusMessage"] = h.status_message

        # Group by matcher
        existing = None
        for group in config[event]:
            if group["matcher"] == matcher:
                existing = group
                break

        if existing:
            existing["hooks"].append(hook_entry)
        else:
            config[event].append({"matcher": matcher, "hooks": [hook_entry]})

    return json.dumps({"hooks": config}, indent=2)


# --- Every other tool ---

# Where the tool reads a project's hooks from.
HOST_DEST = {
    "cursor": ".cursor/hooks.json",
    "codex-cli": ".codex/hooks.json",
    "grok-build": ".grok/hooks/agent-toolkit.json",
    "windsurf": ".devin/hooks.v1.json",  # Windsurf is Devin Desktop now, and reads this file
    "gemini": ".gemini/settings.json",
}
# Files an earlier version of the toolkit wrote and the tool does not read hooks from (any more).
NO_LONGER_USED = {
    "codex-cli": ".codex/config.toml", "grok-build": ".grok/hooks.json", "windsurf": ".windsurf/hooks.json",
}
# Until this is done the tool skips the project's hooks, some without a word.
TRUST_STEP = {
    "cursor": "open the project in Cursor and trust the workspace",
    "codex-cli": "start Codex in the project, trust the project, type /hooks and trust the hooks (again after each change of the file)",
    "grok-build": "start Grok in the project and type /hooks-trust (or start it once with --trust)",
    "windsurf": "open the project and leave Restricted Mode",
    "gemini": "start Gemini in the project and trust the folder",
}
HOST_EVENTS = {
    "cursor": ("preToolUse", "postToolUse", "beforeSubmitPrompt", "sessionStart", "preCompact"),
    "codex-cli": ("PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart"),
    "grok-build": ("PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart", "PostCompact"),
    "windsurf": ("PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart", "PostCompaction"),
    "gemini": ("BeforeTool", "AfterTool", "BeforeAgent", "SessionStart", "PreCompress"),
}
# On these tools a hook that crashes or hangs lets the call through unless it says otherwise.
ASKS_FOR_FAIL_CLOSED = {"cursor": "preToolUse", "grok-build": "PreToolUse"}
HOOK_TIMEOUT_SECONDS = 60


def host_command(host: str, toolkit_path: Path) -> str:
    return f"python3 {shlex.quote(str(toolkit_path) + '/hooks/host_hook.py')} --host {host}"


def host_config_data(host: str, toolkit_path: Path) -> dict:
    """The hook file of one tool, as the data to write as JSON."""
    timeout = HOOK_TIMEOUT_SECONDS * (1000 if host == "gemini" else 1)
    events = {}
    for event in HOST_EVENTS[host]:
        entry = {"command": host_command(host, toolkit_path), "timeout": timeout}
        if ASKS_FOR_FAIL_CLOSED.get(host) == event:
            entry["failClosed"] = True
        events[event] = [entry] if host == "cursor" else [{"hooks": [{"type": "command", **entry}]}]
    if host == "windsurf":
        return events
    return {"version": 1, "hooks": events} if host == "cursor" else {"hooks": events}


# --- Dispatch ---

def generate(tool: str, hooks: List[ToolkitHook], toolkit_path: Path) -> str:
    if tool == "claude-code":
        return generate_claude_code(hooks, toolkit_path)
    return json.dumps(host_config_data(tool, toolkit_path), indent=2) + "\n"


def generate_all(hooks: List[ToolkitHook], toolkit_path: Path) -> Dict[str, str]:
    """Generate configs for all supported tools."""
    return {tool: generate(tool, hooks, toolkit_path) for tool in SUPPORTED_TOOLS}


# --- CLI ---

# Each tool's own path, so that two files with one name do not overwrite each other.
TOOL_FILENAMES = {"claude-code": "settings.json", **HOST_DEST}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate hook configs for AI coding tools"
    )
    parser.add_argument(
        "--tool", choices=SUPPORTED_TOOLS,
        help="Generate for a specific tool (default: all)",
    )
    parser.add_argument(
        "--output", type=Path,
        help="Output directory (default: print to stdout)",
    )
    parser.add_argument(
        "--toolkit-path", type=Path, default=Path(__file__).resolve().parent.parent,
        help="Path to the toolkit root",
    )
    args = parser.parse_args()

    hooks = collect_toolkit_hooks(args.toolkit_path)

    results = {args.tool: generate(args.tool, hooks, args.toolkit_path)} if args.tool else generate_all(hooks, args.toolkit_path)
    for tool, content in results.items():
        if args.output:
            out = args.output / TOOL_FILENAMES[tool]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(content)
            print(f"Written: {out}")
        elif args.tool:
            print(content)
        else:
            print(f"\n{'='*60}\n  {tool} ({TOOL_FILENAMES[tool]})\n{'='*60}\n")
            print(content)

    return 0


if __name__ == "__main__":
    sys.exit(main())
