"""The importable surface of the toolkit: what another product may rely on."""

from __future__ import annotations

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_toolkit
from agent_toolkit import _runtime, cli

PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

# The whole public surface. Changing a name or a signature here is a breaking
# change: it needs a new API_VERSION and a major version.
SURFACE = {
    "API_VERSION": None,
    "DoctorReport": None,
    "GateStatus": None,
    "ToolError": None,
    "__version__": None,
    "bootstrap_text": "(host_id: 'Optional[str]' = None) -> 'str'",
    "build_plan": "(primary_role: 'str', task_type: 'str', active_roles: 'Sequence[str]') -> 'dict'",
    "call_tool": "(tool: 'str', /, **arguments: 'Any') -> 'Any'",
    "doctor": "(project_dir: 'PathLike') -> 'DoctorReport'",
    "gate_status": "(project_dir: 'PathLike') -> 'GateStatus'",
    "get_module": "(skill: 'str', module: 'str') -> 'str'",
    "get_role": "(name: 'str', depth: 'str' = 'compact') -> 'str'",
    "get_skill": "(name: 'str') -> 'dict'",
    "list_agents": "() -> 'list'",
    "list_roles": "() -> 'list'",
    "list_skills": "() -> 'list'",
    "plan_to_text": "(plan: 'dict') -> 'str'",
    "resolve_host": "(payload: 'Optional[dict]' = None) -> 'dict'",
    "role_context": "(project_dir: 'PathLike', roles: 'Optional[Sequence[str]]' = None, max_roles: 'int' = 4) -> 'dict'",
    "select_model": "(task_type: 'str', available: 'Optional[Sequence[str]]' = None) -> 'dict'",
    "tool_names": "() -> 'list'",
    "toolkit_root": "() -> 'Path'",
}


class TestTheSurfaceIsFixed:
    def test_the_public_names_are_exactly_these(self):
        assert sorted(agent_toolkit.__all__) == sorted(SURFACE)

    @pytest.mark.parametrize("name", [name for name, signature in SURFACE.items() if signature])
    def test_each_function_keeps_its_signature(self, name):
        assert str(inspect.signature(getattr(agent_toolkit, name))) == SURFACE[name]

    def test_the_version_is_a_release_number_and_the_api_version_a_whole_number(self):
        assert re.fullmatch(r"\d+\.\d+\.\d+", agent_toolkit.__version__)
        assert agent_toolkit.API_VERSION == 1


class TestWhereTheToolkitIs:
    def test_toolkit_root_in_a_checkout_is_the_repository(self):
        assert agent_toolkit.toolkit_root() == ROOT

    def test_find_root_prefers_the_copy_bundled_in_an_installed_package(self, tmp_path):
        package = tmp_path / "site-packages" / "agent_toolkit"
        (package / "_bundle" / "hooks").mkdir(parents=True)

        assert _runtime.find_root(package) == package / "_bundle"

    def test_find_root_says_what_is_wrong_when_there_is_no_toolkit(self, tmp_path):
        package = tmp_path / "agent_toolkit"
        package.mkdir()

        with pytest.raises(RuntimeError, match="agent-toolkit files not found"):
            _runtime.find_root(package)


class TestInternals:
    def test_load_module_imports_one_of_the_toolkits_own_modules(self):
        assert _runtime.load_module("hooks", "mode_resolver").STRICTEST_MODE == "safe"

    def test_checked_raises_for_an_error_answer_and_passes_anything_else_through(self):
        assert agent_toolkit.checked({"ok": True, "error": ""}) == {"ok": True, "error": ""}
        assert agent_toolkit.checked({"name": "x", "error": "partly", "text": "kept"})["text"] == "kept"
        with pytest.raises(agent_toolkit.ToolError, match="no such thing"):
            agent_toolkit.checked({"ok": False, "error": "no such thing", "hint": "try again"})


class TestCatalogs:
    def test_list_roles_list_skills_and_list_agents_match_the_folders(self):
        assert len(agent_toolkit.list_roles()) == 19
        assert [skill["name"] for skill in agent_toolkit.list_skills()] == sorted(
            path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md"))
        assert {"name", "description"} <= set(agent_toolkit.list_agents()[0])

    def test_tool_names_are_the_mcp_tools(self):
        listed = subprocess.run(
            [sys.executable, "-m", "toolkit_mcp"], cwd=ROOT, capture_output=True, text=True,
            input='{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}\n')
        over_mcp = sorted(tool["name"] for tool in json.loads(listed.stdout)["result"]["tools"])

        assert agent_toolkit.tool_names() == over_mcp and len(over_mcp) == 15


class TestSkillsAndRoles:
    def test_get_skill_gives_the_entry_text_and_its_modules(self):
        skill = agent_toolkit.get_skill("precommit")

        assert skill["name"] == "precommit" and "Pre-Commit Gate" in skill["stub"]
        assert "verify" in [module["name"] if isinstance(module, dict) else module for module in skill["modules"]]

    def test_get_skill_raises_for_a_skill_that_does_not_exist(self):
        with pytest.raises(agent_toolkit.ToolError, match="Unknown skill: deploy-rocket"):
            agent_toolkit.get_skill("deploy-rocket")

    def test_get_module_gives_the_text_of_the_module(self):
        assert agent_toolkit.get_module("precommit", "verify") == (
            ROOT / "skills" / "precommit" / "modules" / "verify.md").read_text(encoding="utf-8")

    def test_get_module_refuses_a_path_outside_the_skill(self):
        with pytest.raises(agent_toolkit.ToolError, match="Invalid module name"):
            agent_toolkit.get_module("precommit", "../../gates")

    def test_get_role_gives_text_for_the_role(self):
        assert "backend" in agent_toolkit.get_role("backend").lower()

    def test_role_context_detects_roles_from_the_project_files(self, tmp_path):
        (tmp_path / "package.json").write_text(json.dumps({"dependencies": {"react": "^19.0.0", "express": "^5.0.0"}}))

        found = agent_toolkit.role_context(tmp_path)

        assert {role["name"] for role in found["roles"]} == {"frontend", "backend"}
        assert found["roles"][0]["signals"] == ["react"] and "frontend" in found["context"].lower()

    def test_role_context_raises_for_a_folder_that_is_not_there(self, tmp_path):
        with pytest.raises(agent_toolkit.ToolError, match="Directory not found"):
            agent_toolkit.role_context(tmp_path / "missing")


class TestPlansModelsAndHosts:
    def test_build_plan_and_plan_to_text_give_ordered_steps(self):
        plan = agent_toolkit.build_plan("backend", "bug_fix", ["backend", "qa"])

        assert plan["primary"] == "backend" and plan["task_type"] == "bug_fix" and plan["steps"]
        assert "bug_fix" in agent_toolkit.plan_to_text(plan)

    def test_select_model_names_a_model_and_why(self):
        chosen = agent_toolkit.select_model("code_generation")

        assert chosen["model"] == "sonnet" and chosen["reason"]

    def test_resolve_host_and_bootstrap_text_for_a_named_host(self):
        assert "hooks" in agent_toolkit.resolve_host({"trajectory_id": "t-1", "agent_action_name": "pre_run_command"})
        assert len(agent_toolkit.bootstrap_text("cursor")) > 100


class TestCallTool:
    def test_call_tool_runs_a_tool_by_name(self):
        assert agent_toolkit.call_tool("get_module", skill="precommit", module="verify")["module"] == "verify"

    def test_call_tool_raises_for_a_name_that_is_not_a_tool(self):
        with pytest.raises(agent_toolkit.ToolError, match="Unknown tool: delete_everything"):
            agent_toolkit.call_tool("delete_everything")


class TestWrongInputIsAToolError:
    def test_call_tool_without_a_needed_argument(self):
        with pytest.raises(agent_toolkit.ToolError, match="get_module: missing argument 'skill'"):
            agent_toolkit.call_tool("get_module")

    def test_plan_to_text_of_something_that_is_not_a_plan(self):
        with pytest.raises(agent_toolkit.ToolError, match="plan_to_text: missing argument 'task_type'"):
            agent_toolkit.plan_to_text({})

    @pytest.mark.parametrize("name", ["nope", "../hooks", ""])
    def test_get_role_of_a_role_that_does_not_exist(self, name):
        with pytest.raises(agent_toolkit.ToolError, match="Unknown role"):
            agent_toolkit.get_role(name)

    def test_get_role_at_a_depth_that_does_not_exist(self):
        with pytest.raises(agent_toolkit.ToolError, match="Unknown depth: bogus; use compact, checks or full"):
            agent_toolkit.get_role("backend", "bogus")

    def test_build_plan_for_an_unknown_role_or_kind_of_task(self):
        with pytest.raises(agent_toolkit.ToolError, match="Unknown role: nope"):
            agent_toolkit.build_plan("nope", "bug_fix", ["nope"])
        with pytest.raises(agent_toolkit.ToolError, match="Unknown role: wizard"):
            agent_toolkit.build_plan("backend", "bug_fix", ["backend", "wizard"])
        with pytest.raises(agent_toolkit.ToolError, match="Unknown task type: party; use new_feature, bug_fix, refactor or migration"):
            agent_toolkit.build_plan("backend", "party", ["backend"])

    def test_known_roles_gives_the_names_back_or_names_the_stranger(self):
        assert agent_toolkit.known_roles(("backend", "frontend")) == ["backend", "frontend"]
        with pytest.raises(agent_toolkit.ToolError, match="Unknown role: Backend"):
            agent_toolkit.known_roles(["backend", "Backend"])

    def test_role_context_for_a_role_that_does_not_exist(self, tmp_path):
        with pytest.raises(agent_toolkit.ToolError, match="Unknown role: nope"):
            agent_toolkit.role_context(tmp_path, roles=["backend", "nope"])


class TestGatesAndDoctor:
    def test_gate_status_says_what_a_commit_still_needs(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))

        status = agent_toolkit.gate_status(tmp_path)

        assert (status.commit_ready, status.commit_missing) == (False, ("precommit",))
        assert isinstance(status.push_ready, bool) and isinstance(status.push_missing, tuple)

    def test_gate_status_without_a_settings_file_agrees_with_the_hook(self, tmp_path):
        # the commit hook lets a project with no gates.json and no toolkit folder through
        status = agent_toolkit.gate_status(tmp_path)

        assert status == agent_toolkit.GateStatus(True, (), True, (), enforced=False)

    def test_gate_status_holds_a_project_whose_settings_file_went_missing(self, tmp_path):
        (tmp_path / ".agent-toolkit").mkdir()

        status = agent_toolkit.gate_status(tmp_path)

        assert (status.commit_ready, status.push_ready, status.enforced) == (False, False, True)
        assert "gates.json is missing" in status.commit_missing[0]

    def test_gate_status_in_signed_mode_asks_the_verifier_not_the_flag_files(self, tmp_path):
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "minimal", "gate_mode": "signed", "profile": "standard"}))

        status = agent_toolkit.gate_status(tmp_path)

        # `minimal` needs no flag file, so the old answer was "ready"; the hook would block
        assert (status.commit_ready, status.push_ready, status.enforced) == (False, False, True)
        assert status.commit_missing[0].startswith("signed mode:")

    def test_gate_status_is_marked_enforced_when_there_is_a_settings_file(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "minimal"}))

        assert agent_toolkit.gate_status(tmp_path) == agent_toolkit.GateStatus(True, (), True, (), enforced=True)

    def test_doctor_gives_the_report_as_text_and_a_problem_count(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "gaurded"}))

        report = agent_toolkit.doctor(tmp_path)

        assert report.problems >= 1 and report.ok is False
        assert "'gaurded' is not a mode" in report.text and report.text.startswith("Toolkit\n")


class TestCommands:
    def test_atk_runs_the_gate_command(self, tmp_path, capsys):
        assert cli.atk(["--project", str(tmp_path), "status"]) == 0
        assert "commit: BLOCKED" in capsys.readouterr().out

    def test_version_flag_prints_the_package_version(self, capsys):
        assert cli.atk(["--version"]) == 0
        assert capsys.readouterr().out.strip() == f"agent-toolkit {agent_toolkit.__version__}"

    def test_setup_shows_the_settings_of_a_project(self, tmp_path, capsys, monkeypatch):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        monkeypatch.chdir(tmp_path)

        assert cli.setup(["--status"]) == 0
        assert "Gate mode" in capsys.readouterr().out

    def test_python_dash_m_runs_atk(self, tmp_path):
        result = subprocess.run([sys.executable, "-m", "agent_toolkit", "--version"], cwd=ROOT, capture_output=True, text=True)

        assert result.stdout.strip() == f"agent-toolkit {agent_toolkit.__version__}"

    def test_mcp_answers_over_stdio(self):
        result = subprocess.run(
            [sys.executable, "-c", "from agent_toolkit import cli; cli.mcp()"], cwd=ROOT, capture_output=True, text=True,
            input='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n')

        assert json.loads(result.stdout)["result"]["serverInfo"] == {"name": "agent-toolkit", "version": agent_toolkit.__version__}


class TestThePackageDefinition:
    def test_the_commands_point_at_functions_that_exist(self):
        scripts = dict(re.findall(r'^([a-z-]+) = "agent_toolkit\.cli:([a-z_]+)"$', PYPROJECT, re.MULTILINE))

        assert scripts == {"atk": "atk", "agent-toolkit-setup": "setup", "agent-toolkit-mcp": "mcp"}
        assert all(callable(getattr(cli, name)) for name in scripts.values())

    def test_every_folder_the_toolkit_reads_at_run_time_is_put_in_the_package(self):
        included = re.search(r"^only-include = \[(.*?)\]", PYPROJECT, re.MULTILINE | re.DOTALL).group(1)
        included = set(re.findall(r'"([^"]+)"', included))
        moved = dict(re.findall(r'^"([^"]+)" = "agent_toolkit/_bundle/([^"]+)"$', PYPROJECT, re.MULTILINE))

        assert all(source == target for source, target in moved.items())
        forced = re.search(r"^\[tool\.hatch\.build\.targets\.wheel\.force-include\]\n(.*?)\n\n", PYPROJECT, re.MULTILINE | re.DOTALL).group(1)
        forced = set(re.findall(r'^"([^"]+)" = ', forced, re.MULTILINE))
        assert included | forced == set(moved) | {"agent_toolkit"}
        included |= forced
        assert all((ROOT / name).exists() for name in included)
        # every top-level folder of tracked Python or skill files the bundle's own code is in
        assert {"hooks", "scripts", "roles", "gate", "skills", "rules", "shared", "hosts", "agents", "functions",
                "templates", "toolkit_mcp", "install.sh"} <= included

    def test_the_sample_reports_signed_setup_seeds_from_are_in_the_package(self):
        # scripts/setup-signed-gates.sh and seed-gate-reports.sh read this folder from the toolkit
        assert '"tests/fixtures/gate-reports" = "agent_toolkit/_bundle/tests/fixtures/gate-reports"' in PYPROJECT
        for script in ("setup-signed-gates.sh", "seed-gate-reports.sh"):
            assert "tests/fixtures/gate-reports" in (ROOT / "scripts" / script).read_text(encoding="utf-8")

    def test_files_git_ignores_are_not_forced_into_the_package(self):
        # forcing a folder in skips the ignore rules: a wheel built from a used checkout would carry local files
        forced = re.search(r"^\[tool\.hatch\.build\.targets\.wheel\.force-include\]\n(.*?)\n\n", PYPROJECT, re.MULTILINE | re.DOTALL).group(1)
        assert all((ROOT / name).is_file() for name in re.findall(r'^"([^"]+)" = ', forced, re.MULTILINE))
        excluded = re.search(r"^\[tool\.hatch\.build\]\nexclude = \[(.*?)\]", PYPROJECT, re.MULTILINE | re.DOTALL).group(1)
        for pattern in ("**/*.key", "**/*.pem", "**/.env", "**/.gates", "**/.scratch", "roles/.learn-cache"):
            assert f'"{pattern}"' in excluded, pattern

    def test_nothing_outside_the_standard_library_is_required(self):
        assert re.search(r"^dependencies = \[\]$", PYPROJECT, re.MULTILINE)

    def test_the_install_lines_name_the_release_the_package_is(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        setup = (ROOT / "setup.sh").read_text(encoding="utf-8")
        tag = f"v{agent_toolkit.__version__}"

        assert f'AGENT_TOOLKIT_REF="${{AGENT_TOOLKIT_REF:-{tag}}}"' in setup
        assert re.findall(r"agent-toolkit(?:\.git)?@(v[0-9.]+)", readme) == [tag]
        library = (ROOT / "docs" / "library.md").read_text(encoding="utf-8")
        assert re.findall(r"agent-toolkit(?:\.git)?@(v[0-9.]+)", library) == [tag]
