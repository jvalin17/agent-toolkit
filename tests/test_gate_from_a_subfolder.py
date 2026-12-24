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
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AGENT_TOOLKIT", "CLAUDE")) or key.endswith("KEY_FILE") or "FLAG_KEY" in key}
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


def _edit(folder, relative="web/pay.py", hook="tdd_enforce.py", project=None):
    path = str((project or folder) / relative) if project else relative
    return _hook(hook, {"hook_event_name": "PreToolUse", "tool_name": "Edit",
                        "tool_input": {"file_path": path, "old_string": "x = 1", "new_string": "x = 2"}}, folder)


class TestEveryRuleFollowsTheProjectsSettings:
    """Found by the second review of 2026-12-24: only the commit gate had learned where the project is."""

    def test_a_project_that_asks_for_no_tests_first_is_not_held_from_a_subfolder(self, shop):
        (shop / "gates.json").write_text('{"mode": "minimal"}\n')

        assert _edit(shop / "web", project=shop) == ""
        assert _edit(shop / "web", project=shop, hook="skill_enforce.py") == ""

    def test_a_project_that_asks_for_them_is_held_from_a_subfolder(self, shop):
        assert '"block"' in _edit(shop / "web", project=shop)
        assert '"block"' in _edit(shop / "web", relative="pay.py"), "a path as seen from the subfolder"

    def test_a_test_file_is_known_as_one_from_a_subfolder(self, shop):
        (shop / "web" / "tests").mkdir()

        assert _edit(shop / "web", relative="tests/helpers.py") == ""
        assert _edit(shop / "web", project=shop, relative="web/test_pay.py") == ""

    def test_the_session_is_recorded_once_in_the_project(self, shop):
        _hook("session_init.py", {"hook_event_name": "SessionStart", "source": "startup"}, shop / "web")
        _hook("session_monitor.py", {"hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_result": "ok",
                                     "tool_input": {"file_path": str(shop / "web" / "test_pay.py")}}, shop / "web")

        assert (shop / ".session" / "state.json").is_file()
        assert not (shop / "web" / ".session").exists()
        assert _edit(shop, project=shop) == "", "the test was edited first, wherever the session was"

    def test_setup_is_offered_from_a_subfolder(self, shop):
        (shop / "gates.json").unlink()

        assert "NOT SET UP YET" in _hook("session_init.py", {"hook_event_name": "SessionStart", "source": "startup"}, shop / "web")

    def test_a_skill_routed_in_a_subfolder_counts_in_the_project(self, shop):
        _hook("route_to_skill.py", {"hook_event_name": "UserPromptSubmit", "prompt": "/implementation add refunds"}, shop / "web")

        assert not (shop / "web" / ".scratch").exists()
        assert '"block"' not in _edit(shop / "web", project=shop, hook="skill_enforce.py")


class TestARepositoryInsideTheProject:
    @pytest.fixture
    def inner(self, shop):
        folder = shop / "vendor" / "ledger"
        folder.mkdir(parents=True)
        (folder / "book.py").write_text("y = 1\n")
        for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "start"]):
            subprocess.run([*GIT, *command], cwd=folder, check=True, capture_output=True)
        return folder

    def test_a_commit_in_it_is_held(self, inner):
        said = _commit(inner)

        assert '"block"' in said and str(inner / ".gates") in said

    def test_its_own_pass_opens_it(self, inner):
        from project_root import resolve_project_root

        _pass(resolve_project_root(hint=inner / ".scratch" / "precommit_x" / "findings.json"))

        assert '"block"' not in _commit(inner)

    def test_one_whose_own_settings_were_deleted_does_not_fall_back_to_the_outer_ones(self, inner, shop):
        (inner / "gates.json").write_text('{"mode": "safe"}\n')
        subprocess.run([*GIT, "add", "gates.json"], cwd=inner, check=True)
        subprocess.run([*GIT, "commit", "-qm", "rules"], cwd=inner, check=True)
        (inner / "gates.json").unlink()

        assert "gates.json is missing" in _commit(inner)


class TestAHomeFolderInGit:
    @pytest.fixture
    def at_home(self, tmp_path, monkeypatch):
        home = tmp_path / "ana"
        (home / "shop" / "web").mkdir(parents=True)
        subprocess.run([*GIT, "init", "-q"], cwd=home, check=True, capture_output=True)
        monkeypatch.setenv("HOME", str(home))
        return home

    def test_a_project_in_it_is_held_from_its_subfolder(self, at_home):
        (at_home / "shop" / "gates.json").write_text('{"mode": "default"}\n')

        assert '"block"' in _commit(at_home / "shop" / "web")

    def test_the_report_and_the_gate_mean_the_same_folder(self, at_home):
        from project_files import project_home
        from project_root import resolve_project_root

        (at_home / "shop" / "gates.json").write_text('{"mode": "default"}\n')

        assert resolve_project_root(at_home / "shop" / "web") == project_home(at_home / "shop" / "web") == at_home / "shop"

    def test_the_homes_own_settings_do_not_reach_the_projects(self, at_home):
        (at_home / "gates.json").write_text('{"mode": "default"}\n')

        assert _commit(at_home / "shop" / "web") == ""


class TestAReportWrittenInASubfolderOpensTheGate:
    """Found by the third review of 2026-12-24: the pass was put in the subfolder and looked for in the project."""

    def _review(self, folder):
        findings = folder / ".scratch" / "reviewer_refunds" / "findings.json"
        findings.parent.mkdir(parents=True)
        findings.write_text(json.dumps({"skill": "reviewer", "slug": "refunds", "topic": "refunds", "areas_reviewed": ["tests"],
                                        "findings": {"high": 0, "medium": 0, "low": 0}}))
        env = {key: value for key, value in os.environ.items() if not key.startswith(("AGENT_TOOLKIT", "CLAUDE")) or "FLAG_KEY" in key}
        done = subprocess.run([sys.executable, str(ROOT / "hooks" / "finalize_report.py"), "reviewer", ".scratch/reviewer_refunds/findings.json"],
                              cwd=folder, env=env, capture_output=True, text=True, timeout=60)
        return json.loads(done.stdout)

    def test_the_report_goes_to_the_project(self, shop):
        said = self._review(shop / "web")

        assert (shop / said["report_path"]).is_file()
        assert not (shop / "web" / "reports").exists() and not (shop / "web" / ".gates").exists()

    def test_the_same_in_a_second_worktree(self, shop, tmp_path):
        second = tmp_path / "second"
        subprocess.run([*GIT, "worktree", "add", "-q", str(second)], cwd=shop, check=True, capture_output=True)

        said = self._review(second / "web")

        assert (second / said["report_path"]).is_file() and not (shop / "reports").exists()

    @pytest.mark.parametrize("where", [".", "web"])
    def test_finalize_and_the_gate_mean_the_same_folder(self, shop, where):
        import finalize_report

        folder = finalize_report.project_of(shop / where / ".scratch" / "precommit_x" / "findings.json")
        _pass(folder)

        assert folder == shop.resolve() and _commit(shop / where) == ""
