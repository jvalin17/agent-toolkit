"""Tests for scripts/setup_modes.py — interactive setup wizard and CLI presets."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "hooks"))
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from setup_modes import (
    PRESETS,
    SETTINGS,
    apply_preset,
    apply_overrides,
    show_status,
    write_config,
    parse_args,
)


@pytest.fixture
def project_dir(tmp_path):
    return tmp_path


class TestPresets:
    """Preset mappings produce valid gates.json configs."""

    def test_all_presets_exist(self):
        assert set(PRESETS.keys()) == {"quick", "balanced", "guarded", "lockdown"}

    def test_quick_uses_minimal_mode(self):
        assert PRESETS["quick"]["mode"] == "minimal"
        assert PRESETS["quick"]["skill_routing"] is False

    def test_balanced_uses_default_mode(self):
        assert PRESETS["balanced"]["mode"] == "default"
        assert PRESETS["balanced"]["skill_routing"] is True

    def test_guarded_uses_standard_mode(self):
        assert PRESETS["guarded"]["mode"] == "standard"

    def test_lockdown_uses_safe_mode(self):
        assert PRESETS["lockdown"]["mode"] == "safe"
        assert PRESETS["lockdown"]["max_session_minutes"] == 70

    def test_all_presets_have_all_settings(self):
        setting_keys = {s["key"] for s in SETTINGS}
        for name, preset in PRESETS.items():
            for key in setting_keys:
                assert key in preset, f"Preset '{name}' missing key '{key}'"


class TestApplyPreset:
    """apply_preset writes correct gates.json."""

    def test_writes_gates_json(self, project_dir):
        apply_preset("quick", project_dir)
        gates_path = project_dir / "gates.json"
        assert gates_path.is_file()
        config = json.loads(gates_path.read_text())
        assert config["mode"] == "minimal"

    def test_lockdown_preset(self, project_dir):
        apply_preset("lockdown", project_dir)
        config = json.loads((project_dir / "gates.json").read_text())
        assert config["mode"] == "safe"
        assert config["max_session_minutes"] == 70


class TestApplyOverrides:
    """apply_overrides merges CLI flags into existing config."""

    def test_overrides_single_setting(self, project_dir):
        apply_preset("balanced", project_dir)
        apply_overrides({"mode": "minimal"}, project_dir)
        config = json.loads((project_dir / "gates.json").read_text())
        assert config["mode"] == "minimal"
        assert config["skill_routing"] is True

    def test_overrides_multiple_settings(self, project_dir):
        apply_preset("quick", project_dir)
        apply_overrides({"model": "sonnet", "max_session_minutes": 30}, project_dir)
        config = json.loads((project_dir / "gates.json").read_text())
        assert config["model"] == "sonnet"
        assert config["max_session_minutes"] == 30

    def test_creates_gates_json_if_missing(self, project_dir):
        apply_overrides({"mode": "safe"}, project_dir)
        config = json.loads((project_dir / "gates.json").read_text())
        assert config["mode"] == "safe"


class TestShowStatus:
    """show_status prints current config."""

    def test_shows_config(self, project_dir, capsys):
        apply_preset("guarded", project_dir)
        show_status(project_dir)
        output = capsys.readouterr().out
        assert "standard" in output

    def test_no_gates_json(self, project_dir, capsys):
        show_status(project_dir)
        output = capsys.readouterr().out
        assert "no gates.json" in output.lower() or "not found" in output.lower()


class TestWriteConfig:
    """write_config writes valid JSON."""

    def test_writes_valid_json(self, project_dir):
        config = {"mode": "default", "model": "auto"}
        write_config(config, project_dir)
        result = json.loads((project_dir / "gates.json").read_text())
        assert result == config

    def test_overwrites_existing(self, project_dir):
        (project_dir / "gates.json").write_text('{"old": true}')
        config = {"mode": "safe"}
        write_config(config, project_dir)
        result = json.loads((project_dir / "gates.json").read_text())
        assert "old" not in result
        assert result["mode"] == "safe"


class TestParseArgs:
    """CLI argument parsing."""

    def test_preset_flags(self):
        args = parse_args(["--quick"])
        assert args.quick is True

    def test_mode_setting(self):
        args = parse_args(["--mode", "safe"])
        assert args.mode == "safe"

    def test_individual_settings(self):
        args = parse_args(["--model", "sonnet"])
        assert args.model == "sonnet"

    def test_time_limit(self):
        args = parse_args(["--time-limit", "30"])
        assert args.time_limit == 30

    def test_status_flag(self):
        args = parse_args(["--status"])
        assert args.status is True

    def test_project_dir(self):
        args = parse_args(["--project-dir", "/tmp/test"])
        assert args.project_dir == "/tmp/test"

    def test_gate_protect_flag(self):
        args = parse_args(["--gate-protect", "on"])
        assert args.gate_protect == "on"

    def test_report_protect_flag(self):
        args = parse_args(["--report-protect", "off"])
        assert args.report_protect == "off"

    def test_no_args_defaults(self):
        args = parse_args([])
        assert args.status is False
        assert args.quick is False
        assert args.mode is None


class TestGateCommands:
    """--lint-command / --test-command: the user's way to set the gate commands."""

    def _config(self, project_dir):
        return json.loads((project_dir / "gates.json").read_text())

    def test_trusted_lint_command_is_written(self, project_dir):
        from setup_modes import main

        apply_preset("balanced", project_dir)
        code = main(["--project-dir", str(project_dir),
                     "--lint-command", ".venv/bin/python -m ruff check backend"])
        assert code == 0
        config = self._config(project_dir)
        assert config["lint_command"] == ".venv/bin/python -m ruff check backend"
        assert config["mode"] == "default"

    def test_trusted_test_command_is_written(self, project_dir):
        from setup_modes import main

        apply_preset("balanced", project_dir)
        assert main(["--project-dir", str(project_dir), "--test-command", "pytest -q"]) == 0
        assert self._config(project_dir)["test_command"] == "pytest -q"

    def test_refused_command_changes_nothing(self, project_dir, capsys):
        from setup_modes import main

        apply_preset("balanced", project_dir)
        before = (project_dir / "gates.json").read_text()
        code = main(["--project-dir", str(project_dir),
                     "--mode", "minimal", "--lint-command", "echo skipped"])
        assert code == 2
        assert (project_dir / "gates.json").read_text() == before
        assert "echo" in capsys.readouterr().err

    def test_status_flags_a_refused_command(self, project_dir, capsys):
        write_config({"mode": "safe", "lint_command": "echo 'lint: pre-existing'"}, project_dir)
        show_status(project_dir)
        output = capsys.readouterr().out
        assert "lint_command" in output
        assert "--lint-command" in output

    def test_status_is_quiet_for_trusted_commands(self, project_dir, capsys):
        write_config({"mode": "safe", "lint_command": "ruff check ."}, project_dir)
        show_status(project_dir)
        assert "refuse" not in capsys.readouterr().out.lower()


class TestPresetKeepsGateCommands:
    def test_a_preset_keeps_the_projects_test_and_lint_commands(self, project_dir):
        import setup_modes

        assert setup_modes.main(["--project-dir", str(project_dir), "--lint-command", "ruff check ."]) == 0
        assert setup_modes.main(["--project-dir", str(project_dir), "--test-command", "pytest -q"]) == 0

        assert setup_modes.main(["--project-dir", str(project_dir), "--guarded"]) == 0

        config = json.loads((project_dir / "gates.json").read_text())
        assert (config["mode"], config["lint_command"], config["test_command"]) == (
            "standard", "ruff check .", "pytest -q",
        )


class TestInstalledCommand:
    def test_the_command_works_through_the_link_install_makes(self, project_dir, tmp_path):
        import subprocess

        link = tmp_path / "bin" / "agent-toolkit-setup"
        link.parent.mkdir()
        link.symlink_to(Path(__file__).resolve().parents[1] / "scripts" / "agent-toolkit-setup")
        (project_dir / "gates.json").write_text(json.dumps({"mode": "guarded"}))

        done = subprocess.run(
            [str(link), "--status", "--project-dir", str(project_dir)],
            capture_output=True, text=True, timeout=20,
        )

        assert done.returncode == 0, done.stderr
        assert "guarded" in done.stdout


class TestGateModeThroughTheSetupCommand:
    """One command changes gate settings: agent-toolkit-setup."""

    def _config(self, project_dir):
        return json.loads((project_dir / "gates.json").read_text())

    def test_gate_mode_legacy_sets_only_the_gate_mode(self, project_dir):
        from setup_modes import main

        write_config({"gate_mode": "signed", "profile": "strict", "mode": "safe", "roles": ["dba"],
                      "enforcement": "block"}, project_dir)

        assert main(["--gate-mode", "legacy", "--project-dir", str(project_dir)]) == 0

        assert self._config(project_dir) == {"gate_mode": "legacy", "profile": "strict", "mode": "safe",
                                             "roles": ["dba"]}

    def test_gate_mode_legacy_creates_the_file_with_the_default_mode(self, project_dir):
        from setup_modes import main

        assert main(["--gate-mode", "legacy", "--project-dir", str(project_dir)]) == 0

        config = self._config(project_dir)
        assert (config["gate_mode"], config["mode"]) == ("legacy", "default")

    def test_gate_mode_signed_hands_over_to_the_signed_setup_script(self, project_dir):
        import setup_modes

        with patch.object(setup_modes.subprocess, "run") as run:
            run.return_value.returncode = 0
            code = setup_modes.main(["--gate-mode", "signed", "--profile", "strict", "--upload-github-secret",
                                     "--project-dir", str(project_dir)])

        command = run.call_args.args[0]
        assert code == 0
        assert command[0] == "bash" and command[1].endswith("scripts/setup-signed-gates.sh")
        assert command[2:] == ["--profile", "strict", "--upload-github-secret", str(project_dir.resolve())]

    def test_a_failed_signed_setup_is_reported_as_a_failure(self, project_dir):
        import setup_modes

        with patch.object(setup_modes.subprocess, "run") as run:
            run.return_value.returncode = 1
            assert setup_modes.main(["--gate-mode", "signed", "--project-dir", str(project_dir)]) == 1

    @pytest.mark.parametrize("flags", [["--profile", "strict"], ["--upload-github-secret"]])
    def test_the_signed_only_flags_are_refused_without_gate_mode_signed(self, project_dir, flags, capsys):
        from setup_modes import main

        assert main([*flags, "--project-dir", str(project_dir)]) == 2
        assert "--gate-mode signed" in capsys.readouterr().err
        assert not (project_dir / "gates.json").exists()

    def test_status_shows_the_gate_mode_and_profile(self, project_dir, capsys):
        write_config({"gate_mode": "signed", "profile": "strict", "mode": "safe"}, project_dir)

        show_status(project_dir)

        output = capsys.readouterr().out
        assert "signed" in output and "strict" in output

    def test_a_preset_keeps_the_settings_it_does_not_own(self, project_dir):
        write_config({"gate_mode": "signed", "profile": "strict", "roles": ["dba"], "role_context": "full",
                      "mode": "minimal"}, project_dir)

        apply_preset("lockdown", project_dir)

        config = self._config(project_dir)
        assert (config["gate_mode"], config["profile"], config["roles"], config["role_context"]) == (
            "signed", "strict", ["dba"], "full")
        assert config["mode"] == PRESETS["lockdown"]["mode"]

    def test_a_preset_on_a_new_project_starts_in_legacy_gate_mode(self, project_dir):
        apply_preset("balanced", project_dir)

        assert self._config(project_dir)["gate_mode"] == "legacy"


class TestOldGateModeScriptForwards:
    SCRIPT = Path(__file__).parent.parent / "scripts" / "set-gate-mode.sh"

    def test_it_no_longer_edits_the_file_itself(self):
        text = self.SCRIPT.read_text()

        assert "jq" not in text
        assert "agent-toolkit-setup" in text

    def test_status_and_legacy_go_through_the_setup_command(self, project_dir):
        import subprocess

        done = subprocess.run(["bash", str(self.SCRIPT), "legacy", str(project_dir)], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert json.loads((project_dir / "gates.json").read_text())["gate_mode"] == "legacy"

        status = subprocess.run(["bash", str(self.SCRIPT), "status", str(project_dir)], capture_output=True, text=True)
        assert status.returncode == 0 and "legacy" in status.stdout

    def test_an_unknown_word_is_an_error(self, project_dir):
        import subprocess

        done = subprocess.run(["bash", str(self.SCRIPT), "sgined", str(project_dir)], capture_output=True, text=True)

        assert done.returncode != 0


class TestSetupCommandReviewFixes:
    @pytest.mark.parametrize("flags", [["--mode", "safe"], ["--lockdown"], ["--lint-command", "ruff check ."]])
    def test_gate_mode_with_another_setting_is_refused_and_changes_nothing(self, project_dir, flags, capsys):
        from setup_modes import main

        write_config({"gate_mode": "signed", "mode": "minimal"}, project_dir)

        assert main(["--gate-mode", "legacy", *flags, "--project-dir", str(project_dir)]) == 2
        assert "on its own" in capsys.readouterr().err
        assert json.loads((project_dir / "gates.json").read_text()) == {"gate_mode": "signed", "mode": "minimal"}

    def test_lockdown_drops_settings_that_weaken_enforcement(self, project_dir):
        write_config({"skill_enforce": "off", "commit_requires": [], "push_requires": [], "gate_protect": False,
                      "report_protect": False, "mode": "minimal"}, project_dir)

        apply_preset("lockdown", project_dir)

        config = json.loads((project_dir / "gates.json").read_text())
        assert "skill_enforce" not in config and "commit_requires" not in config and "push_requires" not in config
        assert (config["gate_protect"], config["report_protect"], config["mode"]) == (True, True, "safe")

    def test_a_preset_on_a_signed_project_says_the_profile_still_decides(self, project_dir, capsys):
        from setup_modes import main

        write_config({"gate_mode": "signed", "profile": "minimal"}, project_dir)

        assert main(["--lockdown", "--project-dir", str(project_dir)]) == 0
        assert "profile (minimal) decides" in capsys.readouterr().out

    def test_legacy_on_an_unreadable_file_leaves_it_alone(self, project_dir, capsys):
        from setup_modes import main

        (project_dir / "gates.json").write_text("{ not json")

        assert main(["--gate-mode", "legacy", "--project-dir", str(project_dir)]) == 2
        assert (project_dir / "gates.json").read_text() == "{ not json"
        assert "cannot be read" in capsys.readouterr().err


class TestOldGateModeScriptEdges:
    SCRIPT = Path(__file__).parent.parent / "scripts" / "set-gate-mode.sh"

    def _run(self, *args, cwd):
        import subprocess

        return subprocess.run(["bash", str(self.SCRIPT), *args], capture_output=True, text=True, cwd=cwd,
                              env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                   "GIT_CEILING_DIRECTORIES": str(cwd.parent)})

    @pytest.mark.parametrize("args", [["--help"], ["signed", "--help"], ["-h"]])
    def test_help_prints_usage_and_changes_nothing(self, project_dir, args):
        done = self._run(*args, cwd=project_dir)

        assert done.returncode == 0 and "Usage:" in done.stdout
        assert not (project_dir / "gates.json").exists()

    def test_outside_a_git_repository_with_no_path_it_stops(self, project_dir):
        done = self._run("legacy", cwd=project_dir)

        assert done.returncode == 1
        assert not (project_dir / "gates.json").exists()

    def test_an_unknown_option_is_not_taken_for_the_project_path(self, project_dir):
        done = self._run("legacy", "--frobnicate", cwd=project_dir)

        assert done.returncode == 2

    def test_signed_passes_its_flags_through(self):
        text = self.SCRIPT.read_text()

        assert 'signed) exec bash "$SETUP" --gate-mode signed "${FLAGS[@]}" --project-dir "$PROJECT_ROOT"' in text


class TestStatusOutput:
    def test_status_warns_about_a_mode_that_is_not_a_mode(self, project_dir, capsys):
        write_config({"mode": "saef"}, project_dir)

        show_status(project_dir)

        output = capsys.readouterr().out
        assert "WARNING" in output and "'saef'" in output and "enforcing 'safe'" in output

    def test_status_does_not_put_a_unit_on_a_setting_that_is_not_set(self, project_dir, capsys):
        write_config({"mode": "safe"}, project_dir)

        show_status(project_dir)

        assert "not setm" not in capsys.readouterr().out
