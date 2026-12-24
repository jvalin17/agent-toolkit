"""Role agents in a pilot-assist run: how many are spawned, and whether every role's input got a verdict."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import atk  # noqa: E402
import pilot_assist_roles as role_agents  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, record_suite, start_run  # noqa: E402

ALL_19 = [
    "ai-ml", "android", "architect", "backend", "code-health", "data-engineer", "data-scientist", "dba", "embedded", "frontend",
    "game-dev", "infrastructure", "ios", "legal", "production", "qa", "requirements-eng", "security", "ux",
]


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "invoices"
    (project / ".scratch" / "pilot-assist").mkdir(parents=True)
    start_run(project, "add refunds", "prompt")
    (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
        "task": "add refunds", "kind": "build", "status": "running", "steps": [{"name": "reviewer", "status": "pending"}],
    }))
    record_suite(project, True, "precommit's own run")
    return project


def _checks(project, *rows):
    (project / ".scratch" / "pilot-assist" / "role-checks.json").write_text(json.dumps({"roles": list(rows)}))


class TestHowManyAgents:
    def test_all_nineteen_roles_fit_in_four_agents_with_security_alone(self):
        agents = role_agents.clusters(ALL_19)

        assert len(agents) == 4 and agents[0] == ["security"]
        assert sorted(role for agent in agents for role in agent) == sorted(ALL_19)
        assert [len(agent) for agent in agents[1:]] == [6, 6, 6]

    def test_few_roles_get_an_agent_each(self):
        assert role_agents.clusters(["backend", "security", "qa"]) == [["security"], ["backend"], ["qa"]]

    def test_the_cap_and_the_dedicated_roles_come_from_the_settings(self):
        agents = role_agents.clusters(["backend", "dba", "qa", "frontend", "legal"], cap=3, dedicated=("legal", "dba"))

        assert agents == [["dba"], ["legal"], ["backend", "qa", "frontend"]]

    def test_a_dedicated_role_stays_alone_even_over_the_cap(self):
        assert role_agents.clusters(["security", "backend", "qa"], cap=1) == [["security"], ["backend", "qa"]]

    def test_without_a_dedicated_role_present_every_agent_is_shared(self):
        assert role_agents.clusters(["backend", "qa", "dba", "frontend", "ux"], cap=2) == [["backend", "dba", "ux"], ["qa", "frontend"]]

    def test_the_command_prints_the_agents_from_the_runs_own_roles(self, project, capsys):
        (project / "gates.json").write_text(json.dumps({"role_agent_cap": 2}))
        _checks(project, {"role": "Security", "input": "Refunds need a login"}, {"role": "backend", "input": ""}, {"role": "dba", "input": ""})

        assert atk.main(["--project", str(project), "pilot-assist", "roles"]) == 0
        printed = capsys.readouterr().out
        assert json.loads(printed[:printed.rindex("}") + 1])["agents"] == [["security"], ["backend", "dba"]]
        assert "pilot-assist: spawn 2 role agents" in printed

    def test_the_stated_choice_that_no_role_has_a_say_spawns_none(self, project):
        (project / "Dockerfile").write_text("FROM python:3.12-slim\n")
        (project / "package.json").write_text(json.dumps({"dependencies": {"react": "18.2.0"}}))
        assert role_agents.plan(project)["agents"] != []  # with no file the project's own files decide
        _checks(project)

        assert role_agents.plan(project)["agents"] == []

    def test_no_agent_is_spawned_while_the_scripted_review_has_a_gap(self, project, capsys):
        record_suite(project, False, "precommit's own run")
        _checks(project, {"role": "security", "input": "Refunds need a login"})

        assert atk.main(["--project", str(project), "pilot-assist", "roles"]) == 1
        printed = capsys.readouterr().out
        assert json.loads(printed[:printed.rindex("}") + 1])["agents"] == []
        assert "spawn no role agent yet: the scripted review has gaps" in printed


class TestEveryRoleIsAnswered:
    def test_an_input_with_no_verdict_blocks_the_reviewer_and_names_role_and_input(self, project):
        _checks(
            project, {"role": "security", "input": "Refunds need the same login as payments", "verdict": ""},
            {"role": "backend", "input": "Amounts stay in cents", "verdict": "pass: refunds.py:14, test_refund_in_cents"},
        )

        assert role_agents.reviewer_gaps(project) == [
            "role checks: 1 of 2 roles asked for something at the requirements stage and gave no verdict at review — "
            "security (Refunds need the same login as payments)"
        ]

    def test_every_input_answered_and_a_role_with_nothing_to_ask_pass(self, project):
        _checks(
            project, {"role": "security", "input": "Refunds need a login", "verdict": "pass: test_refund_needs_login"},
            {"role": "qa", "input": "", "verdict": ""},
        )

        assert role_agents.reviewer_gaps(project) == []

    @pytest.mark.parametrize("content, problem", [
        ("{not json", "role checks: .scratch/pilot-assist/role-checks.json cannot be read as JSON"),
        ('{"roles": {}}', 'role checks: .scratch/pilot-assist/role-checks.json must be an object with a list "roles"'),
        ('{"roles": [{"input": "x"}]}', "role checks: .scratch/pilot-assist/role-checks.json: entry 1 names no role"),
        ('{"roles": [{"role": "qa"}, {"role": "QA"}]}', "role checks: .scratch/pilot-assist/role-checks.json: the role qa has two entries"),
    ])
    def test_a_file_that_cannot_be_used_blocks_and_is_not_read_as_answered(self, project, content, problem):
        (project / ".scratch" / "pilot-assist" / "role-checks.json").write_text(content)

        gaps = role_agents.reviewer_gaps(project)

        assert len(gaps) == 1 and gaps[0].startswith(problem)

    def test_no_run_blocks_nothing(self, project):
        _checks(project, {"role": "security", "input": "Refunds need a login", "verdict": ""})
        close_run(project, "the user ended it")
        (project / ".scratch" / "pilot-assist" / "state.json").unlink()

        assert role_agents.reviewer_gaps(project) == []

    def test_a_run_with_no_role_file_blocks_and_an_empty_list_is_a_stated_choice(self, project):
        assert role_agents.reviewer_gaps(project) == [
            "role checks: there is no .scratch/pilot-assist/role-checks.json. Write one entry for each role that has a say in "
            'this work; when none has, write {"roles": []} and tell the user that no role reviewed it'
        ]
        _checks(project)

        assert role_agents.reviewer_gaps(project) == []

    @pytest.mark.parametrize("verdict", [".", "ok", "looks good to me, nothing to add", "pass", "pass: ok", "pass: looks fine to me", "pass-through of errors is broken in cart/total.py:3"])
    def test_a_verdict_that_is_not_pass_or_fail_with_what_shows_it_blocks(self, project, verdict):
        _checks(project, {"role": "security", "input": "Refunds need a login", "verdict": verdict})

        assert role_agents.reviewer_gaps(project) == [
            "role checks: 1 of 1 verdicts do not say pass or fail with the file, line or test that shows it — "
            f"security ({verdict})"
        ]

    def test_a_failing_verdict_blocks_the_reviewer(self, project):
        _checks(
            project, {"role": "security", "input": "Refunds need a login", "verdict": "fail: refund endpoint has no login check"},
            {"role": "qa", "input": "Refund of 0 is refused", "verdict": "pass: test_refund_of_zero_is_refused"},
        )

        assert role_agents.reviewer_gaps(project) == [
            "role checks: 1 of 2 roles found a problem — security (fail: refund endpoint has no login check)"
        ]

    def test_an_input_taken_away_or_reworded_after_it_was_seen_blocks(self, project):
        _checks(project, {"role": "security", "input": "Refunds need a login", "verdict": ""})
        role_agents.remember_inputs(project)
        _checks(project, {"role": "security", "input": "", "verdict": ""})
        blanked = role_agents.reviewer_gaps(project)
        _checks(project)
        removed = role_agents.reviewer_gaps(project)

        assert blanked == removed == [
            "role checks: 1 roles asked for something earlier in this run and the entry was removed or changed — "
            "security (Refunds need a login)"
        ]

    def test_the_reviewer_gate_stays_shut_on_an_unanswered_role(self, project, monkeypatch):
        from unittest.mock import patch

        import finalize_checks as fc
        import finalize_report as fr
        from gate.attest import CheckResult

        _checks(project, {"role": "security", "input": "Refunds need a login", "verdict": ""})
        (project / ".scratch" / "reviewer_refunds").mkdir(parents=True)
        findings = project / ".scratch" / "reviewer_refunds" / "findings.json"
        findings.write_text(json.dumps({
            "skill": "reviewer", "slug": "refunds", "topic": "refunds", "findings": {"high": 0, "medium": 0, "low": 0},
            "areas_reviewed": ["code quality"],
        }))
        (project / ".gates" / "stamps").mkdir(parents=True)
        (project / ".gates" / "stamps" / "reviewer").write_text('{"skill":"reviewer","timestamp":"2026-12-23T00:00:00Z"}')
        monkeypatch.chdir(project)
        with patch.object(fc, "detect_and_run_tests", return_value=CheckResult("tests", True)), \
                patch.object(fc, "detect_and_run_lint", return_value=CheckResult("lint", True)):
            assert fr.finalize_reviewer(project, findings) == 1
        assert not (project / ".gates" / "reviewer-passed").exists()

    def test_the_gap_has_a_next_step_that_forbids_writing_a_verdict_for_a_role_that_did_not_review(self):
        step = specific_step("role checks: 1 of 2 roles asked for something at the requirements stage and gave no verdict at review — security (x)")

        assert step not in ("", None, FALLBACK) and "Never write a verdict for a role that did not review" in step


class TestTheSkillsSayIt:
    def test_pilot_assist_and_the_reviewer_name_the_file_the_command_and_the_settings(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "## Role agents" in text and ".scratch/pilot-assist/role-checks.json" in text
        assert "`role_agent_cap`" in text and "`dedicated_roles`" in text
        assert "atk.py pilot-assist roles" in (ROOT / "skills" / "pilot-assist" / "modules" / "other-skills.md").read_text()


class TestTheModeIsNotLoweredWithoutTheUser:
    @pytest.mark.parametrize("now, new, lost", [
        ("safe", "minimal", ["tests first", "the plan", "precommit", "the reviewer before a push"]),
        ("default", "tdd", ["precommit"]),
        ("standard", "default", ["the plan"]),
        ("default", "safe", []),
        ("tdd", "tdd", []),
        ("guarded", "tdd", ["precommit"]),
    ])
    def test_the_script_names_the_checks_a_new_mode_would_switch_off(self, tmp_path, now, new, lost):
        from mode_resolver import switched_off_by

        (tmp_path / "gates.json").write_text(json.dumps({"mode": now}))

        assert switched_off_by(new, tmp_path) == lost

    def test_an_unknown_mode_lowers_nothing_and_the_skill_asks_first(self, tmp_path):
        from mode_resolver import switched_off_by

        assert switched_off_by("relaxed", tmp_path) == []
        text = (ROOT / "skills" / "agent-toolkit-mode" / "SKILL.md").read_text()
        assert "Ask before lowering" in text and "switched_off_by(" in text
        assert "Never lower the mode on your own initiative" in (ROOT / "skills" / "pilot-assist" / "modules" / "other-skills.md").read_text()


class TestWhichModelDoesWhichWork:
    def test_the_rules_name_tiers_not_products(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()
        section = text[text.index("## Which model does which work"):text.index("## Code check")]

        assert "the highest available" in section and "the cheapest available" in section and "no model at all" in section
        for product in ("opus", "sonnet", "haiku", "gpt", "gemini", "fable"):
            assert product not in section.lower()
