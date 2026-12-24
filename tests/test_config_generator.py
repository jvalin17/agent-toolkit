"""Tests for scripts/config_generator.py — multi-tool config generation."""

import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from config_generator import (
    SUPPORTED_TOOLS,
    ToolkitHook,
    collect_toolkit_hooks,
    generate_claude_code,
    generate_all,
)


# --- ToolkitHook data class ---


class TestToolkitHook:
    def test_create(self):
        h = ToolkitHook(
            event="PreToolUse",
            matcher="Bash",
            command="python3 hooks/gate_hook.py",
            timeout=5,
        )
        assert h.event == "PreToolUse"
        assert h.matcher == "Bash"
        assert h.command == "python3 hooks/gate_hook.py"
        assert h.timeout == 5


# --- collect_toolkit_hooks ---


class TestCollectToolkitHooks:
    def test_collects_from_toolkit(self):
        hooks = collect_toolkit_hooks(ROOT)
        assert len(hooks) > 0
        events = {h.event for h in hooks}
        assert "PreToolUse" in events
        assert "PostToolUse" in events
        assert "UserPromptSubmit" in events

    def test_all_hooks_have_commands(self):
        hooks = collect_toolkit_hooks(ROOT)
        for h in hooks:
            assert h.command, f"Hook {h.event}/{h.matcher} has no command"

    def test_hooks_reference_existing_scripts(self):
        hooks = collect_toolkit_hooks(ROOT)
        for h in hooks:
            # Extract script path from command
            parts = h.command.split()
            script = parts[-1] if parts else ""
            # Only check python scripts (not bash -c or || true patterns)
            if script.endswith(".py"):
                script_name = Path(script).name
                assert (ROOT / "hooks" / script_name).exists(), (
                    f"Hook references {script_name} but it doesn't exist"
                )


# --- Compaction event per host ---


class TestCompactionEvent:
    """PostCompact is not a real hook event anywhere; each host gets its native name."""

    def _monitor_hooks(self, groups):
        return [h for g in groups for h in g["hooks"] if "session_monitor" in h["command"]]

    def test_only_grok_is_given_postcompact(self):
        """Grok has the event (its manual, 10-hooks.md); the others do not."""
        for tool, output in generate_all(collect_toolkit_hooks(ROOT), ROOT).items():
            assert tool == "grok-build" or '"PostCompact"' not in output, f"{tool} still emits PostCompact"

    def test_claude_code_uses_session_start_compact(self):
        parsed = json.loads(generate_claude_code(collect_toolkit_hooks(ROOT), ROOT))
        compact = [g for g in parsed["hooks"]["SessionStart"] if g["matcher"] == "compact"]
        assert len(compact) == 1
        assert len(self._monitor_hooks(compact)) == 1

    def test_every_other_tool_gets_a_compaction_it_knows(self):
        """Codex starts the session again (source "compact"); the others have an event for it."""
        made = generate_all([], ROOT)
        assert "preCompact" in json.loads(made["cursor"])["hooks"]
        assert "PreCompress" in json.loads(made["gemini"])["hooks"]
        assert "PostCompaction" in json.loads(made["windsurf"])
        assert "SessionStart" in json.loads(made["codex-cli"])["hooks"]
        assert "PostCompact" in json.loads(made["grok-build"])["hooks"]  # its manual: compaction never starts the session again


# --- Claude Code output ---


class TestGenerateClaudeCode:
    def test_produces_valid_json(self):
        hooks = collect_toolkit_hooks(ROOT)
        result = generate_claude_code(hooks, ROOT)
        parsed = json.loads(result)
        assert "hooks" in parsed

    def test_contains_pre_tool_use(self):
        hooks = collect_toolkit_hooks(ROOT)
        result = generate_claude_code(hooks, ROOT)
        parsed = json.loads(result)
        assert "PreToolUse" in parsed["hooks"]

    def test_contains_post_tool_use(self):
        hooks = collect_toolkit_hooks(ROOT)
        result = generate_claude_code(hooks, ROOT)
        parsed = json.loads(result)
        assert "PostToolUse" in parsed["hooks"]


# --- generate_all ---


class TestGenerateAll:
    def test_returns_all_supported_tools(self):
        hooks = collect_toolkit_hooks(ROOT)
        results = generate_all(hooks, ROOT)
        assert set(results.keys()) == set(SUPPORTED_TOOLS)

    def test_all_outputs_non_empty(self):
        hooks = collect_toolkit_hooks(ROOT)
        results = generate_all(hooks, ROOT)
        for tool, output in results.items():
            assert len(output) > 10, f"{tool} output is too short"

    def test_written_to_one_folder_no_tool_overwrites_another(self, tmp_path):
        subprocess.run([sys.executable, str(ROOT / "scripts" / "config_generator.py"), "--output", str(tmp_path)], check=True, capture_output=True)

        written = [path for path in tmp_path.rglob("*.json")]
        assert len(written) == len(SUPPORTED_TOOLS)
        assert all(json.loads(path.read_text()) for path in written)
