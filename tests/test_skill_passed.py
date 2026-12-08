#!/usr/bin/env python3
"""Tests for skill_passed.py — reports gate status after a gated skill runs."""

import json
from pathlib import Path

import pytest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from skill_passed import run_skill_passed  # noqa: E402


@pytest.fixture
def project(tmp_path):
    """Project dir with .gates/ for testing."""
    gates_dir = tmp_path / ".gates"
    gates_dir.mkdir()
    return tmp_path


def make_input(skill: str) -> str:
    return json.dumps({"tool_input": {"skill": skill}})


def parse_context(output: str) -> str:
    """Extract additionalContext from hook response."""
    data = json.loads(output)
    return data["hookSpecificOutput"]["additionalContext"]


class TestGatedSkillPassed:
    def test_precommit_passed_reports_success(self, project):
        (project / ".gates" / "precommit-passed").write_text("READY")
        _, output = run_skill_passed(make_input("precommit"), project)
        context = parse_context(output)
        assert "/precommit PASSED" in context
        assert "gate unlocked" in context

    def test_all_gates_unlocked_message(self, project):
        (project / ".gates" / "precommit-passed").write_text("READY")
        (project / ".gates" / "evaluate-passed").write_text("PASSED 98")
        (project / ".gates" / "reviewer-passed").write_text("PASSED")
        (project / ".gates" / "assess-passed").write_text("PASSED")
        _, output = run_skill_passed(make_input("precommit"), project)
        context = parse_context(output)
        assert "all gates unlocked" in context
        assert "git commit/push is allowed" in context

    def test_reports_remaining_gates(self, project):
        (project / ".gates" / "precommit-passed").write_text("READY")
        _, output = run_skill_passed(make_input("precommit"), project)
        context = parse_context(output)
        assert "/evaluate" in context or "Still needed" in context

    def test_evaluate_passed(self, project):
        (project / ".gates" / "evaluate-passed").write_text("PASSED 98")
        _, output = run_skill_passed(make_input("evaluate"), project)
        context = parse_context(output)
        assert "/evaluate PASSED" in context


class TestGatedSkillNotPassed:
    def test_precommit_not_passed(self, project):
        # No flag file — skill ran but didn't pass
        _, output = run_skill_passed(make_input("precommit"), project)
        context = parse_context(output)
        assert "was started" in context and "What to do:" in context
        assert "gate stays locked" in context

    def test_evaluate_not_passed(self, project):
        _, output = run_skill_passed(make_input("evaluate"), project)
        context = parse_context(output)
        assert "was started" in context and "What to do:" in context


class TestSkillStateTracking:
    """skill_passed.py must write skill_state.json so skill_enforce.py
    can authorize edits when skills are invoked via slash commands."""

    def test_implementation_writes_skill_state(self, project):
        """Invoking /implementation via Skill tool must update skill_state.json."""
        run_skill_passed(make_input("implementation"), project)
        state_file = project / ".scratch" / "skill_state.json"
        assert state_file.is_file(), "skill_state.json not written"
        state = json.loads(state_file.read_text())
        assert state["last_skill_routed"] == "implementation"

    def test_debug_tool_writes_skill_state(self, project):
        """Invoking /debug_tool via Skill tool must update skill_state.json."""
        run_skill_passed(make_input("debug_tool"), project)
        state_file = project / ".scratch" / "skill_state.json"
        assert state_file.is_file(), "skill_state.json not written"
        state = json.loads(state_file.read_text())
        assert state["last_skill_routed"] == "debug_tool"

    def test_explore_writes_skill_state(self, project):
        run_skill_passed(make_input("explore"), project)
        state_file = project / ".scratch" / "skill_state.json"
        assert state_file.is_file()
        state = json.loads(state_file.read_text())
        assert state["last_skill_routed"] == "explore"

    def test_precommit_does_not_overwrite_skill_state(self, project):
        """Gated skills (precommit, evaluate) should NOT overwrite skill_state —
        they don't authorize code edits."""
        scratch = project / ".scratch"
        scratch.mkdir(exist_ok=True)
        (scratch / "skill_state.json").write_text(
            json.dumps({"last_skill_routed": "implementation"})
        )
        (project / ".gates" / "precommit-passed").write_text("READY")
        run_skill_passed(make_input("precommit"), project)
        state = json.loads((scratch / "skill_state.json").read_text())
        assert state["last_skill_routed"] == "implementation", \
            "precommit should not overwrite active skill state"


class TestNonGatedSkills:
    def test_implementation_returns_demo_prompt(self, project):
        """F3.2: /implementation now returns demo prompt, not empty."""
        exit_code, output = run_skill_passed(make_input("implementation"), project)
        assert exit_code == 0
        context = parse_context(output)
        assert "DEMO" in context

    def test_debug_ignored(self, project):
        exit_code, output = run_skill_passed(make_input("debug_tool"), project)
        assert exit_code == 0
        assert output == ""

    def test_explore_ignored(self, project):
        exit_code, output = run_skill_passed(make_input("explore"), project)
        assert exit_code == 0
        assert output == ""


class TestEdgeCases:
    def test_empty_input(self, project):
        exit_code, output = run_skill_passed("", project)
        assert exit_code == 0
        assert output == ""

    def test_invalid_json(self, project):
        exit_code, output = run_skill_passed("bad", project)
        assert exit_code == 0
        assert output == ""

    def test_missing_skill_field(self, project):
        exit_code, output = run_skill_passed(json.dumps({"tool_input": {}}), project)
        assert exit_code == 0
        assert output == ""

    def test_empty_skill(self, project):
        exit_code, output = run_skill_passed(make_input(""), project)
        assert exit_code == 0
        assert output == ""


class TestPrecommitInvalidation:
    """Code-change skills clear precommit-passed so stale passes can't be reused."""

    def test_implementation_clears_precommit_flag(self, project):
        """Starting /implementation invalidates any prior precommit pass."""
        (project / ".gates" / "precommit-passed").write_text("READY")
        run_skill_passed(make_input("implementation"), project)
        assert not (project / ".gates" / "precommit-passed").exists()

    def test_debug_tool_clears_precommit_flag(self, project):
        (project / ".gates" / "precommit-passed").write_text("READY")
        run_skill_passed(make_input("debug_tool"), project)
        assert not (project / ".gates" / "precommit-passed").exists()

    def test_refactor_clears_precommit_flag(self, project):
        (project / ".gates" / "precommit-passed").write_text("READY")
        run_skill_passed(make_input("refactor"), project)
        assert not (project / ".gates" / "precommit-passed").exists()

    def test_precommit_does_not_clear_itself(self, project):
        """Running /precommit should NOT clear its own flag."""
        (project / ".gates" / "precommit-passed").write_text("READY")
        run_skill_passed(make_input("precommit"), project)
        assert (project / ".gates" / "precommit-passed").is_file()

    def test_reviewer_does_not_clear_precommit(self, project):
        """Evaluation skills should NOT invalidate precommit."""
        (project / ".gates" / "precommit-passed").write_text("READY")
        run_skill_passed(make_input("reviewer"), project)
        assert (project / ".gates" / "precommit-passed").is_file()

    def test_no_error_when_no_precommit_flag(self, project):
        """No crash if precommit-passed doesn't exist."""
        assert not (project / ".gates" / "precommit-passed").exists()
        run_skill_passed(make_input("implementation"), project)  # should not raise


class TestStampWriting:
    """Skill invocations write tamper-proof stamps to .gates/stamps/."""

    def test_writes_stamp_on_skill_invocation(self, project):
        """Any skill invocation writes a stamp file."""
        run_skill_passed(make_input("precommit"), project)
        stamp = project / ".gates" / "stamps" / "precommit"
        assert stamp.is_file(), "stamp not written for precommit"

    def test_stamp_contains_skill_and_timestamp(self, project):
        """Stamp file contains skill name and ISO timestamp."""
        run_skill_passed(make_input("reviewer"), project)
        stamp = project / ".gates" / "stamps" / "reviewer"
        data = json.loads(stamp.read_text())
        assert data["skill"] == "reviewer"
        assert "timestamp" in data

    def test_gated_skills_get_stamps(self, project):
        """All gated skills (precommit, evaluate, reviewer, assess) write stamps."""
        for skill in ("precommit", "evaluate", "reviewer", "assess"):
            run_skill_passed(make_input(skill), project)
            stamp = project / ".gates" / "stamps" / skill
            assert stamp.is_file(), f"stamp not written for {skill}"

    def test_code_change_skills_get_stamps(self, project):
        """Code-change skills (implementation, debug_tool) also write stamps."""
        for skill in ("implementation", "debug_tool"):
            run_skill_passed(make_input(skill), project)
            stamp = project / ".gates" / "stamps" / skill
            assert stamp.is_file(), f"stamp not written for {skill}"

    def test_stamps_dir_created_if_missing(self, project):
        """stamps/ dir is created inside .gates/ if it doesn't exist."""
        stamps_dir = project / ".gates" / "stamps"
        assert not stamps_dir.exists()
        run_skill_passed(make_input("implementation"), project)
        assert stamps_dir.is_dir()


class TestDemoCompleted:
    """F3.2: After /implementation completes, inject demo reminder for new features."""

    def test_implementation_injects_demo_prompt(self, project):
        """After /implementation, skill_passed injects demo reminder."""
        _, output = run_skill_passed(make_input("implementation"), project)
        context = parse_context(output)
        assert "DEMO" in context
        assert "real data" in context.lower()

    def test_demo_prompt_scoped_to_new_features(self, project):
        """Demo prompt tells agent it applies to new features, not fix/refactor."""
        _, output = run_skill_passed(make_input("implementation"), project)
        context = parse_context(output)
        assert "new feature" in context.lower()

    def test_non_implementation_no_demo_prompt(self, project):
        """Other non-gated skills don't inject demo prompt."""
        exit_code, output = run_skill_passed(make_input("explore"), project)
        assert exit_code == 0
        assert output == ""


class TestPluginPrefixedSkillName:
    """Installed as a plugin, the Skill tool reports "agent-toolkit:reviewer"."""

    def test_prefixed_skill_stamps_under_bare_name(self, project):
        """finalize looks up .gates/stamps/reviewer, so the stamp must land there."""
        run_skill_passed(make_input("agent-toolkit:reviewer"), project)
        stamp = project / ".gates" / "stamps" / "reviewer"
        assert stamp.is_file()
        assert json.loads(stamp.read_text())["skill"] == "reviewer"

    def test_prefixed_gated_skill_reports_gate_status(self, project):
        (project / ".gates" / "reviewer-passed").write_text("READY")
        _, output = run_skill_passed(make_input("agent-toolkit:reviewer"), project)
        assert "/reviewer PASSED" in parse_context(output)

    def test_prefixed_code_change_skill_clears_precommit_flag(self, project):
        flag = project / ".gates" / "precommit-passed"
        flag.write_text("READY")
        run_skill_passed(make_input("agent-toolkit:implementation"), project)
        assert not flag.exists()


class TestSkillNameIsNotAPath:
    """The skill name becomes a file name under .gates/stamps/; it must not escape it."""

    @pytest.mark.parametrize("name", [
        "../precommit-passed",
        "agent-toolkit:../precommit-passed",
        "/tmp/reviewer",
        "stamps/../../reviewer-passed",
        "review er",
        "reviewer\x00",
        "PRECOMMIT",  # would overwrite the precommit stamp on a case-insensitive disk
        None,
        123,
    ])
    def test_unsafe_name_writes_nothing(self, project, name):
        exit_code, output = run_skill_passed(make_input(name), project)
        assert exit_code == 0
        assert output == ""
        written = [p.name for p in (project / ".gates").rglob("*") if p.is_file()]
        assert written == []

    def test_ordinary_names_still_stamp(self, project):
        run_skill_passed(make_input("debug_tool"), project)
        run_skill_passed(make_input("agent-toolkit-mode"), project)
        stamps = sorted(p.name for p in (project / ".gates" / "stamps").iterdir())
        assert stamps == ["agent-toolkit-mode", "debug_tool"]


class TestFinalizeCommandIsSpelledOut:
    def test_a_started_gated_skill_is_told_the_real_finalize_command(self, project):
        from skill_passed import TOOLKIT_ROOT

        _, output = run_skill_passed(make_input("agent-toolkit:evaluate"), project)

        context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        assert f"python3 {TOOLKIT_ROOT}/hooks/finalize_report.py evaluate .scratch/evaluate_<slug>/findings.json" in context
        assert (TOOLKIT_ROOT / "hooks" / "finalize_report.py").is_file()
