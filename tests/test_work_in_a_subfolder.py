"""Work done in a subfolder of a project: its plans are found, its tests are run, and it can become a project of its own.

Found by a user on 2026-12-28, right after release 0.3.0: /precommit in `pebbles`, a folder of the project
`green_leaf`, said "execution plan missing" although the plan was in `pebbles/.scratch`. Its reports also said
that the tests had passed, while none had been run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts"), str(ROOT)]

import project_files  # noqa: E402

GIT = ["git", "-c", "user.name=Ana", "-c", "user.email=ana@example.com"]
PLAN = {"feature": "looks", "slabs": [{"name": "bold", "build_role": "architect", "review_roles": ["architect"], "skills": ["precommit"], "seams": ["model"]}],
        "created_at": "2026-12-28T00:05:35"}
REVIEW = {"skill": "reviewer", "slug": "looks", "topic": "looks", "areas_reviewed": ["tests"], "findings": {"high": 0, "medium": 0, "low": 0}}


@pytest.fixture
def garden(tmp_path):
    """The project; `pebbles` is a folder in it with a test of its own."""
    project = (tmp_path / "garden").resolve()
    (project / "pebbles" / "code").mkdir(parents=True)
    (project / "pebbles" / "code" / "grid.py").write_text("SIZE = 3\n")
    subprocess.run([*GIT, "init", "-q"], cwd=project, check=True, capture_output=True)
    (project / "gates.json").write_text('{"mode": "default"}\n')
    return project


def _write(folder: Path, name: str, data: object, age: int = 0) -> Path:
    path = folder / ".scratch" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    if age:
        os.utime(path, (path.stat().st_mtime - age,) * 2)
    return path


def _env():
    return {key: value for key, value in os.environ.items()
            if (not key.startswith(("AGENT_TOOLKIT", "CLAUDE", "PYTEST")) or "FLAG_KEY" in key)}


def _review(folder: Path) -> dict:
    _write(folder, "reviewer_looks/findings.json", REVIEW)
    done = subprocess.run([sys.executable, str(ROOT / "hooks" / "finalize_report.py"), "reviewer", ".scratch/reviewer_looks/findings.json"],
                          cwd=folder, env=_env(), capture_output=True, text=True, timeout=100)
    assert done.stdout, done.stderr
    return json.loads(done.stdout)


def _type(folder: Path, line: str) -> str:
    done = subprocess.run([sys.executable, str(ROOT / "hooks" / "route_to_skill.py")], input=json.dumps({"prompt": line}), cwd=folder,
                          env=_env(), capture_output=True, text=True, timeout=60)
    assert "Traceback" not in done.stderr, done.stderr
    return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""


class TestThePlanIsFoundWhereTheWorkIs:
    def _missing(self, project):
        import finalize_checks

        stamp = project / ".gates" / "stamps" / "implementation"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("x")
        return finalize_checks._check_stamps(project, {})

    def test_a_plan_in_the_folder_of_the_session_counts(self, garden, monkeypatch):
        monkeypatch.chdir(garden / "pebbles")
        assert "execution plan missing" in self._missing(garden)[0]

        _write(garden / "pebbles", "execution-plan.json", PLAN)

        assert self._missing(garden) == []

    def test_also_from_a_folder_below_it(self, garden, monkeypatch):
        _write(garden / "pebbles", "execution-plan.json", PLAN)
        monkeypatch.chdir(garden / "pebbles" / "code")

        assert self._missing(garden) == []

    def test_the_plan_of_a_folder_beside_it_does_not_count(self, garden, monkeypatch):
        (garden / "leaves").mkdir()
        _write(garden / "leaves", "execution-plan.json", PLAN)
        monkeypatch.chdir(garden / "pebbles")

        assert "execution plan missing" in self._missing(garden)[0]

    def test_the_plan_written_last_counts(self, garden, monkeypatch):
        old = _write(garden / "pebbles", "execution-plan.json", PLAN, age=600)
        new = _write(garden, "execution-plan.json", PLAN)
        monkeypatch.chdir(garden / "pebbles")

        assert project_files.agents_file(garden, Path(".scratch") / "execution-plan.json") == new
        os.utime(new, (old.stat().st_mtime - 600,) * 2)
        assert project_files.agents_file(garden, Path(".scratch") / "execution-plan.json") == old

    def test_with_none_written_it_is_named_in_the_project(self, garden, monkeypatch):
        monkeypatch.chdir(garden / "pebbles")

        assert project_files.agents_file(garden, Path(".scratch") / "x.json") == garden / ".scratch" / "x.json"

    def test_a_session_somewhere_else_sees_the_project_only(self, garden, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        assert project_files.work_folders(garden) == [garden]

    def test_an_accepted_plan_is_removed_where_it_was(self, garden, monkeypatch):
        import finalize_plans

        plan = _write(garden / "pebbles", "execution-plan.json", PLAN)
        monkeypatch.chdir(garden / "pebbles")
        finalize_plans.accept_plans(garden)

        assert not plan.exists()

    def test_a_test_plan_there_is_checked_against_the_files_there(self, garden, monkeypatch):
        import finalize_precommit

        (garden / "pebbles" / "test_grid.py").write_text("def test_size():\n    assert True\n")
        case = {"id": "TC-1", "description": "size", "test_file": "test_grid.py", "test_name": "test_size", "type": "unit", "input": "3", "expected": "3"}
        plan = _write(garden / "pebbles", "test-plan_grid.json", {"feature": "grid", "created_at": "2026-12-28", "cases": [case], "edge_cases": ["none"]})
        monkeypatch.chdir(garden / "pebbles")

        found = finalize_precommit._check_test_plans(garden)
        assert found["reasons"] == [] and len(found["plans"]) == 1
        assert finalize_precommit._require_test_plan(garden, "diff --git a/pebbles/code/grid.py b/pebbles/code/grid.py\n+x")["blocked"] is False
        finalize_precommit._cleanup_test_plans(garden, found["plans"])
        assert not plan.exists()

    @pytest.mark.parametrize("module, constant", [
        ("pilot_assist_state", "STATE_RELATIVE"), ("pilot_assist_requirements", "AGENT_LIST_RELATIVE"), ("pilot_assist_review", "PLAN_RELATIVE"),
        ("pilot_assist_slabs", "PLAN_RELATIVE"), ("pilot_assist_learning", "PLAN_RELATIVE"), ("pilot_assist_exam", "CHOICE_RELATIVE"),
        ("pilot_assist_exam", "DRAFT_RELATIVE"), ("pilot_assist_app_check", "CHECK_RELATIVE"), ("pilot_assist_roles", "CHECKS_RELATIVE"),
        ("pilot_assist_ui_gate", "TABLE_RELATIVE"),
    ])
    def test_no_reader_looks_in_the_project_alone(self, module, constant):
        """What the agent writes is looked up, never joined to the project's folder."""
        text = (ROOT / "hooks" / f"{module}.py").read_text(encoding="utf-8")

        assert f"dir / {constant}" not in text and f"dir) / {constant}" not in text

    def test_a_run_planned_in_a_subfolder_is_seen(self, garden, monkeypatch):
        import pilot_assist_state as state

        _write(garden / "pebbles", "pilot-assist/state.json", {"task": "looks", "status": "running", "steps": [{"name": "requirements", "status": "pending"}]})
        monkeypatch.chdir(garden / "pebbles")

        assert state.read_state(garden)["task"] == "looks"


class TestTestsThatDidNotRun:
    def test_the_report_says_so(self, garden):
        said = _review(garden / "pebbles")

        assert said["mechanical"]["tests_run"] is False
        assert any(reason.startswith("NO TESTS WERE RUN (non-blocking") and "test_command" in reason for reason in said["blocking_reasons"])
        row = next(line for line in (garden / said["report_path"]).read_text().splitlines() if line.startswith("| tests |"))
        assert "NOT RUN" in row and "passed" not in row

    def test_it_blocks_nothing(self, garden):
        stamp = garden / ".gates" / "stamps"
        stamp.mkdir(parents=True)

        said = _review(garden)

        assert [reason for reason in said["blocking_reasons"] if "NO TESTS" not in reason and "stamp" not in reason] == []

    def test_a_note_alone_leaves_the_review_passed(self, garden, monkeypatch):
        import finalize_checks
        import finalize_report

        monkeypatch.setattr(finalize_checks, "_check_skill_stamp", lambda *_: [])
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        findings = _write(garden, "reviewer_looks/findings.json", REVIEW)

        assert finalize_report.finalize_reviewer(garden, findings) == 0
        assert (garden / ".gates" / "reviewer-passed").is_file()

    def test_the_tests_of_the_folder_are_run_when_the_project_has_none(self, garden):
        (garden / "pebbles" / "requirements.txt").write_text("")
        test = garden / "pebbles" / "test_grid.py"
        test.write_text("def test_size():\n    assert 1 == 1\n")
        said = _review(garden / "pebbles")
        assert said["mechanical"] == {"tests_passed": True, "tests_run": True, "lint_passed": True}

        test.write_text("def test_size():\n    assert 1 == 2222\n")
        said = _review(garden / "pebbles")

        assert said["mechanical"]["tests_passed"] is False
        assert any(reason.startswith("test re-run failed") and "pebbles" in reason for reason in said["blocking_reasons"])

    def test_the_note_names_a_folder_that_has_tests(self, garden):
        (garden / "pebbles" / "code" / "Cargo.toml").write_text("[package]\n")

        said = _review(garden / "pebbles")

        assert any("pebbles/code (Cargo.toml)" in reason for reason in said["blocking_reasons"])

    def test_the_projects_own_command_is_never_replaced(self, garden):
        (garden / "gates.json").write_text('{"mode": "default", "test_command": "true"}\n')
        (garden / "pebbles" / "requirements.txt").write_text("")
        (garden / "pebbles" / "test_grid.py").write_text("def test_size():\n    assert 1 == 2\n")

        assert _review(garden / "pebbles")["mechanical"]["tests_passed"] is True


class TestAFolderWithItsOwnSettings:
    def test_it_is_the_project_for_the_folders_below_it_too(self, garden):
        (garden / "pebbles" / "gates.json").write_text('{"mode": "default"}\n')

        assert project_files.project_home(garden / "pebbles") == garden / "pebbles"
        assert project_files.project_home(garden / "pebbles" / "code") == garden / "pebbles"
        assert project_files.project_home(garden) == garden

    def test_typing_here_sets_the_folder_up(self, garden):
        before = (garden / "gates.json").read_text()

        said = _type(garden / "pebbles", "toolkit setup here recommended")

        assert "saved" in said and "pebbles" in said
        assert json.loads((garden / "pebbles" / "gates.json").read_text())["mode"] == "default"
        assert (garden / "gates.json").read_text() == before

    def test_without_here_the_project_is_set_up_as_before(self, garden):
        _type(garden / "pebbles", "toolkit setup recommended")

        assert not (garden / "pebbles" / "gates.json").exists()
        assert json.loads((garden / "gates.json").read_text())["setup_answered"]

    def test_the_questions_say_how_to_answer_for_the_folder(self, garden):
        said = _type(garden / "pebbles", "toolkit setup here")

        assert "toolkit setup here" in said and "--questions" in said
        assert not (garden / "pebbles" / "gates.json").exists()

    def test_it_never_checks_less_than_the_project_around_it(self, garden):
        (garden / "gates.json").write_text('{"mode": "safe"}\n')

        said = _type(garden / "pebbles", "toolkit setup here recommended")

        assert "Nothing was changed" in said and "agent-toolkit-setup --project-dir" in said and str(garden / "pebbles") in said
        assert not (garden / "pebbles" / "gates.json").exists()

    def test_the_projects_commands_are_not_taken_over(self, garden):
        (garden / "gates.json").write_text('{"mode": "default", "test_command": "npm test", "canary": "Moss"}\n')

        _type(garden / "pebbles", "toolkit setup here recommended")

        assert "test_command" not in json.loads((garden / "pebbles" / "gates.json").read_text())

    def test_here_in_the_project_itself_is_the_project(self, garden):
        _type(garden, "toolkit setup here recommended")

        assert json.loads((garden / "gates.json").read_text())["setup_answered"]

    @pytest.mark.parametrize("command", [
        "echo 'toolkit setup here recommended' | claude -p", "claude -p 'toolkit setup here 1 1 1'",
        "python3 hooks/route_to_skill.py <<< '{\"prompt\": \"toolkit setup here recommended\"}'",
    ])
    def test_the_agent_may_not_type_it(self, command):
        from path_protection import check_protected_paths
        from session_state import SessionState

        assert check_protected_paths(SessionState(session_start="x"), "Bash", "", command)[0]


class TestAtkInASubfolder:
    """The command line way of the tools without hooks."""

    def _atk(self, folder, *words):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "atk.py"), *words], cwd=folder, env={
            **_env(), "GIT_AUTHOR_NAME": "Ana", "GIT_AUTHOR_EMAIL": "ana@example.com", "GIT_COMMITTER_NAME": "Ana", "GIT_COMMITTER_EMAIL": "ana@example.com",
        }, capture_output=True, text=True, timeout=60)

    def test_a_commit_there_needs_the_projects_pass_and_takes_it(self, garden):
        from gate.flags import write_flag

        assert "missing" in self._atk(garden / "pebbles", "commit", "-m", "looks").stderr
        subprocess.run([*GIT, "add", "code"], cwd=garden / "pebbles", check=True)
        write_flag(garden, "precommit", "READY")

        done = self._atk(garden / "pebbles", "commit", "-m", "looks", "code/grid.py")

        assert done.returncode == 0, done.stderr

    def test_a_note_names_its_file_from_there(self, garden):
        (garden / "pebbles" / "code" / "grid.py").write_text("def cells(rows):\n    return rows * 3\n")

        done = self._atk(garden / "pebbles", "pilot-assist", "learn", "note", "--file", "code/grid.py", "--method", "cells", "--item", "grid",
                         "--why", "The grid needs one place that knows how many cells a page has.")

        assert done.returncode == 0, done.stdout + done.stderr
        written = "".join(path.read_text() for path in garden.rglob("*.jsonl"))
        assert '"pebbles/code/grid.py"' in written
        assert not (garden / "pebbles" / ".session").exists() and not (garden / "pebbles" / "docs").exists()


class TestACommitTakesFilesOutsideTheFolder:
    """Found by the review of 2026-12-28: the folder's own pass let files of the project around it through, with none of its checks."""

    @pytest.fixture
    def pebbles(self, garden):
        (garden / "app.py").write_text("TOTAL = 1\n")
        subprocess.run([*GIT, "add", "app.py", "pebbles/code"], cwd=garden, check=True)
        subprocess.run([*GIT, "commit", "-qm", "start"], cwd=garden, check=True)
        (garden / ".git" / "info" / "exclude").write_text(".gates\n.session\n.scratch\nreports\ngates.json\n")
        folder = garden / "pebbles"
        (folder / "gates.json").write_text('{"mode": "default"}\n')
        self._pass(folder)
        return folder

    def _pass(self, project):
        from gate.flags import write_flag

        return write_flag(project, "precommit", "READY")

    def _hook(self, name, event, folder):
        done = subprocess.run([sys.executable, str(ROOT / "hooks" / name)], input=json.dumps(event), cwd=folder, env=_env(), capture_output=True, text=True, timeout=60)
        assert "Traceback" not in done.stderr, done.stderr
        return done.stdout

    def _commit(self, folder, command='git commit -m "looks"'):
        return self._hook("gate_hook.py", {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}, folder)

    def test_its_own_files_need_its_own_pass_only(self, pebbles):
        (pebbles / "code" / "grid.py").write_text("SIZE = 4\n")
        subprocess.run([*GIT, "add", "."], cwd=pebbles, check=True)

        assert self._commit(pebbles) == ""

    def test_a_file_outside_that_is_staged_needs_the_pass_of_the_project_around(self, pebbles, garden):
        (garden / "app.py").write_text("TOTAL = 2\n")
        subprocess.run([*GIT, "add", "app.py"], cwd=garden, check=True)

        said = self._commit(pebbles)
        assert '"block"' in said and "app.py" in said and "missing" not in said.split("app.py")[0]

        self._pass(garden)
        assert self._commit(pebbles) == ""

    @pytest.mark.parametrize("command", [
        "git commit -am looks", "git commit --all -m looks", "git add -A && git commit -m looks", "git add ../app.py && git commit -m looks",
        "git commit ../app.py -m looks", "git commit -q ../app.py -m looks", "cd .. && git add . && git commit -m looks", "git -C .. commit -m looks", "bash -c 'git commit -am looks'",
        "git add :/ && git commit -m looks", "git add $FILES && git commit -m looks",
    ])
    def test_a_command_that_could_take_it_is_held(self, pebbles, garden, command):
        (garden / "app.py").write_text("TOTAL = 2\n")

        assert '"block"' in self._commit(pebbles, command)

    @pytest.mark.parametrize("command", [
        "git commit -m looks", "git add . && git commit -m 'looks of ../app.py'", "git add code/grid.py && git commit -q -m looks && git status",
        "git status; git commit --amend --no-edit", "git add -A . && git commit -m looks",
    ])
    def test_an_edit_outside_that_the_command_leaves_alone_holds_nothing(self, pebbles, garden, command):
        (garden / "app.py").write_text("TOTAL = 2\n")
        (garden / "notes.txt").write_text("later\n")

        assert self._commit(pebbles, command) == ""

    def test_a_project_around_that_checks_no_commits_asks_for_nothing(self, pebbles, garden):
        (garden / "gates.json").write_text('{"mode": "minimal"}\n')

        (garden / "app.py").write_text("TOTAL = 2\n")
        assert self._commit(pebbles, "git commit -am looks") == ""

    def test_the_commit_uses_up_both_passes(self, pebbles, garden):
        outer = self._pass(garden)
        self._hook("gate_cleanup.py", {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "git commit -m looks"}, "tool_response": {}}, pebbles)

        assert not outer.exists() and not (pebbles / ".gates" / "precommit-passed").exists()

    @pytest.mark.parametrize("session, file", [("pebbles", "../app.py"), ("pebbles", "code/grid.py"), (".", "pebbles/code/grid.py")])
    def test_an_edit_cancels_every_pass_the_file_counts_for(self, pebbles, garden, session, file):
        outer, inner = self._pass(garden), pebbles / ".gates" / "precommit-passed"
        folder = garden / session
        self._hook("session_monitor.py", {"hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_result": "ok", "tool_input": {"file_path": str((folder / file).resolve())}}, folder)

        assert not outer.exists()
        assert inner.exists() is file.endswith("app.py")


class TestHereInASecondWorktree:
    def test_the_folder_is_set_up_and_the_main_checkout_is_left_alone(self, garden, tmp_path):
        subprocess.run([*GIT, "add", "pebbles"], cwd=garden, check=True)
        subprocess.run([*GIT, "commit", "-qm", "start"], cwd=garden, check=True)
        second = tmp_path / "second"
        subprocess.run([*GIT, "worktree", "add", "-q", str(second)], cwd=garden, check=True, capture_output=True)
        before = (garden / "gates.json").read_text()

        _type(second / "pebbles", "toolkit setup here recommended")

        assert (garden / "gates.json").read_text() == before
        assert (second / "pebbles" / "gates.json").is_file()


def test_an_older_plan_does_not_come_back(garden, monkeypatch):
    import finalize_plans

    old, new = _write(garden, "execution-plan.json", PLAN, age=600), _write(garden / "pebbles", "execution-plan.json", PLAN)
    monkeypatch.chdir(garden / "pebbles")
    finalize_plans.accept_plans(garden)

    assert not old.exists() and not new.exists()
