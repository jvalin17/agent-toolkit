"""The context added to a prompt stays small: roles are named, their detail is read on demand."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "roles"))

from detect_role import _role_pointers, load_role_context
from orchestrator import _compact_plan, _compact_step, build_orchestration_plan, plan_to_context
from route_to_skill import run_route_to_skill

ROLES = ROOT / "roles"
PROMPT_BUDGET = 2500  # characters of added context for one routed prompt


def _project(tmp_path: Path, settings: dict) -> Path:
    (tmp_path / "package.json").write_text(json.dumps({"dependencies": {"express": "^4.0.0", "react": "^18"}}))
    (tmp_path / "gates.json").write_text(json.dumps(settings))
    return tmp_path


def _routed(project: Path, prompt: str) -> str:
    _, output = run_route_to_skill(json.dumps({"prompt": prompt}), project)
    return json.loads(output)["hookSpecificOutput"]["additionalContext"]


class TestPointerRoleContext:
    def test_it_names_each_role_and_where_its_checklist_is(self):
        context = load_role_context(["backend", "security"], roles_dir=ROLES, depth="pointer")

        assert context.startswith("ACTIVE ROLES: backend, security")
        assert str(ROLES / "backend" / "role.md") in context
        assert str(ROLES / "security" / "role.md") in context

    def test_it_does_not_carry_the_role_files(self):
        pointer = load_role_context(["backend", "security", "qa", "architect"], roles_dir=ROLES, depth="pointer")
        compact = load_role_context(["backend", "security", "qa", "architect"], roles_dir=ROLES)

        assert len(pointer.replace(str(ROLES), "roles")) < 500  # the length of the path to this checkout does not count
        assert len(compact) > 5 * len(pointer)

    def test_it_says_the_checklists_are_not_optional(self):
        context = load_role_context(["backend"], roles_dir=ROLES, depth="pointer")

        assert "Quality Checks" in context and "Anti-Patterns" in context

    def test_a_role_with_no_file_is_named_without_a_path(self, tmp_path):
        context = load_role_context(["backend"], roles_dir=tmp_path, depth="pointer")

        assert "ACTIVE ROLES: backend" in context
        assert "role.md" not in context

    def test_no_roles_means_no_context(self):
        assert load_role_context([], roles_dir=ROLES, depth="pointer") == ""


class TestCompactPlan:
    def _plan(self) -> dict:
        return build_orchestration_plan(primary_role="backend", task_type="new_feature",
                                        active_roles=["backend", "security", "qa"], roles_dir=ROLES)

    def test_every_step_is_one_line(self):
        plan = self._plan()

        text = plan_to_context(plan, roles_dir=ROLES, compact=True)

        steps = [line for line in text.splitlines() if line[:1].isdigit()]
        assert len(steps) == len(plan["steps"])

    def test_it_leaves_the_checklists_out_and_says_where_they_are(self):
        text = plan_to_context(self._plan(), roles_dir=ROLES, compact=True)

        assert "PRE-FLIGHT CHECKLIST" not in text
        assert "role.md" in text

    def test_it_is_several_times_shorter_than_the_full_plan(self):
        plan = self._plan()

        assert len(plan_to_context(plan, roles_dir=ROLES, compact=True)) * 3 < len(plan_to_context(plan, roles_dir=ROLES))

    def test_the_full_plan_is_unchanged_by_default(self):
        assert "PRE-FLIGHT CHECKLIST" in plan_to_context(self._plan(), roles_dir=ROLES)


class TestRoutedPromptStaysSmall:
    def test_a_build_prompt_fits_the_budget(self, tmp_path):
        context = _routed(_project(tmp_path, {}), "build the login page")

        assert "ACTIVE ROLES:" in context
        assert len(context) <= PROMPT_BUDGET, len(context)

    def test_a_bug_fix_prompt_fits_the_budget(self, tmp_path):
        assert len(_routed(_project(tmp_path, {}), "fix the login bug")) <= PROMPT_BUDGET

    def test_full_role_context_can_be_turned_back_on(self, tmp_path):
        context = _routed(_project(tmp_path, {"role_context": "full"}), "build the login page")

        assert "## Manager Principles" in context
        assert len(context) > PROMPT_BUDGET

    def test_an_unknown_setting_keeps_the_small_form(self, tmp_path):
        assert len(_routed(_project(tmp_path, {"role_context": "everything"}), "build the login page")) <= PROMPT_BUDGET

    def test_naming_a_role_still_loads_that_role_in_full(self, tmp_path):
        context = _routed(_project(tmp_path, {}), "use the security role to review auth")

        assert "DIRECT ROLE INVOCATION" in context
        assert len(context) > PROMPT_BUDGET


class TestModeProblemReachesHostsWithoutASessionStartHook:
    def test_a_misspelt_mode_is_reported_on_a_routed_prompt(self, tmp_path):
        context = _routed(_project(tmp_path, {"mode": "saef"}), "build the login page")

        assert "'saef'" in context and "Tell the user" in context
        assert "PILOT-ASSIST:" in context

    def test_and_on_a_prompt_that_routes_nowhere(self, tmp_path):
        assert "'saef'" in _routed(_project(tmp_path, {"mode": "saef"}), "thanks, that looks right")

    def test_a_valid_mode_adds_nothing(self, tmp_path):
        _, output = run_route_to_skill(json.dumps({"prompt": "thanks, that looks right"}),
                                       _project(tmp_path, {"mode": "safe"}))

        assert output == ""


class TestTheFunctionsBehindTheSmallForm:
    def test_role_pointers_lists_only_roles_that_have_a_file(self, tmp_path):
        (tmp_path / "backend").mkdir()
        (tmp_path / "backend" / "role.md").write_text("# Backend")

        lines = _role_pointers(["backend", "dba"], tmp_path).splitlines()

        assert lines[0] == "ACTIVE ROLES: backend, dba"
        assert [line.strip() for line in lines if line.startswith("  ")] == [f"backend: {tmp_path / 'backend' / 'role.md'}"]
        assert not any("manager.md" in line for line in lines)

    def test_role_pointers_names_the_manager_file_when_there_is_one(self, tmp_path):
        (tmp_path / "manager.md").write_text("# Manager")

        assert str(tmp_path / "manager.md") in _role_pointers(["qa"], tmp_path)

    def test_compact_step_for_a_skill_names_the_skill_the_model_and_the_condition(self):
        step = {"type": "skill", "skill": "requirements", "description": "Gather requirements",
                "model_tier": "expensive", "conditional": "requirements_missing"}

        assert _compact_step(1, step, "backend") == "1. /requirements — Gather requirements [opus; skip if requirements missing]"

    def test_compact_step_for_a_parallel_review_names_every_role(self):
        step = {"type": "review", "description": "Cross-role review", "roles": ["security", "qa"],
                "parallel": True, "model_tier": "review"}

        assert _compact_step(5, step, "backend") == (
            "5. review — Cross-role review [roles: security, qa; one subagent per role, in parallel; opus]")

    def test_compact_step_for_a_build_falls_back_to_the_primary_role(self):
        step = {"type": "build", "description": "Build the skeleton", "model_tier": "mid"}

        assert _compact_step(4, step, "backend") == "4. build — Build the skeleton [role: backend; sonnet]"

    def test_compact_plan_has_a_header_one_line_a_step_and_where_the_checklists_are(self, tmp_path):
        plan = {"task_type": "bug_fix", "primary": "backend", "steps": [
            {"type": "skill", "skill": "debug_tool", "description": "Find the cause", "model_tier": "mid"},
            {"type": "build", "description": "Fix it", "model_tier": "mid"},
        ]}

        lines = _compact_plan(plan, tmp_path).splitlines()

        assert lines[0] == "PLAN (bug_fix, primary role: backend) — follow the steps in order:"
        assert lines[1].startswith("1. /debug_tool") and lines[2].startswith("2. build")
        assert f"{tmp_path}/<role>/role.md" in lines[3] and len(lines) == 4
