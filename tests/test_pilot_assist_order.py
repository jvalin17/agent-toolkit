"""Leaving the planned order in a /pilot-assist run.

The user, 2026-12-09: "agent could divert as long as we have last trace of what was done in
pilot assist. only in strict mode we should send agent back otherwise we might waste a lot of
tokens." So a step out of order is written to the work record in every mode, and the agent is
told to return only in the strictest mode.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from pilot_assist_record import read_record, start_run, summary
from pilot_assist_requirements import precommit_reasons
from pilot_assist_state import (
    STATE_RELATIVE, back_on_step_message, out_of_order, planned_step, read_state, resume_context,
    sends_agent_back, state_path,
)
from route_to_skill import run_route_to_skill
from session_monitor import SessionState, handle_post_tool_use
from skill_passed import run_skill_passed

TASK = "add CSV export to the invoices page"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    monkeypatch.chdir(root)
    monkeypatch.delenv("AGENT_TOOLKIT_MODE", raising=False)
    _mode(root, "default")
    return root


def _mode(project: Path, mode: str) -> None:
    (project / "gates.json").write_text(json.dumps({"gate_mode": "legacy", "mode": mode}))


def _plan(project: Path, at: str = "verify", status: str = "running") -> None:
    order = ["requirements", "implementation", "verify", "precommit", "commit"]
    steps = [{"name": name, "status": "done" if order.index(name) < order.index(at) else "pending"} for name in order]
    path = state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": TASK, "kind": "build", "status": status, "steps": steps}))


def _skill(project: Path, name: str) -> str:
    _code, output = run_skill_passed(json.dumps({"tool_input": {"skill": name}}), project)
    return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output else ""


def _edit(project: Path, relative: str):
    _state, message = handle_post_tool_use(
        SessionState(session_start=time.time()), "ok", tool_name="Edit", file_path=str(project / relative))
    return message


def _left(project: Path) -> list:
    return [(entry["what"], entry["planned"]) for entry in summary(project)["left_planned_order"]]


class TestWhatCountsAsLeavingTheOrder:
    """Jumping ahead of the plan counts. Going back, or a helper skill the plan does not list, does not."""

    def test_the_planned_step_is_the_first_one_not_done(self, project):
        _plan(project, at="verify")

        assert planned_step(project) == "verify"

    @pytest.mark.parametrize("status", ["complete", "abandoned"])
    def test_a_plan_that_is_not_running_has_no_planned_step(self, project, status):
        _plan(project, at="requirements", status=status)

        assert planned_step(project) == ""
        assert out_of_order(project, skill="precommit") is None

    def test_with_no_plan_nothing_is_out_of_order(self, project):
        assert out_of_order(project, skill="implementation") is None
        assert out_of_order(project, edited_file="src/invoices.py") is None

    def test_a_later_step_run_early_is_out_of_order(self, project):
        _plan(project, at="requirements")

        assert out_of_order(project, skill="requirements") is None
        assert out_of_order(project, skill="implementation") == ("ran /implementation", "requirements")
        assert out_of_order(project, skill="precommit") == ("ran /precommit", "requirements")

    @pytest.mark.parametrize("skill", ["requirements", "implementation", "verify"])
    def test_going_back_to_an_earlier_step_is_in_order(self, project, skill):
        _plan(project, at="precommit")

        assert out_of_order(project, skill=skill) is None

    @pytest.mark.parametrize("skill", ["reviewer", "readme", "explore", "status", "pilot-assist", "agent-toolkit-mode"])
    def test_a_skill_the_plan_does_not_list_is_in_order(self, project, skill):
        _plan(project, at="requirements")

        assert out_of_order(project, skill=skill) is None

    def test_a_source_or_test_edit_before_the_code_step_is_out_of_order(self, project):
        _plan(project, at="requirements")

        assert out_of_order(project, edited_file="src/invoices.py") == ("edited src/invoices.py", "requirements")
        assert out_of_order(project, edited_file="tests/test_invoices.py") == ("edited tests/test_invoices.py", "requirements")

    @pytest.mark.parametrize("step", ["implementation", "verify", "precommit", "commit"])
    def test_a_source_edit_at_or_after_the_code_step_is_in_order(self, project, step):
        _plan(project, at=step)

        assert out_of_order(project, edited_file="src/invoices.py") is None

    def test_a_plan_with_no_code_step_has_no_edit_out_of_order(self, project):
        path = state_path(project)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"task": TASK, "status": "running", "steps": [
            {"name": "explore", "status": "pending"}, {"name": "precommit", "status": "pending"}]}))

        assert out_of_order(project, edited_file="src/invoices.py") is None

    @pytest.mark.parametrize("path", [
        ".scratch/precommit_invoice-export/findings.json", "requirements/invoice-export.md", "README.md",
        "docs/usage.md", "package.json", ".scratch/pilot-assist/state.json",
    ])
    def test_notes_plans_and_settings_are_not_source_edits(self, project, path):
        _plan(project, at="requirements")

        assert out_of_order(project, edited_file=path) is None


class TestItIsRecordedInEveryMode:
    @pytest.mark.parametrize("mode", ["minimal", "default", "standard", "safe"])
    def test_a_skill_run_out_of_order_is_recorded(self, project, mode):
        _mode(project, mode)
        start_run(project, TASK)
        _plan(project, at="requirements")

        _skill(project, "precommit")

        assert _left(project) == [("ran /precommit", "requirements")]

    @pytest.mark.parametrize("mode", ["minimal", "default", "standard", "safe"])
    def test_a_source_edit_out_of_order_is_recorded(self, project, mode):
        _mode(project, mode)
        start_run(project, TASK)
        _plan(project, at="requirements")

        _edit(project, "src/invoices.py")

        assert _left(project) == [("edited src/invoices.py", "requirements")]

    def test_the_same_thing_twice_in_a_row_is_recorded_once_and_a_different_one_again(self, project):
        start_run(project, TASK)
        _plan(project, at="requirements")

        for relative in ("src/invoices.py", "src/invoices.py", "src/totals.py", "src/invoices.py"):
            _edit(project, relative)

        assert _left(project) == [
            ("edited src/invoices.py", "requirements"), ("edited src/totals.py", "requirements"),
            ("edited src/invoices.py", "requirements"),
        ]

    def test_work_in_order_records_nothing_as_out_of_order(self, project):
        start_run(project, TASK)
        _plan(project, at="implementation")

        _skill(project, "implementation")
        _edit(project, "src/invoices.py")
        _skill(project, "reviewer")

        assert _left(project) == []
        assert [entry["event"] for entry in read_record(project)] == ["run_started", "skill", "edit", "skill"]

    def test_nothing_is_recorded_when_no_run_is_open(self, project):
        _plan(project, at="requirements", status="complete")

        _skill(project, "precommit")

        assert summary(project) == {"run": None}

    def test_precommit_shows_it_as_a_note_and_does_not_block_on_it(self, project):
        start_run(project, "fix the crash on login")
        _plan(project, at="requirements")
        _skill(project, "precommit")
        _edit(project, "src/invoices.py")

        blocking, notes = precommit_reasons(project)

        assert blocking == []
        assert notes[-1] == (
            "PILOT-ASSIST (non-blocking): left the planned order 2 time(s) — "
            "ran /precommit (plan was at requirements); edited src/invoices.py (plan was at requirements)"
        )


class TestTheAgentIsSentBackOnlyInTheStrictestMode:
    @pytest.mark.parametrize("mode, expected", [
        ("minimal", False), ("tdd", False), ("planned", False), ("guarded", False), ("default", False),
        ("standard", False), ("safe", True),
    ])
    def test_which_modes_send_back(self, project, mode, expected):
        _mode(project, mode)

        assert sends_agent_back(project) is expected

    def test_the_environment_can_make_it_the_strictest_mode(self, project, monkeypatch):
        monkeypatch.setenv("AGENT_TOOLKIT_MODE", "safe")

        assert sends_agent_back(project) is True

    @pytest.mark.parametrize("mode", ["minimal", "default", "standard"])
    def test_outside_it_a_step_out_of_order_says_nothing_about_the_order(self, project, mode):
        _mode(project, mode)
        start_run(project, TASK)
        _plan(project, at="requirements")

        assert "PILOT-ASSIST" not in _skill(project, "verify")
        assert _edit(project, "src/invoices.py") is None

    def test_in_it_a_skill_out_of_order_sends_the_agent_back_with_the_step_named(self, project):
        _mode(project, "safe")
        start_run(project, TASK)
        _plan(project, at="requirements")

        message = _skill(project, "verify")

        assert message == back_on_step_message("ran /verify", "requirements")
        assert "What to do: go back to `requirements` and finish it." in message
        assert str(STATE_RELATIVE) in message

    def test_in_it_the_same_skill_again_does_not_repeat_the_message(self, project):
        _mode(project, "safe")
        start_run(project, TASK)
        _plan(project, at="requirements")

        first, second = _skill(project, "verify"), _skill(project, "verify")

        assert "PILOT-ASSIST (strictest mode)" in first
        assert second == ""

    def test_in_it_a_source_edit_out_of_order_sends_the_agent_back_once(self, project):
        _mode(project, "safe")
        start_run(project, TASK)
        _plan(project, at="requirements")

        first = _edit(project, "src/invoices.py")
        second = _edit(project, "src/invoices.py")

        assert first == back_on_step_message("edited src/invoices.py", "requirements")
        assert second is None

    def test_in_it_work_in_order_says_nothing(self, project):
        _mode(project, "safe")
        start_run(project, TASK)
        _plan(project, at="implementation")

        assert _edit(project, "src/invoices.py") is None

    @pytest.mark.parametrize("mode", ["default", "safe"])
    def test_the_hooks_other_work_is_still_done_when_the_agent_is_sent_back(self, project, mode):
        """Found in review: the send-back used to return early and leave a stale precommit pass in place."""
        _mode(project, mode)
        start_run(project, TASK)
        _plan(project, at="requirements")
        flag = project / ".gates" / "precommit-passed"
        flag.parent.mkdir(parents=True)
        flag.write_text("passed")

        message = _skill(project, "implementation")

        assert not flag.exists()
        assert "DEMO with real data before committing" in message
        assert ("PILOT-ASSIST (strictest mode): you ran /implementation" in message) is (mode == "safe")
        assert json.loads((project / ".scratch" / "skill_state.json").read_text()) == {"last_skill_routed": "implementation"}


class TestTheReminderOnEachPrompt:
    def _context(self, project: Path, prompt: str = "ok go on") -> str:
        _code, output = run_route_to_skill(json.dumps({"prompt": prompt}), project)
        return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output else ""

    def test_outside_the_strictest_mode_it_is_two_lines_and_gives_no_order(self, project):
        _plan(project, at="verify")

        text = self._context(project)

        assert text.splitlines()[0] == f"PILOT-ASSIST ACTIVE — task: {TASK} (step 3/5: verify)."
        assert len(text.splitlines()) == 2
        assert 'run_function("pilot_assist_status")' in text
        assert "do not" not in text.lower()
        assert len(text) < 320

    def test_in_the_strictest_mode_it_tells_the_agent_to_stay_on_the_step(self, project):
        _mode(project, "safe")
        _plan(project, at="verify")

        text = self._context(project)

        assert "do not edit code outside it and do not skip to a later step" in text

    def test_the_short_form_is_shorter_than_the_strict_one(self, project):
        _plan(project, at="verify")
        state = read_state(project)

        assert len(resume_context(state)) < len(resume_context(state, strict=True))
