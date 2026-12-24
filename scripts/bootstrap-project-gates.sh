#!/bin/bash
# bootstrap-project-gates.sh — Gate layout for the current git project (legacy default).
# Called automatically from install.sh. Idempotent. No GitHub secret required.
#
#   bootstrap-project-gates.sh [toolkit] [project] [--only-if-set-up]
#
# --only-if-set-up: a project that does not use the toolkit yet is left as it is, and one that does keeps its
# gates.json as it is (this runs by itself; a setting that is not in the file has its default anyway).

set -e

TOOLKIT_DIR="${1:-}"
PROJECT_ROOT="${2:-}"
ONLY_IF_SET_UP="${3:-}"

if [ -z "$TOOLKIT_DIR" ]; then
  TOOLKIT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
fi

if [ -z "$PROJECT_ROOT" ]; then
  if git rev-parse --show-toplevel >/dev/null 2>&1; then
    PROJECT_ROOT="$(git rev-parse --show-toplevel)"
  else
    echo "  [skip] project gates — not inside a git repository"
    exit 0
  fi
fi

PROJECT_ROOT="$(cd "$PROJECT_ROOT" && pwd)"

# The same signs as gate_hook._toolkit_project_marker, plus gates.json itself.
if [ "$ONLY_IF_SET_UP" = "--only-if-set-up" ] && [ ! -f "$PROJECT_ROOT/gates.json" ] && [ ! -d "$PROJECT_ROOT/.agent-toolkit" ] \
    && ! git -C "$PROJECT_ROOT" cat-file -e HEAD:gates.json 2>/dev/null; then
  echo "  [skip] project gates — this project is not set up; type \`toolkit setup\` in the chat, or run agent-toolkit-setup"
  exit 0
fi

TOOLKIT_VERSION="$(git -C "$TOOLKIT_DIR" rev-parse --short HEAD 2>/dev/null || echo "unknown")"

echo ""
echo "Configuring project gates in: $PROJECT_ROOT"

AGENT_DIR="$PROJECT_ROOT/.agent-toolkit"
GATE_DIR="$AGENT_DIR/gate"
mkdir -p "$AGENT_DIR"

# Sync gate module into project (self-contained for CI)
rm -rf "$GATE_DIR"
mkdir -p "$GATE_DIR"
cp -R "$TOOLKIT_DIR/gate/." "$GATE_DIR/"
# Remove __pycache__ if any
find "$GATE_DIR" -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

# Copy CI report generator (self-contained, no finalize_report.py needed)
mkdir -p "$AGENT_DIR/scripts"
cp "$TOOLKIT_DIR/scripts/ci-generate-reports.py" "$AGENT_DIR/scripts/"
echo "  [installed] .agent-toolkit/scripts/ci-generate-reports.py"

cat > "$AGENT_DIR/config.json" << EOF
{
  "toolkit_path": "$TOOLKIT_DIR",
  "toolkit_version": "$TOOLKIT_VERSION",
  "gate_mode": "legacy",
  "installed_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF
echo "  [installed] .agent-toolkit/config.json"

# gates.json
if [ ! -f "$PROJECT_ROOT/gates.json" ]; then
  cp "$TOOLKIT_DIR/templates/gates.json" "$PROJECT_ROOT/gates.json"
  echo "  [installed] gates.json (from template: legacy, block, minimal — set gate_mode signed if needed)"
elif [ "$ONLY_IF_SET_UP" = "--only-if-set-up" ]; then
  echo "  [skip] gates.json (yours, left as it is)"
else
  # Add new top-level keys from template without overwriting user values
  if command -v jq >/dev/null 2>&1; then
    tmp_gates="$(mktemp)"
    if jq -s '
      .[0] as $cur | .[1] as $tpl |
      $cur + ($tpl | del(.profiles) | with_entries(select(.key as $k | ($cur | has($k) | not))))
    ' "$PROJECT_ROOT/gates.json" "$TOOLKIT_DIR/templates/gates.json" > "$tmp_gates" 2>/dev/null; then
      mv "$tmp_gates" "$PROJECT_ROOT/gates.json"
      echo "  [merged] gates.json (added missing keys from template)"
    else
      rm -f "$tmp_gates"
      echo "  [skip] gates.json (already exists)"
    fi
  else
    echo "  [skip] gates.json (already exists)"
  fi
fi

# Signing key — kept OUTSIDE the worktree (~/.agent-toolkit/keys/<project-id>/),
# so an agent working in the repo cannot read it and mint its own tokens.
# A legacy in-repo .gate/signing.key is still honoured if present.
GATE_LOCAL="$PROJECT_ROOT/.gate"
mkdir -p "$GATE_LOCAL"
(cd "$PROJECT_ROOT" && python3 -c "
import sys
from pathlib import Path
sys.path.insert(0, '$AGENT_DIR')
from gate.keys import default_key_path, generate_signing_secret, load_signing_secret
root = Path('.').resolve()
try:
    load_signing_secret(root)
    print(f'  [skip] signing key (already exists: {default_key_path(root)} or legacy .gate/)')
except (FileNotFoundError, ValueError):
    path = generate_signing_secret(project_root=root)
    print(f'  [installed] signing key at {path} (HS256, 0600, outside the repo)')
")

# GitHub Actions workflow
WF_DIR="$PROJECT_ROOT/.github/workflows"
mkdir -p "$WF_DIR"
WF_FILE="$WF_DIR/agent-toolkit-gate.yml"
if [ ! -f "$WF_FILE" ]; then
  cp "$TOOLKIT_DIR/templates/github/workflows/agent-toolkit-gate.yml" "$WF_FILE"
  echo "  [installed] .github/workflows/agent-toolkit-gate.yml"
else
  echo "  [skip] .github/workflows/agent-toolkit-gate.yml (already exists)"
fi

# .gitignore entries
GITIGNORE="$PROJECT_ROOT/.gitignore"
append_ignore() {
  local line="$1"
  if [ -f "$GITIGNORE" ] && grep -qxF "$line" "$GITIGNORE" 2>/dev/null; then
    return
  fi
  echo "$line" >> "$GITIGNORE"
  echo "  [installed] .gitignore + $line"
}

if [ ! -f "$GITIGNORE" ]; then
  touch "$GITIGNORE"
fi
append_ignore ".gate/signing.key"
append_ignore ".gate/private.pem"
append_ignore ".gate/gate-token.jwt"
append_ignore ".gate/attestation.json"
append_ignore ".gates/"
append_ignore ".scratch/"

# Optional: upload signing key to GitHub (only when explicitly requested).
# The key lives under HOME (see above); fall back to a legacy in-repo key.
if [ "${AGENT_TOOLKIT_UPLOAD_GATE_SECRET:-}" = "1" ]; then
  KEY_FILE="$(cd "$PROJECT_ROOT" && python3 -c "
import sys
from pathlib import Path
sys.path.insert(0, '$AGENT_DIR')
from gate.keys import default_key_path
print(default_key_path(Path('.').resolve()))
")"
  if [ ! -f "$KEY_FILE" ] && [ -f "$GATE_LOCAL/signing.key" ]; then
    KEY_FILE="$GATE_LOCAL/signing.key"
  fi
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    if gh secret set AGENT_TOOLKIT_GATE_SECRET < "$KEY_FILE" 2>/dev/null; then
      echo "  [optional] GitHub secret AGENT_TOOLKIT_GATE_SECRET set"
    else
      echo "  [optional] could not set GitHub secret — paste the contents of $KEY_FILE manually if needed"
    fi
  else
    echo "  [optional] gh not available — skip AGENT_TOOLKIT_GATE_SECRET upload"
  fi
fi

echo "  Gate layout ready (default: legacy + block). Signed mode and GitHub secret are optional."
