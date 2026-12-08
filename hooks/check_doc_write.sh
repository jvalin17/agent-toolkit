#!/bin/bash
# Hook: Block writes outside the current working directory
# Triggered by PreToolUse on Write, Edit and NotebookEdit
# Part of agent-toolkit doc-guard feature (installed by default via install.sh)
#
# Policy: the agent should only write files within the project it's working on.
# Writes to ~/.claude/ (toolkit, memory, settings) are also allowed.
# Everything else requires user confirmation.
#
# The target is compared by its real location: `..` segments and symlinks are
# resolved first, whether or not the parent folder exists yet, so neither a
# missing folder nor a link inside the project can make an outside path look
# inside. If the path cannot be resolved the write is blocked (fail closed).

# Developer mode: in the toolkit's own repository, launched with AGENT_TOOLKIT_DEV=1,
# no hook is applied. dev_mode.py decides (the one place that rule lives).
if [ "${AGENT_TOOLKIT_DEV:-}" = "1" ] && python3 "$(dirname "$0")/dev_mode.py" "$0" 2>/dev/null; then
    exit 0
fi

INPUT=$(cat)
FILE_PATH=$(printf '%s' "$INPUT" | jq -r '.tool_input.file_path // .tool_input.notebook_path // empty')

# Nothing to check if no path provided
[ -z "$FILE_PATH" ] && exit 0

resolve() {
    python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1" 2>/dev/null
}

# True when $1 is strictly inside directory $2 (plain string prefix, no regex).
inside() {
    [ -n "$2" ] || return 1
    case "$1" in
        "$2"/*) return 0 ;;
    esac
    return 1
}

block() {
    jq -cn --arg reason "$1" '{decision: "block", reason: $reason}'
    exit 0
}

CWD=$(pwd -P)
RESOLVED=$(resolve "$FILE_PATH")

[ -z "$RESOLVED" ] && block "Write outside project directory: $FILE_PATH -- The path could not be resolved, so it cannot be shown to be inside the current project ($CWD). Please confirm this is intended."

# Allow: files within current working directory
inside "$RESOLVED" "$CWD" && exit 0

# Allow: files within git repository root (monorepo support)
GIT_ROOT=$(git rev-parse --show-toplevel 2>/dev/null)
[ -n "$GIT_ROOT" ] && inside "$RESOLVED" "$(resolve "$GIT_ROOT")" && exit 0

# Allow: ~/.claude/ internal files (memory, plans, settings, hooks)
inside "$RESOLVED" "$(resolve "$HOME/.claude")" && exit 0

# Block: anything outside the project directory
block "Write outside project directory: $FILE_PATH -- The agent is trying to write outside the current project ($CWD). Please confirm this is intended."
