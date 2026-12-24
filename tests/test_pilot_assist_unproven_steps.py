"""A step the agent marks done with nothing behind it is not believed: not in the handoff, not on resume."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import finalize_checks as fc  # noqa: E402
import pilot_assist_handoff as handoff  # noqa: E402
import pilot_assist_record as record  # noqa: E402
import pilot_assist_state as state_module  # noqa: E402
from functions import pilot_assist_status  # noqa: E402
from route_to_skill import run_route_to_skill  # noqa: E402


def _plan(project, *steps, status="running"):
    path = project / ".scratch" / "pilot-assist" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "task": "refund an invoice", "status": status,
        "steps": [{"name": name, "status": state} for name, state in steps],
    }))


@pytest.fixture
def project(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    record.start_run(tmp_path, "refund an invoice", "prompt")
    return tmp_path


def _section(project, title):
    text = (project / "HANDOFF.md").read_text()
    return [line for line in text.split(f"## {title}\n")[1].split("\n## ")[0].splitlines() if line.startswith("- ")]


class TestWhatCountsAsEvidence:
    def test_a_skill_that_never_ran_is_unproven(self, project):
        _plan(project, ("verify", "done"), ("commit", "pending"))

        assert state_module.unproven_steps(project) == ["verify"]

    def test_a_skill_the_hooks_saw_is_proven(self, project):
        record.record_skill(project, "verify")
        _plan(project, ("verify", "done"), ("commit", "pending"))

        assert state_module.unproven_steps(project) == []

    @pytest.mark.parametrize("step, event, fields", [
        ("implementation", "edit", {"file": "invoices/refund.py", "test": False}),
        ("debug_tool", "edit", {"file": "invoices/refund.py", "test": False}),
        ("requirements", "edit", {"file": "requirements/refund.md", "test": False}),
        ("architecture", "edit", {"file": "architecture/refund.md", "test": False}),
        ("precommit", "suite", {"passed": True, "summary": "4 passed"}),
        ("commit", "commit", {"commit": "a1b2c3d4", "subject": "Refund an invoice"}),
    ])
    def test_the_work_itself_is_evidence(self, project, step, event, fields):
        _plan(project, (step, "done"), ("push", "pending"))
        assert state_module.unproven_steps(project) == [step]

        record.record(project, event, **fields)

        assert state_module.unproven_steps(project) == []

    def test_a_commit_step_with_no_commit_is_unproven(self, project):
        _plan(project, ("commit", "done"), ("push", "pending"))

        assert state_module.unproven_steps(project) == ["commit"]

    @pytest.mark.parametrize("name", ["push", "exam question", "ask the user"])
    def test_a_step_the_hooks_cannot_see_is_not_judged(self, project, name):
        _plan(project, (name, "done"), ("commit", "pending"))

        assert state_module.unproven_steps(project) == []

    def test_a_skipped_step_is_not_judged(self, project):
        _plan(project, ("explore", "skipped"), ("commit", "pending"))

        assert state_module.unproven_steps(project) == []

    def test_without_a_record_nothing_is_judged(self, tmp_path):
        _plan(tmp_path, ("verify", "done"), ("commit", "pending"))

        assert state_module.unproven_steps(tmp_path) == []

    def test_a_run_reopened_from_its_plan_keeps_what_the_last_record_proved(self, project):
        """After a week of silence the record is closed and a new one opened for the same task."""
        record.record_skill(project, "verify")
        _plan(project, ("verify", "done"), ("commit", "pending"))
        record.close_run(project, "nothing was recorded for a week")

        record.record(project, "test_run", command="pytest")

        assert record.read_record(project)[0]["source"] == "plan"
        assert state_module.unproven_steps(project) == []

    def test_steps_done_before_any_hook_watched_are_not_judged(self, tmp_path):
        """The run is first seen through its plan: what came before was seen by nobody."""
        _plan(tmp_path, ("verify", "done"), ("commit", "pending"))

        record.record(tmp_path, "test_run", command="pytest")

        assert record.read_record(tmp_path)[0]["source"] == "plan"
        assert state_module.unproven_steps(tmp_path) == []

    def test_what_another_task_did_proves_nothing(self, project):
        record.record_skill(project, "verify")
        record.start_run(project, "export invoices", "prompt")
        _plan(project, ("verify", "done"), ("commit", "pending"))

        assert state_module.unproven_steps(project) == ["verify"]


class TestWhereItShows:
    def test_the_handoff_puts_the_step_under_next_and_says_why(self, project):
        record.record_skill(project, "implementation")
        _plan(project, ("implementation", "done"), ("verify", "done"), ("commit", "pending"))

        handoff.update(project)

        assert _section(project, "Done") == ["- implementation"]
        assert _section(project, "Next") == ["- verify (was marked done, but nothing shows it ran)", "- commit"]
        assert "Step 2 of 3: verify." in (project / "HANDOFF.md").read_text()

    def test_a_finished_run_says_which_step_nothing_shows(self, project):
        record.record_skill(project, "implementation")
        _plan(project, ("implementation", "done"), ("verify", "done"), status="complete")
        (project / "HANDOFF.md").write_text(handoff.MARKER + "\n## Goal\n\nrefund an invoice\n")

        handoff.update(project)

        text = (project / "HANDOFF.md").read_text()
        assert "## COMPLETE" in text
        assert "Marked done, but nothing shows they ran: verify" in text
        assert _section(project, "Done") == ["- implementation"]

    def test_continuing_the_run_goes_back_to_that_step(self, project):
        _plan(project, ("verify", "done"), ("commit", "pending"))

        _code, output = run_route_to_skill(json.dumps({"prompt": "/pilot-assist"}), project)

        told = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        assert "step 1/2: verify" in told
        assert "marked done, but nothing shows it ran: verify" in told
        assert "skipped" in told  # the way out when it was left out on purpose

    def test_the_status_function_names_it(self, project):
        _plan(project, ("verify", "done"), ("commit", "pending"))

        assert pilot_assist_status.run({"project_dir": str(project)})["marked_done_but_never_seen"] == ["verify"]

    def test_precommit_notes_it_and_does_not_block(self, project):
        _plan(project, ("verify", "done"), ("precommit", "pending"))

        blocking, notes = fc._pilot_assist_reasons(project, True, False)

        assert not [reason for reason in blocking if "verify" in reason]
        assert "STEPS (non-blocking): marked done, but nothing shows they ran: verify" in notes

    def test_the_plan_file_itself_is_not_changed(self, project):
        _plan(project, ("verify", "done"), ("commit", "pending"))
        before = (project / ".scratch/pilot-assist/state.json").read_text()

        handoff.update(project)
        run_route_to_skill(json.dumps({"prompt": "/pilot-assist"}), project)

        assert (project / ".scratch/pilot-assist/state.json").read_text() == before


def test_a_document_is_no_evidence_of_code(project):
    record.record(project, "edit", file="docs/refund.md", test=False)
    _plan(project, ("implementation", "done"), ("push", "pending"))

    assert state_module.unproven_steps(project) == ["implementation"]


def test_a_commit_made_through_the_gate_is_evidence(project):
    record.record(project, "gated_clean", commit="a1b2c3d4")
    _plan(project, ("commit", "done"), ("push", "pending"))

    assert state_module.unproven_steps(project) == []


def test_a_record_that_cannot_be_read_accuses_nobody(project, monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError("damaged")

    _plan(project, ("verify", "done"), ("push", "pending"))
    monkeypatch.setattr(record, "read_record", broken)

    assert state_module.unproven_steps(project) == []
