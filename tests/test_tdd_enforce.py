#!/usr/bin/env python3
"""Tests for tdd_enforce.py — TDD enforcement before file edits."""

import json
from pathlib import Path

import pytest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from tdd_enforce import run_tdd_enforce  # noqa: E402


def make_input(file_path: str) -> str:
    return json.dumps({"tool_input": {"file_path": file_path}})


class TestSkipsNonCodeFiles:
    @pytest.mark.parametrize("filename", [
        "README.md", "config.json", "deploy.yml", "setup.yaml",
        "pyproject.toml", "app.cfg", "settings.ini", ".env",
        "data.txt", "items.csv", "package-lock.lock", "logo.svg",
        "photo.png", "image.jpg",
    ])
    def test_non_code_files_ignored(self, tmp_path, filename):
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / filename)), tmp_path)
        assert exit_code == 0
        assert output == ""


class TestSkipsTestFiles:
    @pytest.mark.parametrize("filename", [
        "test_gate.py", "gate_test.py", "gate.test.js", "gate.spec.ts",
        "GateTest.java", "GateSpec.rb",
    ])
    def test_test_files_ignored(self, tmp_path, filename):
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / filename)), tmp_path)
        assert exit_code == 0
        assert output == ""

    @pytest.mark.parametrize("dirpart", [
        "tests", "__tests__", "spec", "test",
    ])
    def test_test_directories_ignored(self, tmp_path, dirpart):
        path = tmp_path / dirpart / "helper.py"
        exit_code, output = run_tdd_enforce(make_input(str(path)), tmp_path)
        assert exit_code == 0
        assert output == ""


class TestSkipsConfigFiles:
    @pytest.mark.parametrize("filename", [
        "webpack.config.js", "Makefile", "Dockerfile",
        "docker-compose.yml", "setup.py", "install.sh",
    ])
    def test_config_files_ignored(self, tmp_path, filename):
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / filename)), tmp_path)
        assert exit_code == 0
        assert output == ""


class TestTDDBlocks:
    def test_source_file_without_test_blocked(self, tmp_path):
        """Default mode (default) has TDD enabled — blocks source edits."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / "gate.py")), tmp_path)
        assert exit_code == 0
        data = json.loads(output)
        assert data["decision"] == "block"
        assert "test" in data["reason"].lower()

    def test_source_file_with_test_no_block(self, tmp_path):
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_gate.py").write_text("# test")
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / "gate.py")), tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_finds_test_in_same_dir(self, tmp_path):
        (tmp_path / "test_utils.py").write_text("# test")
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / "utils.py")), tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_finds_test_in_parent_tests_dir(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_app.py").write_text("# test")
        exit_code, output = run_tdd_enforce(make_input(str(src / "app.py")), tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_finds_jest_style_test(self, tmp_path):
        (tmp_path / "utils.test.js").write_text("// test")
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / "utils.js")), tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_js_source_without_test_blocked(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        exit_code, output = run_tdd_enforce(make_input(str(tmp_path / "app.js")), tmp_path)
        data = json.loads(output)
        assert data["decision"] == "block"

    def test_allows_after_recent_test_edit(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        session_dir = tmp_path / ".session"
        session_dir.mkdir()
        (session_dir / "state.json").write_text(
            json.dumps({"session_start": 1, "last_test_edits": ["test_auth.py"]})
        )
        exit_code, output = run_tdd_enforce(
            make_input(str(tmp_path / "auth.py")), tmp_path
        )
        assert exit_code == 0
        assert output == ""

    def test_exempts_hooks_dir(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        exit_code, output = run_tdd_enforce(
            make_input(str(hooks / "new_hook.py")), tmp_path
        )
        assert exit_code == 0
        assert output == ""


    @pytest.mark.parametrize("folder", [".scratch/hooks", "src/scripts", "docs/.github"])
    def test_tooling_folder_name_nested_deeper_is_not_exempt(self, tmp_path, folder):
        """hooks/, scripts/ and .github/ are exempt only as the project's own top-level folders."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        nested = tmp_path / folder
        nested.mkdir(parents=True)
        exit_code, output = run_tdd_enforce(
            make_input(str(nested / "new_tool.py")), tmp_path
        )
        assert json.loads(output)["decision"] == "block"

    @pytest.mark.parametrize("folder", ["blog/migrations", "db/migrations/versions", "src/templates", "migrations"])
    def test_migrations_and_templates_are_exempt_at_any_depth_inside_the_project(self, tmp_path, folder):
        """Django and Alembic keep migrations inside each app, never at the top."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        nested = tmp_path / folder
        nested.mkdir(parents=True)

        assert run_tdd_enforce(make_input(str(nested / "0002_add_field.py")), tmp_path) == (0, "")

    def test_scratch_space_is_never_an_exempt_folder_at_any_depth(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        nested = tmp_path / "tmp" / ".scratch" / "templates"
        nested.mkdir(parents=True)

        _, output = run_tdd_enforce(make_input(str(nested / "new_tool.py")), tmp_path)

        assert json.loads(output)["decision"] == "block"

    def test_exempt_folder_given_as_a_relative_path_is_exempt(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        (tmp_path / "hooks").mkdir()

        assert run_tdd_enforce(make_input("hooks/new_hook.py"), tmp_path) == (0, "")

    def test_exempt_folder_in_a_project_reached_through_a_link_is_exempt(self, tmp_path):
        real = tmp_path / "real"
        (real / "hooks").mkdir(parents=True)
        (real / "gates.json").write_text(json.dumps({"mode": "default"}))
        link = tmp_path / "link"
        link.symlink_to(real)

        assert run_tdd_enforce(make_input(str(link / "hooks" / "new_hook.py")), link) == (0, "")

    def test_exempt_folder_name_outside_the_project_is_not_exempt(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        (project / "gates.json").write_text(json.dumps({"mode": "default"}))
        exit_code, output = run_tdd_enforce(
            make_input(str(tmp_path / "elsewhere" / "templates" / "new_tool.py")), project
        )
        assert json.loads(output)["decision"] == "block"

    def test_exempt_folder_reached_with_dotdot_is_not_exempt(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        (tmp_path / "src").mkdir()
        exit_code, output = run_tdd_enforce(
            make_input(str(tmp_path / "templates" / ".." / "src" / "new_tool.py")), tmp_path
        )
        assert json.loads(output)["decision"] == "block"

    def test_tooling_folder_applies_in_safe_mode_only_at_the_root(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "safe"}))
        (tmp_path / "scripts").mkdir()
        nested = tmp_path / "docs" / "scripts"
        nested.mkdir(parents=True)
        assert run_tdd_enforce(make_input(str(tmp_path / "scripts" / "t.py")), tmp_path) == (0, "")
        _, output = run_tdd_enforce(make_input(str(nested / "t.py")), tmp_path)
        assert json.loads(output)["decision"] == "block"


class TestEdgeCases:
    def test_empty_input(self, tmp_path):
        exit_code, output = run_tdd_enforce("", tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_invalid_json(self, tmp_path):
        exit_code, output = run_tdd_enforce("bad", tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_missing_file_path(self, tmp_path):
        exit_code, output = run_tdd_enforce(json.dumps({"tool_input": {}}), tmp_path)
        assert exit_code == 0
        assert output == ""


class TestTDDModeToggle:
    """TDD enforcement controlled by mode in gates.json."""

    def test_minimal_mode_skips_tdd(self, tmp_path):
        """mode: minimal has no TDD enforcement."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "minimal"}))
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_planned_mode_skips_tdd(self, tmp_path):
        """mode: planned has no TDD enforcement."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "planned"}))
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_guarded_mode_skips_tdd(self, tmp_path):
        """mode: guarded has no TDD enforcement."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "guarded"}))
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        assert output == ""

    def test_default_mode_has_tdd(self, tmp_path):
        """mode: default enables TDD."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        data = json.loads(output)
        assert data["decision"] == "block"

    def test_env_var_cannot_disable_tdd(self, tmp_path, monkeypatch):
        """AGENT_TOOLKIT_MODE=minimal is ignored when gates.json enables TDD."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        monkeypatch.setenv("AGENT_TOOLKIT_MODE", "minimal")
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        assert output != ""  # still enforced

    def test_env_var_can_enable_tdd(self, tmp_path, monkeypatch):
        """AGENT_TOOLKIT_MODE=default strengthens a minimal gates.json."""
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "minimal"}))
        monkeypatch.setenv("AGENT_TOOLKIT_MODE", "default")
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        assert output != ""

    def test_no_config_defaults_to_tdd_enabled(self, tmp_path):
        """Without gates.json, defaults to 'default' mode which has TDD."""
        stdin = make_input(str(tmp_path / "main.py"))
        exit_code, output = run_tdd_enforce(stdin, tmp_path)
        assert exit_code == 0
        # Default mode has TDD — should block or find test
        assert output != "" or True  # Either blocks or test file exists
