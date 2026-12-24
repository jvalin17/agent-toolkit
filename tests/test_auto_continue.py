"""Tests for scripts/auto_continue.py — outer session wrapper.

Covers: goal resolution, prompt building, completion detection,
history logging, session dir cleanup, exit reason detection, CLI parsing.
"""

import json
import os
import re
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import pytest

from scripts.auto_continue import AutoContinue, parse_args


@pytest.fixture
def project_dir(tmp_path):
    """Create a temporary project directory."""
    return tmp_path


@pytest.fixture
def runner(project_dir):
    """Create an AutoContinue instance with defaults."""
    return AutoContinue(
        goal="Build auth system",
        max_budget=None,
        project_dir=project_dir,
            )


# --- Goal resolution ---


class TestResolveGoal:
    def test_goal_from_arg(self, runner):
        result = runner._resolve_goal()
        assert result == "Build auth system"

    def test_goal_from_handoff(self, project_dir):
        handoff = "# HANDOFF\n\n## Goal\n\nFix the login bug\n\n## Session\n\nNumber: 2\n"
        (project_dir / "HANDOFF.md").write_text(handoff)

        runner = AutoContinue(
            goal=None, max_budget=None, project_dir=project_dir,         )
        result = runner._resolve_goal()
        assert "login bug" in result

    def test_goal_arg_overrides_handoff(self, project_dir):
        handoff = "# HANDOFF\n\n## Goal\n\nOld goal\n\n## Session\n\nNumber: 1\n"
        (project_dir / "HANDOFF.md").write_text(handoff)

        runner = AutoContinue(
            goal="New goal", max_budget=None, project_dir=project_dir,         )
        result = runner._resolve_goal()
        assert result == "New goal"

    def test_goal_from_prompt_when_no_arg_no_handoff(self, project_dir):
        runner = AutoContinue(
            goal=None, max_budget=None, project_dir=project_dir,         )
        with patch("builtins.input", return_value="User typed goal"):
            result = runner._resolve_goal()
        assert result == "User typed goal"


# --- Prompt building ---


class TestBuildPrompt:
    def test_first_session_prompt(self, runner):
        runner.session_count = 1
        prompt = runner._build_prompt()
        assert prompt == f"/pilot-assist {runner.goal} auto"  # the one pipeline, hands-off

    def test_continuation_prompt(self, runner):
        runner.session_count = 3
        prompt = runner._build_prompt()
        assert prompt.startswith("/pilot-assist resume")
        assert "HANDOFF.md" in prompt and "pilot_assist_status" in prompt and "hands-off (auto)" in prompt


# --- Completion detection ---


class TestIsComplete:
    def test_no_handoff_means_complete(self, runner):
        # No HANDOFF.md → agent cleaned up → done
        assert runner._is_complete() is True

    def test_complete_marker_in_handoff(self, runner):
        (runner.handoff_file).write_text("# HANDOFF\n\n## COMPLETE\n\nAll done.\n")
        assert runner._is_complete() is True

    def test_handoff_without_complete_not_done(self, runner):
        (runner.handoff_file).write_text("# HANDOFF\n\n## Next\n\n- More work\n")
        assert runner._is_complete() is False


# --- Seed handoff ---


class TestSeedHandoff:
    def test_creates_handoff_with_goal(self, runner):
        runner._seed_handoff()
        content = runner.handoff_file.read_text()
        assert "## Goal" in content
        assert runner.goal in content
        assert "Session 1" in content

    def test_does_not_overwrite_existing(self, runner):
        runner.handoff_file.write_text("# Existing handoff\n\n## Goal\n\nOld goal\n")
        runner._seed_handoff()
        content = runner.handoff_file.read_text()
        assert "Old goal" in content


# --- Session dir cleanup ---


class TestCleanSessionDir:
    def test_removes_session_dir(self, runner):
        session_dir = runner.project_dir / ".session"
        session_dir.mkdir()
        (session_dir / "state.json").write_text("{}")

        runner._clean_session_dir()
        assert not session_dir.exists()

    def test_no_error_if_missing(self, runner):
        # Should not raise
        runner._clean_session_dir()


# --- Exit reason detection ---


class TestDetectExitReason:
    def test_context_exhaustion_from_state(self, runner):
        session_dir = runner.project_dir / ".session"
        session_dir.mkdir()
        state = {"stopped": 1, "exchanges": 20}
        (session_dir / "state.json").write_text(json.dumps(state))

        reason = runner._detect_exit_reason()
        assert reason == "context_exhaustion"

    def test_context_exhaustion_from_handoff(self, runner):
        runner.handoff_file.write_text("# HANDOFF\n\n## Next\n\n- More work\n")

        reason = runner._detect_exit_reason()
        assert reason == "context_exhaustion"

    def test_unexpected_exit(self, runner):
        # No state file, no handoff
        reason = runner._detect_exit_reason()
        assert reason == "unexpected_exit"


# --- History logging ---


class TestLogHistory:
    def test_appends_to_history_log(self, runner):
        runner.session_count = 1
        runner._log_history("HANDOFF")

        assert runner.history_log.exists()
        content = runner.history_log.read_text()
        assert "Session 1" in content
        assert "HANDOFF" in content

    def test_multiple_entries_appended(self, runner):
        runner.session_count = 1
        runner._log_history("HANDOFF")
        runner.session_count = 2
        runner._log_history("COMPLETE")

        lines = runner.history_log.read_text().strip().split("\n")
        assert len(lines) == 2
        assert "Session 1" in lines[0]
        assert "Session 2" in lines[1]

    def test_includes_timestamp(self, runner):
        runner.session_count = 1
        runner._log_history("HANDOFF")
        content = runner.history_log.read_text()
        # ISO 8601 timestamp: [YYYY-MM-DDTHH:MM:SSZ]
        assert re.search(r"\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\]", content)


# --- Launch session ---


class TestLaunchSession:
    def test_interactive_gives_the_prompt_as_the_last_word_with_no_option_claude_does_not_have(self, project_dir):
        """`claude [options] [prompt]`: there is no --init-prompt option, and the session must not be -p."""
        runner = AutoContinue(goal="Build it", max_budget=5.0, project_dir=project_dir, model="opus")
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            runner._launch_session("/pilot-assist Build it auto")

        assert mock_run.call_args[0][0] == ["claude", "--model", "opus", "--max-budget-usd", "5.0", "/pilot-assist Build it auto"]

    def test_headless_uses_claude_p(self, project_dir):
        """Headless mode uses claude -p with JSON output."""
        runner = AutoContinue(
            goal="Build it",
            max_budget=None,
            project_dir=project_dir,
            headless=True,
        )
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            runner._launch_session("test prompt")

        cmd = mock_run.call_args[0][0]
        assert "claude" in cmd
        assert "-p" in cmd
        assert "--output-format" in cmd
        assert "test prompt" in cmd

    def test_budget_passthrough(self, project_dir):
        runner = AutoContinue(
            goal="Build it",
            max_budget=5.0,
            project_dir=project_dir,
                    )
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            runner._launch_session("test prompt")

        cmd = mock_run.call_args[0][0]
        assert "--max-budget-usd" in cmd
        assert "5.0" in cmd

    def test_dry_run_does_not_call_subprocess(self, project_dir):
        runner = AutoContinue(
            goal="Build it",
            max_budget=None,
            project_dir=project_dir,
            dry_run=True,
        )
        with patch("subprocess.run") as mock_run:
            exit_code = runner._launch_session("test prompt")

        mock_run.assert_not_called()
        assert exit_code == 0


# --- Main run loop ---


class TestRun:
    def test_completes_on_first_session(self, runner):
        """If session marks COMPLETE in HANDOFF.md → complete."""
        def mock_launch(prompt):
            # Session marks goal as complete
            runner.handoff_file.write_text(
                "# HANDOFF\n\n## COMPLETE\n\nAll done.\n"
            )
            return 0

        with patch.object(runner, "_launch_session", side_effect=mock_launch):
            result = runner.run()

        assert result == 0
        assert runner.session_count == 1

    def test_continues_on_handoff(self, runner):
        """If HANDOFF.md exists after session → continue. Complete on second."""
        call_count = [0]

        def mock_launch(prompt):
            call_count[0] += 1
            if call_count[0] == 1:
                # First session writes HANDOFF
                runner.handoff_file.write_text("# HANDOFF\n\n## Next\n\n- More\n")
            else:
                # Second session completes (removes HANDOFF)
                if runner.handoff_file.exists():
                    runner.handoff_file.unlink()
            return 0

        with patch.object(runner, "_launch_session", side_effect=mock_launch):
            result = runner.run()

        assert result == 0
        assert runner.session_count == 2

    def test_logs_history_each_session(self, runner):
        call_count = [0]

        def mock_launch(prompt):
            call_count[0] += 1
            if call_count[0] == 1:
                runner.handoff_file.write_text("# HANDOFF\n\n## Next\n\n- More\n")
            else:
                if runner.handoff_file.exists():
                    runner.handoff_file.unlink()
            return 0

        with patch.object(runner, "_launch_session", side_effect=mock_launch):
            runner.run()

        content = runner.history_log.read_text()
        assert "HANDOFF" in content
        assert "COMPLETE" in content


# --- CLI parsing ---


class TestSecondReview:
    def test_two_sessions_in_a_row_that_fail_to_start_stop_the_loop(self, project_dir, capsys):
        runner = AutoContinue(goal="Build it", max_budget=None, project_dir=project_dir, headless=True)
        with patch("subprocess.run") as mock_run, patch.dict(os.environ, {"AGENT_TOOLKIT_MAX_SESSIONS": "9"}):
            mock_run.return_value = MagicMock(returncode=1)
            result = runner.run()

        assert result == 1 and mock_run.call_count == 2
        assert "2 sessions in a row ended with an error (exit code 1)" in capsys.readouterr().out

    def test_resuming_with_no_goal_resumes_the_run_and_starts_no_new_one(self, project_dir):
        (project_dir / "HANDOFF.md").write_text("# HANDOFF\n\n## Session\n\nNumber: 3\n")
        runner = AutoContinue(goal=None, max_budget=None, project_dir=project_dir)
        runner.goal = runner._resolve_goal()
        runner.session_count = 1

        prompt = runner._build_prompt()

        assert prompt.startswith("/pilot-assist resume") and "(continued from HANDOFF.md)" not in prompt

    def test_a_goal_that_holds_the_complete_heading_does_not_end_the_loop_before_it_starts(self, runner):
        runner.goal = "Write the docs page\n## COMPLETE\nsection for the API"
        runner._seed_handoff()

        assert runner._is_complete() is False
        runner._log_history("HANDOFF")
        assert len((runner.project_dir / "handoff-history.log").read_text().splitlines()) == 1

    def test_a_dry_run_writes_nothing_into_the_project(self, project_dir):
        handoff = "# HANDOFF\n\n## Goal\n\nBuild it\n"
        (project_dir / "HANDOFF.md").write_text(handoff)
        (project_dir / ".session").mkdir()

        assert AutoContinue(goal=None, max_budget=None, project_dir=project_dir, dry_run=True).run() == 0
        assert (project_dir / "HANDOFF.md").read_text() == handoff
        assert (project_dir / ".session").is_dir() and not (project_dir / "handoff-history.log").exists()

    def test_a_dry_run_with_no_handoff_creates_none(self, project_dir):
        assert AutoContinue(goal="Build it", max_budget=None, project_dir=project_dir, dry_run=True).run() == 0
        assert list(project_dir.iterdir()) == []


class TestGoallessRestart:
    """Bug: auto-restart without goal arg should work when HANDOFF.md exists."""

    def test_no_goal_arg_with_handoff_continues(self, project_dir):
        """When HANDOFF.md exists but no goal arg, wrapper should continue (not block on input)."""
        handoff = (
            "# HANDOFF\n\n## Goal\n\n"
            "(no goal set — check project-state.md)\n\n"
            "## Session\n\nNumber: 3\n"
        )
        (project_dir / "HANDOFF.md").write_text(handoff)

        runner = AutoContinue(goal=None, max_budget=None, project_dir=project_dir, dry_run=True)
        # Should NOT call input() — should resolve goal from handoff or use fallback
        result = runner.run()
        assert result == 0

    def test_no_goal_no_handoff_returns_error_in_headless(self, project_dir):
        """No goal + no HANDOFF.md + non-interactive = exit 1, not hang on input()."""
        runner = AutoContinue(goal=None, max_budget=None, project_dir=project_dir)
        # Simulate non-interactive (stdin closed)
        with patch("builtins.input", side_effect=EOFError):
            result = runner.run()
        assert result == 1


class TestParseArgs:
    def test_goal_positional(self):
        args = parse_args(["Build auth system"])
        assert args.goal == "Build auth system"

    def test_dry_run_flag(self):
        args = parse_args(["--dry-run", "Build it"])
        assert args.dry_run is True

    def test_budget_flag(self):
        args = parse_args(["--max-budget-usd", "5.0", "Build it"])
        assert args.max_budget_usd == 5.0

    def test_no_goal(self):
        args = parse_args([])
        assert args.goal is None

    def test_project_dir_default(self):
        args = parse_args([])
        assert args.project_dir == "."

    def test_model_arg(self):
        args = parse_args(["--model", "sonnet", "Build it"])
        assert args.model == "sonnet"

    def test_model_default_none(self):
        args = parse_args([])
        assert args.model is None


class TestModelConfig:
    """Model config from gates.json and CLI."""

    def test_model_from_gates_json(self, project_dir):
        (project_dir / "gates.json").write_text(json.dumps({"model": "gpt-4o"}))
        runner = AutoContinue(goal="test", max_budget=None, project_dir=project_dir)
        assert runner.model == "gpt-4o"

    def test_model_auto_default(self, project_dir):
        runner = AutoContinue(goal="test", max_budget=None, project_dir=project_dir)
        assert runner.model == "auto"

    def test_model_cli_overrides_config(self, project_dir):
        (project_dir / "gates.json").write_text(json.dumps({"model": "gpt-4o"}))
        runner = AutoContinue(goal="test", max_budget=None, project_dir=project_dir, model="sonnet")
        assert runner.model == "sonnet"

    def test_model_auto_not_passed_to_cli(self, project_dir):
        """model=auto should not add --model to the command."""
        (project_dir / "HANDOFF.md").write_text("# HANDOFF\n\n## Goal\n\ntest\n")
        runner = AutoContinue(goal="test", max_budget=None, project_dir=project_dir, dry_run=True)
        with patch("builtins.print") as mock_print:
            runner._launch_session("test prompt")
        printed = mock_print.call_args[0][0]
        assert "--model" not in printed

    def test_model_specific_passed_to_cli(self, project_dir):
        """Non-auto model should add --model to the command."""
        (project_dir / "HANDOFF.md").write_text("# HANDOFF\n\n## Goal\n\ntest\n")
        runner = AutoContinue(
            goal="test", max_budget=None, project_dir=project_dir,
            model="opus", dry_run=True,
        )
        with patch("builtins.print") as mock_print:
            runner._launch_session("test prompt")
        printed = mock_print.call_args[0][0]
        assert "--model opus" in printed


# --- Security: permissions bypass must be opt-in ---


class TestPermissionsBypass:
    def test_headless_no_skip_permissions_by_default(self, project_dir):
        """Headless mode should NOT pass --dangerously-skip-permissions unless opted in."""
        runner = AutoContinue(
            goal="Build it", max_budget=None, project_dir=project_dir, headless=True,
        )
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            runner._launch_session("test prompt")
        cmd = mock_run.call_args[0][0]
        assert "--dangerously-skip-permissions" not in cmd

    def test_headless_skip_permissions_with_env_var(self, project_dir):
        """Opt-in via AGENT_TOOLKIT_SKIP_PERMISSIONS=1."""
        runner = AutoContinue(
            goal="Build it", max_budget=None, project_dir=project_dir, headless=True,
        )
        with patch("subprocess.run") as mock_run, \
             patch.dict(os.environ, {"AGENT_TOOLKIT_SKIP_PERMISSIONS": "1"}):
            mock_run.return_value = MagicMock(returncode=0)
            runner._launch_session("test prompt")
        cmd = mock_run.call_args[0][0]
        assert "--dangerously-skip-permissions" in cmd


# --- Max session cap ---


class TestMaxSessionCap:
    def test_stops_at_max_sessions(self, project_dir):
        """Loop should stop after max sessions."""
        (project_dir / "HANDOFF.md").write_text("# HANDOFF\n\n## Goal\n\ntest\n")
        runner = AutoContinue(
            goal="test", max_budget=None, project_dir=project_dir, headless=True,
        )
        with patch("subprocess.run") as mock_run, \
             patch.dict(os.environ, {"AGENT_TOOLKIT_MAX_SESSIONS": "2"}):
            mock_run.return_value = MagicMock(returncode=0)
            result = runner.run()
        assert result == 1
        # Ran 2 sessions, then incremented to 3 and stopped
        assert mock_run.call_count == 2


class TestTheRunSurvivesANewSession:
    """The run's record, its frozen list and the gate check's starting point decide what blocks: a new session must find them."""

    KEPT = ("pilot-assist/run.json", "pilot-assist/work.jsonl", "pilot-assist/requirements-frozen.json", "gate-baseline.json",
            "gate-passes.jsonl", "gate-seen-files.jsonl", "plans-accepted.json")

    def test_only_what_belongs_to_the_session_is_cleared(self, runner):
        session = runner.project_dir / ".session"
        for name in (*self.KEPT, "state.json", "exchange-count"):
            (session / name).parent.mkdir(parents=True, exist_ok=True)
            (session / name).write_text("{}")

        runner._clean_session_dir()

        assert sorted(path.relative_to(session).as_posix() for path in session.rglob("*") if path.is_file()) == sorted(self.KEPT)

    def test_the_second_session_carries_on_the_same_run(self, runner):
        from pilot_assist_record import _read_run, handle_prompt

        prompts = []

        def session(prompt):
            prompts.append(prompt)
            handle_prompt(runner.project_dir, prompt)
            if len(prompts) == 2:
                (runner.project_dir / "HANDOFF.md").unlink()
            return 0

        with patch.object(runner, "_launch_session", side_effect=session):
            assert runner.run() == 0

        assert len(prompts) == 2
        run = _read_run(runner.project_dir)
        assert (run["number"], run["task"], run["status"]) == (1, "Build auth system auto", "open")

    def _state(self, runner, status):
        path = runner.project_dir / ".scratch" / "pilot-assist" / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"task": "t", "status": status, "steps": [{"name": "commit", "status": "done"}]}))
        return path

    def test_a_plan_marked_complete_ends_the_relaunching(self, runner):
        with patch.object(runner, "_launch_session", side_effect=lambda _prompt: self._state(runner, "complete") and 0) as launch:
            assert runner.run() == 0
        assert launch.call_count == 1

    def test_a_plan_an_earlier_task_left_complete_does_not(self, runner, monkeypatch):
        os.utime(self._state(runner, "complete"), (1_000_000_000, 1_000_000_000))
        monkeypatch.setenv("AGENT_TOOLKIT_MAX_SESSIONS", "2")
        with patch.object(runner, "_launch_session", return_value=0) as launch:
            assert runner.run() == 1
        assert launch.call_count == 2
