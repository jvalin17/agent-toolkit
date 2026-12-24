"""Tests for hooks/session_init.py — SessionStart hook replacement.

Covers: scan_project_files, init_session_state, check_hook_integrity,
detect_continuation, build_context, main (JSON output).
"""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Add hooks/ to path so session_monitor's sibling imports resolve
sys.path.insert(0, str(Path(__file__).parent.parent / "hooks"))
from hooks.session_init import (
    build_context,
    check_hook_integrity,
    clear_stale_gates,
    detect_continuation,
    load_session_config,
    init_session_state,
    main,
    scan_project_files,
)


@pytest.fixture
def project_dir(tmp_path):
    """Create a temporary project directory with common files."""
    return tmp_path


# --- scan_project_files ---


class TestScanProjectFiles:
    def test_priority_files_listed_first(self, project_dir):
        (project_dir / "HANDOFF.md").write_text("# Handoff")
        (project_dir / "project-state.md").write_text("# State")
        (project_dir / "random.md").write_text("# Random")

        files, _ = scan_project_files(project_dir)
        # Priority files should appear before non-priority
        priority_entries = [e for e in files if "PRIORITY" in e]
        assert len(priority_entries) == 2
        assert "HANDOFF.md" in priority_entries[0]
        assert "project-state.md" in priority_entries[1]

    def test_requirements_and_architecture_dirs(self, project_dir):
        req_dir = project_dir / "requirements"
        req_dir.mkdir()
        (req_dir / "auth.md").write_text("# Auth")
        arch_dir = project_dir / "architecture"
        arch_dir.mkdir()
        (arch_dir / "system.md").write_text("# System")

        files, _ = scan_project_files(project_dir)
        assert any("requirements/auth.md" in e for e in files)
        assert any("architecture/system.md" in e for e in files)

    def test_reports_counted_not_listed(self, project_dir):
        reports_dir = project_dir / "reports" / "evaluate"
        reports_dir.mkdir(parents=True)
        (reports_dir / "report1.md").write_text("# R1")
        (reports_dir / "report2.md").write_text("# R2")

        files, report_count = scan_project_files(project_dir)
        # Reports should be counted but not individually listed
        assert report_count == 2
        assert not any("report1.md" in e for e in files)

    def test_readme_excluded(self, project_dir):
        (project_dir / "README.md").write_text("# README")
        (project_dir / "proposal.md").write_text("# Proposal")

        result_files, _ = scan_project_files(project_dir)
        assert not any("README.md" in e for e in result_files)
        assert any("proposal.md" in e for e in result_files)

    def test_empty_directory(self, project_dir):
        result_files, report_count = scan_project_files(project_dir)
        assert result_files == []
        assert report_count == 0

    def test_claude_md_is_priority(self, project_dir):
        (project_dir / "CLAUDE.md").write_text("# Claude")

        result_files, _ = scan_project_files(project_dir)
        priority = [e for e in result_files if "PRIORITY" in e]
        assert any("CLAUDE.md" in e for e in priority)

    def test_decisions_md_is_priority(self, project_dir):
        (project_dir / "DECISIONS.md").write_text("# Decisions")

        result_files, _ = scan_project_files(project_dir)
        priority = [e for e in result_files if "PRIORITY" in e]
        assert any("DECISIONS.md" in e for e in priority)


# --- init_session_state ---


class TestInitSessionState:
    def test_creates_state_json(self, project_dir):
        session_dir = project_dir / ".session"
        init_session_state(session_dir)

        state_file = session_dir / "state.json"
        assert state_file.exists()

        data = json.loads(state_file.read_text())
        assert data["exchanges"] == 0
        assert data["tool_calls"] == 0
        assert data["cumulative_output_bytes"] == 0
        assert data["compactions"] == 0
        assert data["warned"] is False
        assert data["stopped"] == 0
        assert data["stop_at_tool_call"] == 0
        assert "session_start" in data

    def test_creates_session_directory(self, project_dir):
        session_dir = project_dir / ".session"
        assert not session_dir.exists()

        init_session_state(session_dir)
        assert session_dir.is_dir()

    def test_overwrites_existing_state(self, project_dir):
        session_dir = project_dir / ".session"
        session_dir.mkdir()
        (session_dir / "state.json").write_text('{"exchanges": 99}')

        init_session_state(session_dir)
        data = json.loads((session_dir / "state.json").read_text())
        assert data["exchanges"] == 0


# --- check_hook_integrity ---


def _write_required_hooks(hooks_dir: Path) -> None:
    hooks_dir.mkdir(parents=True, exist_ok=True)
    for hook in (
        "gate_hook.py", "skill_passed.py", "gate_cleanup.py",
        "route_to_skill.py", "session_init.py", "session_monitor.py",
        "tdd_enforce.py",
    ):
        (hooks_dir / hook).write_text("# hook")


def _registered_settings() -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {"hooks": [{"command": "python3 /tk/hooks/gate_hook.py"}]},
                {"hooks": [{"command": "python3 /tk/hooks/session_monitor.py"}]},
            ],
            "PostToolUse": [
                {"hooks": [{"command": "python3 /tk/hooks/skill_passed.py"}]},
            ],
        }
    }


class TestCheckHookIntegrity:
    def test_no_warnings_when_toolkit_hooks_and_settings_ok(
        self, project_dir, tmp_path
    ):
        hooks_dir = tmp_path / "toolkit-hooks"
        _write_required_hooks(hooks_dir)
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(json.dumps(_registered_settings()))

        with patch(
            "hooks.session_init.resolve_toolkit_hooks_dir",
            return_value=hooks_dir,
        ):
            warnings = check_hook_integrity(project_dir, settings_path=settings_file)

        assert warnings == []

    def test_missing_toolkit_hook_reported(self, project_dir, tmp_path):
        hooks_dir = tmp_path / "toolkit-hooks"
        hooks_dir.mkdir()
        (hooks_dir / "gate_hook.py").write_text("# only one")

        with patch(
            "hooks.session_init.resolve_toolkit_hooks_dir",
            return_value=hooks_dir,
        ):
            warnings = check_hook_integrity(project_dir, settings_path=None)

        assert any("MISSING toolkit hook" in w for w in warnings)

    def test_python_hooks_skip_executable_check(self, project_dir, tmp_path):
        hooks_dir = tmp_path / "toolkit-hooks"
        _write_required_hooks(hooks_dir)
        for hook in hooks_dir.glob("*.py"):
            hook.chmod(0o644)

        settings_file = tmp_path / "settings.json"
        settings_file.write_text(json.dumps(_registered_settings()))

        with patch(
            "hooks.session_init.resolve_toolkit_hooks_dir",
            return_value=hooks_dir,
        ):
            warnings = check_hook_integrity(project_dir, settings_path=settings_file)

        assert not any("NOT EXECUTABLE" in w for w in warnings)

    def test_settings_missing_hook_registration(self, project_dir, tmp_path):
        hooks_dir = tmp_path / "toolkit-hooks"
        _write_required_hooks(hooks_dir)
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(json.dumps({"hooks": {}}))

        with patch(
            "hooks.session_init.resolve_toolkit_hooks_dir",
            return_value=hooks_dir,
        ):
            warnings = check_hook_integrity(project_dir, settings_path=settings_file)

        assert any("NOT REGISTERED" in w for w in warnings)

    def test_settings_with_hooks_registered(self, project_dir, tmp_path):
        hooks_dir = tmp_path / "toolkit-hooks"
        _write_required_hooks(hooks_dir)
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(json.dumps(_registered_settings()))

        with patch(
            "hooks.session_init.resolve_toolkit_hooks_dir",
            return_value=hooks_dir,
        ):
            warnings = check_hook_integrity(project_dir, settings_path=settings_file)

        registration_warnings = [w for w in warnings if "NOT REGISTERED" in w]
        assert registration_warnings == []

    def test_user_project_without_hooks_dir_is_not_false_missing(
        self, project_dir, tmp_path
    ):
        """Regression: do not warn about project_dir/hooks/ — hooks live in toolkit."""
        hooks_dir = tmp_path / "toolkit-hooks"
        _write_required_hooks(hooks_dir)
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(json.dumps(_registered_settings()))
        assert not (project_dir / "hooks").exists()

        with patch(
            "hooks.session_init.resolve_toolkit_hooks_dir",
            return_value=hooks_dir,
        ):
            warnings = check_hook_integrity(project_dir, settings_path=settings_file)

        assert warnings == []


# --- detect_continuation ---


class TestDetectContinuation:
    def test_no_handoff_file(self, project_dir):
        is_continuation, goal, session_number = detect_continuation(project_dir)
        assert is_continuation is False
        assert goal == ""
        assert session_number == 0

    def test_handoff_with_goal(self, project_dir):
        handoff = """# HANDOFF

## Goal

Build auth system with token refresh

## Session

Number: 3
Previous sessions: 2

## Done

- [x] Token storage
"""
        (project_dir / "HANDOFF.md").write_text(handoff)

        is_continuation, goal, session_number = detect_continuation(project_dir)
        assert is_continuation is True
        assert "auth system" in goal
        assert session_number == 3

    def test_handoff_without_goal_section(self, project_dir):
        handoff = """# HANDOFF

## Done

- [x] Something
"""
        (project_dir / "HANDOFF.md").write_text(handoff)

        is_continuation, goal, session_number = detect_continuation(project_dir)
        assert is_continuation is True
        assert goal == ""
        assert session_number == 0

    def test_handoff_with_complete_marker(self, project_dir):
        handoff = """# HANDOFF

## COMPLETE

All tasks done.
"""
        (project_dir / "HANDOFF.md").write_text(handoff)

        is_continuation, goal, session_number = detect_continuation(project_dir)
        # COMPLETE marker means nothing to continue
        assert is_continuation is False

    def test_session_number_parsing(self, project_dir):
        handoff = """# HANDOFF

## Goal

Fix bugs

## Session

Number: 7
Previous sessions: 6
"""
        (project_dir / "HANDOFF.md").write_text(handoff)

        _, _, session_number = detect_continuation(project_dir)
        assert session_number == 7


# --- load_session_config ---


class TestLoadSessionConfig:
    def test_reads_mode_from_gates_json(self, project_dir):
        """load_session_config reads the 'mode' field from gates.json."""
        gates = {"gate_mode": "legacy", "mode": "safe"}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        config = load_session_config(project_dir)
        assert config["mode"] == "safe"

    def test_missing_mode_field_returns_default(self, project_dir):
        """If gates.json has no 'mode' field, default to 'default'."""
        gates = {"gate_mode": "legacy"}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        config = load_session_config(project_dir)
        assert config["mode"] == "default"

    def test_missing_gates_json_returns_defaults(self, project_dir):
        """If gates.json doesn't exist, return defaults."""
        config = load_session_config(project_dir)
        assert config["mode"] == "default"
        assert config["compact_at_minutes"] == 70
        assert config["max_session_minutes"] == 200
        assert config["skill_routing"] is True
        assert config["model"] == "auto"
        assert config["report_protect"] is True

    def test_report_protect_defaults_true_when_missing(self, project_dir):
        gates = {"gate_mode": "legacy"}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        config = load_session_config(project_dir)
        assert config["report_protect"] is True

    def test_report_protect_env_cannot_switch_off(self, project_dir):
        """A planted env var must not disable report protection for the session."""
        gates = {"report_protect": True}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        with patch.dict(os.environ, {"AGENT_TOOLKIT_REPORT_PROTECT": "false"}):
            config = load_session_config(project_dir)
        assert config["report_protect"] is True

    def test_report_protect_env_can_switch_on(self, project_dir):
        gates = {"report_protect": False}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        with patch.dict(os.environ, {"AGENT_TOOLKIT_REPORT_PROTECT": "true"}):
            config = load_session_config(project_dir)
        assert config["report_protect"] is True

    def test_env_var_overrides_gates_json(self, project_dir):
        """AGENT_TOOLKIT_MODE env var overrides gates.json."""
        gates = {"mode": "minimal"}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        with patch.dict(os.environ, {"AGENT_TOOLKIT_MODE": "safe"}):
            config = load_session_config(project_dir)
        assert config["mode"] == "safe"

    def test_max_session_minutes_from_config(self, project_dir):
        """max_session_minutes is read from gates.json."""
        gates = {"max_session_minutes": 45}
        (project_dir / "gates.json").write_text(json.dumps(gates))

        config = load_session_config(project_dir)
        assert config["max_session_minutes"] == 45

    def test_all_fields_from_config(self, project_dir):
        """All config fields are read from gates.json."""
        gates = {
            "mode": "safe",
            "max_session_minutes": 30,
            "skill_routing": False,
            "continue": True,
            "model": "gpt-4o",
        }
        (project_dir / "gates.json").write_text(json.dumps(gates))

        config = load_session_config(project_dir)
        assert config["mode"] == "safe"
        assert config["max_session_minutes"] == 30
        assert config["skill_routing"] is False
        assert config["continue"] is True
        assert config["model"] == "gpt-4o"


# --- build_context ---


class TestBuildContext:
    def test_includes_mandatory_rules(self):
        context = build_context(
            files=["- HANDOFF.md (PRIORITY — read this first)"],
            report_count=0,
            warnings=[],
            continuation=None,
        )
        assert "MANDATORY RULES" in context
        assert "AGENT TOOLKIT ACTIVE" in context
        assert "G-SESSION-1" in context

    def test_includes_file_list(self):
        files = [
            "- HANDOFF.md (PRIORITY — read this first)",
            "- requirements/auth.md",
        ]
        context = build_context(files=files, report_count=0, warnings=[], continuation=None)
        assert "HANDOFF.md" in context
        assert "requirements/auth.md" in context

    def test_includes_report_count(self):
        context = build_context(
            files=["- HANDOFF.md (PRIORITY — read this first)"],
            report_count=5,
            warnings=[],
            continuation=None,
        )
        assert "5 report(s)" in context

    def test_includes_warnings(self):
        warnings = ["MISSING hook: gate.sh", "NOT EXECUTABLE: tdd-enforce.sh"]
        context = build_context(files=[], report_count=0, warnings=warnings, continuation=None)
        assert "HARNESS INTEGRITY WARNINGS" in context
        assert "MISSING hook: gate.sh" in context

    def test_includes_continuation_context(self):
        continuation = {
            "goal": "Build auth system",
            "session_number": 3,
        }
        context = build_context(
            files=["- HANDOFF.md (PRIORITY — read this first)"],
            report_count=0,
            warnings=[],
            continuation=continuation,
        )
        assert "CONTINUATION SESSION" in context
        assert "session 3" in context.lower() or "Session 3" in context
        assert "Build auth system" in context

    def test_no_files_message(self):
        context = build_context(files=[], report_count=0, warnings=[], continuation=None)
        assert "No project .md files found" in context

    def test_available_skills_listed(self):
        context = build_context(files=[], report_count=0, warnings=[], continuation=None)
        assert "/requirements" in context
        assert "/precommit" in context


# --- clear_stale_gates ---


class TestClearStaleGates:
    def test_clears_gate_files(self, project_dir):
        gates_dir = project_dir / ".gates"
        gates_dir.mkdir()
        (gates_dir / "impl.gate").write_text("locked")
        (gates_dir / "debug.gate").write_text("locked")

        warnings = clear_stale_gates(project_dir)
        assert not gates_dir.exists() or len(list(gates_dir.iterdir())) == 0
        assert any("2 files" in w for w in warnings)

    def test_no_gates_dir(self, project_dir):
        warnings = clear_stale_gates(project_dir)
        assert warnings == []

    def test_empty_gates_dir(self, project_dir):
        gates_dir = project_dir / ".gates"
        gates_dir.mkdir()

        warnings = clear_stale_gates(project_dir)
        assert warnings == []


# --- main (JSON output) ---


class TestMain:
    @pytest.fixture(autouse=True)
    def _no_real_update(self, monkeypatch):
        """main() starts the toolkit's update, which syncs the install into the developer's real
        ~/.claude/settings.json and points it at whichever checkout the suite runs from."""
        self.update_calls = []
        monkeypatch.setattr("hooks.session_init.run_toolkit_update", lambda: self.update_calls.append("update"))

    def test_session_start_asks_for_one_update(self, project_dir):
        with patch("hooks.session_init.get_project_dir", return_value=project_dir):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps({"hook_event_name": "SessionStart"})
                with patch("sys.stdout"):
                    with patch("hooks.session_init.get_settings_path", return_value=None):
                        main()

        assert self.update_calls == ["update"]

    def test_outputs_valid_json(self, project_dir):
        """main() should output valid SessionStart JSON."""
        with patch("hooks.session_init.get_project_dir", return_value=project_dir):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps({
                    "hook_event_name": "SessionStart",
                })
                with patch("sys.stdout") as mock_stdout:
                    written = []
                    mock_stdout.write = lambda s: written.append(s)
                    mock_stdout.flush = lambda: None

                    with patch("hooks.session_init.get_settings_path", return_value=None):
                        exit_code = main()

        assert exit_code == 0
        output = "".join(written)
        data = json.loads(output)
        assert "hookSpecificOutput" in data
        assert data["hookSpecificOutput"]["hookEventName"] == "SessionStart"
        assert "additionalContext" in data["hookSpecificOutput"]

    def test_initializes_state_file(self, project_dir):
        """main() should create .session/state.json."""
        with patch("hooks.session_init.get_project_dir", return_value=project_dir):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps({
                    "hook_event_name": "SessionStart",
                })
                with patch("sys.stdout") as mock_stdout:
                    mock_stdout.write = lambda s: None
                    mock_stdout.flush = lambda: None

                    with patch("hooks.session_init.get_settings_path", return_value=None):
                        main()

        state_file = project_dir / ".session" / "state.json"
        assert state_file.exists()
        data = json.loads(state_file.read_text())
        assert data["exchanges"] == 0

    def test_mode_shown_in_config_summary(self):
        """build_context includes mode name in config summary."""
        context = build_context(
            files=["- HANDOFF.md (PRIORITY — read this first)"],
            report_count=0,
            warnings=[],
            continuation=None,
            session_config={"mode": "safe"},
        )
        assert "mode=safe" in context

    def test_continuation_context_injected(self, project_dir):
        """When HANDOFF.md exists with a goal, continuation context appears."""
        handoff = "# HANDOFF\n\n## Goal\n\nBuild the widget\n\n## Session\n\nNumber: 2\n"
        (project_dir / "HANDOFF.md").write_text(handoff)

        with patch("hooks.session_init.get_project_dir", return_value=project_dir):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps({
                    "hook_event_name": "SessionStart",
                })
                with patch("sys.stdout") as mock_stdout:
                    written = []
                    mock_stdout.write = lambda s: written.append(s)
                    mock_stdout.flush = lambda: None

                    with patch("hooks.session_init.get_settings_path", return_value=None):
                        main()

        output = "".join(written)
        data = json.loads(output)
        context = data["hookSpecificOutput"]["additionalContext"]
        assert "CONTINUATION SESSION" in context
        assert "Build the widget" in context


# --- Role integration ---


class TestBuildContextWithRoles:
    def test_role_context_included_when_provided(self):
        context = build_context(
            files=["- project-state.md (PRIORITY — read this first)"],
            report_count=0,
            warnings=[],
            continuation=None,
            role_context="ACTIVE ROLES: backend, frontend\n\n## Manager Principles\n\n1. QUALITY",
        )
        assert "ACTIVE ROLES: backend, frontend" in context
        assert "QUALITY" in context

    def test_no_role_context_when_none(self):
        context = build_context(
            files=["- project-state.md (PRIORITY — read this first)"],
            report_count=0,
            warnings=[],
            continuation=None,
            role_context=None,
        )
        assert "ACTIVE ROLES" not in context

    def test_no_role_context_when_empty(self):
        context = build_context(
            files=[],
            report_count=0,
            warnings=[],
            continuation=None,
            role_context="",
        )
        assert "ACTIVE ROLES" not in context

    def test_role_context_appears_after_config(self):
        context = build_context(
            files=["- project-state.md (PRIORITY — read this first)"],
            report_count=0,
            warnings=[],
            continuation=None,
            session_config={"tdd": True, "skill_routing": True,
                            "compact_at_minutes": 70, "max_session_minutes": 200,
                            "model": "auto", "gate_protect": True,
                            "report_protect": True},
            role_context="ACTIVE ROLES: backend",
        )
        config_pos = context.find("Config:")
        role_pos = context.find("ACTIVE ROLES:")
        assert config_pos < role_pos


class TestGateCommandWarnings:
    """Session start says so when gates.json holds a command the gate refuses."""

    def test_refused_lint_command_is_warned(self, tmp_path):
        from session_init import check_gate_commands

        (tmp_path / "gates.json").write_text(
            json.dumps({"mode": "safe", "lint_command": "echo 'lint: pre-existing'"})
        )
        warnings = check_gate_commands(tmp_path)
        assert len(warnings) == 1
        assert "lint_command" in warnings[0]
        assert "agent-toolkit-setup --lint-command" in warnings[0]

    def test_trusted_commands_and_missing_config_are_quiet(self, tmp_path):
        from session_init import check_gate_commands

        assert check_gate_commands(tmp_path) == []
        (tmp_path / "gates.json").write_text(json.dumps({"lint_command": "ruff check ."}))
        assert check_gate_commands(tmp_path) == []


class TestModeNameWarning:
    def test_a_misspelt_mode_is_reported_at_session_start(self, tmp_path):
        from session_init import check_mode_name

        (tmp_path / "gates.json").write_text(json.dumps({"mode": "saef"}))

        warnings = check_mode_name(tmp_path)

        assert len(warnings) == 1
        assert "'saef'" in warnings[0] and "enforcing 'safe'" in warnings[0]
        assert "tell the user" in warnings[0]

    def test_a_valid_mode_and_a_missing_file_say_nothing(self, tmp_path):
        from session_init import check_mode_name

        assert check_mode_name(tmp_path) == []
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "standard"}))
        assert check_mode_name(tmp_path) == []

    def test_the_session_config_carries_the_enforced_mode(self, tmp_path, monkeypatch):
        from session_init import load_session_config

        monkeypatch.delenv("AGENT_TOOLKIT_MODE", raising=False)
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "saef"}))

        assert load_session_config(tmp_path)["mode"] == "safe"


class TestSessionStartCarriesTheSettingsWarnings:
    def test_a_misspelt_mode_reaches_the_session_start_output(self, tmp_path, monkeypatch, capsys):
        """Through main(), so the warning cannot be dropped from the wiring unnoticed."""
        import io

        import session_init

        (tmp_path / "gates.json").write_text(json.dumps({"mode": "saef"}))
        monkeypatch.delenv("AGENT_TOOLKIT_MODE", raising=False)
        monkeypatch.setattr(session_init, "get_project_dir", lambda: tmp_path)
        monkeypatch.setattr(session_init, "get_settings_path", lambda: tmp_path / "settings.json")
        monkeypatch.setattr(session_init, "run_toolkit_update", lambda: None)
        monkeypatch.setattr(session_init, "check_double_install", lambda: ["agent-toolkit is installed twice"])
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))

        assert session_init.main() == 0

        context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
        assert "'saef'" in context and "enforcing 'safe'" in context
        assert "installed twice" in context

    def test_the_double_install_check_never_raises(self, monkeypatch):
        import session_init

        monkeypatch.setattr(session_init, "toolkit_root", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

        assert session_init.check_double_install() == []


class TestAFileAKilledCheckLeftBroken:
    """The test check breaks a line for a moment. Killed the hard way, it cannot put it back; the next session does."""

    GOOD, BROKEN = b"def fee(total):\n    return total >= 50\n", b"def fee(total):\n    return total < 50\n"

    def _start(self, project, monkeypatch, capsys):
        import io

        import session_init

        monkeypatch.setattr(session_init, "get_project_dir", lambda: project)
        monkeypatch.setattr(session_init, "get_settings_path", lambda: project / "settings.json")
        monkeypatch.setattr(session_init, "run_toolkit_update", lambda: None)
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        assert session_init.main() == 0
        return json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]

    def _left_by(self, project, pid):
        import pilot_assist_test_check as test_check

        (project / "fees.py").write_bytes(self.BROKEN)
        note = project / test_check.RESTORE_RELATIVE
        test_check._write_note(note, "fees.py", self.GOOD, self.BROKEN)
        note.write_text(json.dumps({**json.loads(note.read_text()), "pid": pid, "since": test_check._began(pid)}))

    def test_it_is_put_back_and_said(self, tmp_path, monkeypatch, capsys):
        import subprocess

        gone = subprocess.Popen(["true"])
        gone.wait()
        self._left_by(tmp_path, gone.pid)

        said = self._start(tmp_path, monkeypatch, capsys)

        assert (tmp_path / "fees.py").read_bytes() == self.GOOD
        assert "put back as it was" in said

    def test_a_check_that_is_still_working_in_another_session_is_not_disturbed(self, tmp_path, monkeypatch, capsys):
        self._left_by(tmp_path, os.getppid())

        said = self._start(tmp_path, monkeypatch, capsys)

        assert (tmp_path / "fees.py").read_bytes() == self.BROKEN
        assert "put back as it was" not in said


class TestLongPriorityFilesAreFlagged:
    """A priority file is read at every session start, so a long one is paid for every time."""

    def test_scan_project_files_flags_a_priority_file_over_the_size_limit(self, tmp_path):
        from session_init import PRIORITY_FILE_MAX_CHARS, scan_project_files

        (tmp_path / "HANDOFF.md").write_text("## Shipped in March\n" + "- invoice export fixed\n" * 900)
        (tmp_path / "project-state.md").write_text("## In progress\n- refund flow\n")
        files, _ = scan_project_files(tmp_path)

        assert PRIORITY_FILE_MAX_CHARS == 12_000
        assert files[0].startswith("- HANDOFF.md (PRIORITY — read this first)")
        assert "20,720 characters" in files[0]
        assert "archive/" in files[0]
        assert files[1] == "- project-state.md (PRIORITY — read this first)"

    def test_scan_project_files_leaves_a_file_at_the_limit_alone(self, tmp_path):
        from session_init import scan_project_files

        (tmp_path / "HANDOFF.md").write_text("x" * 12_000)
        files, _ = scan_project_files(tmp_path)

        assert files == ["- HANDOFF.md (PRIORITY — read this first)"]
