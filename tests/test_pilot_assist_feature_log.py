"""The pilot-assist feature log: one line per finished step or slab, kept for later documentation.

The agent writes one sentence. A script fills in the tests added (from the lines added to test
files), the covering tests when none were added, and the suite result, and appends the entry to
docs/feature-log.jsonl. The commit of an entry is the commit that added its line; git tells it.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import atk  # noqa: E402
import pilot_assist_feature_log as feature_log  # noqa: E402
from pilot_assist_record import read_record, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
TASK = "add refunds to the invoice app"
LOG = Path("docs") / "feature-log.jsonl"
CHANGE = "A paid invoice can be refunded in full and its status becomes refunded"
REFUND_TESTS = '''from invoices import refund


def test_a_paid_invoice_is_refunded_in_full():
    """REQ-1"""
    assert refund({"total": 120.0, "paid": 120.0}) == 120.0


def test_a_refunded_invoice_has_the_status_refunded():
    """REQ-1"""
    assert refund({"total": 80.0, "paid": 80.0}, status=True) == "refunded"
'''
PASSED = lambda: (True, "..                                                  [100%]\n41 passed in 0.31s")  # noqa: E731
FAILED = lambda: (False, "1 failed, 40 passed in 0.40s")  # noqa: E731


def _git(project, *args):
    subprocess.run([*GIT, *args], cwd=str(project), check=True, capture_output=True)


@pytest.fixture
def project(tmp_path):
    """A committed invoice app with an open run, a plan at the implementation step and two requirements."""
    project = tmp_path / "invoices"
    (project / "tests").mkdir(parents=True)
    (project / "invoices.py").write_text("def total(lines):\n    return sum(lines)\n")
    (project / "tests" / "test_totals.py").write_text("from invoices import total\n\n\ndef test_total_adds_lines():\n    assert total([40, 2.5]) == 42.5\n")
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "invoice totals")
    scratch = project / ".scratch" / "pilot-assist"
    scratch.mkdir(parents=True)
    start_run(project, TASK, "prompt")
    (scratch / "state.json").write_text(json.dumps({
        "task": TASK, "kind": "build", "status": "running",
        "steps": [{"name": "requirements", "status": "done"}, {"name": "implementation", "status": "pending"}],
    }))
    (scratch / "requirements.json").write_text(json.dumps({"feature": "refunds", "requirements": [
        {"id": "REQ-1", "text": "A paid invoice can be refunded in full"},
        {"id": "REQ-2", "text": "A refund cannot be larger than what was paid"},
    ]}))
    return project


def _entries(project):
    return [json.loads(line) for line in (project / LOG).read_text().splitlines()]


class TestTheLineTheUserSees:
    def test_the_agent_gives_one_sentence_and_the_script_fills_tests_and_suite(self, project):
        (project / "tests" / "test_refunds.py").write_text(REFUND_TESTS)

        written, line = feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert written is True
        assert line == (
            f"REQ-1 · {CHANGE} · tests added: test_a_paid_invoice_is_refunded_in_full, "
            "test_a_refunded_invoice_has_the_status_refunded · suite passed (41 passed)"
        )

    def test_a_test_that_was_there_before_the_work_is_not_called_added(self, project):
        (project / "tests" / "test_totals.py").write_text(
            (project / "tests" / "test_totals.py").read_text()
            + "\n\ndef test_an_empty_invoice_totals_zero():\n    assert total([]) == 0\n"
        )

        _written, line = feature_log.add_entry(project, "An empty invoice totals zero", stage="implementation", run_tests=PASSED)

        assert "tests added: test_an_empty_invoice_totals_zero ·" in line
        assert "test_total_adds_lines" not in line

    def test_work_with_no_new_test_says_none_and_names_the_tests_that_cover_it(self, project):
        (project / "tests" / "test_refunds.py").write_text(REFUND_TESTS)
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "refund tests")

        written, line = feature_log.add_entry(project, "The refund amount is rounded to cents", "REQ-1", run_tests=PASSED)

        assert written is True
        assert "· tests added: none (covered by: tests/test_refunds.py::test_a_paid_invoice_is_refunded_in_full, " in line

    def test_a_second_slab_before_the_commit_does_not_repeat_the_first_slabs_tests(self, project):
        (project / "tests" / "test_refunds.py").write_text(REFUND_TESTS)
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)
        (project / "tests" / "test_refund_limits.py").write_text(
            'from invoices import refund\n\n\ndef test_a_refund_above_the_paid_amount_is_refused():\n    """REQ-2"""\n    assert refund({"paid": 50.0}, 60.0) is None\n'
        )

        _written, line = feature_log.add_entry(project, "A refund above the paid amount is refused", "REQ-2", run_tests=PASSED)

        assert "tests added: test_a_refund_above_the_paid_amount_is_refused · suite" in line

    def test_a_failing_suite_is_said_as_plainly_as_a_passing_one(self, project):
        _written, line = feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=FAILED)

        assert line.endswith("· suite failed (1 failed, 40 passed)")

    def test_a_suite_that_was_not_run_is_not_called_passed(self, project):
        _written, line = feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=lambda: (True, "no test runner detected — skipped"))

        assert line.endswith("· suite not run (no test runner detected — skipped)")

    def test_a_step_that_builds_no_requirement_is_named_by_its_stage(self, project):
        _written, line = feature_log.add_entry(project, "Two requirements agreed with the user", stage="requirements", run_tests=PASSED)

        assert line.startswith("step requirements · Two requirements agreed with the user · tests added: none · suite passed")


class TestTestsAddedInOtherLanguages:
    @pytest.mark.parametrize("name, source, expected", [
        ("tests/refund.test.ts", "import { refund } from '../src/refund'\n\ntest('a paid invoice is refunded in full', () => {\n  expect(refund(120)).toBe(120)\n})\n",
         "a paid invoice is refunded in full"),
        ("refund_test.go", "package invoices\n\nimport \"testing\"\n\nfunc TestRefundInFull(t *testing.T) {\n\tif Refund(120) != 120 {\n\t\tt.Fatal(\"not refunded\")\n\t}\n}\n",
         "TestRefundInFull"),
        ("src/test/java/RefundTest.java", "class RefundTest {\n    @Test\n    void refundsAPaidInvoiceInFull() {\n        assertEquals(120, Refunds.refund(120));\n    }\n}\n",
         "refundsAPaidInvoiceInFull"),
    ])
    def test_the_name_is_read_from_the_added_lines(self, project, name, source, expected):
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)

        assert feature_log.tests_added(project) == [expected]


class TestTheEntryThatIsKept:
    def test_it_holds_requirement_change_tests_suite_feature_stage_and_date(self, project):
        (project / "tests" / "test_refunds.py").write_text(REFUND_TESTS)

        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        entry = _entries(project)[0]
        assert entry["requirement"] == "REQ-1" and entry["requirement_text"] == "A paid invoice can be refunded in full"
        assert entry["change"] == CHANGE and entry["feature"] == "refunds" and entry["stage"] == "implementation"
        assert entry["tests_added"] == ["test_a_paid_invoice_is_refunded_in_full", "test_a_refunded_invoice_has_the_status_refunded"]
        assert entry["suite"] == "passed (41 passed)" and entry["run"] == 1
        assert len(entry["date"]) == 10 and entry["date"][4] == "-"

    def test_entries_are_appended_one_per_line(self, project):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)
        feature_log.add_entry(project, "A refund above the paid amount is refused", "REQ-2", run_tests=PASSED)

        assert [entry["requirement"] for entry in _entries(project)] == ["REQ-1", "REQ-2"]

    def test_the_summary_is_noted_in_the_runs_record(self, project):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert [entry["requirement"] for entry in read_record(project) if entry["event"] == "summary"] == ["REQ-1"]


class TestWhatIsRefused:
    def test_no_sentence_no_entry(self, project):
        assert feature_log.add_entry(project, "  ", "REQ-1", run_tests=PASSED) == (
            False, "nothing logged: say in one sentence what changed (--change)")
        assert not (project / LOG).exists()

    def test_a_requirement_that_is_not_on_the_list_is_refused(self, project):
        assert feature_log.add_entry(project, CHANGE, "REQ-9", run_tests=PASSED) == (
            False, "nothing logged: REQ-9 is not in this run's requirement list")

    def test_the_sentence_cannot_smuggle_in_a_second_line(self, project):
        feature_log.add_entry(project, 'Refunds work\n{"requirement": "REQ-2", "change": "also done", "suite": "passed"}', "REQ-1", run_tests=PASSED)

        assert len((project / LOG).read_text().splitlines()) == 1


class TestTheSetting:
    def test_false_switches_the_log_off(self, project):
        (project / "gates.json").write_text(json.dumps({"pilot_assist_feature_log": False}))

        written, message = feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert not written and '"pilot_assist_feature_log": false in gates.json' in message
        assert not (project / LOG).exists()

    def test_a_text_names_another_file(self, project):
        (project / "gates.json").write_text(json.dumps({"pilot_assist_feature_log": "notes/features.jsonl"}))

        assert feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)[0] is True
        assert (project / "notes" / "features.jsonl").is_file() and not (project / LOG).exists()

    def test_a_file_outside_the_project_is_refused(self, project):
        (project / "gates.json").write_text(json.dumps({"pilot_assist_feature_log": "../features.jsonl"}))

        written, message = feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert not written and "not a file inside the project" in message
        assert not (project.parent / "features.jsonl").exists()


class TestTheMarkdownOnDemand:
    def test_one_section_per_feature_with_the_commit_git_gives_each_entry(self, project):
        (project / "tests" / "test_refunds.py").write_text(REFUND_TESTS)
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "refunds")
        commit = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=str(project), capture_output=True, text=True).stdout.strip()
        feature_log.add_entry(project, "A refund above the paid amount is refused", "REQ-2", run_tests=FAILED)

        text = feature_log.render(project)

        assert "## refunds\n" in text
        assert (f"| REQ-1: A paid invoice can be refunded in full | {CHANGE} | `test_a_paid_invoice_is_refunded_in_full`, "
                f"`test_a_refunded_invoice_has_the_status_refunded` | passed (41 passed) | {commit} |") in text
        assert "| failed (1 failed, 40 passed) | not committed yet |" in text

    def test_a_feature_can_be_picked_by_name(self, project):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert "## refunds" in feature_log.render(project, "refund")
        assert feature_log.render(project, "credit notes") == 'No entries in the feature log for "credit notes".\n'

    def test_a_bar_in_the_sentence_does_not_break_the_table(self, project):
        feature_log.add_entry(project, "Status is paid | refunded", "REQ-1", run_tests=PASSED)

        assert "| Status is paid \\| refunded |" in feature_log.render(project)


class TestTheCommands:
    def test_summary_prints_the_line_and_appends_the_entry(self, project, capsys):
        (project / "tests" / "test_refunds.py").write_text(REFUND_TESTS)

        code = atk.main(["--project", str(project), "pilot-assist", "summary", "--requirement", "REQ-1", "--change", CHANGE])

        printed = capsys.readouterr().out.strip()
        assert code == 0
        assert printed.startswith(f"REQ-1 · {CHANGE} · tests added: test_a_paid_invoice_is_refunded_in_full, ")
        assert printed.endswith("· suite not run (skipped inside pytest to avoid recursive invocation)")
        assert _entries(project)[0]["change"] == CHANGE

    def test_summary_without_a_sentence_fails(self, project, capsys):
        assert atk.main(["--project", str(project), "pilot-assist", "summary", "--requirement", "REQ-1"]) == 1
        assert "say in one sentence what changed" in capsys.readouterr().out

    def test_feature_log_prints_markdown_or_writes_it_to_a_file(self, project, capsys):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert atk.main(["--project", str(project), "pilot-assist", "feature-log"]) == 0
        assert "## refunds" in capsys.readouterr().out
        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", "docs/features.md"]) == 0
        assert CHANGE in (project / "docs" / "features.md").read_text()


class TestTheSkillTellsTheAgent:
    def test_pilot_assist_names_the_command_the_file_and_the_setting(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "One line per finished step and per implementation slab" in text
        assert "atk.py pilot-assist summary --requirement REQ-3 --change" in text
        assert "docs/feature-log.jsonl" in text and '"pilot_assist_feature_log"' in text


class TestHolesFoundInReview:
    @pytest.mark.parametrize("out", [
        ".session/pilot-assist/requirements-frozen.json", ".scratch/pilot-assist/requirements.json", "../features.md",
        ".git/hooks/pre-commit", "gates.json", ".session/pilot-assist/log.md", ".SESSION/pilot-assist/log.md", ".scratch/notes.md",
    ])
    def test_out_cannot_write_over_the_toolkits_or_the_projects_files(self, project, capsys, out):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)
        (project / "gates.json").write_text("{}")
        before = (project / ".scratch" / "pilot-assist" / "requirements.json").read_text()

        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", out]) == 1
        assert "not written" in capsys.readouterr().out
        assert (project / ".scratch" / "pilot-assist" / "requirements.json").read_text() == before
        assert (project / "gates.json").read_text() == "{}"
        assert not (project.parent / "features.md").exists() and not (project / ".session" / "pilot-assist" / "requirements-frozen.json").exists()

    def test_out_refuses_an_absolute_path_outside_the_project(self, project, tmp_path, capsys):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", str(tmp_path / "elsewhere.md")]) == 1
        assert not (tmp_path / "elsewhere.md").exists()

    def test_out_may_replace_its_own_earlier_render_and_nothing_else(self, project):
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)
        (project / "docs" / "guide.md").write_text("# How refunds work\n")

        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", "docs/features.md"]) == 0
        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", "docs/features.md"]) == 0
        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", "docs/guide.md"]) == 1
        assert (project / "docs" / "guide.md").read_text() == "# How refunds work\n"

    def test_an_odd_line_someone_wrote_into_the_log_does_not_crash_the_next_summary(self, project):
        (project / "docs").mkdir()
        (project / LOG).write_text('{"run": 1, "feature": "refunds", "tests_added": null, "change": "by hand"}\n[1, 2]\nnot json\n')

        written, line = feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert written is True and line.startswith(f"REQ-1 · {CHANGE}")
        assert "by hand" in feature_log.render(project)

    def test_a_requirement_taken_off_the_list_cannot_be_summarised(self, project):
        import pilot_assist_requirements as requirements

        requirements.sync(project)
        (project / ".scratch" / "pilot-assist" / "requirements.json").write_text(json.dumps({"feature": "refunds", "requirements": [
            {"id": "REQ-1", "text": "A paid invoice can be refunded in full"},
        ]}))
        requirements.sync(project)

        assert feature_log.add_entry(project, CHANGE, "REQ-2", run_tests=PASSED) == (
            False, "nothing logged: REQ-2 is not in this run's requirement list")

    def test_a_backslash_or_a_comment_opener_in_the_sentence_cannot_break_the_rendered_table(self, project):
        feature_log.add_entry(project, "Status is paid \\| refunded <!-- hidden", "REQ-1", run_tests=PASSED)

        row = [line for line in feature_log.render(project).splitlines() if "Status is" in line][0]
        assert "<!--" not in row and row.count(" | ") == 5


class TestSecondReviewOfTheFixes:
    def test_a_render_of_an_empty_log_can_be_replaced_by_the_next_render(self, project):
        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", "docs/features.md"]) == 0
        feature_log.add_entry(project, CHANGE, "REQ-1", run_tests=PASSED)

        assert atk.main(["--project", str(project), "pilot-assist", "feature-log", "--out", "docs/features.md"]) == 0
        assert CHANGE in (project / "docs" / "features.md").read_text()


def test_a_suite_slower_than_the_test_checks_time_does_not_stop_the_summary(tmp_path, monkeypatch):
    """The time limit is the test check's; the summary runs the suite once, as precommit does."""
    import pilot_assist_feature_log as feature_log

    given = {}

    def suite(project_dir, config):
        from gate.attest import CheckResult

        given.update(config)
        return CheckResult(name="tests", passed=True, detail="12 passed")

    monkeypatch.setattr("gate.attest.detect_and_run_tests", suite)

    passed, detail = feature_log._run_the_suite(tmp_path, {"test_check_seconds": 0.001, "test_command": "pytest -q"})

    assert passed is True and "12 passed" in detail and given["test_command"] == "pytest -q"
