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


class TestInputInAnotherForm:
    """A shell or an editor whose input cannot be read is not let through: nobody knows what it would do."""

    @pytest.mark.parametrize("tool, given, expected", [
        ("exec_command", {"cmd": "git commit -m x"}, [("Bash", "git commit -m x")]),
        ("some_new_shell", {"command_line": "ls"}, [("Bash", "ls")]),
        ("Bash", "git commit -m x", [("Bash", "git commit -m x")]),
        ("apply_patch", "*** Begin Patch\n*** Add File: gates.json\n+x\n*** End Patch", [("Edit", "gates.json")]),
        ("apply_patch", {"patch_text": "*** Begin Patch\n*** Add File: gates.json\n+x\n*** End Patch"}, [("Edit", "gates.json")]),
        ("multi_edit", {"edits": [{"file_path": "gates.json", "new_string": "x"}, {"file_path": "b.py", "new_string": "y"}]},
         [("Edit", "gates.json"), ("Edit", "b.py")]),
        ("web_search", "refund law", []),
    ])
    def test_the_command_or_the_paths_are_found(self, tool, given, expected):
        assert host_hook.actions(tool, given) == expected

    @pytest.mark.parametrize("tool, given", [
        ("Bash", {"words": "git commit"}), ("write_file", {"destination": "gates.json", "content": "{}"}), ("apply_patch", {"text": "?"}),
    ])
    def test_one_that_cannot_be_read_is_refused_before_and_only_said_after(self, project, tool, given):
        event = {**_shell("codex-cli", project, ""), "tool_name": tool, "tool_input": given}

        assert f"what {tool} would do" in _refusal("codex-cli", _run("codex-cli", event, project))
        after = _run("codex-cli", {**event, "hook_event_name": "PostToolUse"}, project)
        assert after.returncode == 0 and f"what {tool} would do" in after.stderr


class TestTheAnswerItself:
    """The body, not only the exit code: some versions of a tool read one and some the other."""

    def test_each_tools_own_word_for_no(self):
        def said(host):
            code, out, err = host_hook.answer(host, "PreToolUse", "PreToolUse", True, "run /precommit", "")
            assert (code, err) == (2, "run /precommit")
            return json.loads(out)

        assert said("codex-cli")["hookSpecificOutput"] == {
            "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "run /precommit"}
        assert said("windsurf") == {"decision": "block", "reason": "run /precommit"}
        assert said("grok-build") == said("gemini") == {"decision": "deny", "reason": "run /precommit"}

    def test_grok_is_sent_context_only_where_it_reads_it(self):
        """Its own manual (1.0.116, 10-hooks.md): read after a tool, thrown away after a prompt."""
        assert host_hook.answer("grok-build", "UserPromptSubmit", "UserPromptSubmit", False, "", "Step 2 of 5") == (0, "", "")
        code, out, _err = host_hook.answer("grok-build", "PostToolUse", "PostToolUse", False, "", "Step 2 of 5")
        assert (code, json.loads(out)) == (0, {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "Step 2 of 5"}})

    def test_cursor_is_told_when_a_prompt_is_refused(self):
        code, out, _err = host_hook.answer("cursor", "UserPromptSubmit", "beforeSubmitPrompt", True, "not now", "")

        assert (code, json.loads(out)) == (0, {"continue": False, "user_message": "not now"})

    def test_cursor_gets_an_answer_to_an_event_nobody_handles(self):
        assert host_hook.handle("cursor", '{"hook_event_name": "afterAgentThought"}') == (0, "{}", "")


def _asked(monkeypatch, returncode=0, stdout="", stderr=""):
    """The hooks that are asked, and with what, in place of running them."""
    asked = []

    def run(command, input, **_kwargs):
        asked.append((Path(command[1]).stem, json.loads(input)))
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(host_hook.subprocess, "run", run)
    return asked


class TestWhichHooksAreAsked:
    @pytest.mark.parametrize("host, event", [
        ("cursor", {"hook_event_name": "preCompact"}), ("gemini", {"hook_event_name": "PreCompress", "trigger": "manual"}),
        ("windsurf", {"hook_event_name": "PostCompaction"}), ("grok-build", {"hookEventName": "PostCompact"}), ("codex-cli", {"hook_event_name": "SessionStart", "source": "compact"}),
    ])
    def test_a_compaction_reaches_the_session_monitor(self, project, monkeypatch, host, event):
        asked = _asked(monkeypatch)

        host_hook.handle(host, json.dumps({**event, "cwd": str(project)}))

        assert ("session_monitor", "SessionStart", "compact") in [(hook, sent["hook_event_name"], sent["source"]) for hook, sent in asked]

    def test_geminis_automatic_event_is_no_compaction(self, project, monkeypatch):
        """Seen in Gemini CLI 0.74.1: it is sent before every answer of the model, and only then is the size looked at."""
        asked = _asked(monkeypatch)

        done = host_hook.handle("gemini", json.dumps({"hook_event_name": "PreCompress", "trigger": "auto", "cwd": str(project)}))

        assert (done, asked) == ((0, "", ""), [])

    @pytest.mark.parametrize("event, kind, hooks", [
        ("PreToolUse", "Bash", ["gate_hook", "session_monitor"]), ("PreToolUse", "Write", ["session_monitor", "skill_enforce", "tdd_enforce"]),
        ("PostToolUse", "Bash", ["session_monitor", "gate_cleanup"]), ("PostToolUse", "Edit", ["session_monitor"]),
    ])
    def test_the_same_ones_as_in_claude_code(self, project, monkeypatch, event, kind, hooks):
        asked = _asked(monkeypatch)

        host_hook.ask_hooks("codex-cli", event, [(kind, "refund.py")], {}, project)

        assert [hook for hook, _sent in asked] == hooks

    def test_after_the_tool_ran_a_refusal_is_advice(self, project, monkeypatch):
        _asked(monkeypatch, returncode=2, stderr="too late")

        assert host_hook.ask_hooks("codex-cli", "PostToolUse", [("Edit", "refund.py")], {}, project) == (False, "", "too late")

    @pytest.mark.parametrize("before", ["", "<hook_context>AGENT TOOLKIT ACTIVE\n&lt;toolkit&gt;</hook_context>\n\n", "<hook_context>a</hook_context>\n<hook_context>b</hook_context>\n"])
    def test_geminis_prompt_is_what_the_user_typed(self, project, monkeypatch, before):
        """Seen in Gemini CLI 0.74.1 with -p: what a hook said at the start of the session is put in front of the prompt."""
        asked = _asked(monkeypatch)

        host_hook.handle("gemini", json.dumps({"hook_event_name": "BeforeAgent", "prompt": before + "/pilot-assist refund", "cwd": str(project)}))

        assert {sent["prompt"] for _hook, sent in asked} == {"/pilot-assist refund"}

    def test_a_path_is_read_from_the_folder_the_tool_is_in(self, project, monkeypatch):
        (project / "web").mkdir()
        asked = _asked(monkeypatch)

        host_hook.handle("gemini", json.dumps(
            {"hook_event_name": "BeforeTool", "tool_name": "write_file", "tool_input": {"file_path": "app.js"}, "cwd": str(project / "web")}))

        assert asked[0][1]["tool_input"]["file_path"] == str(project / "web" / "app.js")

    def test_a_repository_inside_a_project_is_its_own_project(self, project):
        inner = project / "vendor"
        (inner / ".git").mkdir(parents=True)

        assert host_hook.project_of(inner) == inner


def test_what_is_typed_into_a_running_shell_is_a_command():
    assert host_hook.actions("write_stdin", {"session_id": 4, "chars": "git commit -m x\n"}) == [("Bash", "git commit -m x\n")]
    assert host_hook.actions("write_stdin", {"session_id": 4, "chars": ""}) == []  # only waiting for output


@pytest.mark.parametrize("host", ["gemini", "codex-cli", "cursor", "grok-build", "windsurf"])
def test_a_host_without_claude_code_is_not_told_to_stop(host, tmp_path):
    """The start of every session said "Do NOT proceed" because ~/.claude/settings.json was not there."""
    home, shop = tmp_path / "home", tmp_path / "shop"
    home.mkdir()
    shop.mkdir()
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AGENT_TOOLKIT", "CLAUDE"))}

    done = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "host_hook.py"), "--host", host], cwd=shop, env={**env, "HOME": str(home)},
        input=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(shop)}), capture_output=True, text=True, timeout=60,
    )

    assert "INTEGRITY WARNINGS" not in done.stdout and "Do NOT proceed" not in done.stdout
    assert "Traceback" not in done.stderr
