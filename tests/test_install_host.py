"""install_host_hooks: each tool's hook file, in the shape and place its documentation gives."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks"))

from config_generator import SUPPORTED_TOOLS  # noqa: E402
from host_config import load_host_config  # noqa: E402
from install_host_hooks import HOST_DEST, install_host_hooks  # noqa: E402

FILES = {"cursor": ".cursor/hooks.json", "codex-cli": ".codex/hooks.json", "grok-build": ".grok/hooks/agent-toolkit.json",
         "windsurf": ".devin/hooks.v1.json", "gemini": ".gemini/settings.json"}
BEFORE = {"cursor": "preToolUse", "gemini": "BeforeTool"}


def _events(host, data):
    return data if host == "windsurf" else data["hooks"]


def _install(host, project):
    result = install_host_hooks(host, project, toolkit_root=ROOT)
    assert result["ok"] is True, result
    return json.loads((project / FILES[host]).read_text(encoding="utf-8"))


def _commands(host, data, event):
    entries = _events(host, data).get(event, [])
    return [entry["command"] for entry in entries] if host == "cursor" else [hook["command"] for entry in entries for hook in entry["hooks"]]


@pytest.mark.parametrize("host", sorted(FILES))
class TestEveryTool:
    def test_the_file_is_where_the_tool_reads_it_and_calls_the_one_script(self, host, tmp_path):
        data = _install(host, tmp_path)

        assert HOST_DEST[host] == FILES[host] == load_host_config(host)["hooks_config"]["path"]
        commands = _commands(host, data, BEFORE.get(host, "PreToolUse"))
        assert len(commands) == 1 and f"{ROOT}/hooks/host_hook.py" in commands[0] and commands[0].endswith(f"--host {host}")
        assert (tmp_path / "AGENTS.md").is_file()
        assert load_host_config(host)["hooks"] == "structural"

    def test_installing_twice_changes_nothing(self, host, tmp_path):
        assert _install(host, tmp_path) == _install(host, tmp_path)

    def test_what_the_user_has_there_stays(self, host, tmp_path):
        event = BEFORE.get(host, "PreToolUse")
        own = {"command": "./audit.sh"} if host == "cursor" else {"matcher": "x", "hooks": [{"type": "command", "command": "./audit.sh"}]}
        path = tmp_path / FILES[host]
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({event: [own]} if host == "windsurf" else {"theme": "dark", "hooks": {event: [own]}}))

        data = _install(host, tmp_path)

        assert "./audit.sh" in _commands(host, data, event) and len(_commands(host, data, event)) == 2
        assert host == "windsurf" or data["theme"] == "dark"

    def test_a_file_that_cannot_be_read_is_left_alone_and_said(self, host, tmp_path):
        path = tmp_path / FILES[host]
        path.parent.mkdir(parents=True)
        path.write_text("{ // my notes\n")

        result = install_host_hooks(host, tmp_path, toolkit_root=ROOT)

        assert result["ok"] is False and FILES[host] in result["error"]
        assert path.read_text() == "{ // my notes\n"


def test_cursors_file_has_the_version_and_flat_entries_it_asks_for(tmp_path):
    data = _install("cursor", tmp_path)

    assert data["version"] == 1
    assert set(data["hooks"]) == {"preToolUse", "postToolUse", "beforeSubmitPrompt", "sessionStart", "preCompact"}
    assert all("hooks" not in entry for entries in data["hooks"].values() for entry in entries)
    assert data["hooks"]["preToolUse"][0]["failClosed"] is True


def test_grok_refuses_when_the_hook_fails(tmp_path):
    before = _install("grok-build", tmp_path)["hooks"]["PreToolUse"][0]["hooks"][0]

    assert before["failClosed"] is True and before["type"] == "command"


def test_geminis_times_are_in_milliseconds_and_the_others_in_seconds(tmp_path):
    assert _install("gemini", tmp_path / "g")["hooks"]["BeforeTool"][0]["hooks"][0]["timeout"] == 60000
    assert _install("codex-cli", tmp_path / "c")["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] == 60


def test_the_users_codex_settings_are_not_touched(tmp_path):
    settings = tmp_path / ".codex" / "config.toml"
    settings.parent.mkdir()
    settings.write_text('model = "my-model"\n')

    _install("codex-cli", tmp_path)

    assert settings.read_text() == 'model = "my-model"\n'


@pytest.mark.parametrize("host, old", [
    ("codex-cli", ".codex/config.toml"), ("grok-build", ".grok/hooks.json"), ("windsurf", ".windsurf/hooks.json"),
])
def test_a_file_an_earlier_version_wrote_is_named_and_not_deleted(host, old, tmp_path):
    path = tmp_path / old
    path.parent.mkdir()
    path.write_text(f"python3 {ROOT}/hooks/gate_hook.py")

    result = install_host_hooks(host, tmp_path, toolkit_root=ROOT)

    assert result["no_longer_used"] == [old] and path.is_file()


def test_entries_an_earlier_version_wrote_into_cursors_file_are_replaced(tmp_path):
    path = tmp_path / ".cursor" / "hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"hooks": {"preToolUse": [{"matcher": "Shell", "hooks": [
        {"type": "command", "command": f"python3 {ROOT}/hooks/gate_hook.py", "timeout": 5}]}]}}))

    data = _install("cursor", tmp_path)

    assert len(data["hooks"]["preToolUse"]) == 1 and "gate_hook" not in json.dumps(data)


def test_a_path_with_a_space_is_quoted(tmp_path):
    from config_generator import host_config_data

    command = host_config_data("codex-cli", Path("/opt/my tools/agent-toolkit"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

    assert command == "python3 '/opt/my tools/agent-toolkit/hooks/host_hook.py' --host codex-cli"


def test_a_tool_nobody_knows_gets_the_command_line_way(tmp_path):
    result = install_host_hooks("default", tmp_path, toolkit_root=ROOT)

    assert result["ok"] is True and result["mode"] == "cli_only"
    assert (tmp_path / ".agent-toolkit" / "CLI_ONLY.md").is_file()


def test_every_hook_file_is_policy_the_agent_may_not_write():
    from gate_integrity import HOST_REGISTRATION_FILES, SETTINGS_FILES
    from path_protection import check_protected_paths
    from session_state import SessionState

    for path in FILES.values():
        assert check_protected_paths(SessionState(session_start="x"), "Write", f"/home/ana/shop/{path}", "")[0], path
        assert check_protected_paths(SessionState(session_start="x"), "Bash", "", f"echo x > {path}")[0], path
        assert path in HOST_REGISTRATION_FILES + SETTINGS_FILES


def test_the_document_says_what_is_enforced_where():
    text = (ROOT / "docs" / "other-llms.md").read_text()

    assert "## What pilot-assist enforces on each tool" in text
    table = text.split("## What pilot-assist enforces on each tool")[1].split("\n## ")[0]
    for name in ("Claude Code", "Cursor", "Codex", "Grok", "Windsurf", "Gemini"):
        assert name in table
    assert re.search(r"not (?:been )?tried", table), "it must say that no real tool was run"
    assert set(SUPPORTED_TOOLS) == {"claude-code", *FILES}


def test_a_hook_of_the_user_that_is_called_update_stays(tmp_path):
    path = tmp_path / ".cursor" / "hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"version": 1, "hooks": {"preToolUse": [{"command": "/opt/team/update.sh --check"}, {"command": f"bash {ROOT}/update.sh || true"}]}}))

    commands = _commands("cursor", _install("cursor", tmp_path), "preToolUse")

    assert "/opt/team/update.sh --check" in commands
    assert not any(f"{ROOT}/update.sh" in command for command in commands)


def test_an_old_file_that_is_not_ours_is_not_named(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('model = "o3"\n')

    assert "no_longer_used" not in install_host_hooks("codex-cli", tmp_path, toolkit_root=ROOT)


@pytest.mark.parametrize("host, how", [
    ("codex-cli", "/hooks"), ("grok-build", "/hooks-trust"), ("cursor", "trust"), ("windsurf", "Restricted Mode"), ("gemini", "trust"),
])
def test_the_user_is_told_what_must_be_done_before_the_hooks_run(tmp_path, host, how):
    """Seen in Codex 0.180.0 and Grok 1.0.116: hooks that are not trusted are skipped without a word, and the commit goes through."""
    result = install_host_hooks(host, tmp_path, toolkit_root=ROOT)

    assert how in result["do_this_first"] and "nothing is enforced" in result["do_this_first"]


def test_install_host_hooks_refuses_a_host_name_it_does_not_know(tmp_path):
    """`codex` used to install instructions only, with no hooks and no error."""
    result = install_host_hooks("codex", tmp_path, toolkit_root=ROOT)

    assert result["ok"] is False
    assert "unknown host 'codex'" in result["error"]
    assert "Did you mean codex-cli?" in result["error"]
    for known in ("cursor", "codex-cli", "grok-build", "gemini", "windsurf"):
        assert known in result["error"]
    assert not (tmp_path / ".agent-toolkit").exists()
    assert not (tmp_path / "AGENTS.md").exists()


def test_install_host_hooks_refuses_a_name_with_no_near_match(tmp_path):
    result = install_host_hooks("emacs", tmp_path, toolkit_root=ROOT)

    assert result["ok"] is False
    assert "Did you mean" not in result["error"]


def test_the_command_exits_with_an_error_for_an_unknown_host(tmp_path, capsys):
    from install_host_hooks import main

    assert main(["--host", "grok", "--project", str(tmp_path), "--toolkit", str(ROOT)]) != 0
    assert "Did you mean grok-build?" in capsys.readouterr().out
