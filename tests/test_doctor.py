"""`atk doctor`: one place that says what is installed, what is enforced here, and what to fix."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks"))

import atk
import doctor
from doctor import OK, NOTE, PROBLEM
from install_host_hooks import install_host_hooks


def _texts(findings, level=None):
    return [finding.text for finding in findings if level is None or finding.level == level]


def _hook(event_command_pairs):
    hooks = {}
    for event, matcher, command in event_command_pairs:
        hooks.setdefault(event, []).append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
    return hooks


@pytest.fixture
def toolkit(tmp_path):
    """A small toolkit copy: two skills, one agent."""
    root = tmp_path / "agent-toolkit"
    for skill in ("precommit", "reviewer"):
        (root / "skills" / skill).mkdir(parents=True)
        (root / "skills" / skill / "SKILL.md").write_text(f"# {skill}\n")
    (root / "agents").mkdir()
    (root / "agents" / "rules-indexer.md").write_text("# rules-indexer\n")
    (root / "hooks").mkdir()
    return root


@pytest.fixture
def claude_home(tmp_path, toolkit):
    """Claude Code set up from that copy: hooks registered, every skill linked."""
    home = tmp_path / "home" / ".claude"
    (home / "skills").mkdir(parents=True)
    (home / "agents").mkdir()
    for skill in ("precommit", "reviewer"):
        (home / "skills" / skill).symlink_to(toolkit / "skills" / skill)
    (home / "agents" / "rules-indexer.md").symlink_to(toolkit / "agents" / "rules-indexer.md")
    settings = {"hooks": _hook([
        ("PreToolUse", "Bash", f"python3 {toolkit}/hooks/gate_hook.py"),
        ("SessionStart", "startup", f"python3 {toolkit}/hooks/session_init.py"),
        ("SessionStart", "compact", f"python3 {toolkit}/hooks/session_init.py"),
    ])}
    (home / "settings.json").write_text(json.dumps(settings))
    return home


def _settings(claude_home, **changes):
    path = claude_home / "settings.json"
    settings = json.loads(path.read_text())
    settings.update(changes)
    path.write_text(json.dumps(settings))


def _install_plugin(claude_home, enabled):
    (claude_home / "plugins").mkdir()
    (claude_home / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {"agent-toolkit@agent-toolkit": [{"scope": "user"}]}}))
    _settings(claude_home, enabledPlugins={"agent-toolkit@agent-toolkit": enabled})


class TestClaudeCodeInstall:
    def test_a_clean_install_has_no_problems(self, claude_home, toolkit):
        findings = doctor.check_claude_code(claude_home, toolkit)

        assert _texts(findings, PROBLEM) == []
        assert "Hooks: 3 registered from this copy" in _texts(findings, OK)
        assert "Skills: 2 of 2 linked" in _texts(findings, OK)

    def test_the_same_hook_under_two_matchers_is_not_a_repeat(self, claude_home, toolkit):
        assert not any("twice" in text for text in _texts(doctor.check_claude_code(claude_home, toolkit)))

    def test_a_hook_registered_twice_for_the_same_event_and_matcher_is_a_problem(self, claude_home, toolkit):
        command = f"python3 {toolkit}/hooks/gate_hook.py"
        _settings(claude_home, hooks=_hook([("PreToolUse", "Bash", command), ("PreToolUse", "Bash", command)]))

        problems = _texts(doctor.check_claude_code(claude_home, toolkit), PROBLEM)

        assert problems == ["Hooks: gate_hook.py is registered twice on PreToolUse, so it runs twice"]

    def test_no_hooks_at_all_says_how_to_install(self, claude_home, toolkit):
        _settings(claude_home, hooks={})

        [problem] = [f for f in doctor.check_claude_code(claude_home, toolkit) if f.level == PROBLEM]

        assert problem.text == "Hooks: none registered, so nothing is enforced in Claude Code"
        assert problem.fix == f"cd {toolkit} && ./install.sh"

    def test_the_pip_package_beside_a_checkout_install_is_not_a_problem(self, claude_home, toolkit, tmp_path):
        bundle = tmp_path / "site-packages" / "agent_toolkit" / "_bundle"
        (bundle / "skills" / "precommit").mkdir(parents=True)
        (bundle / "skills" / "precommit" / "SKILL.md").write_text("# precommit\n")
        (bundle.parent / "_version.py").write_text('__version__ = "0.2.0"\n')

        findings = doctor.check_claude_code(claude_home, bundle)

        assert _texts(findings, PROBLEM) == []
        assert _texts(findings) == [
            f"Hooks: 3 registered from the checkout at {toolkit}; the pip package reports, the checkout enforces"]

    def test_the_pip_package_alone_says_hooks_come_from_a_checkout(self, claude_home, tmp_path):
        bundle = tmp_path / "site-packages" / "agent_toolkit" / "_bundle"
        bundle.mkdir(parents=True)
        (bundle.parent / "_version.py").write_text('__version__ = "0.2.0"\n')
        _settings(claude_home, hooks={})

        [problem] = doctor.check_claude_code(claude_home, bundle)

        assert problem.level == PROBLEM
        assert problem.text == "Hooks: none registered, so nothing is enforced in Claude Code"
        assert "site-packages" not in problem.fix and "git clone" in problem.fix and "install.sh" in problem.fix

    def test_hooks_that_point_at_another_copy_are_named(self, claude_home, toolkit):
        _settings(claude_home, hooks=_hook([("PreToolUse", "Bash", "python3 /opt/old/agent-toolkit/hooks/gate_hook.py")]))

        problems = _texts(doctor.check_claude_code(claude_home, toolkit), PROBLEM)

        assert "Hooks: 1 registered from another copy: /opt/old/agent-toolkit" in problems

    def test_a_skill_that_is_not_linked_is_named(self, claude_home, toolkit):
        (claude_home / "skills" / "reviewer").unlink()

        [problem] = [f for f in doctor.check_claude_code(claude_home, toolkit) if f.level == PROBLEM]

        assert problem.text == "Skills: 1 of 2 linked; missing: reviewer"
        assert problem.fix == f"cd {toolkit} && ./install.sh"

    def test_a_link_whose_file_is_gone_is_a_problem(self, claude_home, toolkit):
        (claude_home / "agents" / "test-generator.md").symlink_to(toolkit / "agents" / "test-generator.md")

        problems = _texts(doctor.check_claude_code(claude_home, toolkit), PROBLEM)

        assert "Links: 1 point at files this copy no longer has: test-generator.md" in problems

    def test_an_enabled_plugin_copy_beside_the_hooks_is_a_double_install(self, claude_home, toolkit):
        _install_plugin(claude_home, enabled=True)

        [problem] = [f for f in doctor.check_claude_code(claude_home, toolkit) if f.level == PROBLEM]

        assert problem.text == "Installed twice: this copy and an enabled plugin copy. Every hook runs twice"
        assert problem.fix == "claude plugin disable agent-toolkit@agent-toolkit"

    def test_a_disabled_plugin_copy_is_only_mentioned(self, claude_home, toolkit):
        _install_plugin(claude_home, enabled=False)

        findings = doctor.check_claude_code(claude_home, toolkit)

        assert _texts(findings, PROBLEM) == []
        assert "Plugin copy: installed, disabled" in _texts(findings, NOTE)

    def test_the_plugin_alone_is_a_complete_install(self, claude_home, toolkit):
        _install_plugin(claude_home, enabled=True)
        _settings(claude_home, hooks={})
        for link in (claude_home / "skills").iterdir():
            link.unlink()

        findings = doctor.check_claude_code(claude_home, toolkit)

        assert _texts(findings, PROBLEM) == []
        assert "Installed as a Claude Code plugin; hooks and skills come from the plugin copy" in _texts(findings, OK)

    def test_a_machine_without_claude_code_is_only_a_note(self, tmp_path, toolkit):
        findings = doctor.check_claude_code(tmp_path / "nobody" / ".claude", toolkit)

        assert [(f.level, f.text) for f in findings] == [(NOTE, "Claude Code is not set up on this machine")]

    def test_settings_that_are_not_json_are_a_problem_not_a_crash(self, claude_home, toolkit):
        (claude_home / "settings.json").write_text("{ not json")

        assert "Hooks: none registered, so nothing is enforced in Claude Code" in _texts(
            doctor.check_claude_code(claude_home, toolkit), PROBLEM)


class TestHostsInTheProject:
    def test_cursor_without_its_hooks_file_says_what_to_run(self, tmp_path):
        (tmp_path / ".cursor").mkdir()

        [finding] = doctor.check_hosts(tmp_path, ROOT)

        assert (finding.level, finding.text) == (PROBLEM, "cursor: hooks are not installed, so nothing is enforced")
        assert finding.fix == f"{ROOT}/install.sh --host cursor --project {tmp_path}"

    def test_cursor_with_hooks_from_this_copy_is_enforced(self, tmp_path):
        (tmp_path / ".cursor").mkdir()
        (tmp_path / ".cursor" / "hooks.json").write_text(json.dumps({"command": f"python3 {ROOT}/hooks/host_hook.py --host cursor"}))

        [finding] = doctor.check_hosts(tmp_path, ROOT)

        assert (finding.level, finding.text) == (OK, "cursor: hooks installed; commit and push are blocked until the gates pass")

    def test_cursor_hooks_from_another_copy_are_a_problem(self, tmp_path):
        (tmp_path / ".cursor").mkdir()
        (tmp_path / ".cursor" / "hooks.json").write_text('{"command": "python3 /opt/old/agent-toolkit/hooks/gate_hook.py"}')

        [finding] = doctor.check_hosts(tmp_path, ROOT)

        assert (finding.level, finding.text) == (PROBLEM, "cursor: the hooks file does not point at this copy of the toolkit")

    def test_a_hooks_file_from_an_earlier_version_enforces_nothing(self, tmp_path):
        (tmp_path / ".cursor").mkdir()
        (tmp_path / ".cursor" / "hooks.json").write_text(json.dumps({"command": f"python3 {ROOT}/hooks/gate_hook.py"}))

        [finding] = doctor.check_hosts(tmp_path, ROOT)

        assert finding.level == PROBLEM and "from an earlier version" in finding.text
        assert finding.fix == f"{ROOT}/install.sh --host cursor --project {tmp_path}"

    def test_a_host_without_hooks_is_told_commits_go_through_atk(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "load_host_config", lambda _host: {"hooks": "cli_only"})
        host = "windsurf"
        (tmp_path / ".windsurf").mkdir()

        [finding] = doctor.check_hosts(tmp_path, ROOT)

        assert finding.level == NOTE
        assert finding.text == f"{host}: no hooks on this host; commits are gated only when made through atk"
        assert finding.fix == f'python3 {ROOT}/scripts/atk.py --project {tmp_path} commit -m "message"'

    def test_a_project_with_no_host_folder_has_nothing_to_report(self, tmp_path):
        assert doctor.check_hosts(tmp_path, ROOT) == []

    def test_every_host_in_the_project_is_reported(self, tmp_path):
        for folder in (".cursor", ".windsurf", ".codex"):
            (tmp_path / folder).mkdir()

        assert [f.text.split(":")[0] for f in doctor.check_hosts(tmp_path, ROOT)] == ["codex-cli", "cursor", "windsurf"]


class TestProjectSettings:
    def _write(self, project, config):
        (project / "gates.json").write_text(json.dumps(config))

    def test_the_mode_gate_mode_and_profile_are_shown(self, tmp_path):
        self._write(tmp_path, {"mode": "guarded", "gate_mode": "signed", "profile": "python"})

        assert _texts(doctor.check_settings(tmp_path), OK) == ["Mode: guarded", "Gate mode: signed", "Profile: python"]

    def test_a_profile_under_legacy_gates_is_said_to_have_no_effect(self, tmp_path):
        """Profiles choose the required skills only in signed gate mode; in legacy mode the mode does."""
        self._write(tmp_path, {"mode": "standard", "profile": "paranoid"})

        findings = doctor.check_settings(tmp_path)

        assert _texts(findings, OK) == ["Mode: standard", "Gate mode: legacy"]
        assert _texts(findings, NOTE) == [
            "Profile: paranoid has no effect here; profiles apply only in signed gate mode, and the mode decides"]

    def test_a_packaged_copy_reports_the_package_version(self, tmp_path):
        bundle = tmp_path / "agent_toolkit" / "_bundle"
        bundle.mkdir(parents=True)
        (tmp_path / "agent_toolkit" / "_version.py").write_text('__version__ = "0.2.0"\n')

        assert doctor.toolkit_version(bundle) == "0.2.0"

    def test_a_rust_project_with_no_commands_is_told_which_to_set(self, tmp_path):
        self._write(tmp_path, {"mode": "default"})
        (tmp_path / "Cargo.toml").write_text("[package]\n")

        [note] = [f for f in doctor.check_settings(tmp_path) if f.text.startswith("Commands:")]

        assert note.level == NOTE
        assert note.text == "Commands: this looks like a Rust project and gates.json names no test_command or lint_command"
        assert note.fix == (
            'agent-toolkit-setup --test-command "cargo test" --lint-command "cargo clippy --all-targets -- -D warnings"')

    def test_only_the_missing_command_is_suggested(self, tmp_path):
        self._write(tmp_path, {"mode": "default", "test_command": "go test ./..."})
        (tmp_path / "go.mod").write_text("module shop\n")

        [note] = [f for f in doctor.check_settings(tmp_path) if f.text.startswith("Commands:")]

        assert note.text.endswith("names no lint_command") and note.fix == 'agent-toolkit-setup --lint-command "go vet ./..."'

    def test_a_project_with_both_commands_or_no_known_project_file_gets_no_suggestion(self, tmp_path):
        self._write(tmp_path, {"mode": "default"})
        assert [f for f in doctor.check_settings(tmp_path) if f.text.startswith("Commands:")] == []
        (tmp_path / "Cargo.toml").write_text("[package]\n")
        self._write(tmp_path, {"mode": "default", "test_command": "cargo test", "lint_command": "cargo clippy"})
        assert [f for f in doctor.check_settings(tmp_path) if f.text.startswith("Commands:")] == []

    def test_a_misspelt_mode_is_a_problem_with_the_command_that_fixes_it(self, tmp_path):
        self._write(tmp_path, {"mode": "gaurded"})

        [problem] = [f for f in doctor.check_settings(tmp_path) if f.level == PROBLEM]

        assert problem.text == "Mode: 'gaurded' is not a mode; 'safe', the strictest, is enforced until it is fixed"
        assert problem.fix == "agent-toolkit-setup --mode <name>"

    def test_a_gate_command_the_gate_refuses_is_a_problem(self, tmp_path):
        self._write(tmp_path, {"mode": "default", "lint_command": "echo ok"})

        problems = _texts(doctor.check_settings(tmp_path), PROBLEM)

        assert len(problems) == 1 and problems[0].startswith("lint_command: the gate refuses to run it")

    def test_no_settings_file_means_the_gates_are_off(self, tmp_path):
        [finding] = doctor.check_settings(tmp_path)

        assert (finding.level, finding.text) == (NOTE, "No gates.json: this is not a toolkit project and nothing is gated")
        assert finding.fix == "agent-toolkit-setup"

    def test_an_unreadable_settings_file_is_a_problem(self, tmp_path):
        (tmp_path / "gates.json").write_text("{ not json")

        [finding] = doctor.check_settings(tmp_path)

        assert finding.level == PROBLEM and finding.text.startswith("gates.json cannot be read")


class TestGates:
    def test_each_action_is_ready_or_names_what_is_missing(self, tmp_path):
        answers = {"commit": (False, ["precommit"]), "push": (True, [])}

        findings = doctor.check_gates(tmp_path, lambda project, action: answers[action])

        assert [(f.level, f.text) for f in findings] == [
            (NOTE, "commit: blocked until these pass: precommit"), (OK, "push: ready")]


class TestToolkitVersion:
    def test_a_copy_that_is_not_a_git_checkout_has_no_version(self, toolkit):
        assert doctor.toolkit_version(toolkit) == "unknown"

    def test_a_tagged_checkout_reports_its_tag(self, toolkit):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Ana", "-c", "user.email=ana@example.com", *args],
                           cwd=toolkit, check=True, capture_output=True)
        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", "Start")
        git("tag", "v0.1.0")

        assert doctor.toolkit_version(toolkit) == "v0.1.0"


class TestTheReport:
    SECTIONS = [
        ("Toolkit", [doctor.Finding(OK, "Version: v0.1.0")]),
        ("Claude Code", [doctor.Finding(PROBLEM, "Skills: 1 of 2 linked; missing: reviewer", "cd /opt/agent-toolkit && ./install.sh")]),
        ("Hosts in this project", []),
        ("Gates", [doctor.Finding(NOTE, "commit: blocked until these pass: precommit")]),
    ]

    def test_it_prints_each_section_that_has_something_and_the_fix_under_a_problem(self):
        assert doctor.render(self.SECTIONS).splitlines() == [
            "Toolkit",
            "  ok       Version: v0.1.0",
            "Claude Code",
            "  PROBLEM  Skills: 1 of 2 linked; missing: reviewer",
            "           fix: cd /opt/agent-toolkit && ./install.sh",
            "Gates",
            "  note     commit: blocked until these pass: precommit",
            "",
            "1 problem found.",
        ]

    def test_a_report_with_no_problems_says_so(self):
        assert doctor.render(self.SECTIONS[:1]).splitlines()[-1] == "No problems found."

    def test_it_exits_1_only_when_there_is_a_problem(self):
        assert (doctor.exit_code(self.SECTIONS), doctor.exit_code(self.SECTIONS[:1])) == (1, 0)


class TestTheCommand:
    def test_atk_doctor_reports_on_the_project_it_is_given(self, tmp_path, claude_home, capsys, monkeypatch):
        install_host_hooks("windsurf", tmp_path, toolkit_root=ROOT)
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
        monkeypatch.setattr(doctor.Path, "home", classmethod(lambda cls: tmp_path / "nobody"))

        code = atk.main(["--project", str(tmp_path), "doctor"])

        out = capsys.readouterr().out
        assert code == 0
        assert "windsurf: hooks installed" in out and "Mode: default" in out
        assert "commit: blocked until these pass: precommit" in out
        assert out.rstrip().endswith("No problems found.")

    def test_it_runs_as_a_script(self, tmp_path):
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(tmp_path), "doctor"],
                                capture_output=True, text=True)

        assert result.returncode in (0, 1) and result.stdout.startswith("Toolkit\n")
        assert "Traceback" not in result.stderr
