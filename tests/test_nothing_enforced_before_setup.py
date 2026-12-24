"""Until a project is set up no working rule is enforced in it. Once it is, nothing the agent does switches them off."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT)]

from path_protection import check_protected_paths  # noqa: E402
from session_state import SessionState  # noqa: E402
from skill_enforce import run_skill_enforce  # noqa: E402
from tdd_enforce import run_tdd_enforce  # noqa: E402

ID = ("-c", "user.name=Ana", "-c", "user.email=ana@example.com")


@pytest.fixture(autouse=True)
def _no_mode_from_outside(monkeypatch):
    monkeypatch.delenv("AGENT_TOOLKIT_MODE", raising=False)


@pytest.fixture
def shop(tmp_path):
    project = tmp_path / "shop"
    (project / "src").mkdir(parents=True)
    (project / "src" / "pay.py").write_text("x = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    return project


def _agent_call(event, folder):
    env = {key: value for key, value in os.environ.items() if key != "AGENT_TOOLKIT_DEV"}
    return subprocess.run([sys.executable, str(ROOT / "hooks" / "taxonomy_enforce.py")], input=event, cwd=folder, env=env, capture_output=True, text=True).stdout


def _held(project, where=None):
    """Which rules stop work in this folder."""
    edit = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {
        "file_path": "src/pay.py", "old_string": "x = 1", "new_string": "def pay():\n    return 2"}})
    agent = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"description": "look around", "prompt": "find the prices"}})
    folder = where or project
    said = {"test first": run_tdd_enforce(edit, folder)[1], "skill first": run_skill_enforce(edit, folder)[1], "agent model": _agent_call(agent, folder)}
    return {rule for rule, out in said.items() if '"block"' in out or '"deny"' in out}


ALL = {"test first", "skill first", "agent model"}


def test_a_project_nobody_set_up_is_not_held(shop):
    assert _held(shop) == set()


def test_once_the_user_answered_every_rule_counts(shop):
    from setup_in_chat import handle

    handle(shop, "toolkit setup recommended")

    assert _held(shop) == ALL


def test_later_is_not_a_yes(shop):
    from setup_in_chat import handle

    handle(shop, "toolkit setup later")

    assert _held(shop) == set()


def test_a_subfolder_of_a_project_that_is_set_up_is_held(shop):
    (shop / "gates.json").write_text("{}")

    assert _held(shop, shop / "src") == ALL


@pytest.mark.parametrize("sign", ["tracked", ".agent-toolkit"])
def test_taking_the_settings_away_does_not_end_the_rules(shop, sign):
    if sign == "tracked":
        (shop / "gates.json").write_text("{}")
        subprocess.run(["git", "add", "gates.json"], cwd=shop, check=True)
        subprocess.run(["git", *ID, "commit", "-qm", "gates"], cwd=shop, check=True)
        (shop / "gates.json").unlink()
    else:
        (shop / ".agent-toolkit").mkdir()

    assert _held(shop) == ALL


def test_a_second_worktree_of_a_project_that_is_set_up_is_held(shop):
    subprocess.run(["git", "add", "src"], cwd=shop, check=True)
    subprocess.run(["git", *ID, "commit", "-qm", "start"], cwd=shop, check=True)
    (shop / "gates.json").write_text("{}")
    other = shop.parent / "other"
    subprocess.run(["git", "worktree", "add", "-q", str(other)], cwd=shop, check=True)

    assert _held(other) == ALL


def test_a_run_or_a_mode_the_user_asked_for_counts_as_a_yes(shop, monkeypatch):
    from pilot_assist_record import start_run

    start_run(shop, "add refunds")
    assert "test first" in _held(shop)

    (shop / ".session").rename(shop / "gone")
    monkeypatch.setenv("AGENT_TOOLKIT_MODE", "safe")
    assert "test first" in _held(shop)


def test_a_settings_file_that_cannot_be_read_still_holds(shop):
    (shop / "gates.json").write_text("{broken")

    assert "test first" in _held(shop)


def test_the_toolkits_own_records_stay_protected_before_setup(shop, monkeypatch):
    monkeypatch.chdir(shop)

    assert check_protected_paths(SessionState(session_start=0), "Write", str(shop / ".gates" / "precommit-passed"), "")[0]


def test_pilot_assist_is_not_suggested_where_it_is_switched_off(shop):
    edit = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "src/pay.py"}})
    for config, named in (({}, True), ({"pilot_assist": False}, False)):
        (shop / "gates.json").write_text(json.dumps(config))
        assert ("/pilot-assist" in run_skill_enforce(edit, shop)[1]) is named


def test_a_repository_inside_a_project_that_is_set_up_is_held(shop):
    (shop / "gates.json").write_text("{}")
    inner = shop / "vendor" / "tax"
    (inner / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=inner, check=True)

    assert _held(inner) == ALL
