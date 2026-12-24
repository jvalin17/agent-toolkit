"""Every block from the toolkit tells the agent what to do next.

Decided by the user 2026-11-26: "every block from toolkit must give agent how it
could fix that block by following correct path."

Two collectors, so a message cannot be added without being checked:

1. From the source. Every piece of text a hook hands to a block (the argument
   of ``make_block_json`` / ``make_block_response`` / ``gate_finish``, what the
   message-building functions return, the message constants) is read out of
   the hook files and must hold the words "What to do:".
2. From finalize. Every blocking reason written in the finalize and compliance
   modules must have its own next step in ``next_steps.py``; the generic
   fallback does not count.

Plus the five messages the user met that sent the agent nowhere, each pinned by
what it now says.
"""

import ast
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "hooks"
sys.path.insert(0, str(HOOKS))
sys.path.insert(0, str(ROOT))

import next_steps  # noqa: E402
from gate_hook import run_gate  # noqa: E402
from next_steps import MARKER  # noqa: E402
from path_protection import check_protected_paths  # noqa: E402
from session_state import SessionState  # noqa: E402

# Calls whose argument is shown to the agent as the reason for a block.
BLOCK_CALLS = {"make_block_json", "make_block_response", "gate_finish"}
# Functions whose returned text becomes a block reason. file -> function names.
MESSAGE_BUILDERS = {
    "gate_hook.py": {"_verify_signed_gate", "_check_stale_precommit", "_gate_integrity_message"},
    "session_monitor.py": {"handle_pre_tool_use"},
    "taxonomy_enforce.py": {"check_model_match"},
    "hook_io.py": {"run_guarded"},
    "tdd_enforce.py": {"run_tdd_enforce"},
}
# Inside those functions, a reason is often built in a variable first.
REASON_VARIABLES = {"reason", "message"}
# Constants that hold a block reason. file -> names.
MESSAGE_CONSTANTS = {
    "path_protection.py": {
        "CONFIG_MESSAGE", "SECRET_MESSAGE", "GATE_WRITING_TOOL_MESSAGE", "APPROVE_MESSAGE",
        "DISGUISE_MESSAGE", "SETUP_CLI_MESSAGE", "READ_ONLY_HINT",
    },
    "skill_enforce.py": {"NO_SKILL_MESSAGE"},
    "check_doc_write.py": {"NEXT_STEP"},
}
# Where finalize collects its blocking reasons.
REASON_FILES = (
    "finalize_precommit.py", "finalize_checks.py", "finalize_plans.py", "finalize_report.py", "compliance.py",
)
REASON_LISTS = {"reasons", "issues"}
NOT_BLOCKING = "(non-blocking"
MIN_STEP_LENGTH = 20


def _texts(node) -> list:
    """The literal text of a string expression; one entry per alternative (`a if x else b`)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return ["".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [left + right for left in _texts(node.left) or [""] for right in _texts(node.right) or [""]]
    if isinstance(node, ast.IfExp):
        return _texts(node.body) + _texts(node.orelse)
    if isinstance(node, ast.Tuple):
        return [text for element in node.elts for text in _texts(element)]
    if isinstance(node, ast.Dict):
        return [text for key, value in zip(node.keys, node.values)
                if isinstance(key, ast.Constant) and key.value == "reason" for text in _texts(value)]
    return []


def _call_name(call: ast.Call) -> str:
    return getattr(call.func, "id", getattr(call.func, "attr", ""))


def _hook_block_messages() -> list:
    """(where, text) for every block reason written out in the hook files."""
    found = []
    for path in sorted(HOOKS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        builders = MESSAGE_BUILDERS.get(path.name, set())
        constants = MESSAGE_CONSTANTS.get(path.name, set())
        for node in ast.walk(tree):
            where = f"{path.name}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Call) and _call_name(node) in BLOCK_CALLS and node.args:
                found += [(where, text) for text in _texts(node.args[0])]
            elif isinstance(node, ast.FunctionDef) and node.name in builders:
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Return) and inner.value is not None:
                        found += [(f"{path.name}:{inner.lineno}", text) for text in _texts(inner.value)]
                    elif isinstance(inner, ast.Assign) and any(getattr(t, "id", "") in REASON_VARIABLES for t in inner.targets):
                        found += [(f"{path.name}:{inner.lineno}", text) for text in _texts(inner.value)]
            elif isinstance(node, ast.Assign) and any(getattr(t, "id", "") in constants for t in node.targets):
                found += [(where, text) for text in _texts(node.value)]
    return [(where, text) for where, text in found if text.strip()]


def _finalize_reasons() -> list:
    """(where, text) for every blocking reason written out in finalize and compliance."""
    found = []
    for name in REASON_FILES:
        tree = ast.parse((HOOKS / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) == "append" and node.args:
                if getattr(node.func.value, "id", "") in REASON_LISTS:
                    found += [(f"{name}:{node.lineno}", text) for text in _texts(node.args[0])]
            elif isinstance(node, ast.Return) and isinstance(node.value, ast.List) and name in ("finalize_checks.py", "finalize_plans.py"):
                found += [(f"{name}:{node.lineno}", text) for element in node.value.elts for text in _texts(element)]
    # A text that starts with a placeholder only wraps another reason, which is collected itself.
    return [
        (where, text) for where, text in found
        if text.strip() and NOT_BLOCKING not in text and not text.startswith("{}")
    ]


def _has_step(text: str) -> bool:
    return MARKER in text and len(text.split(MARKER, 1)[1].strip()) >= MIN_STEP_LENGTH


class TestEveryHookBlockSaysWhatToDo:
    def test_the_collector_finds_the_messages(self):
        files = {where.split(":")[0] for where, _text in _hook_block_messages()}

        assert {"gate_hook.py", "path_protection.py", "session_monitor.py", "tdd_enforce.py",
                "taxonomy_enforce.py", "skill_enforce.py", "hook_io.py", "check_doc_write.py"} <= files
        assert len(_hook_block_messages()) >= 25

    @pytest.mark.parametrize("where, text", _hook_block_messages(), ids=lambda value: value if ":" in str(value)[:30] else None)
    def test_message_states_a_next_step(self, where, text):
        assert _has_step(text), f"{where} blocks without saying what to do next: {text!r}"

    def test_protected_folder_messages_state_a_next_step(self):
        from path_protection import PROTECTED_PATHS

        assert [spec["rule"] for spec in PROTECTED_PATHS if not _has_step(spec["message"])] == []

    def test_gate_integrity_findings_always_carry_a_next_step(self):
        from gate_integrity_checks import _finding, format_findings

        for kind in ("repairable", "user_only"):
            finding = _finding(kind, "code", "what", "where", "why", "Put the removed test back and run it.")
            assert f"{MARKER} {finding['next']}" in format_findings([finding])
            assert len(finding["next"]) >= MIN_STEP_LENGTH


class TestEveryFinalizeReasonSaysWhatToDo:
    def test_the_collector_finds_the_reasons(self):
        assert len(_finalize_reasons()) >= 25

    @pytest.mark.parametrize("where, text", _finalize_reasons(), ids=lambda value: value if ":" in str(value)[:30] else None)
    def test_reason_has_its_own_next_step(self, where, text):
        assert _has_step(text) or next_steps.specific_step(text), (
            f"{where} has no next step of its own in next_steps.py: {text!r}"
        )

    def test_a_reason_nobody_listed_still_gets_a_next_step(self):
        told = next_steps.with_next_step("something new went wrong")

        assert told.startswith("something new went wrong")
        assert "tell the user" in told.split(MARKER, 1)[1]

    def test_a_reason_that_already_says_what_to_do_is_left_alone(self):
        reason = f"gates are odd. {MARKER} ask the user to look at gates.json."

        assert next_steps.with_next_step(reason) == reason

    def test_a_non_blocking_note_is_left_alone(self):
        note = "SPOT CHECK (non-blocking): src/billing.py has no test"

        assert next_steps.with_next_step(note) == note

    def test_finalize_prints_each_blocking_reason_with_its_step(self, capsys):
        import finalize_checks

        finalize_checks._emit_response({"blocking_reasons": ["test re-run failed: pytest", "rules: 2 violation(s)"]}, False)

        printed = json.loads(capsys.readouterr().out)["blocking_reasons"]
        assert [reason.split(MARKER)[0].strip() for reason in printed] == [
            "test re-run failed: pytest", "rules: 2 violation(s)",
        ]
        assert "fix the failing tests" in printed[0]
        assert all(_has_step(reason) for reason in printed)


def _state() -> SessionState:
    return SessionState(session_start=int(time.time()), gate_protect=True, report_protect=True)


class TestTheFiveMessagesThatSentTheAgentNowhere:
    def test_a_read_chained_to_another_command_is_told_to_read_on_its_own_line(self):
        _blocked, message = check_protected_paths(_state(), "Bash", "", "cat .gates/precommit-passed && npm test")

        assert "only read-only commands may name this path" not in message
        assert "run the read on its own" in message
        assert "Read tool" in message

    def test_a_policy_file_named_beside_a_write_is_told_how_to_read_it(self):
        _blocked, message = check_protected_paths(_state(), "Bash", "", "cat gates.json && touch notes.txt")

        assert "on its own line" in message
        assert "Ask the user" in message

    def test_the_commit_gate_says_which_folder_it_looked_in_and_what_to_run(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"gate_mode": "legacy", "mode": "guarded"}))
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m work"}})

        _code, output = run_gate(event, tmp_path)

        reason = json.loads(output)["reason"]
        assert str(tmp_path / ".gates") in reason
        assert "run /precommit" in reason
        assert "git worktree" in reason

    def test_a_missing_execution_plan_does_not_accuse_and_says_what_to_do(self, tmp_path):
        import finalize_checks

        stamps = tmp_path / ".gates" / "stamps"
        stamps.mkdir(parents=True)
        (stamps / "implementation").write_text(json.dumps({"skill": "implementation"}))

        reasons = finalize_checks._check_stamps(tmp_path, {})

        assert len(reasons) == 1
        assert "was deleted" not in reasons[0] and "bypasses" not in reasons[0]
        told = next_steps.with_next_step(reasons[0])
        assert "write .scratch/execution-plan.json again" in told  # after a pass it is not asked for: test_pilot_assist_joins.py
        assert ".scratch/execution-plan.json" in told

    def test_a_skill_that_was_only_started_is_not_called_failed(self, tmp_path):
        from skill_passed import run_skill_passed

        (tmp_path / "gates.json").write_text(json.dumps({"gate_mode": "legacy", "mode": "guarded"}))
        event = json.dumps({"tool_name": "Skill", "tool_input": {"skill": "evaluate"}})

        _code, output = run_skill_passed(event, tmp_path)

        assert "did NOT pass" not in output
        assert "was started" in output
        assert MARKER in output


class TestBlocksDoNotAskForWhatTheAgentMayNotDo:
    def test_a_missing_policy_file_is_the_users_to_restore(self, tmp_path):
        (tmp_path / ".agent-toolkit").mkdir()
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m work"}})

        _code, output = run_gate(event, tmp_path)

        reason = json.loads(output)["reason"]
        assert "ask the user to restore gates.json" in reason

    def test_an_unreadable_policy_file_is_the_users_to_fix(self, tmp_path):
        (tmp_path / "gates.json").write_text("{not json")
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push"}})

        _code, output = run_gate(event, tmp_path)

        assert "ask the user to fix gates.json" in json.loads(output)["reason"]

    def test_the_doc_guard_block_is_valid_json_with_a_next_step(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(tmp_path / "other" / "notes.txt")}})

        done = subprocess.run(
            ["/bin/bash", str(HOOKS / "check_doc_write.sh")], input=payload, capture_output=True, text=True,
            cwd=str(project), timeout=10,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(tmp_path)},
        )

        assert _has_step(json.loads(done.stdout)["reason"])


class TestABlockReachesTheAgentOnEitherChannel:
    def test_a_blocked_tool_call_gives_its_reason_on_stderr_as_well_as_stdout(self, tmp_path):
        (tmp_path / "gates.json").write_text(json.dumps({"gate_mode": "legacy", "mode": "guarded"}))
        event = json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": "Write",
            "tool_input": {"file_path": str(tmp_path / ".gates" / "precommit-passed"), "content": "READY"},
        })

        done = subprocess.run(
            [sys.executable, str(HOOKS / "session_monitor.py")], input=event, capture_output=True, text=True,
            cwd=str(tmp_path), timeout=20,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(tmp_path)},
        )

        assert done.returncode == 2
        assert MARKER in json.loads(done.stdout)["reason"]
        assert ".gates/ is hook-managed" in done.stderr and MARKER in done.stderr
