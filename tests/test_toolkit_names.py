"""toolkit_names — the one place skill names and mode names are listed."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import toolkit_names

LISTS = ("GATED_SKILLS", "CODE_CHANGE_SKILLS", "PRE_CODE_SKILLS", "CODE_CHANGE_STAMPS", "MODE_NAMES", "SKILL_NAME")
SOURCES = [path for folder in ("hooks", "scripts", "gate", "toolkit_mcp")
           for path in sorted((ROOT / folder).rglob("*.py")) if path.name != "toolkit_names.py"]


def _literal_assignments(path: Path) -> dict:
    """Module-level NAME = <literal collection> assignments in a file."""
    found = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Set, ast.Tuple, ast.List, ast.Call)):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id.lstrip("_")] = node.value
    return found


class TestOneDefinition:
    @pytest.mark.parametrize("path", SOURCES, ids=lambda path: str(path.relative_to(ROOT)))
    def test_no_other_file_writes_these_lists_out_again(self, path):
        again = sorted(set(_literal_assignments(path)) & set(LISTS))

        assert again == [], f"{path.name} defines {again}: import them from toolkit_names"

    def test_the_hooks_that_used_their_own_lists_share_this_one(self):
        import gate_hook
        import skill_enforce
        import skill_passed

        assert skill_enforce.CODE_CHANGE_SKILLS is toolkit_names.CODE_CHANGE_SKILLS
        assert skill_passed.CODE_CHANGE_SKILLS is toolkit_names.CODE_CHANGE_SKILLS
        assert skill_passed.GATED_SKILLS is toolkit_names.GATED_SKILLS
        assert gate_hook._CODE_CHANGE_STAMPS is toolkit_names.CODE_CHANGE_STAMPS

    def test_the_report_writer_supports_exactly_the_gated_skills(self):
        import finalize_report

        assert set(finalize_report.SUPPORTED_SKILLS) == set(toolkit_names.GATED_SKILLS)

    def test_a_skill_that_only_reads_is_not_a_code_change_stamp(self):
        assert "explore" in toolkit_names.CODE_CHANGE_SKILLS
        assert "explore" not in toolkit_names.CODE_CHANGE_STAMPS
        assert toolkit_names.CODE_CHANGE_STAMPS < toolkit_names.CODE_CHANGE_SKILLS

    def test_every_gated_skill_has_a_skill_folder(self):
        for skill in toolkit_names.GATED_SKILLS:
            assert (ROOT / "skills" / skill / "SKILL.md").is_file(), skill


class TestModeNames:
    def test_the_mode_table_and_the_name_list_agree(self):
        from mode_resolver import MODES

        assert tuple(MODES) == toolkit_names.MODE_NAMES

    def test_the_setup_command_offers_exactly_these_modes(self):
        import setup_modes_data

        offered = [question["options"] for question in setup_modes_data.SETTINGS if question.get("key") == "mode"]
        assert offered == [list(toolkit_names.MODE_NAMES)]

    def test_the_mode_skill_lists_exactly_these_modes(self):
        text = (ROOT / "skills" / "agent-toolkit-mode" / "SKILL.md").read_text()
        description = next(line for line in text.splitlines() if line.startswith("description:"))

        assert description.rstrip('"').endswith("Modes: " + ", ".join(toolkit_names.MODE_NAMES))


class TestBareSkillName:
    @pytest.mark.parametrize("given, bare", [
        ("reviewer", "reviewer"),
        ("agent-toolkit:reviewer", "reviewer"),
        ("a:b:precommit", "precommit"),
        ("debug_tool", "debug_tool"),
    ])
    def test_a_plugin_prefix_is_dropped(self, given, bare):
        assert toolkit_names.bare_skill_name(given) == bare

    @pytest.mark.parametrize("given", ["", None, 7, ["reviewer"], "../reviewer", "a/b", "Reviewer", "reviewer ",
                                       "agent-toolkit:../../x", ".", "reviewer\n"])
    def test_anything_that_is_not_a_plain_skill_name_is_empty(self, given):
        assert toolkit_names.bare_skill_name(given) == ""


class TestOneResponseBuilder:
    def test_the_context_response_is_built_in_one_place(self):
        import gate_hook
        import hook_io
        import route_to_skill
        import session_state
        import tdd_enforce

        assert gate_hook.make_hook_response is hook_io.context_json
        assert tdd_enforce.make_hook_response is hook_io.context_json
        assert json.loads(route_to_skill.make_hook_response("hi")) == json.loads(
            hook_io.context_json("hi", event="UserPromptSubmit"))
        assert json.loads(session_state.make_hook_response("Stop", "hi")) == json.loads(
            hook_io.context_json("hi", event="Stop"))

    @pytest.mark.parametrize("name", ["route_to_skill.py", "session_state.py", "gate_hook.py", "tdd_enforce.py"])
    def test_those_hooks_do_not_build_the_json_themselves(self, name):
        tree = ast.parse((ROOT / "hooks" / name).read_text())
        builder = next((node for node in tree.body
                        if isinstance(node, ast.FunctionDef) and node.name == "make_hook_response"), None)

        assert builder is None or "hookSpecificOutput" not in ast.unparse(builder)
