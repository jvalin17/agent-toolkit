"""The commit gate belongs to the project, whatever folder the session is in.

Found on 2026-12-24: with a gates.json that is not in git, which is how setup leaves it, a commit from a
subfolder was not held at all. The pass and its cancelling had the same fault.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT)]

GIT = ["git", "-c", "user.name=Ana", "-c", "user.email=ana@example.com"]


@pytest.fixture
def shop(tmp_path):
    project = tmp_path / "shop"
    (project / "web").mkdir(parents=True)
    (project / "web" / "pay.py").write_text("x = 1\n")
    for command in (["init", "-q"], ["add", "web"], ["commit", "-qm", "start"]):
        subprocess.run([*GIT, *command], cwd=project, check=True, capture_output=True)
    (project / "gates.json").write_text('{"mode": "default"}\n')
    return project


def _hook(name, event, folder):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AGENT_TOOLKIT", "CLAUDE"))}
    done = subprocess.run([sys.executable, str(ROOT / "hooks" / name)], input=json.dumps(event), cwd=folder, env=env,
                          capture_output=True, text=True, timeout=60)
    assert "Traceback" not in done.stderr
    return done.stdout


def _commit(folder, command="git commit -am paid"):
    return _hook("gate_hook.py", {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}, folder)


def _pass(project):
    from gate.flags import write_flag

    return write_flag(project, "precommit", "READY")


def test_a_commit_from_a_subfolder_is_held(shop):
    said = _commit(shop / "web")

    assert '"block"' in said and "missing precommit" in said
    assert str(shop / ".gates") in said


def test_it_is_held_when_the_settings_were_deleted_but_the_toolkits_folder_is_there(shop):
    (shop / "gates.json").unlink()
    (shop / ".agent-toolkit").mkdir()

    assert '"block"' in _commit(shop / "web")


def test_a_subfolder_of_a_second_worktree_is_held(shop, tmp_path):
    subprocess.run([*GIT, "worktree", "add", "-q", str(tmp_path / "second")], cwd=shop, check=True, capture_output=True)

    said = _commit(tmp_path / "second" / "web")

    assert '"block"' in said and str(tmp_path / "second" / ".gates") in said


def test_a_project_that_is_not_set_up_is_still_left_alone(shop):
    (shop / "gates.json").unlink()

    assert _commit(shop / "web") == ""


def test_a_project_inside_a_home_folder_in_git_is_not_held_by_the_homes_settings(shop, monkeypatch, tmp_path):
    from project_files import project_home

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: shop))

    assert project_home(shop / "web") == shop / "web"


def test_an_edit_from_a_subfolder_cancels_the_pass(shop):
    import session_monitor

    flag = _pass(shop)
    session_monitor._invalidate_precommit_on_edit("Edit", str(shop / "web" / "pay.py"), shop / "web")

    assert not flag.exists()


def test_a_commit_made_from_a_subfolder_uses_up_the_pass(shop):
    flag = _pass(shop)
    (shop / "web" / "pay.py").write_text("x = 2\n")
    subprocess.run([*GIT, "commit", "-qam", "paid"], cwd=shop / "web", check=True, capture_output=True)

    _hook("gate_cleanup.py", {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "git commit -qam paid"},
                              "tool_response": {"stdout": "[main 1234567] paid", "stderr": "", "exitCode": 0}}, shop / "web")

    assert not flag.exists()
