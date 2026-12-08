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
