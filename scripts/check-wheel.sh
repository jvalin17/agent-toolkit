#!/usr/bin/env bash
# Build the wheel, install it into a clean environment, and run every installed
# command from an empty folder, so nothing can be read from the checkout.
#
#   bash scripts/check-wheel.sh          needs the "build" package: pip install build
#   PYTHON=python3.12 bash scripts/check-wheel.sh
#
# Exit 0: the wheel builds, carries no local files, and its commands run.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
WORK="$(cd "$(mktemp -d)" && pwd -P)"   # the real path: macOS temp folders sit behind a link
trap 'rm -rf "$WORK"' EXIT

echo "check-wheel: building"
"$PYTHON" -m build --wheel --outdir "$WORK/dist" "$ROOT" > "$WORK/build.log" 2>&1 || {
    cat "$WORK/build.log"
    echo "check-wheel: the wheel did not build" >&2
    exit 1
}
WHEEL="$(ls "$WORK"/dist/*.whl)"

echo "check-wheel: looking for local files in $(basename "$WHEEL")"
"$PYTHON" - "$WHEEL" <<'PY'
import re
import sys
import zipfile

names = zipfile.ZipFile(sys.argv[1]).namelist()
local = re.compile(r"(^|/)(__pycache__|\.gates?|\.scratch|\.session|\.env|\.DS_Store)(/|$)|\.(pyc|key|pem)$")
found = [name for name in names if local.search(name)]
if found:
    sys.exit("check-wheel: the wheel carries local files:\n  " + "\n  ".join(found[:20]))
for needed in ("agent_toolkit/__init__.py", "agent_toolkit/_bundle/hooks/languages.py",
               "agent_toolkit/_bundle/skills/precommit/SKILL.md", "agent_toolkit/_bundle/install.sh"):
    if needed not in names:
        sys.exit(f"check-wheel: the wheel is missing {needed}")
PY

echo "check-wheel: installing into a clean environment"
"$PYTHON" -m venv "$WORK/venv"
BIN="$WORK/venv/bin"
"$BIN/python" -m pip install --quiet --disable-pip-version-check "$WHEEL"

mkdir "$WORK/empty"
cd "$WORK/empty"

expected="agent-toolkit $(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/agent_toolkit/_version.py")"
actual="$("$BIN/atk" --version)"
if [ "$actual" != "$expected" ]; then
    echo "check-wheel: atk --version says '$actual', the source says '$expected'" >&2
    exit 1
fi

location="$("$BIN/python" -c 'import agent_toolkit; print(agent_toolkit.__file__)')"
case "$location" in
    "$WORK"/venv/*) ;;
    *) echo "check-wheel: agent_toolkit was imported from $location, not from the installed wheel" >&2; exit 1 ;;
esac

"$BIN/atk" doctor > "$WORK/doctor.log" 2>&1 || {
    cat "$WORK/doctor.log"
    echo "check-wheel: atk doctor failed in an empty folder" >&2
    exit 1
}
"$BIN/agent-toolkit-setup" --help > /dev/null

printf '%s\n' \
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
    '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
    | "$BIN/agent-toolkit-mcp" \
    | "$BIN/python" -c '
import json, sys
tools = []
for line in sys.stdin:
    tools += [tool["name"] for tool in json.loads(line).get("result", {}).get("tools", [])]
if len(tools) < 15 or "get_skill" not in tools:
    sys.exit(f"check-wheel: the installed MCP server lists {len(tools)} tools")
'

echo "check-wheel: ok ($actual)"
