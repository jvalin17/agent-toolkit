#!/bin/bash
# install.sh — Install agent-toolkit skills and agents into ~/.claude/ for global access
#
# Skills go to:  ~/.claude/skills/
# Agents go to:  ~/.claude/agents/
# Old commands:  ~/.claude/commands/ (cleaned up if migrated)
#
# Usage:
#   ./install.sh            # full install (interactive on conflicts)
#   ./install.sh --sync-only  # quiet idempotent sync (used by update.sh)
#   ./install.sh --host cursor [--project DIR]  # host hooks + short rules only
#   ./install.sh --allow-double-install  # install even though the plugin copy is enabled

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SYNC_ONLY=0
ALLOW_DOUBLE=0
HOST_ONLY=""
PROJECT_DIR="."
while [ $# -gt 0 ]; do
    case "$1" in
        --sync-only) SYNC_ONLY=1; shift ;;
        --allow-double-install) ALLOW_DOUBLE=1; shift ;;
        --host) HOST_ONLY="$2"; shift 2 ;;
        --project) PROJECT_DIR="$2"; shift 2 ;;
        *) shift ;;
    esac
done

# Fast path: host-only install (Phase B)
if [ -n "$HOST_ONLY" ]; then
    exec python3 "$SCRIPT_DIR/scripts/install_host_hooks.py" --host "$HOST_ONLY" --project "$PROJECT_DIR" --toolkit "$SCRIPT_DIR"
fi

# Note: argv was consumed above; full Claude install path below uses SYNC_ONLY only

# --- One copy only ---
# With the plugin copy enabled as well, every hook runs twice and every skill
# loads twice. A full install stops. The quiet sync carries on, because it runs
# at session start and must not fail the session: session_init.py gives the
# warning there. Only exit code 3 means "double install"; a fault in the check
# itself does not stop an install.
if [ "$SYNC_ONLY" != "1" ] && [ "$ALLOW_DOUBLE" != "1" ] && command -v python3 >/dev/null 2>&1; then
    check_code=0
    python3 "$SCRIPT_DIR/scripts/install_check.py" plugin || check_code=$?
    if [ "$check_code" -eq 3 ]; then
        exit 3
    fi
fi

# Quiet sync when invoked from update.sh (set AGENT_TOOLKIT_SYNC_VERBOSE=1 to debug)
if [ "$SYNC_ONLY" = "1" ] && [ "${AGENT_TOOLKIT_SYNC_VERBOSE:-}" != "1" ]; then
    exec >/dev/null
fi
SKILLS_SRC="$SCRIPT_DIR/skills"
AGENTS_SRC="$SCRIPT_DIR/agents"
SHARED_SRC="$SCRIPT_DIR/shared"
OLD_COMMANDS_SRC="$SCRIPT_DIR/commands"

SKILLS_DEST="$HOME/.claude/skills"
AGENTS_DEST="$HOME/.claude/agents"
SHARED_DEST="$HOME/.claude/shared"
OLD_COMMANDS_DEST="$HOME/.claude/commands"

installed=0
skipped=0
cleaned=0

# --- Helper ---
link_item() {
    local src="$1"
    local dest="$2"
    local name="$3"
    local type="$4"  # "file" or "dir"

    if [ "$type" = "dir" ]; then
        if [ -L "$dest" ]; then
            current="$(readlink "$dest")"
            if [ "$current" = "$src" ]; then
                if [ "$SYNC_ONLY" != "1" ]; then
                    echo "  [skip] $name (already linked)"
                fi
                skipped=$((skipped + 1))
                return
            fi
            rm "$dest"
        elif [ -d "$dest" ]; then
            if [ "$SYNC_ONLY" = "1" ]; then
                skipped=$((skipped + 1))
                return
            fi
            echo "  [warn] $name exists as directory. Replace with symlink? (y/n)"
            read -r answer
            [ "$answer" != "y" ] && { skipped=$((skipped + 1)); return; }
            rm -rf "$dest"
        fi
        ln -s "$src" "$dest"
    else
        if [ -L "$dest" ]; then
            current="$(readlink "$dest")"
            if [ "$current" = "$src" ]; then
                if [ "$SYNC_ONLY" != "1" ]; then
                    echo "  [skip] $name (already linked)"
                fi
                skipped=$((skipped + 1))
                return
            fi
            rm "$dest"
        elif [ -f "$dest" ]; then
            if [ "$SYNC_ONLY" = "1" ]; then
                skipped=$((skipped + 1))
                return
            fi
            echo "  [warn] $name exists as file. Replace? (y/n)"
            read -r answer
            [ "$answer" != "y" ] && { skipped=$((skipped + 1)); return; }
            mv "$dest" "${dest}.bak"
        fi
        ln -s "$src" "$dest"
    fi
    if [ "$SYNC_ONLY" != "1" ]; then
        echo "  [installed] $name"
    fi
    installed=$((installed + 1))
}

# --- Install Skills ---
echo "Installing skills..."
mkdir -p "$SKILLS_DEST"

for skill_dir in "$SKILLS_SRC"/*/; do
    [ -d "$skill_dir" ] || continue
    skill_name="$(basename "$skill_dir")"
    link_item "$skill_dir" "$SKILLS_DEST/$skill_name" "$skill_name" "dir"
done

# --- Install Agents ---
echo ""
echo "Installing agents..."
mkdir -p "$AGENTS_DEST"

for agent_file in "$AGENTS_SRC"/*.md; do
    [ -f "$agent_file" ] || continue
    filename="$(basename "$agent_file")"
    link_item "$agent_file" "$AGENTS_DEST/$filename" "$filename" "file"
done

# --- Install Shared Files ---
echo ""
echo "Installing shared files..."
mkdir -p "$SHARED_DEST"

for shared_file in "$SHARED_SRC"/*.md; do
    [ -f "$shared_file" ] || continue
    filename="$(basename "$shared_file")"
    link_item "$shared_file" "$SHARED_DEST/$filename" "$filename" "file"
done

# --- Clean up links an earlier version left behind ---
echo ""
echo "Checking for stale links..."
if command -v python3 >/dev/null 2>&1; then
    python3 "$SCRIPT_DIR/scripts/install_check.py" links --toolkit "$SCRIPT_DIR" --remove \
        "$SKILLS_DEST" "$AGENTS_DEST" "$SHARED_DEST" || true
fi

# --- Clean up old commands that migrated to skills ---
echo ""
echo "Checking for old commands to clean up..."

if [ -L "$OLD_COMMANDS_DEST/requirements.md" ]; then
    old_target="$(readlink "$OLD_COMMANDS_DEST/requirements.md")"
    if echo "$old_target" | grep -q "agent-toolkit"; then
        rm "$OLD_COMMANDS_DEST/requirements.md"
        echo "  [cleaned] commands/requirements.md (migrated to skill)"
        cleaned=$((cleaned + 1))
    fi
fi

# --- Detect AI coding tool ---
echo ""
echo "Detecting AI coding tool..."

DETECTED_AGENT=""
if command -v python3 &> /dev/null; then
    DETECTED_AGENT=$(python3 -c "
import sys; sys.path.insert(0, '$SCRIPT_DIR/hooks')
from agent_detect import detect_agent
print(detect_agent())
" 2>/dev/null || echo "")
fi

# Default to claude-code if detection fails or returns unknown
if [ -z "$DETECTED_AGENT" ] || [ "$DETECTED_AGENT" = "unknown" ]; then
    DETECTED_AGENT="claude-code"
fi
echo "  Detected: $DETECTED_AGENT"

# Set config file path based on detected tool
case "$DETECTED_AGENT" in
    claude-code)
        SETTINGS_FILE="$HOME/.claude/settings.json"
        ;;
    cursor)
        SETTINGS_FILE=".cursor/hooks.json"
        ;;
    codex-cli)
        SETTINGS_FILE=".codex/hooks.json"
        ;;
    grok-build)
        SETTINGS_FILE=".grok/hooks/agent-toolkit.json"
        ;;
    windsurf)
        SETTINGS_FILE=".devin/hooks.v1.json"
        ;;
    gemini)
        SETTINGS_FILE=".gemini/settings.json"
        ;;
esac

# --- Install hooks ---
echo ""
echo "Setting up hooks..."

HOOKS_SRC="$SCRIPT_DIR/hooks"

# Every other tool: one hook file in the project, added to what is there
install_non_claude_hooks() {
    local tool="$1"
    local dest="$2"

    if python3 "$SCRIPT_DIR/scripts/install_host_hooks.py" --host "$tool" --project . --toolkit "$SCRIPT_DIR"; then
        echo "  [installed] hooks for $tool → $dest"
    else
        echo "  [error] no hooks installed for $tool"
    fi
}

install_hooks() {
    local toolkit_path="$SCRIPT_DIR"
    local update_command="bash $toolkit_path/update.sh || true"
    local gate_cmd="python3 $toolkit_path/hooks/gate_hook.py"
    local skill_passed_cmd="python3 $toolkit_path/hooks/skill_passed.py"
    local gate_cleanup_cmd="python3 $toolkit_path/hooks/gate_cleanup.py"
    local route_cmd="python3 $toolkit_path/hooks/route_to_skill.py"
    local session_init_cmd="python3 $toolkit_path/hooks/session_init.py"
    local tdd_cmd="python3 $toolkit_path/hooks/tdd_enforce.py"
    local skill_enforce_cmd="python3 $toolkit_path/hooks/skill_enforce.py"
    local taxonomy_cmd="python3 $toolkit_path/hooks/taxonomy_enforce.py"
    local monitor_cmd="python3 $toolkit_path/hooks/session_monitor.py"
    local doc_guard_cmd="bash $toolkit_path/hooks/check_doc_write.sh"
    local deferral_cmd="python3 $toolkit_path/hooks/deferral_detect.py"
    local canary_cmd="python3 $toolkit_path/hooks/canary_check.py"

    if [ ! -f "$SETTINGS_FILE" ]; then
        cat > "$SETTINGS_FILE" << HOOKEOF
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Skill",
        "hooks": [
          {
            "type": "command",
            "command": "$update_command",
            "timeout": 10,
            "statusMessage": "Checking for toolkit updates..."
          }
        ]
      },
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "$gate_cmd",
            "timeout": 5,
            "statusMessage": "Checking quality gates..."
          }
        ]
      },
      {
        "matcher": "Edit|Write",
        "hooks": [
          {
            "type": "command",
            "command": "$tdd_cmd",
            "timeout": 5
          }
        ]
      },
      {
        "matcher": "Write|Edit|NotebookEdit",
        "hooks": [
          {
            "type": "command",
            "command": "$doc_guard_cmd",
            "timeout": 5,
            "statusMessage": "Checking write path..."
          }
        ]
      },
      {
        "matcher": "Bash|Write|Edit|Read|Skill|mcp__agent-toolkit__stamp_skill",
        "hooks": [
          {
            "type": "command",
            "command": "$monitor_cmd",
            "timeout": 5,
            "statusMessage": "Session monitor..."
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Skill",
        "hooks": [
          {
            "type": "command",
            "command": "$skill_passed_cmd",
            "timeout": 5
          }
        ]
      },
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "$gate_cleanup_cmd",
            "timeout": 5
          }
        ]
      },
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "$monitor_cmd",
            "timeout": 5,
            "statusMessage": "Session monitor (post-tool)..."
          }
        ]
      }
    ]
  }
}
HOOKEOF
        echo "  [installed] all hooks (created $SETTINGS_FILE)"

        # Add UserPromptSubmit and SessionStart hooks
        local tmp_file_fresh=$(mktemp)
        jq --arg route "$route_cmd" --arg init "$session_init_cmd" --arg monitor "$monitor_cmd" --arg deferral "$deferral_cmd" --arg canary "$canary_cmd" '
            .hooks.UserPromptSubmit = [{"matcher": "", "hooks": [{"type": "command", "command": $route, "timeout": 5}, {"type": "command", "command": $monitor, "timeout": 5}, {"type": "command", "command": $deferral, "timeout": 5}, {"type": "command", "command": $canary, "timeout": 5}]}] |
            .hooks.SessionStart = [{"matcher": "startup", "hooks": [{"type": "command", "command": $init, "timeout": 5}]}, {"matcher": "compact", "hooks": [{"type": "command", "command": $init, "timeout": 5}, {"type": "command", "command": $monitor, "timeout": 5, "statusMessage": "Session monitor (compact)..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file_fresh" && mv "$tmp_file_fresh" "$SETTINGS_FILE"
        echo "  [installed] skill routing + session init + session monitor hooks"
        return
    fi

    # Merge hooks into existing settings — remove old hooks, add new ones
    local tmp_file=$(mktemp)

    # Remove old single-skill hooks if present
    jq '
        .hooks.PreToolUse = [(.hooks.PreToolUse // [])[] | select(.hooks | all(.command | (contains("precommit-gate") | not)))] |
        .hooks.PostToolUse = [(.hooks.PostToolUse // [])[] | select(.hooks | all(.command | ((contains("precommit-passed") | not) and (contains("post-commit-cleanup") | not))))]
    ' "$SETTINGS_FILE" > "$tmp_file" 2>/dev/null && mv "$tmp_file" "$SETTINGS_FILE"

    # Add/update auto-update hook
    if jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | .command | contains("update.sh"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$update_command" '
            .hooks.PreToolUse = [.hooks.PreToolUse[]? | if (.hooks[]? | .command | contains("update.sh")) then .hooks = [.hooks[]? | if (.command | contains("update.sh")) then .command = $cmd else . end] else . end]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [updated] auto-update hook"
    else
        jq --arg cmd "$update_command" '
            .hooks //= {} | .hooks.PreToolUse //= [] |
            .hooks.PreToolUse += [{"matcher": "Skill", "hooks": [{"type": "command", "command": $cmd, "timeout": 10, "statusMessage": "Checking for toolkit updates..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] auto-update hook"
    fi

    # Migrate bash hooks → Python hooks
    local bash_py_migrations=(
        "gate.sh:gate_hook.py:PreToolUse"
        "gate.py:gate_hook.py:PreToolUse"
        "skill-passed.sh:skill_passed.py:PostToolUse"
        "gate-cleanup.sh:gate_cleanup.py:PostToolUse"
        "tdd-enforce.sh:tdd_enforce.py:PreToolUse"
        "route-to-skill.sh:route_to_skill.py:UserPromptSubmit"
    )
    for migration in "${bash_py_migrations[@]}"; do
        IFS=':' read -r old_name new_name event <<< "$migration"
        if jq -e ".hooks.${event}[]? | select(.hooks[]? | .command | contains(\"${old_name}\"))" "$SETTINGS_FILE" > /dev/null 2>&1; then
            local new_cmd="python3 $toolkit_path/hooks/$new_name"
            jq --arg old "$old_name" --arg new "$new_cmd" --arg evt "$event" '
                .hooks[($evt)] = [.hooks[($evt)][] | if (.hooks[]? | .command | contains($old)) then .hooks = [.hooks[] | if (.command | contains($old)) then .command = $new else . end] else . end]
            ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
            echo "  [migrated] $old_name → $new_name"
        fi
    done

    # Add gate hook
    if ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | .command | contains("gate_hook.py"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$gate_cmd" '
            .hooks.PreToolUse += [{"matcher": "Bash", "hooks": [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Checking quality gates..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] quality gate hook (blocks commit/push without required skills)"
    else
        echo "  [skip] quality gate hook (already installed)"
    fi

    # Add skill-passed hook (replaces old precommit-passed)
    if ! jq -e '.hooks.PostToolUse[]? | select(.hooks[]? | .command | contains("skill_passed"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$skill_passed_cmd" '
            .hooks //= {} | .hooks.PostToolUse //= [] |
            .hooks.PostToolUse += [{"matcher": "Skill", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] skill-passed hook (tracks which skills have run)"
    else
        echo "  [skip] skill-passed hook (already installed)"
    fi

    # Add gate-cleanup hook (replaces old post-commit-cleanup)
    if ! jq -e '.hooks.PostToolUse[]? | select(.hooks[]? | .command | contains("gate_cleanup"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$gate_cleanup_cmd" '
            .hooks.PostToolUse += [{"matcher": "Bash", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] gate-cleanup hook (resets gates after commit)"
    else
        echo "  [skip] gate-cleanup hook (already installed)"
    fi

    # Add tdd-enforce hook (PreToolUse on Edit/Write)
    if ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | .command | contains("tdd_enforce"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$tdd_cmd" '
            .hooks.PreToolUse += [{"matcher": "Edit|Write", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] TDD enforcement hook (reminds about test-first on source edits)"
    else
        echo "  [skip] TDD enforcement hook (already installed)"
    fi

    # Add skill-enforce hook (PreToolUse on Edit/Write — warns/blocks code edits without skill)
    if ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | .command | contains("skill_enforce"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$skill_enforce_cmd" '
            .hooks.PreToolUse += [{"matcher": "Edit|Write", "hooks": [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Checking skill workflow..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] skill enforcement hook (warns if no skill workflow active)"
    else
        echo "  [skip] skill enforcement hook (already installed)"
    fi

    # Add taxonomy-enforce hook (PreToolUse on Agent — checks model parameter)
    if ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | .command | contains("taxonomy_enforce"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$taxonomy_cmd" '
            .hooks.PreToolUse += [{"matcher": "Agent", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] taxonomy enforcement hook (checks model parameter on Agent calls)"
    else
        echo "  [skip] taxonomy enforcement hook (already installed)"
    fi

    # Add doc-guard hook (PreToolUse on Write, Edit and NotebookEdit — blocks writes outside project dir)
    if ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | (.command // "") | tostring | contains("check_doc_write"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$doc_guard_cmd" '
            .hooks.PreToolUse += [{"matcher": "Write|Edit|NotebookEdit", "hooks": [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Checking write path..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] doc-guard hook (blocks writes outside project directory)"
    else
        # An earlier install registered it for Write only. Only such an entry is touched:
        # the guard moves to an entry that covers all three tools, and any other hook
        # that shared the entry keeps its Write matcher. Entries with a wider matcher,
        # no matcher, or no guard are left exactly as they are.
        if jq -e '.hooks.PreToolUse[]? | objects | select(.matcher == "Write") | select(any(.hooks[]?; (.command // "") | tostring | contains("check_doc_write")))' "$SETTINGS_FILE" > /dev/null 2>&1 \
            && jq '
                def is_guard: (.command // "") | tostring | contains("check_doc_write");
                .hooks.PreToolUse |= [ .[] |
                    if (type == "object" and .matcher == "Write" and any(.hooks[]?; is_guard)) then
                        (if all(.hooks[]; is_guard) then .matcher = "Write|Edit|NotebookEdit"
                         else (.hooks |= map(select(is_guard | not))),
                              {"matcher": "Write|Edit|NotebookEdit", "hooks": [.hooks[] | select(is_guard)]}
                         end)
                    else . end ]
            ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"; then
            echo "  [updated] doc-guard hook (covers Write, Edit and NotebookEdit)"
        else
            echo "  [skip] doc-guard hook (already installed)"
        fi
    fi

    # Add route-to-skill hook (UserPromptSubmit)
    if ! jq -e '.hooks.UserPromptSubmit[]? | select(.hooks[]? | .command | contains("route_to_skill"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$route_cmd" '
            .hooks //= {} | .hooks.UserPromptSubmit //= [] |
            .hooks.UserPromptSubmit += [{"matcher": "", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] skill routing hook (detects intent, routes to correct skill)"
    else
        echo "  [skip] skill routing hook (already installed)"
    fi

    # Add canary hook (UserPromptSubmit — context-loss detection via canary word)
    if ! jq -e '.hooks.UserPromptSubmit[]? | select(.hooks[]? | .command | contains("canary_check"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$canary_cmd" '
            .hooks //= {} | .hooks.UserPromptSubmit //= [] |
            .hooks.UserPromptSubmit = [.hooks.UserPromptSubmit[]? | .hooks += [{"type": "command", "command": $cmd, "timeout": 5}]]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] canary hook (context-loss detection via greeting word)"
    else
        echo "  [skip] canary hook (already installed)"
    fi

    # Add anti-deferral hook (UserPromptSubmit — detects lazy deferral patterns)
    if ! jq -e '.hooks.UserPromptSubmit[]? | select(.hooks[]? | .command | contains("deferral_detect"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$deferral_cmd" '
            .hooks //= {} | .hooks.UserPromptSubmit //= [] |
            .hooks.UserPromptSubmit = [.hooks.UserPromptSubmit[]? | .hooks += [{"type": "command", "command": $cmd, "timeout": 5}]]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] anti-deferral hook (detects lazy deferral patterns)"
    else
        echo "  [skip] anti-deferral hook (already installed)"
    fi

    # Add session-monitor hook (PreToolUse + UserPromptSubmit)
    if ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]? | .command | contains("session_monitor"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$monitor_cmd" '
            .hooks.PreToolUse += [{"matcher": "Bash|Write|Edit|Read|Skill|mcp__agent-toolkit__stamp_skill", "hooks": [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Session monitor..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        # Also add to UserPromptSubmit for exchange counting
        jq --arg cmd "$monitor_cmd" '
            .hooks //= {} | .hooks.UserPromptSubmit //= [] |
            .hooks.UserPromptSubmit = [.hooks.UserPromptSubmit[]? | .hooks += [{"type": "command", "command": $cmd, "timeout": 5}]]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] session monitor hook (tracks exchanges, enforces time/context limits)"
    else
        echo "  [skip] session monitor hook (already installed)"
        # An earlier version registered it for fewer tools: reads never reached it.
        python3 "$SCRIPT_DIR/scripts/install_check.py" matcher --settings "$SETTINGS_FILE"
    fi

    # Add session-monitor PostToolUse hook (byte tracking)
    if ! jq -e '.hooks.PostToolUse[]? | select(.hooks[]? | .command | contains("session_monitor"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$monitor_cmd" '
            .hooks //= {} | .hooks.PostToolUse //= [] |
            .hooks.PostToolUse += [{"matcher": "", "hooks": [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Session monitor (post-tool)..."}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] session monitor PostToolUse hook (byte tracking)"
    else
        echo "  [skip] session monitor PostToolUse hook (already installed)"
    fi

    # Migrate: "PostCompact" is not a Claude Code hook event (settings.json rejects it).
    # Compaction is delivered as SessionStart with matcher "compact".
    if jq -e '.hooks.PostCompact' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq 'del(.hooks.PostCompact)' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [migrated] removed invalid PostCompact hook key"
    fi

    # Add session-monitor compaction hook (SessionStart, matcher "compact")
    if ! jq -e '.hooks.SessionStart[]? | select(.matcher == "compact") | .hooks[]? | select(.command | contains("session_monitor"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$monitor_cmd" '
            .hooks //= {} | .hooks.SessionStart //= [] |
            if any(.hooks.SessionStart[]; .matcher == "compact") then
                .hooks.SessionStart |= map(if .matcher == "compact" then .hooks += [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Session monitor (compact)..."}] else . end)
            else
                .hooks.SessionStart += [{"matcher": "compact", "hooks": [{"type": "command", "command": $cmd, "timeout": 5, "statusMessage": "Session monitor (compact)..."}]}]
            end
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] session monitor compaction hook (SessionStart/compact)"
    else
        echo "  [skip] session monitor compaction hook (already installed)"
    fi

    # Add session-init hook (SessionStart — startup + compact)
    if ! jq -e '.hooks.SessionStart[]? | select(.hooks[]? | .command | contains("session_init"))' "$SETTINGS_FILE" > /dev/null 2>&1; then
        jq --arg cmd "$session_init_cmd" '
            .hooks //= {} | .hooks.SessionStart //= [] |
            .hooks.SessionStart += [{"matcher": "startup", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}, {"matcher": "compact", "hooks": [{"type": "command", "command": $cmd, "timeout": 5}]}]
        ' "$SETTINGS_FILE" > "$tmp_file" && mv "$tmp_file" "$SETTINGS_FILE"
        echo "  [installed] session init hook (loads toolkit rules at session start)"
    else
        echo "  [skip] session init hook (already installed)"
    fi

    # Refresh all hook command paths to current toolkit (handles moved clone directory)
    if jq --arg tp "$toolkit_path" '
      def refresh(cmd):
        if (cmd | type) != "string" then cmd
        elif cmd | contains("update.sh") then ($tp + "/update.sh || true")
        elif cmd | contains("gate_hook.py") or cmd | contains("/hooks/gate.py") then "python3 " + $tp + "/hooks/gate_hook.py"
        elif cmd | contains("skill_passed.py") then "python3 " + $tp + "/hooks/skill_passed.py"
        elif cmd | contains("gate_cleanup.py") then "python3 " + $tp + "/hooks/gate_cleanup.py"
        elif cmd | contains("route_to_skill.py") then "python3 " + $tp + "/hooks/route_to_skill.py"
        elif cmd | contains("session_init.py") then "python3 " + $tp + "/hooks/session_init.py"
        elif cmd | contains("tdd_enforce.py") then "python3 " + $tp + "/hooks/tdd_enforce.py"
        elif cmd | contains("session_monitor.py") then "python3 " + $tp + "/hooks/session_monitor.py"
        elif cmd | contains("check_doc_write") then "bash " + $tp + "/hooks/check_doc_write.sh"
        elif cmd | contains("skill_enforce.py") then "python3 " + $tp + "/hooks/skill_enforce.py"
        elif cmd | contains("taxonomy_enforce.py") then "python3 " + $tp + "/hooks/taxonomy_enforce.py"
        elif cmd | contains("deferral_detect.py") then "python3 " + $tp + "/hooks/deferral_detect.py"
        elif cmd | contains("canary_check.py") then "python3 " + $tp + "/hooks/canary_check.py"
        else cmd end;
      walk(
        if type == "object" and has("command") and (.command | type == "string") then
          .command = refresh(.command)
        else .
        end
      )
    ' "$SETTINGS_FILE" > "$tmp_file" 2>/dev/null; then
        mv "$tmp_file" "$SETTINGS_FILE"
        if [ "$SYNC_ONLY" != "1" ]; then
            echo "  [updated] hook paths → $toolkit_path"
        fi
    else
        rm -f "$tmp_file"
    fi

    # Deduplicate hook entries (repeated install.sh runs can accumulate copies)
    if jq '
      def dedupe_event(entries):
        entries
        | group_by(.matcher // "")
        | map({
            matcher: (.[0].matcher // ""),
            hooks: (
              [.[].hooks[]?]
              | unique_by(.command)
            )
          });
      if .hooks then
        .hooks |= with_entries(.value |= dedupe_event(.))
      else .
      end
    ' "$SETTINGS_FILE" > "$tmp_file" 2>/dev/null; then
        mv "$tmp_file" "$SETTINGS_FILE"
        if [ "$SYNC_ONLY" != "1" ]; then
            echo "  [updated] deduplicated hook entries in settings.json"
        fi
    else
        rm -f "$tmp_file"
    fi
}

# Install hooks based on detected tool
if [ "$DETECTED_AGENT" != "claude-code" ]; then
    # Every other tool: scripts/install_host_hooks.py
    if command -v python3 &> /dev/null; then
        install_non_claude_hooks "$DETECTED_AGENT" "$SETTINGS_FILE"
    else
        echo "  [skip] hooks (python3 required for non-Claude tool config generation)"
    fi
elif command -v jq &> /dev/null; then
    # Claude Code: use the existing incremental jq-based installer
    install_hooks
else
    echo "  [skip] hooks (jq not installed — install jq for hook enforcement)"
fi

# --- Project gates bootstrap (auto — same install, no extra step) ---
if command -v python3 &> /dev/null; then
    if [ "$SYNC_ONLY" = "1" ]; then
        # An automatic sync asks nobody, so it only refreshes projects that were set up.
        "$SCRIPT_DIR/scripts/bootstrap-project-gates.sh" "$SCRIPT_DIR" "" --only-if-set-up
    else
        "$SCRIPT_DIR/scripts/bootstrap-project-gates.sh" "$SCRIPT_DIR"
    fi
else
    echo ""
    echo "  [skip] project gates bootstrap (python3 required)"
fi

# --- agent-toolkit-continue entry point ---
echo ""
echo "Setting up agent-toolkit-continue..."
CONTINUE_SRC="$SCRIPT_DIR/scripts/agent-toolkit-continue"
LOCAL_BIN="$HOME/.local/bin"

if [ -x "$CONTINUE_SRC" ]; then
    if [ -d "$LOCAL_BIN" ] || mkdir -p "$LOCAL_BIN" 2>/dev/null; then
        # Clean up old claude-auto symlink if present
        if [ -L "$LOCAL_BIN/claude-auto" ]; then
            rm "$LOCAL_BIN/claude-auto"
            echo "  [removed] old claude-auto symlink"
        fi
        if [ -L "$LOCAL_BIN/agent-toolkit-continue" ]; then
            current="$(readlink "$LOCAL_BIN/agent-toolkit-continue")"
            if [ "$current" = "$CONTINUE_SRC" ]; then
                echo "  [skip] agent-toolkit-continue (already linked in $LOCAL_BIN)"
            else
                ln -sf "$CONTINUE_SRC" "$LOCAL_BIN/agent-toolkit-continue"
                echo "  [updated] agent-toolkit-continue → $LOCAL_BIN/agent-toolkit-continue"
            fi
        else
            ln -s "$CONTINUE_SRC" "$LOCAL_BIN/agent-toolkit-continue"
            echo "  [installed] agent-toolkit-continue → $LOCAL_BIN/agent-toolkit-continue"
        fi
        if ! echo "$PATH" | grep -q "$LOCAL_BIN"; then
            echo "  [note] Add $LOCAL_BIN to your PATH to use 'agent-toolkit-continue' directly"
        fi
    else
        echo "  [skip] agent-toolkit-continue symlink (could not create $LOCAL_BIN)"
        echo "  Run directly: python3 scripts/auto_continue.py"
    fi
else
    echo "  [skip] agent-toolkit-continue (script not found)"
fi

# --- agent-toolkit-setup entry point ---
echo ""
echo "Setting up agent-toolkit-setup..."
SETUP_SRC="$SCRIPT_DIR/scripts/agent-toolkit-setup"

if [ -x "$SETUP_SRC" ]; then
    if [ -d "$LOCAL_BIN" ] || mkdir -p "$LOCAL_BIN" 2>/dev/null; then
        if [ -L "$LOCAL_BIN/agent-toolkit-setup" ]; then
            current="$(readlink "$LOCAL_BIN/agent-toolkit-setup")"
            if [ "$current" = "$SETUP_SRC" ]; then
                echo "  [skip] agent-toolkit-setup (already linked in $LOCAL_BIN)"
            else
                ln -sf "$SETUP_SRC" "$LOCAL_BIN/agent-toolkit-setup"
                echo "  [updated] agent-toolkit-setup → $LOCAL_BIN/agent-toolkit-setup"
            fi
        else
            ln -s "$SETUP_SRC" "$LOCAL_BIN/agent-toolkit-setup"
            echo "  [installed] agent-toolkit-setup → $LOCAL_BIN/agent-toolkit-setup"
        fi
    else
        echo "  [skip] agent-toolkit-setup symlink (could not create $LOCAL_BIN)"
        echo "  Run directly: python3 scripts/setup_modes.py"
    fi
else
    echo "  [skip] agent-toolkit-setup (script not found)"
fi

# --- Summary ---
if [ "$SYNC_ONLY" = "1" ]; then
    exit 0
fi

echo ""
echo "Done. Installed: $installed, Skipped: $skipped, Cleaned: $cleaned"
echo ""
echo "Next: in your project, run agent-toolkit-setup. It asks a few questions and says what to expect."
echo ""
echo "Skills available as slash commands:"
for skill_dir in "$SKILLS_SRC"/*/; do
    [ -d "$skill_dir" ] || continue
    echo "  /$(basename "$skill_dir")"
done
echo ""
echo "Sub-agents available for skills to spawn:"
for agent_file in "$AGENTS_SRC"/*.md; do
    [ -f "$agent_file" ] || continue
    echo "  $(basename "$agent_file" .md)"
done
