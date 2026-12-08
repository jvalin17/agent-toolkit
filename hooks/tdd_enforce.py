#!/usr/bin/env python3
"""tdd_enforce.py — TDD reminder or strict block before file edits.

Runs as PreToolUse hook on Edit and Write tools.
Default (`tdd_mode: remind`): injects TDD reminder context.
Strict (`tdd_mode: strict`): blocks source edits until a test exists or
a test file was edited in the last 5 tool calls (F2.5).
"""

if __name__ == "__main__":  # developer mode: first, before any other import (dev_mode.py)
    import os

    if os.environ.get("AGENT_TOOLKIT_DEV") == "1":
        try:
            from dev_mode import exit_if_on

            exit_if_on(__file__)
        except Exception as exc:  # noqa: BLE001 — a fault in the check means "not on": enforce as normal
            import sys

            sys.stderr.write(f"developer mode check failed, so hooks stay on: {exc!r}\n")

import json
import os
import re
import sys
from pathlib import Path
from typing import Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_hook import load_gate_config
from mode_resolver import resolve_mode_from_config
from session_state import load_state, STATE_FILENAME, SESSION_DIR

NON_CODE_EXTENSIONS = {
    ".md", ".json", ".yml", ".yaml", ".toml", ".cfg", ".ini",
    ".env", ".txt", ".csv", ".lock", ".svg", ".png", ".jpg",
}

TEST_NAME_PATTERNS = re.compile(
    r"^test_|_test\.|\.test\.|\.spec\.|Test\.|Spec\."
)

TEST_DIR_PATTERNS = re.compile(r"(^|/)(__tests__|tests?|spec)(/|$)")

CONFIG_PATTERNS = re.compile(
    r"\.config\.|^Makefile$|^Dockerfile$|^docker-compose|^setup\.|\.sh$"
)

# Folders whose files need no test of their own.
# Tooling folders count only as the project's own top-level folders: a folder
# that merely has one of these names somewhere else (nested deeper, or outside
# the project) is not exempt, so a file cannot be moved under such a name to
# skip the rule.
TDD_EXEMPT_ROOT_DIRS = frozenset({"hooks", "scripts", ".github"})
# Frameworks keep these inside each app (blog/migrations, src/templates), so
# they are exempt at any depth, but still only inside the project.
TDD_EXEMPT_ANYWHERE_DIRS = frozenset({"migrations", "templates"})
# Scratch space is not an app: a file parked under .scratch/templates is not a template.
NOT_APP_DIRS = frozenset({".scratch"})


def in_exempt_root_dir(file_path: Path, project_dir: Path) -> bool:
    """True when the file really sits in an exempt folder of this project."""
    root = os.path.realpath(str(project_dir))
    real = os.path.realpath(os.path.join(root, str(file_path)))
    try:
        relative = Path(real).relative_to(root)
    except ValueError:
        return False
    folders = relative.parts[:-1]
    if not folders:
        return False
    if folders[0] in TDD_EXEMPT_ROOT_DIRS:
        return True
    return not NOT_APP_DIRS.intersection(folders) and bool(TDD_EXEMPT_ANYWHERE_DIRS.intersection(folders))

LAST_TEST_EDITS_WINDOW = 5


def make_hook_response(message: str) -> str:
    from hook_io import context_json

    return context_json(message)


def make_block_response(reason: str, agent: str = "claude-code") -> str:
    from hook_io import make_block_json

    return make_block_json(reason, agent=agent)


def find_test_file(file_path: Path, project_dir: Path) -> bool:
    basename = file_path.stem
    extension = file_path.suffix
    source_dir = file_path.parent

    test_patterns = [
        f"test_{basename}{extension}",
        f"{basename}_test{extension}",
        f"{basename}.test{extension}",
        f"{basename}.spec{extension}",
        f"{basename}Test{extension}",
        f"{basename}Spec{extension}",
    ]

    search_dirs = [
        source_dir,
        source_dir.parent / "tests",
        source_dir.parent / "test",
        source_dir.parent / "__tests__",
        project_dir / "tests",
        project_dir / "test",
        project_dir / "__tests__",
    ]

    for test_name in test_patterns:
        for search_dir in search_dirs:
            if (search_dir / test_name).is_file():
                return True
    return False


def is_skipped_file(file_path: Path, filename: str, project_dir: Optional[Path] = None) -> bool:
    if file_path.suffix in NON_CODE_EXTENSIONS or filename.startswith(".env"):
        return True
    if TEST_NAME_PATTERNS.search(filename):
        return True
    if TEST_DIR_PATTERNS.search(str(file_path)):
        return True
    if CONFIG_PATTERNS.search(filename):
        return True
    if in_exempt_root_dir(file_path, project_dir or Path.cwd()):
        return True
    return False


def recent_test_edit(project_dir: Path) -> bool:
    state_file = project_dir / SESSION_DIR / STATE_FILENAME
    state = load_state(state_file)
    return bool(state.last_test_edits)


def run_tdd_enforce(
    stdin_input: str,
    project_dir: Path,
) -> Tuple[int, str]:
    config = load_gate_config(project_dir)
    mode = resolve_mode_from_config(config)
    if not mode.tdd:
        return 0, ""

    from hook_io import parse_hook_stdin

    agent, canonical = parse_hook_stdin(stdin_input)
    file_path_str = canonical.get("file_path") or ""

    if not file_path_str:
        return 0, ""

    file_path = Path(file_path_str)
    filename = file_path.name

    if is_skipped_file(file_path, filename, project_dir):
        return 0, ""

    if find_test_file(file_path, project_dir):
        return 0, ""

    if recent_test_edit(project_dir):
        return 0, ""

    message = (
        (
            f"Write the test for {filename} first — source edits need a test file. What to do: create "
            f"the test file (for example tests/test_{file_path.stem}{file_path.suffix}) with a failing "
            "test for this change, then make this edit again."
        )
    )
    return 0, make_block_response(message, agent=agent)


def main() -> int:
    stdin_input = sys.stdin.read()
    project_dir = Path.cwd()
    exit_code, output = run_tdd_enforce(stdin_input, project_dir)
    if output:
        print(output)
    return exit_code


if __name__ == "__main__":
    from hook_io import run_guarded

    sys.exit(run_guarded(main, "tdd_enforce"))
