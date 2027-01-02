#!/usr/bin/env python3
"""tdd_enforce.py — no source edit before its test.

Runs as PreToolUse hook on Edit and Write tools. In a mode with TDD it
blocks a source edit until a test for the file exists or a test file was
edited in this session (F2.5). An edit that adds a function is blocked until a
test names that function, each one, whatever was tested before.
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

from gate_hook import is_set_up, load_gate_config
from hook_io import context_json as make_hook_response  # noqa: F401
from languages import has_inline_tests, has_test_file, is_test_path, read_code, suggested_test_file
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




def make_block_response(reason: str, agent: str = "claude-code") -> str:
    from hook_io import make_block_json

    return make_block_json(reason, agent=agent)


def find_test_file(file_path: Path, project_dir: Path) -> bool:
    """A test file named after this source file, in the old places or where its language keeps tests."""
    return _find_named_test_file(file_path, project_dir) or has_test_file(file_path, project_dir)


def _find_named_test_file(file_path: Path, project_dir: Path) -> bool:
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
    if is_test_path(_inside_project(file_path, project_dir or Path.cwd())):
        return True
    if CONFIG_PATTERNS.search(filename):
        return True
    if in_exempt_root_dir(file_path, project_dir or Path.cwd()):
        return True
    return False


def _inside_project(file_path: Path, project_dir: Path) -> str:
    """The path from the project folder, with forward slashes; the bare name for a file outside it."""
    root = os.path.realpath(str(project_dir))
    real = os.path.realpath(os.path.join(root, str(file_path)))
    try:
        return Path(real).relative_to(root).as_posix()
    except ValueError:
        return file_path.name


def _edit_text(canonical: dict) -> str:
    """The text an Edit or Write is about to put in the file, whatever the host calls it."""
    raw = canonical.get("raw") or {}
    tool_input = raw.get("tool_input") or raw.get("toolInput") or {}
    if not isinstance(tool_input, dict):
        return ""
    parts = [tool_input.get(key) for key in ("content", "new_string", "new_str", "newString")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        parts += [item.get("new_string") or item.get("newString") for item in edits if isinstance(item, dict)]
    return "\n".join(part for part in parts if isinstance(part, str))


def carries_its_own_tests(file_path: Path, canonical: dict) -> bool:
    """Rust keeps unit tests in the file they test: the file as it is, or the edit, holds a test module."""
    on_disk = read_code(file_path) if file_path.is_file() else None
    return has_inline_tests(file_path, on_disk or "") or has_inline_tests(file_path, _edit_text(canonical))


def _new_functions(file_path: Path, canonical: dict, project_dir: Path) -> Tuple[bool, list]:
    """(does this edit add functions, those of them that no test names). Nothing when the host does not give the text."""
    from new_functions import adds_functions, in_an_edit, text_after

    raw = canonical.get("raw") or {}
    given = raw.get("tool_input") or raw.get("toolInput") or {}
    if not isinstance(given, dict):
        return False, []
    before = (read_code(project_dir / file_path) or "") if (project_dir / file_path).is_file() else ""
    whole = given.get("content")
    edits = given.get("edits") if isinstance(given.get("edits"), list) else [given]
    after = whole if isinstance(whole, str) else text_after(before, [edit for edit in edits if isinstance(edit, dict)])
    relative = _inside_project(file_path, project_dir)
    if not adds_functions(relative, before, after):
        return False, []
    return True, in_an_edit(relative, before, after, project_dir)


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
    if not mode.tdd or not is_set_up(project_dir):
        return 0, ""

    from hook_io import parse_hook_stdin

    agent, canonical = parse_hook_stdin(stdin_input)
    file_path_str = canonical.get("file_path") or ""

    if not file_path_str:
        return 0, ""

    from project_files import seen_from_the_project

    file_path = Path(seen_from_the_project(file_path_str, project_dir))
    filename = file_path.name

    if is_skipped_file(file_path, filename, project_dir):
        return 0, ""

    adds, untested = _new_functions(file_path, canonical, project_dir)
    if untested:
        from new_functions import named

        example = untested[0][1]
        return 0, make_block_response(
            f"Write the test first: this edit adds {named(untested)}, and no test names "
            f"{'it' if len(untested) == 1 else 'them'}. What to do: add a failing test for each (for example "
            f"`test_{example.lstrip('_')}` in {suggested_test_file(file_path)}), run it to see it fail, then make this edit again. "
            "For several functions, take them one at a time.",
            agent=agent,
        )
    if adds:
        return 0, ""  # each new function has its test

    if find_test_file(file_path, project_dir):
        return 0, ""

    if recent_test_edit(project_dir):
        return 0, ""

    if carries_its_own_tests(file_path, canonical):
        return 0, ""

    message = (
        f"Write the test for {filename} first — source edits need a test file. What to do: create "
        f"the test file (for example {suggested_test_file(file_path)}) with a failing "
        "test for this change, then make this edit again."
    )
    return 0, make_block_response(message, agent=agent)


def main() -> int:
    stdin_input = sys.stdin.read()
    from project_files import here

    project_dir = here()
    exit_code, output = run_tdd_enforce(stdin_input, project_dir)
    if output:
        print(output)
    return exit_code


if __name__ == "__main__":
    from hook_io import run_guarded

    sys.exit(run_guarded(main, "tdd_enforce"))
