"""One script puts the toolkit's hooks behind every other tool's own hook events.

The events are the ones each tool's documentation gives (read 2026-12-24). None of the tools was run.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

import host_hook  # noqa: E402

HOOK = ROOT / "hooks" / "host_hook.py"


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    (project / "gates.json").write_text(json.dumps({"mode": "guarded", "gate_mode": "legacy", "test_command": "true"}))
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    return project


def _shell(host, project, command, after=False):
    if host == "cursor":
        event = {"hook_event_name": "postToolUse" if after else "preToolUse", "tool_name": "Shell", "tool_input": {"command": command},
                 "cursor_version": "2.4", "conversation_id": "c1", "workspace_roots": [str(project)]}
    elif host == "grok-build":
        event = {"hookEventName": "PostToolUse" if after else "PreToolUse", "toolName": "run_terminal_cmd",
                 "toolInput": {"command": command}, "sessionId": "s1", "cwd": str(project), "workspaceRoot": str(project)}
    elif host == "gemini":
        event = {"hook_event_name": "AfterTool" if after else "BeforeTool", "tool_name": "run_shell_command",
                 "tool_input": {"command": command}, "session_id": "s1", "cwd": str(project)}
    else:
        event = {"hook_event_name": "PostToolUse" if after else "PreToolUse", "tool_name": {"codex-cli": "Bash", "windsurf": "exec"}[host],
                 "tool_input": {"command": command}, "session_id": "s1", "turn_id": "t1", "cwd": str(project)}
    return event


def _write(host, project, path, after=False):
    event = _shell(host, project, "", after)
    names = {"cursor": "Write", "grok-build": "Edit", "gemini": "write_file", "windsurf": "edit", "codex-cli": "apply_patch"}
    event["toolName" if host == "grok-build" else "tool_name"] = names[host]
    given = {"file_path": str(path), "content": "x = 1\n"}
    if host == "codex-cli":
        given = {"command": f"*** Begin Patch\n*** Add File: {path}\n+x = 1\n*** End Patch\n"}
    event["toolInput" if host == "grok-build" else "tool_input"] = given
    return event


def _prompt(host, project, text):
    event = _shell(host, project, "")
    for key in ("tool_name", "toolName", "tool_input", "toolInput"):
        event.pop(key, None)
    name = {"cursor": "beforeSubmitPrompt", "gemini": "BeforeAgent"}.get(host, "UserPromptSubmit")
    event["hookEventName" if host == "grok-build" else "hook_event_name"] = name
    event["prompt"] = text
    return event


def _run(host, event, cwd, **env):
    environment = {key: value for key, value in os.environ.items() if not key.startswith(("AGENT_TOOLKIT_", "CLAUDE"))}
    environment.update(env)
    return subprocess.run([sys.executable, str(HOOK), "--host", host], input=event if isinstance(event, str) else json.dumps(event),
                          cwd=cwd, capture_output=True, text=True, timeout=60, env=environment)


def _refusal(host, done):
    """The reason the tool would show, read the way the tool's documentation says it reads an answer. "" when let through."""
    said = json.loads(done.stdout) if done.stdout.strip() else {}
    if host == "cursor":
        assert done.returncode == 0  # the JSON is only read then
        return said.get("agent_message", "") if said.get("permission") == "deny" else ""
    if done.returncode == 2:
        return done.stderr.strip()
    assert done.returncode == 0
    assert said.get("decision") not in ("deny", "block")
    return ""


HOSTS = ["cursor", "codex-cli", "grok-build", "windsurf", "gemini"]


@pytest.mark.parametrize("host", HOSTS)
class TestEveryTool:
    def test_a_commit_without_precommit_is_refused_with_the_reason(self, host, project):
        reason = _refusal(host, _run(host, _shell(host, project, "git commit -m refund"), project))

        assert "precommit" in reason and "What to do" in reason

    def test_the_toolkits_own_state_cannot_be_written(self, host, project):
        assert _refusal(host, _run(host, _write(host, project, project / ".gates" / "precommit-passed"), project))
        assert _refusal(host, _run(host, _shell(host, project, "echo x > .session/state"), project))

    def test_source_before_its_test_is_refused(self, host, project):
        (project / "gates.json").write_text(json.dumps({"mode": "tdd", "gate_mode": "legacy", "test_command": "true"}))

        assert "Write the test for refund.py first" in _refusal(host, _run(host, _write(host, project, project / "refund.py"), project))

    def test_ordinary_work_goes_through_and_is_never_approved_for_the_user(self, host, project):
        done = _run(host, _shell(host, project, "ls"), project)

        assert _refusal(host, done) == ""
        assert "allow" not in done.stdout and "approve" not in done.stdout

    def test_the_prompt_opens_a_run_and_edits_and_tests_are_recorded(self, host, project):
        import pilot_assist_record as record

        _run(host, _prompt(host, project, "/pilot-assist learning=off refund an invoice"), project)
        assert record._read_run(project)["task"] == "refund an invoice"
        assert record._read_run(project)["learning"] == "off"

        _run(host, _write(host, project, project / "refund.py", after=True), project)
        _run(host, _shell(host, project, "python3 -m pytest", after=True), project)

        events = [(entry["event"], entry.get("file") or entry.get("command")) for entry in record.read_record(project)[1:]]
        assert events == [("edit", "refund.py"), ("test_run", "python3 -m pytest")]
        assert "refund an invoice" in (project / "HANDOFF.md").read_text()

    def test_started_in_a_subfolder_it_still_works_on_the_project(self, host, project):
        folder = project / "web"
        folder.mkdir()
        event = _shell(host, folder, "git commit -m refund")

        assert "precommit" in _refusal(host, _run(host, event, folder))

    def test_an_event_that_cannot_be_read_before_a_tool_is_refused(self, host, project):
        done = _run(host, "{not json", project)

        assert _refusal(host, done)

    def test_an_event_nobody_handles_passes(self, host, project):
        done = _run(host, {"hook_event_name": "Notification", "cwd": str(project)}, project)

        assert done.returncode == 0


class TestContextForTheAgent:
    @pytest.mark.parametrize("host, event, where", [
        ("codex-cli", "UserPromptSubmit", ("hookSpecificOutput", "additionalContext")),
        ("windsurf", "UserPromptSubmit", ("hookSpecificOutput", "additionalContext")),
        ("gemini", "BeforeAgent", ("hookSpecificOutput", "additionalContext")),
    ])
    def test_a_continued_run_is_told_to_the_agent(self, project, host, event, where):
        _run(host, _prompt(host, project, "/pilot-assist refund an invoice"), project)
        plan = project / ".scratch" / "pilot-assist" / "state.json"
        plan.parent.mkdir(parents=True)
        plan.write_text(json.dumps({"task": "refund an invoice", "status": "running", "steps": [{"name": "verify", "status": "pending"}]}))

        said = json.loads(_run(host, _prompt(host, project, "/pilot-assist"), project).stdout)

        assert said[where[0]]["hookEventName"] == event
        assert "PILOT-ASSIST ACTIVE" in said[where[0]][where[1]]

    @pytest.mark.parametrize("host", ["cursor", "grok-build"])
    def test_a_tool_with_no_place_for_it_is_sent_nothing_it_would_misread(self, project, host):
        done = _run(host, _prompt(host, project, "/pilot-assist refund an invoice"), project)

        assert done.stdout.strip() in ("", '{"continue": true}')

    def test_cursor_gets_it_at_the_start_of_a_session(self, project):
        event = {"hook_event_name": "sessionStart", "session_id": "s", "cursor_version": "2.4", "workspace_roots": [str(project)]}

        assert json.loads(_run("cursor", event, project).stdout)["additional_context"]

    def test_no_update_of_the_toolkit_is_run_from_another_tool(self, project, tmp_path):
        """update.sh links into ~/.claude, which is Claude Code's."""
        home = tmp_path / "home"
        home.mkdir()

        _run("codex-cli", {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(project)}, project, HOME=str(home))

        assert not (home / ".claude").exists()


class TestWhichFilesAnEditTouches:
    def test_every_file_of_a_patch_is_checked(self, project):
        patch = ("*** Begin Patch\n*** Update File: README.md\n@@\n-a\n+b\n*** Update File: notes.md\n*** Move to: .gates/precommit-passed\n"
                 "@@\n-a\n+b\n*** End Patch\n")
        event = {**_shell("codex-cli", project, ""), "tool_name": "apply_patch", "tool_input": {"command": patch}}

        assert ".gates/" in _refusal("codex-cli", _run("codex-cli", event, project))

    def test_a_patch_run_through_the_shell_is_checked_too(self, project):
        command = "apply_patch <<'EOF'\n*** Begin Patch\n*** Delete File: gates.json\n*** End Patch\nEOF\n"

        assert _refusal("codex-cli", _run("codex-cli", _shell("codex-cli", project, command), project))

    @pytest.mark.parametrize("tool, given, expected", [
        ("some_new_shell", {"command": "ls"}, [("Bash", "ls")]),
        ("shell", {"command": ["bash", "-lc", "git commit -m x"]}, [("Bash", "git commit -m x")]),
        ("some_new_editor", {"path": "a.py", "new_string": "x"}, [("Edit", "a.py")]),
        ("Read", {"file_path": "a.py"}, [("Read", "a.py")]),
        ("Delete", {"path": "a.py"}, [("Delete", "a.py")]),
        ("web_search", {"query": "refund law"}, []),
    ])
    def test_a_tool_is_known_by_its_name_or_by_what_it_is_given(self, tool, given, expected):
        assert host_hook.actions(tool, given) == expected

    def test_deleting_needs_no_test_but_may_not_touch_protected_files(self, project):
        def delete(path):
            return {**_shell("cursor", project, ""), "tool_name": "Delete", "tool_input": {"path": str(path)}}

        assert _refusal("cursor", _run("cursor", delete(project / "refund.py"), project)) == ""
        assert _refusal("cursor", _run("cursor", delete(project / "gates.json"), project))


@pytest.mark.parametrize("event, refused", [("PreToolUse", True), ("PostToolUse", False)])
def test_a_hook_that_crashes_refuses_a_call_that_has_not_happened_yet(project, monkeypatch, event, refused):
    crashed = subprocess.CompletedProcess([], 1, "", "Traceback\nSyntaxError: invalid syntax")
    monkeypatch.setattr(host_hook.subprocess, "run", lambda *_args, **_kwargs: crashed)

    blocked, reason, _context = host_hook.ask_hooks("codex-cli", event, [("Bash", "git commit -m x")], {}, project)

    assert blocked is refused
    assert ("SyntaxError" in reason and "What to do" in reason) is refused


def test_a_hook_that_hangs_refuses_the_tool_call(project, monkeypatch):
    def hang(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("gate_hook", 25)

    monkeypatch.setattr(host_hook.subprocess, "run", hang)

    blocked, reason, _context = host_hook.ask_hooks("codex-cli", "PreToolUse", [("Bash", "git commit -m x")], {}, project)

    assert blocked and "What to do" in reason
