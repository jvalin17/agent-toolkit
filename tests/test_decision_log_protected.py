"""The log of what the agent decided on its own is written by the script; the agent cannot edit it."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

from path_protection import check_protected_paths  # noqa: E402
from session_state import SessionState  # noqa: E402


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _check(tool, path="", command=""):
    return check_protected_paths(SessionState(session_start="2026-12-24T09:00:00Z"), tool, path, command, agent="claude-code")


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
@pytest.mark.parametrize("absolute", [True, False])
def test_an_edit_is_refused_and_names_the_way(project, tool, absolute):
    path = "pilot-assist-logs/decisions.md"
    blocked, message = _check(tool, str(project / path) if absolute else path)

    assert blocked
    assert "pilot-assist decide" in message and "What to do:" in message


@pytest.mark.parametrize("command", [
    "echo x > pilot-assist-logs/decisions.md",
    "rm -rf pilot-assist-logs",
    "cd pilot-assist-logs && rm decisions.md",
    "sed -i '' 's/float/Decimal/' pilot-assist-logs/decisions.md",
])
def test_a_shell_write_is_refused(command):
    assert _check("Bash", command=command)[0]


@pytest.mark.parametrize("command", [
    "cat pilot-assist-logs/decisions.md",
    "python3 /opt/agent-toolkit/scripts/atk.py pilot-assist decide --decision 'Round once' --reason 'Same amount everywhere'",
    "echo x > docs/decisions.md",
])
def test_reading_logging_and_the_projects_own_file_are_allowed(command):
    assert _check("Bash", command=command) == (False, "")


def test_reading_with_the_tool_and_a_decisions_file_elsewhere_are_allowed():
    assert _check("Read", "pilot-assist-logs/decisions.md") == (False, "")
    assert _check("Write", "docs/decisions.md") == (False, "")


def test_another_folder_named_in_gates_json_is_protected_too(project):
    (project / "gates.json").write_text(json.dumps({"pilot_assist_logs": "notes/agent"}))

    assert _check("Write", "notes/agent/decisions.md")[0]
    assert _check("Bash", command="echo x >> notes/agent/decisions.md")[0]
    assert _check("Bash", command="echo x > notes/agent/todo.txt") == (False, "")
