"""install_host_hooks — Phase B."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks"))

from install_host_hooks import install_host_hooks


def test_install_cursor_writes_hooks_with_toolkit_path(tmp_path):
    result = install_host_hooks("cursor", tmp_path, toolkit_root=ROOT)
    assert result["ok"] is True
    assert result["mode"] == "structural"
    hooks = tmp_path / ".cursor" / "hooks.json"
    assert hooks.is_file()
    text = hooks.read_text(encoding="utf-8")
    assert str(ROOT) in text
    assert "gate_hook.py" in text
    assert (tmp_path / "AGENTS.md").is_file()


def test_install_gemini_is_cli_only(tmp_path):
    result = install_host_hooks("gemini", tmp_path, toolkit_root=ROOT)
    assert result["ok"] is True
    assert result["mode"] == "cli_only"
    assert (tmp_path / ".agent-toolkit" / "CLI_ONLY.md").is_file()
    assert (tmp_path / "AGENTS.md").is_file()


def test_install_grok_writes_hooks(tmp_path):
    result = install_host_hooks("grok-build", tmp_path, toolkit_root=ROOT)
    assert result["ok"] is True
    assert (tmp_path / ".grok" / "hooks.json").is_file()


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
