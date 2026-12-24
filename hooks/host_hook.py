#!/usr/bin/env python3
"""The toolkit's hooks for every tool other than Claude Code: one script that translates.

    python3 host_hook.py --host cursor|codex-cli|grok-build|windsurf|gemini

Each tool has its own names for the same few moments (before a tool runs,
after it, a prompt, the start of a session), its own names for the shell and
the editor, and its own way to be told "no". The hooks themselves know one
form, Claude Code's. This script reads the tool's event, asks the same hooks
in that form, and answers in the tool's own.

The forms are the ones in each tool's documentation, read on 2026-12-24
(docs/other-llms.md has the links). A tool this script does not know by name
is recognised by what it is given: a command is a shell, a path with new text
is an edit.

Before a tool runs, anything that goes wrong here refuses the call. Nothing
here ever says "allow": that could switch off the tool's own question to the
user. It only says "no", or nothing.

No developer-mode check of its own: the hooks it asks step aside themselves.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

HOOKS = Path(__file__).resolve().parent
HOSTS = ("cursor", "codex-cli", "grok-build", "windsurf", "gemini")
BEFORE, AFTER, PROMPT, START, COMPACT = "PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart", "Compaction"
EVENTS = {
    "PreToolUse": BEFORE, "PostToolUse": AFTER, "UserPromptSubmit": PROMPT, "SessionStart": START, "PostCompaction": COMPACT, "PostCompact": COMPACT,
    "preToolUse": BEFORE, "postToolUse": AFTER, "beforeSubmitPrompt": PROMPT, "sessionStart": START, "preCompact": COMPACT,
    "BeforeTool": BEFORE, "AfterTool": AFTER, "BeforeAgent": PROMPT, "PreCompress": COMPACT,
}
SHELLS = frozenset({
    "bash", "shell", "exec", "run_shell_command", "run_terminal_cmd", "run_terminal_command", "local_shell", "exec_command", "unified_exec",
})
WRITERS = frozenset({"write", "write_file", "create_file", "notebook_edit", "notebookedit", "file_write"})
EDITORS = frozenset({"edit", "multiedit", "replace", "apply_patch", "search_replace", "str_replace", "edit_file", "tabwrite"})
READERS = frozenset({"read", "read_file", "file_read"})
COMMAND_KEYS = ("command", "cmd", "command_line")
PATH_KEYS = ("file_path", "filePath", "path", "target_file", "absolute_path", "notebook_path", "filename", "uri")
NEW_TEXT_KEYS = ("content", "contents", "new_string", "newString", "old_string", "edits", "code_edit", "file_text")
PATCH_START = "*** Begin Patch"
PATCH_FILE = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$", re.MULTILINE)
# What each kind of action is shown to before it happens.
ASKED_BEFORE = {
    "Bash": ("gate_hook", "session_monitor"),
    "Write": ("session_monitor", "skill_enforce", "tdd_enforce"),
    "Edit": ("session_monitor", "skill_enforce", "tdd_enforce"),
    "Delete": ("session_monitor",),
    "Read": ("session_monitor",),
}
# Gemini puts what a hook said at the start of the session in front of the user's first prompt.
SAID_BY_HOOKS = re.compile(r"^(?:\s*<hook_context>.*?</hook_context>\s*)+", re.DOTALL)
HOOK_SECONDS = 25
FAULT = "This is a fault in the toolkit, not in your work. What to do: stop and tell the user this message."


# --- Reading the tool's event -----------------------------------------------------------


def _patched_files(text: str) -> List[Tuple[str, str]]:
    return [("Edit", path) for path in PATCH_FILE.findall(text)]


def _command_text(command: object) -> str:
    if isinstance(command, list):
        words = [str(word) for word in command]
        if len(words) >= 3 and re.fullmatch(r"-\w*c", words[1]):
            return words[2]  # ["bash", "-lc", "the command"]
        return " ".join(words)
    return command if isinstance(command, str) else ""


def _path_in(given: dict) -> str:
    return next((given[key] for key in PATH_KEYS if isinstance(given.get(key), str) and given[key]), "")


def actions(tool: str, given: object) -> List[Tuple[str, str]]:
    """What this tool call does, as (Bash|Write|Edit|Delete|Read, the command or the path). [] for a tool that is none of these.

    ValueError when it is a shell or an editor and what it is given cannot be read.
    """
    known = tool.lower()
    if not isinstance(given, dict):
        given = {"command": given} if isinstance(given, str) and known in SHELLS | {"apply_patch"} else {}
    command = next((text for text in (_command_text(given.get(key)) for key in COMMAND_KEYS) if text), "")
    patch = next((text for text in given.values() if isinstance(text, str) and PATCH_START in text), "")
    edits = given.get("edits") if isinstance(given.get("edits"), list) else []
    paths = [path for path in [_path_in(given), *(_path_in(edit) for edit in edits if isinstance(edit, dict))] if path]
    if known == "write_stdin":  # typing into a shell that is running
        typed = given.get("chars")
        return [("Bash", typed)] if isinstance(typed, str) and typed.strip() else []
    if known in SHELLS or (command and not patch and known not in WRITERS | EDITORS | READERS):
        found = [("Bash", command)] * bool(command) + (_patched_files(command) if PATCH_START in command else [])
    elif patch:
        found = _patched_files(patch)
    elif known in ("delete", "delete_file"):
        found = [("Delete", path) for path in paths]
    elif known in READERS:
        return [("Read", path) for path in paths]
    elif known in WRITERS:
        found = [("Write", path) for path in paths]
    elif known in EDITORS or any(key in given for key in NEW_TEXT_KEYS):
        found = [("Edit", path) for path in paths]
    else:
        return []
    if not found and known in SHELLS | WRITERS | EDITORS | {"delete", "delete_file"}:
        raise ValueError(f"it does not say in a known form what {tool} would do; it gave: {', '.join(map(str, given)) or 'nothing'}")
    return found


def _field(event: dict, *names: str) -> object:
    return next((event[name] for name in names if event.get(name)), None)


def _started_in(event: dict) -> Path:
    roots = event.get("workspace_roots")
    folder = (roots[0] if isinstance(roots, list) and roots else None) or _field(event, "workspaceRoot", "cwd") or os.getcwd()
    folder = Path(str(folder))
    return folder if folder.is_dir() else Path.cwd()


def project_of(folder: Path) -> Path:
    """The project a session started in: the nearest folder above with a gates.json, inside the same repository."""
    for one in (folder, *folder.parents):
        if (one / "gates.json").is_file():
            return one
        if (one / ".git").exists():
            break
    return folder


# --- Asking the hooks -------------------------------------------------------------------


def _ask(host: str, hook: str, payload: dict, project: Path) -> Tuple[bool, str]:
    """(refused, what the hook said)."""
    environment = {**os.environ, "AGENT_TOOLKIT_TOOL": host}
    done = subprocess.run(
        [sys.executable, str(HOOKS / f"{hook}.py")], input=json.dumps(payload), cwd=str(project), env=environment,
        capture_output=True, text=True, timeout=HOOK_SECONDS, check=False,
    )
    try:
        said = json.loads(done.stdout) if done.stdout.strip() else {}
    except ValueError:
        said = {}
    said = said if isinstance(said, dict) else {}
    inner = said.get("hookSpecificOutput") if isinstance(said.get("hookSpecificOutput"), dict) else {}
    if done.returncode == 2 or said.get("decision") in ("block", "deny") or inner.get("permissionDecision") == "deny":
        return True, str(said.get("reason") or done.stderr.strip() or f"{hook} refused this and gave no reason. {FAULT}")
    if done.returncode != 0:
        lines = done.stderr.strip().splitlines()
        raise OSError(f"it crashed: {lines[-1] if lines else 'exit code ' + str(done.returncode)}")
    return False, str(inner.get("additionalContext") or said.get("message") or "")


def ask_hooks(host: str, event: str, acts: List[Tuple[str, str]], raw: dict, project: Path) -> Tuple[bool, str, str]:
    """(refused, why, what the agent should know)."""
    asked: List[Tuple[str, dict]] = []
    if event in (BEFORE, AFTER):
        for kind, what in acts:
            tool = "Edit" if kind == "Delete" else kind
            payload = {"hook_event_name": event, "tool_name": tool, "tool_input": {"command" if kind == "Bash" else "file_path": what}}
            hooks = ASKED_BEFORE[kind] if event == BEFORE else ("session_monitor",) + (("gate_cleanup",) if kind == "Bash" else ())
            asked += [(hook, payload) for hook in hooks]
    elif event == PROMPT:
        payload = {"hook_event_name": PROMPT, "prompt": SAID_BY_HOOKS.sub("", str(_field(raw, "prompt", "userPrompt", "user_prompt") or ""))}
        asked = [(hook, payload) for hook in ("route_to_skill", "session_monitor")]
    elif event == START:
        payload = {"hook_event_name": START, "source": str(raw.get("source") or "startup"), "asked_by": "host_hook"}
        asked = [("session_init", payload)] + ([("session_monitor", payload)] if payload["source"] == "compact" else [])
    elif event == COMPACT:
        asked = [("session_monitor", {"hook_event_name": START, "source": "compact"})]

    told: List[str] = []
    for hook, payload in asked:
        try:
            refused, said = _ask(host, hook, payload, project)
        except (OSError, subprocess.SubprocessError) as exc:
            if event == BEFORE:
                return True, f"{hook} could not be asked ({type(exc).__name__}: {exc}), so the call is refused. {FAULT}", ""
            sys.stderr.write(f"host_hook: {hook} could not be asked: {exc}\n")
            continue
        if refused and event in (BEFORE, PROMPT):
            return True, said, ""
        if said and said not in told:
            told.append(said)
    return False, "", "\n\n".join(told)


# --- Answering in the tool's own form ---------------------------------------------------


def answer(host: str, event: str, native_event: str, refused: bool, reason: str, context: str) -> Tuple[int, str, str]:
    """(exit code, stdout, stderr)."""
    if host == "cursor":
        # Read only with exit code 0. A hook that must answer (failClosed) and says nothing counts as failed, so {} is said.
        if event == PROMPT:
            said: Dict[str, object] = {"continue": not refused}
            if refused:
                said["user_message"] = reason
        elif refused:
            said = {"permission": "deny", "user_message": reason, "agent_message": reason}
        else:
            said = {"additional_context": context} if context and event in (AFTER, START) else {}
        return 0, json.dumps(said), ""
    if refused:
        if host == "codex-cli":
            said = {"hookSpecificOutput": {"hookEventName": native_event, "permissionDecision": "deny", "permissionDecisionReason": reason}}
        else:
            said = {"decision": "block" if host == "windsurf" else "deny", "reason": reason}
        return 2, json.dumps(said), reason
    # Grok reads it only after a tool, and none of them reads it before a tool in every version.
    if context and event in ((AFTER,) if host == "grok-build" else (AFTER, PROMPT, START)):
        return 0, json.dumps({"hookSpecificOutput": {"hookEventName": native_event, "additionalContext": context}}), ""
    return 0, "", ""


def handle(host: str, text: str) -> Tuple[int, str, str]:
    native_event, event = "", BEFORE  # until it is known what this is, a fault refuses
    try:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("the event is not an object")
        native_event = str(_field(raw, "hook_event_name", "hookEventName") or "")
        if native_event not in EVENTS:
            return 0, "{}" if host == "cursor" else "", ""
        event = EVENTS[native_event]
        if native_event == "PreCompress" and raw.get("trigger") != "manual":
            return 0, "", ""  # Gemini sends it before every answer, and only then looks whether there is anything to compact
        folder = _started_in(raw)
        acts = actions(str(_field(raw, "tool_name", "toolName") or ""), _field(raw, "tool_input", "toolInput"))
        acts = [(kind, what if kind == "Bash" else os.path.join(str(folder), os.path.expanduser(what))) for kind, what in acts]
        refused, reason, context = ask_hooks(host, event, acts, raw, project_of(folder))
    except Exception as exc:  # noqa: BLE001 — a hook that crashes lets the call through on most tools
        refused, context = event == BEFORE, ""
        reason = f"The toolkit's hook could not read this event ({type(exc).__name__}: {exc}). {FAULT}"
        if not refused:
            sys.stderr.write(reason + "\n")
    return answer(host, event, native_event or BEFORE, refused, reason, context)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ask the toolkit's hooks about an event of another tool.")
    parser.add_argument("--host", choices=HOSTS, default="codex-cli")
    args = parser.parse_args(argv)
    code, out, err = handle(args.host, sys.stdin.read())
    if out:
        print(out)
    if err:
        sys.stderr.write(err + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
