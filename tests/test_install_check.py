"""install_check — a second copy of the toolkit, and links left by an old one."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import install_check

PLUGIN_KEY = "agent-toolkit@agent-toolkit"


def _claude_home(tmp_path: Path, installed: dict, enabled: dict | None) -> Path:
    home = tmp_path / ".claude"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": installed}))
    if enabled is not None:
        (home / "settings.json").write_text(json.dumps({"enabledPlugins": enabled}))
    return home


class TestPluginCopy:
    def test_no_plugin_files_means_no_plugin_copy(self, tmp_path):
        assert install_check.plugin_copy(tmp_path / ".claude") == install_check.ABSENT

    def test_an_enabled_plugin_copy_is_found(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{"scope": "user"}]}, {PLUGIN_KEY: True})

        assert install_check.plugin_copy(home) == install_check.ENABLED

    def test_a_disabled_plugin_copy_is_not_a_second_install(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{"scope": "user"}]}, {PLUGIN_KEY: False})

        assert install_check.plugin_copy(home) == install_check.DISABLED

    def test_a_plugin_enabled_but_no_longer_installed_is_absent(self, tmp_path):
        home = _claude_home(tmp_path, {}, {PLUGIN_KEY: True})

        assert install_check.plugin_copy(home) == install_check.ABSENT

    def test_the_plugin_is_matched_by_name_from_any_marketplace(self, tmp_path):
        home = _claude_home(tmp_path, {"agent-toolkit@a-fork": [{}]}, {"agent-toolkit@a-fork": True})

        assert install_check.plugin_copy(home) == install_check.ENABLED

    def test_another_plugin_is_not_the_toolkit(self, tmp_path):
        home = _claude_home(tmp_path, {"warp@claude-code-warp": [{}]}, {"warp@claude-code-warp": True})

        assert install_check.plugin_copy(home) == install_check.ABSENT

    @pytest.mark.parametrize("text", ["", "{not json", "[]", '{"plugins": []}'])
    def test_an_unreadable_plugin_list_does_not_stop_the_install(self, tmp_path, text):
        home = tmp_path / ".claude"
        (home / "plugins").mkdir(parents=True)
        (home / "plugins" / "installed_plugins.json").write_text(text)

        assert install_check.plugin_copy(home) == install_check.ABSENT

    def test_an_installed_plugin_with_no_enabled_entry_counts_as_disabled(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{}]}, None)

        assert install_check.plugin_copy(home) == install_check.DISABLED


class TestStaleLinks:
    def _toolkit(self, tmp_path: Path) -> Path:
        toolkit = tmp_path / "dev" / "agent-toolkit"
        (toolkit / "skills" / "reviewer").mkdir(parents=True)
        (toolkit / "agents").mkdir()
        (toolkit / "agents" / "rules-indexer.md").write_text("x")
        return toolkit

    def test_a_link_to_a_file_the_toolkit_removed_is_stale(self, tmp_path):
        toolkit = self._toolkit(tmp_path)
        dest = tmp_path / "agents"
        dest.mkdir()
        (dest / "code-reviewer.md").symlink_to(toolkit / "agents" / "code-reviewer.md")
        (dest / "rules-indexer.md").symlink_to(toolkit / "agents" / "rules-indexer.md")

        found = install_check.sort_links(dest, toolkit)

        assert [link.name for link in found.dangling] == ["code-reviewer.md"]
        assert found.other_copy == []

    def test_a_dangling_link_to_somewhere_else_is_left_alone(self, tmp_path):
        toolkit = self._toolkit(tmp_path)
        dest = tmp_path / "skills"
        dest.mkdir()
        (dest / "mine").symlink_to(tmp_path / "my-own-skills" / "mine")

        assert install_check.sort_links(dest, toolkit).dangling == []

    def test_a_link_into_another_toolkit_copy_is_reported_not_removed(self, tmp_path):
        toolkit = self._toolkit(tmp_path)
        old_copy = tmp_path / ".claude" / "agent-toolkit" / "skills" / "readme"
        old_copy.mkdir(parents=True)
        dest = tmp_path / "skills"
        dest.mkdir()
        (dest / "readme").symlink_to(old_copy)
        (dest / "reviewer").symlink_to(toolkit / "skills" / "reviewer")

        found = install_check.sort_links(dest, toolkit)

        assert found.dangling == []
        assert [link.name for link in found.other_copy] == ["readme"]

    def test_real_files_and_directories_are_never_listed(self, tmp_path):
        toolkit = self._toolkit(tmp_path)
        dest = tmp_path / "skills"
        (dest / "shared").mkdir(parents=True)
        (dest / "notes.md").write_text("x")

        found = install_check.sort_links(dest, toolkit)

        assert found.dangling == [] and found.other_copy == []

    def test_a_missing_folder_has_no_links(self, tmp_path):
        found = install_check.sort_links(tmp_path / "nowhere", self._toolkit(tmp_path))

        assert found.dangling == [] and found.other_copy == []


class TestCommandLine:
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(REPO / "scripts" / "install_check.py"), *args],
                              capture_output=True, text=True)

    def test_an_enabled_plugin_copy_exits_3_and_says_how_to_fix_it(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{}]}, {PLUGIN_KEY: True})

        done = self._run("plugin", "--claude-home", str(home))

        assert done.returncode == 3
        assert f"claude plugin disable {PLUGIN_KEY}" in done.stderr

    def test_no_plugin_copy_exits_0_and_says_nothing(self, tmp_path):
        done = self._run("plugin", "--claude-home", str(tmp_path / ".claude"))

        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")

    def test_clean_removes_only_the_dangling_toolkit_links(self, tmp_path):
        toolkit = tmp_path / "agent-toolkit"
        (toolkit / "agents").mkdir(parents=True)
        (toolkit / "agents" / "kept.md").write_text("x")
        dest = tmp_path / "agents"
        dest.mkdir()
        (dest / "gone.md").symlink_to(toolkit / "agents" / "gone.md")
        (dest / "kept.md").symlink_to(toolkit / "agents" / "kept.md")
        (dest / "own.md").write_text("x")

        done = self._run("links", "--toolkit", str(toolkit), "--remove", str(dest))

        assert done.returncode == 0
        assert sorted(path.name for path in dest.iterdir()) == ["kept.md", "own.md"]
        assert "[cleaned] gone.md" in done.stdout

    def test_without_remove_nothing_is_deleted(self, tmp_path):
        toolkit = tmp_path / "agent-toolkit"
        (toolkit / "agents").mkdir(parents=True)
        dest = tmp_path / "agents"
        dest.mkdir()
        (dest / "gone.md").symlink_to(toolkit / "agents" / "gone.md")

        done = self._run("links", "--toolkit", str(toolkit), str(dest))

        assert (dest / "gone.md").is_symlink()
        assert "[stale] gone.md" in done.stdout


class TestLinksThisToolkitDidNotMake:
    def test_a_dangling_link_into_another_agent_toolkit_folder_is_left_alone(self, tmp_path):
        toolkit = tmp_path / "dev" / "agent-toolkit"
        (toolkit / "skills").mkdir(parents=True)
        dest = tmp_path / "skills"
        dest.mkdir()
        (dest / "unmounted").symlink_to("/Volumes/NotMounted/agent-toolkit/skills/reviewer")
        (dest / "relative").symlink_to("../other/agent-toolkit/gone")

        found = install_check.sort_links(dest, toolkit)

        assert found.dangling == []
        assert sorted(link.name for link in found.other_copy) == ["relative", "unmounted"]

    def test_remove_leaves_them_in_place(self, tmp_path):
        toolkit = tmp_path / "dev" / "agent-toolkit"
        (toolkit / "skills").mkdir(parents=True)
        dest = tmp_path / "skills"
        dest.mkdir()
        (dest / "unmounted").symlink_to("/Volumes/NotMounted/agent-toolkit/skills/reviewer")

        assert install_check.main(["links", "--toolkit", str(toolkit), "--remove", str(dest)]) == 0
        assert (dest / "unmounted").is_symlink()

    def test_a_relative_dangling_link_into_this_toolkit_is_stale(self, tmp_path):
        toolkit = tmp_path / "agent-toolkit"
        (toolkit / "agents").mkdir(parents=True)
        dest = tmp_path / "agents"
        dest.mkdir()
        (dest / "gone.md").symlink_to("../agent-toolkit/agents/gone.md")

        assert [link.name for link in install_check.sort_links(dest, toolkit).dangling] == ["gone.md"]


class TestSessionStartWarning:
    def test_two_copies_are_reported(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{}]}, {PLUGIN_KEY: True})

        warning = install_check.double_install_warning(home, tmp_path / "dev" / "agent-toolkit")

        assert "installed twice" in warning and f"claude plugin disable {PLUGIN_KEY}" in warning

    def test_the_plugin_copy_does_not_report_itself(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{}]}, {PLUGIN_KEY: True})
        plugin_copy = home / "plugins" / "cache" / "agent-toolkit" / "agent-toolkit" / "bd39b807844f"

        assert install_check.double_install_warning(home, plugin_copy) == ""

    def test_one_copy_says_nothing(self, tmp_path):
        home = _claude_home(tmp_path, {PLUGIN_KEY: [{}]}, {PLUGIN_KEY: False})

        assert install_check.double_install_warning(home, tmp_path / "dev" / "agent-toolkit") == ""


class TestInstallerRefusesASecondCopy:
    """install.sh is run for real, in a home folder made for the test."""

    def _install(self, tmp_path, *flags):
        home = tmp_path / "home"
        _claude_home(home, {PLUGIN_KEY: [{}]}, {PLUGIN_KEY: True})
        work = tmp_path / "work"
        work.mkdir()
        done = subprocess.run(["bash", str(REPO / "install.sh"), *flags], cwd=work, capture_output=True, text=True,
                              env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
                              timeout=60)
        return home, done

    def test_a_full_install_stops_with_exit_3_and_links_nothing(self, tmp_path):
        home, done = self._install(tmp_path)

        assert done.returncode == 3
        assert "claude plugin disable" in done.stderr
        assert not (home / ".claude" / "skills").exists()
        assert not (home / ".claude" / "agents").exists()

    def test_a_fault_in_the_check_does_not_read_as_a_double_install(self):
        text = (REPO / "install.sh").read_text()

        assert '[ "$check_code" -eq 3 ]' in text

    def test_the_installer_cleans_stale_links(self):
        assert "install_check.py\" links" in (REPO / "install.sh").read_text()


class TestSessionMonitorMatcher:
    """An older install registered the session monitor without the Read tool, so reads went unchecked."""

    MONITOR = "python3 /Users/maria/agent-toolkit/hooks/session_monitor.py"

    def _settings(self, tmp_path: Path, matcher: str) -> Path:
        path = tmp_path / "settings.json"
        path.write_text(json.dumps({
            "model": "opus",
            "hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /x/hooks/gate_hook.py"}]},
                {"matcher": matcher, "hooks": [{"type": "command", "command": self.MONITOR, "timeout": 5}]},
            ]},
        }, indent=2))
        return path

    def _matchers(self, path: Path) -> list:
        return [entry["matcher"] for entry in json.loads(path.read_text())["hooks"]["PreToolUse"]]

    def test_the_matcher_of_an_older_install_gains_the_missing_tools(self, tmp_path):
        path = self._settings(tmp_path, "Bash|Write|Edit|Skill")

        assert install_check.widen_monitor_matcher(path) is True
        assert self._matchers(path) == ["Bash", "Bash|Write|Edit|Skill|Read|mcp__agent-toolkit__stamp_skill"]
        assert json.loads(path.read_text())["model"] == "opus"

    def test_a_current_matcher_is_left_alone_and_the_file_is_not_rewritten(self, tmp_path):
        path = self._settings(tmp_path, install_check.MONITOR_MATCHER)
        before = path.read_text()

        assert install_check.widen_monitor_matcher(path) is False
        assert path.read_text() == before

    def test_a_matcher_for_every_tool_is_left_alone(self, tmp_path):
        for everything in ("", "*"):
            path = self._settings(tmp_path, everything)

            assert install_check.widen_monitor_matcher(path) is False

    @pytest.mark.parametrize("content", ["", "{not json", "[]", '{"hooks": []}', '{"hooks": {"PreToolUse": "x"}}'])
    def test_a_missing_or_broken_settings_file_changes_nothing(self, tmp_path, content):
        path = tmp_path / "settings.json"
        if content:
            path.write_text(content)

        assert install_check.widen_monitor_matcher(path) is False
        assert (path.read_text() if path.exists() else "") == content

    def test_the_command_says_what_it_did(self, tmp_path, capsys):
        path = self._settings(tmp_path, "Bash|Write|Edit|Skill")

        assert install_check.main(["matcher", "--settings", str(path)]) == 0
        assert "[updated] session monitor hook now also sees Read" in capsys.readouterr().out

    def test_the_installer_registers_and_widens_with_the_same_matcher(self):
        text = (REPO / "install.sh").read_text()
        registered = json.loads((REPO / "hooks" / "hooks.json").read_text())

        assert 'install_check.py" matcher --settings "$SETTINGS_FILE"' in text
        assert text.count(f'"matcher": "{install_check.MONITOR_MATCHER}"') == 1  # one place, for a new settings file and for one that is there
        assert '"matcher": "Bash|Write|Edit|Skill"' not in text
        assert install_check.MONITOR_MATCHER in json.dumps(registered)
