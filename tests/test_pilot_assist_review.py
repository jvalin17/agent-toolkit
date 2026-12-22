"""The pilot-assist scripted review: requirements, plan and tests are matched by code, with no model.

A requirement no slab builds, a slab that names no requirement, a requirement with no test, failing
tests, or a requirement list changed after it was frozen: each is a gap that blocks precommit or
/reviewer. Outside a pilot-assist run nothing here runs.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import atk  # noqa: E402
import finalize_checks as fc  # noqa: E402
import pilot_assist_review as scripted  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, read_record, record_skill, record_suite, start_run  # noqa: E402

TASK = "add refunds to the invoice app"
REQUIREMENTS = [
    {"id": "REQ-1", "text": "A paid invoice can be refunded in full"},
    {"id": "REQ-2", "text": "A refund cannot be larger than what was paid"},
]
TESTS = '''def test_a_paid_invoice_is_refunded_in_full():
    # REQ-1
    assert refund(120.0, paid=120.0) == 120.0


def test_a_refund_above_the_paid_amount_is_refused():
    # REQ-2
    assert refund(60.0, paid=50.0) is None
'''


def _slab(name, *ids):
    return {"name": name, "build_role": "backend", "review_roles": ["qa"], "skills": ["precommit"], "requirements": list(ids)}


def _write_plan(project, *slabs):
    (project / ".scratch" / "execution-plan.json").write_text(json.dumps({"feature": "refunds", "slabs": list(slabs)}))


def _write_list(project, rows):
    (project / ".scratch" / "pilot-assist" / "requirements.json").write_text(json.dumps({"feature": "refunds", "requirements": rows}))


@pytest.fixture
def project(tmp_path):
    """An open run with two requirements, a test for each and a plan whose slabs build both."""
    project = tmp_path / "invoices"
    (project / ".scratch" / "pilot-assist").mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "tests" / "test_refunds.py").write_text(TESTS)
    start_run(project, TASK, "prompt")
    (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
        "task": TASK, "kind": "build", "status": "running",
        "steps": [{"name": "implementation", "status": "pending"}, {"name": "precommit", "status": "pending"}],
    }))
    _write_list(project, REQUIREMENTS)
    _write_plan(project, _slab("full refund", "REQ-1"), _slab("refund limit", "REQ-2"))
    record_suite(project, True, "precommit's own run")
    return project


class TestWhenEverythingMatches:
    def test_no_gap_and_the_coverage_names_slab_and_test_for_each_requirement(self, project):
        found = scripted.review(project)

        assert found["gaps"] == []
        assert found["requirements"]["REQ-2"] == {
            "text": "A refund cannot be larger than what was paid", "slabs": ["refund limit"],
            "tests": ["tests/test_refunds.py::test_a_refund_above_the_paid_amount_is_refused"],
        }
        assert found["suite"] == "passed"

    def test_the_coverage_file_is_kept_where_the_agent_cannot_write(self, project):
        scripted.review(project)

        kept = json.loads((project / ".session" / "pilot-assist" / "coverage.json").read_text())
        assert sorted(kept["requirements"]) == ["REQ-1", "REQ-2"] and kept["gaps"] == []

    def test_one_slab_may_build_several_requirements(self, project):
        _write_plan(project, _slab("refunds", "REQ-1", "REQ-2"))

        assert scripted.review(project)["gaps"] == []


class TestGapsBetweenPlanAndRequirements:
    def test_a_requirement_no_slab_builds_is_a_gap_that_names_it(self, project):
        _write_plan(project, _slab("full refund", "REQ-1"))

        assert scripted.review(project)["gaps"] == [
            "plan gap: 1 of 2 requirements are built by no slab of the plan — REQ-2 (A refund cannot be larger than what was paid)"
        ]

    def test_a_slab_that_names_no_requirement_is_a_gap(self, project):
        _write_plan(project, _slab("full refund", "REQ-1", "REQ-2"), _slab("export refunds to CSV"))

        assert scripted.review(project)["gaps"] == ["plan gap: 1 of 2 slabs name no requirement — export refunds to CSV"]

    def test_a_slab_with_no_requirements_field_at_all_is_the_same_gap(self, project):
        slab = _slab("export refunds to CSV")
        del slab["requirements"]
        _write_plan(project, _slab("refunds", "REQ-1", "REQ-2"), slab)

        assert scripted.review(project)["gaps"] == ["plan gap: 1 of 2 slabs name no requirement — export refunds to CSV"]

    def test_a_requirement_that_is_not_on_the_list_does_not_count(self, project):
        _write_plan(project, _slab("refunds", "REQ-1", "REQ-2"), _slab("credit notes", "REQ-7"))

        assert scripted.review(project)["gaps"] == [
            "plan gap: the plan names requirements that are not on the list — REQ-7 (slab credit notes)"
        ]

    def test_a_plan_that_cannot_be_read_is_a_gap_not_a_pass(self, project):
        (project / ".scratch" / "execution-plan.json").write_text("{not json")

        gaps = scripted.review(project)["gaps"]

        assert len(gaps) == 1 and gaps[0].startswith("plan gap: .scratch/execution-plan.json cannot be used")


class TestGapsInTheTests:
    def test_a_requirement_with_no_test_is_a_gap(self, project):
        (project / "tests" / "test_refunds.py").write_text(TESTS.replace("    # REQ-2\n", ""))

        assert scripted.review(project)["gaps"] == [
            "requirements without a test: 1 of 2 — REQ-2 (A refund cannot be larger than what was paid)"
        ]

    def test_failing_tests_at_the_last_precommit_are_a_gap(self, project):
        record_suite(project, False, "precommit's own run")

        found = scripted.review(project)

        assert found["gaps"] == ["the project's tests failed at the last precommit"] and found["suite"] == "failed"

    def test_precommit_does_not_repeat_what_it_checks_itself(self, project):
        (project / "tests" / "test_refunds.py").write_text(TESTS.replace("    # REQ-2\n", ""))
        record_suite(project, False, "precommit's own run")

        assert scripted.checked_at_precommit(project)[0] == []


class TestTheFrozenList:
    def test_the_list_is_frozen_the_first_time_it_is_seen_beside_a_plan(self, project):
        found = scripted.review(project)

        assert "REVIEW (non-blocking): the requirement list is frozen now, with 2 requirements" in found["notes"]
        assert [entry["count"] for entry in read_record(project) if entry["event"] == "requirements_frozen"] == [2]
        assert scripted.review(project)["notes"] == []

    def test_a_requirement_reworded_afterwards_is_a_gap(self, project):
        scripted.review(project)
        _write_list(project, [REQUIREMENTS[0], {"id": "REQ-2", "text": "A refund above the paid amount is capped"}])

        assert scripted.review(project)["gaps"] == [
            "requirement list changed after it was frozen, and /requirements was not run again — REQ-2 reworded"
        ]

    def test_a_requirement_taken_off_afterwards_is_a_gap_even_with_the_plan_trimmed_to_fit(self, project):
        scripted.review(project)
        _write_list(project, REQUIREMENTS[:1])
        _write_plan(project, _slab("full refund", "REQ-1"))

        assert scripted.review(project)["gaps"] == [
            "requirement list changed after it was frozen, and /requirements was not run again — REQ-2 removed"
        ]

    def test_a_requirement_added_afterwards_is_a_gap(self, project):
        scripted.review(project)
        _write_list(project, REQUIREMENTS + [{"id": "REQ-3", "text": "A refund is written to the audit log"}])
        _write_plan(project, _slab("refunds", "REQ-1", "REQ-2", "REQ-3"))
        (project / "tests" / "test_refunds.py").write_text(TESTS + "\n\ndef test_a_refund_is_audited():\n    # REQ-3\n    assert audit() == 1\n")

        assert scripted.review(project)["gaps"] == [
            "requirement list changed after it was frozen, and /requirements was not run again — REQ-3 added"
        ]

    def test_running_requirements_again_freezes_the_changed_list_anew(self, project):
        scripted.review(project)
        record_skill(project, "requirements")
        _write_list(project, [REQUIREMENTS[0], {"id": "REQ-2", "text": "A refund above the paid amount is capped"}])

        found = scripted.review(project)

        assert found["gaps"] == []
        assert any("/requirements was run again, so it is frozen anew; tell the user" in note for note in found["notes"])
        assert scripted.review(project)["gaps"] == []

    def test_a_new_run_starts_with_nothing_frozen(self, project):
        scripted.review(project)
        start_run(project, "add credit notes", "prompt")
        _write_list(project, [{"id": "REQ-1", "text": "A credit note has its own number"}])
        _write_plan(project, _slab("credit notes", "REQ-1"))
        (project / "tests" / "test_refunds.py").write_text("def test_credit_note_number():\n    # REQ-1\n    assert number() == 'CN-1'\n")

        assert [gap for gap in scripted.review(project)["gaps"] if "frozen" in gap] == []


class TestThePlanIsKeptAfterPrecommitRemovesIt:
    def test_the_reviewer_can_still_match_the_plan(self, project):
        _write_plan(project, _slab("full refund", "REQ-1"))
        scripted.review(project)
        (project / ".scratch" / "execution-plan.json").unlink()

        assert scripted.checked_at_reviewer(project) == [
            "plan gap: 1 of 2 requirements are built by no slab of the plan — REQ-2 (A refund cannot be larger than what was paid)"
        ]

    def test_a_run_that_never_had_a_plan_is_noted_and_not_blocked_on_it(self, project):
        (project / ".scratch" / "execution-plan.json").unlink()

        found = scripted.review(project)

        assert found["gaps"] == []
        assert "REVIEW (non-blocking): this run has no execution plan yet, so the plan was not matched" in found["notes"]


class TestWhereItRuns:
    def test_precommit_blocks_on_a_plan_gap(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        _write_plan(project, _slab("full refund", "REQ-1"))

        blocking, _notes = fc._pilot_assist_reasons(project, True, True)

        assert [reason for reason in blocking if reason.startswith("plan gap")] == [
            "plan gap: 1 of 2 requirements are built by no slab of the plan — REQ-2 (A refund cannot be larger than what was paid)"
        ]

    def test_outside_a_run_the_reviewer_is_unchanged(self, project):
        _write_plan(project, _slab("full refund", "REQ-1"))
        close_run(project, "the user ended it")
        (project / ".scratch" / "pilot-assist" / "state.json").unlink()

        assert scripted.checked_at_reviewer(project) == []
        assert scripted.checked_at_precommit(project) == ([], [])

    def test_it_can_be_switched_off_and_says_so(self, project):
        _write_plan(project, _slab("full refund", "REQ-1"))
        (project / "gates.json").write_text(json.dumps({"pilot_assist_review": False}))

        assert scripted.checked_at_precommit(project) == ([], [
            'REVIEW (non-blocking): the scripted review is switched off for this project ("pilot_assist_review": false in gates.json)'
        ])

    def test_a_crash_reads_as_not_reviewed(self, project, monkeypatch):
        monkeypatch.setattr(scripted, "review", lambda *args, **kwargs: 1 / 0)

        gaps = scripted.checked_at_reviewer(project)

        assert len(gaps) == 1 and gaps[0].startswith("The scripted review could not be done at the reviewer (ZeroDivisionError")

    def test_the_command_prints_the_coverage_and_fails_on_a_gap(self, project, capsys):
        assert atk.main(["--project", str(project), "pilot-assist", "review"]) == 0
        assert "pilot-assist: 0 gaps; role agents may be spawned" in capsys.readouterr().out
        _write_plan(project, _slab("full refund", "REQ-1"))

        assert atk.main(["--project", str(project), "pilot-assist", "review"]) == 1
        printed = capsys.readouterr().out
        assert "REQ-2 (A refund cannot be larger than what was paid)" in printed and "pilot-assist: 1 gaps" in printed


class TestEveryGapSaysWhatToDo:
    @pytest.mark.parametrize("reason", [
        "plan gap: 1 of 2 slabs name no requirement — export refunds to CSV",
        "requirement list changed after it was frozen, and /requirements was not run again — REQ-2 reworded",
        "the project's tests failed at the last precommit",
    ])
    def test_the_gap_has_its_own_next_step(self, reason):
        assert specific_step(reason) not in ("", None, FALLBACK)

    def test_a_changed_list_is_never_fitted_to_the_code(self):
        step = specific_step("requirement list changed after it was frozen, and /requirements was not run again — REQ-2 removed")

        assert "run /requirements again" in step and "Never change the list to fit the code" in step


class TestTheSkillsSayIt:
    def test_the_plan_schema_shows_requirements_per_slab(self):
        assert '"requirements": ["REQ-1", "REQ-2"]' in (ROOT / "skills" / "implementation" / "modules" / "workflow.md").read_text()

    def test_the_reviewer_spawns_role_agents_only_after_the_script_is_green(self):
        text = (ROOT / "skills" / "reviewer" / "SKILL.md").read_text()

        assert "atk.py pilot-assist review" in text and "spawn no role agent until it reports no gap" in text
        assert "Outside a pilot-assist run nothing changes" in text

    def test_pilot_assist_explains_the_review_and_its_switch(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "## Scripted review" in text and '"pilot_assist_review": false' in text
