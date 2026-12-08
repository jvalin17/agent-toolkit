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
# inside. If the input cannot be read the write is blocked (fail closed).
# The rules live in check_doc_write.py, next to this file.

# Developer mode: in the toolkit's own repository, launched with AGENT_TOOLKIT_DEV=1,
# no hook is applied. dev_mode.py decides (the one place that rule lives).
if [ "${AGENT_TOOLKIT_DEV:-}" = "1" ] && python3 "$(dirname "$0")/dev_mode.py" "$0" 2>/dev/null; then
    exit 0
fi

# The decision is made in Python (one program to depend on, and it writes the
# JSON itself, so a path with quotes cannot break the answer). If Python is
# missing, fails or says nothing it should have said, the write is refused.
refuse() {
    printf '%s\n' "{\"decision\":\"block\",\"reason\":\"Write outside project directory: $1, so the target cannot be shown to be inside the current project and the write was refused. What to do: stop and tell the user that agent-toolkit needs a working python3 on PATH; do not try another way to write the file.\"}"
    exit 0
}

command -v python3 >/dev/null 2>&1 || refuse "python3 was not found"

ANSWER=$(python3 "$(dirname "$0")/check_doc_write.py") || refuse "python3 could not run the write guard"
[ -n "$ANSWER" ] && printf '%s\n' "$ANSWER"
exit 0
