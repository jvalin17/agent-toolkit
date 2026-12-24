"""One command: /pilot-assist asks at the start, works alone, and leaves a HANDOFF.md the user can come back to."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import pilot_assist_handoff as handoff  # noqa: E402
import pilot_assist_record as work_record  # noqa: E402
import session_monitor  # noqa: E402
from session_state import SessionState  # noqa: E402

TASK = "add division to the calculator"


def _git(project, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com", *args],
        cwd=str(project), check=True, capture_output=True, text=True,
    ).stdout


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = tmp_path / "calculator"
    project.mkdir()
    (project / "calc.py").write_text("def add(left, right):\n    return left + right\n")
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "start")
    monkeypatch.chdir(project)
    return project


def _plan(project, *done, status="running", task=TASK, **more):
    names = ("requirements", "implementation", "verify", "precommit", "commit")
    if work_record.run_is_open(project):
        for name in done:
            work_record.record_skill(project, name)
    steps = [{"name": name, "status": "done" if name in done else "pending"} for name in names]
    path = project / ".scratch" / "pilot-assist" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": task, "kind": "build", "status": status, "steps": steps, **more}))
    return path


def _tool(tool, file_path="", command=""):
    session_monitor.handle_post_tool_use(
        SessionState(session_start="2026-12-23T20:00:00Z"), "ok", tool_name=tool, file_path=str(file_path), command=command)


def _text(project):
    return (project / "HANDOFF.md").read_text()


class TestTheHandoffIsWrittenByTheHooks:
    def test_when_the_plan_changes(self, project):
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))

        text = _text(project)
        assert f"## Goal\n\n{TASK}\n" in text
        assert "Step 2 of 5: implementation" in text
        assert "- requirements\n" in text.split("## Done")[1].split("## Next")[0]
        assert "- verify\n" in text.split("## Next")[1]
        assert "type `/pilot-assist`" in text

    def test_what_it_waits_for_is_named(self, project):
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements", status="paused", reason="Which currency?\n## COMPLETE"))

        assert "Waiting for you: Which currency? ## COMPLETE" in _text(project)
        assert "\n## COMPLETE" not in _text(project)

    def test_edits_that_are_not_committed_and_commits_are_named(self, project):
        work_record.start_run(project, TASK)
        _plan(project, "requirements")
        _tool("Edit", project / "calc.py")
        assert "Not committed yet: calc.py" in _text(project)

        work_record.record_commit(project, "a" * 40, "Add division")
        _tool("Bash", command="git log")
        assert "aaaaaaa Add division" in _text(project) and "Not committed yet" not in _text(project)

    def test_a_skipped_step_gives_its_reason(self, project):
        work_record.start_run(project, TASK)
        path = _plan(project, "requirements")
        state = json.loads(path.read_text())
        state["steps"][1].update(status="skipped", reason="already built")
        path.write_text(json.dumps(state))
        _tool("Write", path)

        assert "- implementation (skipped: already built)" in _text(project)

    def test_nothing_is_written_when_nothing_changed(self, project):
        work_record.start_run(project, TASK)
        path = _plan(project, "requirements")
        _tool("Write", path)
        before = (project / "HANDOFF.md").stat().st_mtime_ns
        _tool("Bash", command="ls")
        assert (project / "HANDOFF.md").stat().st_mtime_ns == before

    def test_no_run_no_handoff(self, project):
        _tool("Edit", project / "calc.py")
        assert not (project / "HANDOFF.md").exists()

    def test_a_broken_plan_does_not_break_the_tool_call(self, project):
        work_record.start_run(project, TASK)
        path = _plan(project)
        path.write_text('{"steps": ["x", 3, {"name": null}], "status": "running", "task": ["a"]}')
        _tool("Write", path)


class TestItStaysOutOfGitAndOutOfTheWay:
    def test_git_does_not_see_it_and_no_tracked_file_changes(self, project):
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project))
        assert (project / "HANDOFF.md").is_file()
        assert "HANDOFF" not in _git(project, "status", "--short", "--untracked-files=all")
        assert not (project / ".gitignore").exists()

    def test_a_handoff_somebody_else_wrote_is_left_alone(self, project):
        (project / "HANDOFF.md").write_text("# My notes\n\nkeep me\n")
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project))

        assert _text(project) == "# My notes\n\nkeep me\n"
        assert TASK in (project / "pilot-assist-logs" / "HANDOFF.md").read_text()
        assert handoff.where(project) == Path("pilot-assist-logs/HANDOFF.md")
        assert "pilot-assist-logs" not in _git(project, "status", "--short", "--untracked-files=all")

    def test_the_same_when_it_is_only_a_link(self, project, tmp_path):
        (tmp_path / "elsewhere.md").write_text("mine\n")
        (project / "HANDOFF.md").symlink_to(tmp_path / "elsewhere.md")
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project))
        assert (tmp_path / "elsewhere.md").read_text() == "mine\n"


class TestTheEndOfARun:
    def _finished(self, project):
        work_record.start_run(project, TASK)
        path = _plan(project, "requirements")
        _tool("Write", path)
        work_record.record(project, "gated_clean")
        _tool("Write", _plan(project, "requirements", "implementation", "verify", "precommit", "commit", status="complete"))

    def test_it_says_complete_so_that_nobody_carries_on_with_it(self, project):
        from session_init import detect_continuation

        self._finished(project)
        assert "\n## COMPLETE\n" in _text(project)
        assert detect_continuation(project)[0] is False

    def test_it_is_not_written_again_once_the_user_deleted_it(self, project):
        self._finished(project)
        (project / "HANDOFF.md").unlink()
        _tool("Edit", project / "calc.py")
        assert not (project / "HANDOFF.md").exists()

    def test_a_run_the_user_stopped_can_still_be_continued(self, project):
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))
        work_record.handle_prompt(project, "/pilot-assist stop")
        handoff.update(project)
        assert "You ended this run" in _text(project) and "## COMPLETE" not in _text(project)


    def test_the_next_run_starts_with_a_clean_handoff(self, project):
        self._finished(project)
        path = project / "HANDOFF.md"
        path.write_text(path.read_text().replace("## Done", "The last session stopped: 700 KB\n\n## Done").replace("Number: 1", "Number: 4"))
        work_record.start_run(project, "add powers")
        _tool("Write", _plan(project, task="add powers"))
        assert "add powers" in _text(project) and "700 KB" not in _text(project) and "Number: 1" in _text(project)

    def test_stopping_shows_at_once(self, project):
        from route_to_skill import run_route_to_skill

        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))
        run_route_to_skill(json.dumps({"prompt": "/pilot-assist stop"}), project)
        assert "You ended this run" in _text(project)

    def test_the_command_alone_with_nothing_to_continue_leaves_no_empty_handoff(self, project):
        from route_to_skill import run_route_to_skill

        run_route_to_skill(json.dumps({"prompt": "/pilot-assist"}), project)
        assert not (project / "HANDOFF.md").exists()

    def test_a_tool_without_hooks_gets_it_through_atk(self, project):
        import atk

        work_record.start_run(project, TASK)
        _plan(project, "requirements")
        atk.main(["--project", str(project), "pilot-assist", "status"])
        assert "Step 2 of 5" in _text(project)


class TestTheSessionLimitKeepsThePlan:
    def test_a_hard_stop_during_a_run_adds_the_reason_and_the_next_session(self, project):
        from auto_handoff import parse_handoff_header, write_auto_handoff

        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))
        write_auto_handoff(project / "HANDOFF.md", SessionState(session_start="x"), "[HARD STOP] 700 KB", _text(project), "")

        assert "[HARD STOP] 700 KB" in _text(project) and "Step 2 of 5: implementation" in _text(project)
        assert parse_handoff_header(_text(project)) == (TASK, 2)
        _tool("Bash", command="ls")
        assert parse_handoff_header(_text(project)) == (TASK, 2)

    def test_a_new_session_is_told_of_the_run_and_waits_for_the_word(self, project):
        import session_init

        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))
        told = session_init.continuation_message(project, {"session_number": 1, "goal": TASK})

        assert "unfinished /pilot-assist run" in told and "/pilot-assist" in told and "auto-continuation" not in told

    def test_the_wrapper_is_told_to_go_on(self, project, monkeypatch):
        import session_init

        monkeypatch.setenv("AGENT_TOOLKIT_CONTINUE", "true")
        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))
        assert "continue from where the previous session left off" in session_init.continuation_message(
            project, {"session_number": 2, "goal": TASK})


class TestTheCommandAlone:
    def test_continues_the_run_it_finds(self, project):
        work_record.start_run(project, TASK)
        work_record.close_run(project, "a week passed")
        _plan(project, "requirements")
        work_record.handle_prompt(project, "/pilot-assist")
        assert work_record._read_run(project)["task"] == TASK

    def test_the_command_alone_gets_the_same_line_and_so_does_a_session_nobody_watches(self, project, monkeypatch):
        from route_to_skill import run_route_to_skill

        _plan(project, "requirements")
        said = run_route_to_skill(json.dumps({"prompt": "/pilot-assist"}), project)[1]
        assert "Done: requirements." in said and "Next: verify" in said and "Nobody" not in said
        monkeypatch.setenv("AGENT_TOOLKIT_UNATTENDED", "1")
        assert "Nobody" in run_route_to_skill(json.dumps({"prompt": "/pilot-assist"}), project)[1]

    def test_a_new_task_is_not_shown_the_old_plan(self, project):
        from route_to_skill import run_route_to_skill

        _plan(project, "requirements")
        assert run_route_to_skill(json.dumps({"prompt": "/pilot-assist add powers"}), project)[1] == ""


    def test_the_clean_up_does_not_bring_the_handoff_back(self, project):
        import atk
        import pilot_assist_cleanup as cleanup

        work_record.start_run(project, TASK)
        _tool("Write", _plan(project, "requirements"))
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup"]) == 0
        assert (project / "HANDOFF.md").is_file()
        cleanup.note_answer(project, "yes")
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup", "--yes"]) == 0
        assert not (project / "HANDOFF.md").exists()


class TestTheStatusNamesTheHandoff:
    def test_status(self, project):
        from skill_pull import run_function

        work_record.start_run(project, TASK)
        _plan(project)
        assert run_function("pilot_assist_status", {"project_dir": str(project)})["handoff"] == "HANDOFF.md"


class TestTheInstructions:
    def _text(self, *parts):
        return " ".join(ROOT.joinpath(*parts).read_text().split())

    def test_there_is_one_command_and_no_word_to_know(self):
        import re

        text = self._text("skills", "pilot-assist", "SKILL.md")
        assert "/pilot-assist resume" not in text
        for name in ("skills/pilot-assist/SKILL.md", "docs/workflow.md", "docs/skills.md", "docs/README.md", "README.md",
                     "skills/precommit/modules/verify.md", "skills/precommit/references/readme-validation.md",
                     "skills/reviewer/modules/scored.md", "skills/learning/SKILL.md"):
            assert not re.search(r"pilot-assist[^\n]{0,30} auto`|`auto`|\*\*`auto`\*\*", (ROOT / name).read_text()), name

    def test_everything_is_asked_before_the_code_and_the_commit_is_not(self):
        text = self._text("skills", "pilot-assist", "SKILL.md")
        assert "Ask everything before the first line of code" in text
        assert "Commit when precommit is green, without asking" in text
        assert "Before a push" in text
        assert "changes the user had not committed" in text

    def test_the_page_on_the_other_skills_says_which_stops_a_run_skips(self):
        page = (ROOT / "skills" / "pilot-assist" / "modules" / "other-skills.md").read_text()
        row = {line.split("|")[1].strip(): line for line in page.splitlines() if line.startswith("|")}

        assert "steps 0, 7, 9 and 10 of each slab do not stop" in page
        assert "do not wait" in row["`debug_tool`"] and "Do not wait at Step 5" in row["`verify`"]
        assert "go-ahead for the commit, never for a push" in row["`precommit`"]
        assert "Read `modules/other-skills.md`" in self._text("skills", "pilot-assist", "SKILL.md").replace("First read", "Read")
        from skill_pull import get_module

        assert "During a run" in str(get_module("pilot-assist", "other-skills"))


class TestTheWrapper:
    def _runner(self, project, **more):
        from auto_continue import AutoContinue

        runner = AutoContinue(goal=TASK, max_budget=None, project_dir=project, **more)
        runner.session_count = 1
        return runner

    def test_it_types_the_one_command(self, project):
        assert self._runner(project)._build_prompt() == f"/pilot-assist {TASK}"

    def test_with_nobody_at_the_keyboard_the_session_is_told_so(self, project, monkeypatch):
        import auto_continue
        from pilot_assist_state import NOBODY_THERE, nobody_is_there

        seen = {}
        monkeypatch.setattr(auto_continue.subprocess, "run", lambda cmd, **kw: seen.update(kw["env"]) or subprocess.CompletedProcess(cmd, 0))
        self._runner(project, headless=True)._launch_session("x")
        assert seen["AGENT_TOOLKIT_UNATTENDED"] == "1"
        seen.clear()
        self._runner(project)._launch_session("x")
        assert "AGENT_TOOLKIT_UNATTENDED" not in seen

        assert not nobody_is_there()
        monkeypatch.setenv("AGENT_TOOLKIT_UNATTENDED", "1")
        assert nobody_is_there() and "log" in NOBODY_THERE

    def test_the_clean_up_never_deletes_then(self, project, monkeypatch):
        import pilot_assist_cleanup as cleanup

        (project / "old.md").write_text("x\n")
        cleanup.show(project)
        cleanup.note_answer(project, "yes")
        monkeypatch.setenv("AGENT_TOOLKIT_UNATTENDED", "1")
        assert cleanup.delete(project)[0] is False and (project / "old.md").is_file()


class TestLintLooksAtTheProjectOnly:
    def test_the_toolkits_own_files_are_left_out(self, tmp_path, monkeypatch):
        from gate import attest

        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        seen = []
        monkeypatch.setattr(attest, "run_command", lambda command, cwd, **_kw: seen.append(command) or attest.CheckResult("lint", True, ""))
        attest.detect_and_run_lint(tmp_path, {})
        assert seen[0][-3:] == [".", "--extend-exclude", ".agent-toolkit"]

    def test_with_the_real_program(self, tmp_path):
        from gate import attest

        if subprocess.run([sys.executable, "-m", "ruff", "--version"], capture_output=True).returncode:
            pytest.skip("ruff is not installed")
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        (tmp_path / ".agent-toolkit").mkdir()
        (tmp_path / ".agent-toolkit" / "a.py").write_text("import os\n")
        assert attest.detect_and_run_lint(tmp_path, {}).passed
        (tmp_path / "b.py").write_text("import os\n")
        assert not attest.detect_and_run_lint(tmp_path, {}).passed


class TestTheUsersOwnFileInTheLogsFolder:
    def test_it_is_left_alone_and_the_runs_handoff_gets_another_name(self, project):
        (project / "HANDOFF.md").write_text("my own handoff\n")
        logs = project / "pilot-assist-logs"
        logs.mkdir()
        (logs / "HANDOFF.md").write_text("my notes under logs\n")

        work_record.handle_prompt(project, f"/pilot-assist {TASK}")

        assert handoff.update(project) == Path("pilot-assist-logs/HANDOFF.pilot-assist.md")
        assert (logs / "HANDOFF.md").read_text() == "my notes under logs\n" and (project / "HANDOFF.md").read_text() == "my own handoff\n"
        assert TASK in (logs / "HANDOFF.pilot-assist.md").read_text()
        assert "HANDOFF.pilot-assist.md" not in _git(project, "status", "--porcelain", "-uall")
