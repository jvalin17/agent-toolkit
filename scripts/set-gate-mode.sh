#!/bin/bash
# set-gate-mode.sh — kept for older instructions. It forwards to agent-toolkit-setup,
# which is the one command that changes gate settings.
#
#   set-gate-mode.sh status [project-root]   ->  agent-toolkit-setup --status
#   set-gate-mode.sh legacy [project-root]   ->  agent-toolkit-setup --gate-mode legacy
#   set-gate-mode.sh signed [--upload-github-secret] [--profile NAME] [project-root]
#                                            ->  agent-toolkit-setup --gate-mode signed ...

set -e

SETUP="$(cd "$(dirname "$0")" && pwd)/agent-toolkit-setup"
WORD="${1:-}"
shift || true
case "$WORD" in -h|--help) WORD="help" ;; esac

FLAGS=()
PROJECT_ROOT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --upload-github-secret) FLAGS+=("$1"); shift ;;
    --profile) FLAGS+=("$1" "${2:?profile name required}"); shift 2 ;;
    -h|--help) WORD="help"; shift ;;
    -*) echo "Unknown option: $1" >&2; exit 2 ;;
    *) PROJECT_ROOT="$1"; shift ;;
  esac
done
if [ -z "$PROJECT_ROOT" ] && [ "$WORD" != "help" ]; then
  if ! PROJECT_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)"; then
    echo "Error: pass the project path or run inside a git repository." >&2
    exit 1
  fi
fi

case "$WORD" in
  status) exec bash "$SETUP" --status --project-dir "$PROJECT_ROOT" ;;
  legacy) exec bash "$SETUP" --gate-mode legacy --project-dir "$PROJECT_ROOT" ;;
  signed) exec bash "$SETUP" --gate-mode signed "${FLAGS[@]}" --project-dir "$PROJECT_ROOT" ;;
  help)
    echo "Usage: $0 status|legacy|signed [--upload-github-secret] [--profile NAME] [project-root]"
    echo "It forwards to agent-toolkit-setup: agent-toolkit-setup --help"
    ;;
  *)
    echo "Usage: $0 status|legacy|signed [--upload-github-secret] [--profile NAME] [project-root]" >&2
    echo "Or use agent-toolkit-setup directly: agent-toolkit-setup --help" >&2
    exit 2
    ;;
esac
