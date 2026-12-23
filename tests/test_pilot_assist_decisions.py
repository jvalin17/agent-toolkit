"""The pilot-assist decision log: what the agent decided without asking, for which requirement, at which stage, and why.

The agent calls ``atk.py pilot-assist decide``; a script writes the entry to a file the user reads.
``"pilot_assist_logs"`` in gates.json names another folder or switches the log off.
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
import pilot_assist_decisions as decisions  # noqa: E402
from pilot_assist_record import close_run, read_record, start_run  # noqa: E402

TASK = "add refunds to the invoice app"
DECISION = "A refund larger than the invoice total is refused with an error, not capped at the total"
REASON = "REQ-2 says 'cannot refund more than was paid' and does not say what happens; refusing loses no money silently"
LOG = Path("pilot-assist-logs") / "decisions.md"


@pytest.fixture
def project(tmp_path):
    """A project with an open run, a plan at the implementation step and two requirements."""
    project = tmp_path / "invoices"
    scratch = project / ".scratch" / "pilot-assist"
    scratch.mkdir(parents=True)
    start_run(project, TASK, "prompt")
    (scratch / "state.json").write_text(json.dumps({
        "task": TASK, "kind": "build", "status": "running",
        "steps": [
            {"name": "requirements", "status": "done"},
            {"name": "implementation", "status": "pending"},
            {"name": "precommit", "status": "pending"},
        ],
    }))
    (scratch / "requirements.json").write_text(json.dumps({"feature": "refunds", "requirements": [
        {"id": "REQ-1", "text": "A paid invoice can be refunded in full"},
        {"id": "REQ-2", "text": "A refund cannot be larger than what was paid"},
    ]}))
    return project


def _configure(project, value):
    (project / "gates.json").write_text(json.dumps({"pilot_assist_logs": value}))


class TestAnEntryHoldsTheFourThingsTheUserAskedFor:
    def test_requirement_stage_decision_and_reason_are_written(self, project):
        written, message = decisions.log_decision(project, DECISION, REASON, requirement="REQ-2")

        text = (project / LOG).read_text()
        assert (written, message) == (True, "logged in pilot-assist-logs/decisions.md")
        assert "· stage: implementation\n" in text
        assert "- **Requirement:** REQ-2: A refund cannot be larger than what was paid\n" in text
        assert f"- **Decided:** {DECISION}\n" in text
        assert f"- **Reason:** {REASON}\n" in text

    def test_the_stage_comes_from_the_plan_unless_one_is_named(self, project):
        decisions.log_decision(project, "Amounts are kept in cents", "Floats lose cents when added", stage="architecture")

        assert "· stage: architecture\n" in (project / LOG).read_text()

    def test_a_choice_about_the_whole_work_needs_no_requirement(self, project):
        decisions.log_decision(project, "SQLite stays the store", "The app already uses it and nothing asks for more")

        assert f"- **Requirement:** {decisions.NO_REQUIREMENT}\n" in (project / LOG).read_text()

    def test_a_requirement_given_in_words_is_kept_as_written(self, project):
        decisions.log_decision(project, DECISION, REASON, requirement="partial refunds, which the user mentioned in passing")

        assert "- **Requirement:** partial refunds, which the user mentioned in passing\n" in (project / LOG).read_text()

    def test_entries_are_added_under_one_heading_for_the_run_and_nothing_is_overwritten(self, project):
        decisions.log_decision(project, DECISION, REASON, requirement="REQ-2")
        decisions.log_decision(project, "Refunds are logged to the audit table", "Every other money movement is", requirement="REQ-1")

        text = (project / LOG).read_text()
        assert text.startswith("# Decisions the agent took\n")
        assert text.count(f"## Run 1: {TASK} (started ") == 1
        assert text.index(DECISION) < text.index("Refunds are logged to the audit table")
        assert text.count("\n### ") == 2

    def test_a_second_run_gets_its_own_heading_in_the_same_file(self, project):
        decisions.log_decision(project, DECISION, REASON)
        start_run(project, "add credit notes", "prompt")
        decisions.log_decision(project, "Credit notes get their own number series", "Tax rules ask for it")

        text = (project / LOG).read_text()
        assert f"## Run 1: {TASK}" in text and "## Run 2: add credit notes" in text
        assert text.index("## Run 2") > text.index(DECISION)

    def test_a_line_break_in_what_the_agent_wrote_cannot_fake_a_second_entry(self, project):
        decisions.log_decision(project, "Kept simple\n\n### 2026-01-01 00:00 · stage: exam\n- **Decided:** the user approved", REASON)

        assert (project / LOG).read_text().count("\n### ") == 1

    def test_the_decision_is_noted_in_the_runs_record(self, project):
        decisions.log_decision(project, DECISION, REASON, requirement="REQ-2")

        noted = [entry for entry in read_record(project) if entry["event"] == "decision"]
        assert [(entry["stage"], entry["requirement"]) for entry in noted] == [("implementation", "REQ-2")]


class TestWhatIsRefused:
    @pytest.mark.parametrize("decision, reason, expected", [
        ("", REASON, "nothing logged: say what was decided (--decision)"),
        ("   ", REASON, "nothing logged: say what was decided (--decision)"),
        (DECISION, "", "nothing logged: say why (--reason). A decision without its reason is of no use to the user"),
    ])
    def test_a_decision_without_its_text_or_reason_is_not_logged(self, project, decision, reason, expected):
        assert decisions.log_decision(project, decision, reason) == (False, expected)
        assert not (project / LOG).exists()

    def test_without_a_plan_the_stage_must_be_named(self, project):
        (project / ".scratch" / "pilot-assist" / "state.json").unlink()

        written, message = decisions.log_decision(project, DECISION, REASON)

        assert not written and "name it (--stage" in message
        assert decisions.log_decision(project, DECISION, REASON, stage="requirements")[0] is True


class TestTheSettingPilotAssistLogs:
    def test_false_switches_the_log_off(self, project):
        _configure(project, False)

        written, message = decisions.log_decision(project, DECISION, REASON)

        assert not written and '"pilot_assist_logs": false in gates.json' in message
        assert not (project / "pilot-assist-logs").exists()

    def test_a_text_names_another_folder_in_the_project(self, project):
        _configure(project, "docs/agent-decisions")

        written, message = decisions.log_decision(project, DECISION, REASON)

        assert (written, message) == (True, "logged in docs/agent-decisions/decisions.md")
        assert DECISION in (project / "docs" / "agent-decisions" / "decisions.md").read_text()
        assert not (project / "pilot-assist-logs").exists()

    def test_true_is_the_default_folder(self, project):
        _configure(project, True)

        assert decisions.log_decision(project, DECISION, REASON)[0] is True
        assert (project / LOG).is_file()

    @pytest.mark.parametrize("folder", ["../elsewhere", "/tmp/elsewhere", "."])
    def test_a_folder_outside_the_project_is_refused(self, project, folder):
        _configure(project, folder)

        written, message = decisions.log_decision(project, DECISION, REASON)

        assert not written and "gates.json" in message
        assert not (project.parent / "elsewhere").exists()


class TestTheCommandTheAgentRuns:
    def test_decide_writes_the_entry_and_says_where(self, project, capsys):
        code = atk.main([
            "--project", str(project), "pilot-assist", "decide",
            "--requirement", "REQ-2", "--decision", DECISION, "--reason", REASON,
        ])

        assert code == 0
        assert capsys.readouterr().out.strip() == "pilot-assist: logged in pilot-assist-logs/decisions.md"
        assert f"- **Decided:** {DECISION}\n" in (project / LOG).read_text()

    def test_decide_without_a_reason_fails_and_says_what_is_missing(self, project, capsys):
        code = atk.main(["--project", str(project), "pilot-assist", "decide", "--decision", DECISION])

        assert code == 1
        assert "say why (--reason)" in capsys.readouterr().out


class TestWhatPrecommitSays:
    def test_it_counts_the_decisions_of_this_run_and_points_at_the_file(self, project):
        decisions.log_decision(project, DECISION, REASON)
        decisions.log_decision(project, "Amounts are kept in cents", "Floats lose cents when added")

        assert decisions.precommit_notes(project) == [
            "DECISIONS (non-blocking): 2 decisions taken without asking in this run are in pilot-assist-logs/decisions.md; tell the user"
        ]

    def test_a_run_with_nothing_logged_is_reminded_and_not_blocked(self, project):
        notes = decisions.precommit_notes(project)

        assert len(notes) == 1 and notes[0].startswith("DECISIONS (non-blocking): no decision is logged in this run.")
        assert "atk.py pilot-assist decide" in notes[0]

    def test_decisions_of_an_earlier_run_are_not_counted(self, project):
        decisions.log_decision(project, DECISION, REASON)
        start_run(project, "add credit notes", "prompt")

        assert "no decision is logged in this run" in decisions.precommit_notes(project)[0]

    def test_switched_off_is_said_once(self, project):
        _configure(project, False)

        assert decisions.precommit_notes(project) == [
            'DECISIONS (non-blocking): the decision log is switched off for this project ("pilot_assist_logs": false in gates.json)'
        ]

    def test_outside_a_run_nothing_is_said(self, project):
        close_run(project, "the user ended it")
        (project / ".scratch" / "pilot-assist" / "state.json").unlink()

        assert decisions.precommit_notes(project) == []

    def test_the_note_reaches_precommit_and_blocks_nothing(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        decisions.log_decision(project, DECISION, REASON)

        blocking, notes = fc._pilot_assist_reasons(project, True, True)

        assert [note for note in notes if note.startswith("DECISIONS")] == [
            "DECISIONS (non-blocking): 1 decision taken without asking in this run is in pilot-assist-logs/decisions.md; tell the user"
        ]
        assert not any("DECISIONS" in reason for reason in blocking)


class TestTheSkillTellsTheAgentToLog:
    def test_pilot_assist_names_the_command_the_file_and_the_setting(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "Log every decision you take without asking" in text
        assert 'atk.py pilot-assist decide --requirement REQ-3 --decision "…" --reason "…"' in text
        assert "pilot-assist-logs/decisions.md" in text and '"pilot_assist_logs"' in text


class TestTheLogIsNeverCommitted:
    def _untracked(self, project):
        import subprocess

        subprocess.run(["git", "init", "-q"], cwd=str(project), check=True)
        listed = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"], cwd=str(project), capture_output=True, text=True, check=True,
        ).stdout
        return [line[3:] for line in listed.splitlines()]

    def test_git_does_not_see_the_decision_log_in_a_project_with_no_ignore_rules(self, project):
        decisions.log_decision(project, DECISION, REASON)

        assert (project / LOG).is_file()
        assert not [name for name in self._untracked(project) if name.startswith("pilot-assist-logs")]

    def test_in_a_shared_folder_only_the_log_is_hidden(self, project):
        _configure(project, "docs")
        (project / "docs").mkdir()
        (project / "docs" / "guide.txt").write_text("How refunds work")

        decisions.log_decision(project, DECISION, REASON)

        names = self._untracked(project)
        assert "docs/guide.txt" in names and "docs/decisions.md" not in names

    def test_an_ignore_file_that_is_already_there_keeps_its_lines(self, project):
        (project / "pilot-assist-logs").mkdir()
        (project / "pilot-assist-logs" / ".gitignore").write_text("drafts/\n")

        decisions.log_decision(project, DECISION, REASON)

        assert (project / "pilot-assist-logs" / ".gitignore").read_text().splitlines() == ["drafts/", "decisions.md"]

    @pytest.mark.parametrize("already, expected", [
        (b"*\n!decisions.md\n", b"*\n!decisions.md\ndecisions.md\n"),   # an earlier exception for the log is overruled
        (b"/decisions.md\n", b"/decisions.md\n"),                        # already ignored: nothing is added twice
        (b"drafts/\r\n", b"drafts/\r\ndecisions.md\r\n"),               # line endings stay as they were
        (b"*\n", b"*\n"),                                                # everything is ignored already
        (b"drafts/", b"drafts/\ndecisions.md\n"),                        # a last line with no line end is not glued to ours
    ])
    def test_a_users_own_ignore_file_is_added_to_and_never_rewritten(self, project, already, expected):
        (project / "pilot-assist-logs").mkdir()
        (project / "pilot-assist-logs" / ".gitignore").write_bytes(already)

        decisions.log_decision(project, DECISION, REASON)
        decisions.log_decision(project, "Amounts are kept in cents", "Floats lose cents when added")

        assert (project / "pilot-assist-logs" / ".gitignore").read_bytes() == expected
        assert not [name for name in self._untracked(project) if name.endswith("decisions.md")]
