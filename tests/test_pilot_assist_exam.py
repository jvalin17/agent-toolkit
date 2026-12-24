"""The optional end-to-end exam of a /pilot-assist run.

After the requirements the user is asked whether they want an exam. If they do, they pick
workflows. At each precommit a separate agent writes new end-to-end tests for them, which the agent
that builds the app cannot read. Precommit runs them once, removes them and checks the results: all
pass, or it blocks and names each failed workflow with the error it gave. No exam is kept.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import pilot_door  # noqa: E402
import pilot_assist_exam as exam
import pilot_assist_exam_honesty as honesty
import pilot_assist_exam_run as runner
from next_steps import FALLBACK, specific_step
from path_protection import check_protected_paths
from pilot_assist_record import close_run, read_record, record_skill, start_run
from pilot_assist_requirements import AGENT_LIST_RELATIVE, sync
from session_state import SessionState
from skill_pull import run_function

TASK = "a refunds command that keeps a ledger"
REFUND_REQUIREMENTS = [
    {"id": "REQ-1", "text": "A refund is rounded to whole cents, half up, and written to the ledger"},
    {"id": "REQ-2", "text": "A negative amount is refused with an error and nothing is recorded"},
]
WORKFLOWS = [
    {"id": "WF-1", "name": "Refund an amount and find it in the ledger", "requirements": ["REQ-1"]},
    {"id": "WF-2", "name": "A negative refund is refused and nothing is recorded", "requirements": ["REQ-2"]},
]
# The exam drives the app from outside: it runs the command and reads what it printed and stored.
EXAM_TESTS = '''import subprocess
import sys
from pathlib import Path

LEDGER = Path("ledger.txt")


def _refund(*amounts):
    LEDGER.unlink(missing_ok=True)
    return [subprocess.run([sys.executable, "refunds.py", a], capture_output=True, text=True) for a in amounts]


def test_a_refund_is_rounded_and_written_to_the_ledger():
    done = _refund("2.675")[0]
    assert done.returncode == 0
    assert done.stdout.strip() == "refunded 2.68"
    assert LEDGER.read_text().splitlines() == ["2.68"]


def test_two_refunds_are_both_in_the_ledger():
    _refund("10", "0.5")
    assert LEDGER.read_text().splitlines() == ["10.00", "0.50"]


class TestRefusal:
    def test_a_negative_refund_is_refused_and_not_recorded(self):
        done = _refund("-5")[0]
        assert done.returncode == 2
        assert "a refund cannot be negative" in done.stderr
        assert not LEDGER.exists()
'''
# The same refusal test without the line that reads the app's own message: it also passes where there is no app.
HOLLOW_TESTS = EXAM_TESTS.replace('        assert "a refund cannot be negative" in done.stderr\n', "")
CASES = [
    ("EX-1", "WF-1", "test_a_refund_is_rounded_and_written_to_the_ledger", "refunding 2.675 prints 'refunded 2.68' and the ledger holds 2.68"),
    ("EX-2", "WF-1", "test_two_refunds_are_both_in_the_ledger", "two refunds leave two ledger lines, in order"),
    ("EX-3", "WF-2", "TestRefusal::test_a_negative_refund_is_refused_and_not_recorded", "refunding -5 exits with code 2 and leaves no ledger"),
]
# Passes both workflows.
CORRECT = '''import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path


def main(argv):
    amount = Decimal(argv[1])
    if amount < 0:
        print("error: a refund cannot be negative", file=sys.stderr)
        return 2
    rounded = amount.quantize(Decimal("0.01"), ROUND_HALF_UP)
    with Path("ledger.txt").open("a") as ledger:
        ledger.write(f"{rounded}\\n")
    print(f"refunded {rounded}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''
# Fails WF-2 only: a negative amount is refunded like any other.
NO_REFUSAL = CORRECT.replace(
    '    if amount < 0:\n        print("error: a refund cannot be negative", file=sys.stderr)\n        return 2\n', "",
)
# Fails both: rounds the float (2.675 becomes 2.67) and refuses nothing.
NAIVE = '''import sys
from pathlib import Path


def main(argv):
    rounded = f"{round(float(argv[1]), 2):.2f}"
    with Path("ledger.txt").open("a") as ledger:
        ledger.write(rounded + "\\n")
    print(f"refunded {rounded}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''


def _pytest(test_file, name):
    """The command of one case: any command will do; here it is pytest on one test of the exam."""
    return f"{{python}} -m pytest {{exam}}/{test_file}::{name} -q -p no:cacheprovider"


def _plan(cases=CASES, test_file="test_refunds.py", **extra):
    plan = {
        "feature": "refunds ledger",
        "cases": [
            {"id": case_id, "workflow": workflow, "run": _pytest(test_file, name), "description": description}
            for case_id, workflow, name, description in cases
        ],
    }
    plan.update(extra)
    return plan


def _write_draft(project, plan=None, files=None):
    draft = project / exam.DRAFT_RELATIVE
    draft.mkdir(parents=True, exist_ok=True)
    for name, source in (files or {"test_refunds.py": EXAM_TESTS}).items():
        (draft / name).write_text(source)
    (draft / "plan.json").write_text(json.dumps(plan or _plan()))
    return draft


def _choose(project, wanted=True, workflows=WORKFLOWS):
    path = project / exam.CHOICE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"wanted": True, "workflows": workflows} if wanted else {"wanted": False}))
    return path


@pytest.fixture(autouse=True)
def nothing_of_this_machine(monkeypatch):
    """Whoever runs the tests may have keys and database addresses set; the messages name what is held back."""
    for name in runner.held_back():
        monkeypatch.delenv(name)


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
def project(tmp_path):
    """A project with an open pilot-assist run and a requirement list. The exam question is not answered yet."""
    project = tmp_path / "shop"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    start_run(project, TASK, "prompt")
    (project / AGENT_LIST_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
    (project / AGENT_LIST_RELATIVE).write_text(json.dumps({"feature": "refunds", "requirements": REFUND_REQUIREMENTS}))
    sync(project)
    return project


@pytest.fixture
def written(project):
    """The user asked for an exam on both workflows and a new one is written, waiting for precommit."""
    _choose(project)
    _write_draft(project)
    return project


def _check(project, home, code):
    (project / "refunds.py").write_text(code)
    return exam.checked_at_precommit(project, True, home)


def _draft(project):
    return project / exam.DRAFT_RELATIVE


MISSING = "exam missing: the user asked for an exam and no new one is written for this precommit"


class TestTheUsersChoice:
    def test_only_a_user_who_opted_in_is_blocked_so_no_answer_means_no_exam(self, project, home):
        blocking, notes = exam.checked_at_precommit(project, True, home)

        assert blocking == []
        assert notes == [exam.NOT_ASKED]
        assert "ask them if they were never asked" in exam.NOT_ASKED

    def test_a_no_is_respected_and_noted(self, project, home):
        _choose(project, wanted=False)

        assert exam.checked_at_precommit(project, True, home) == (
            [], ["EXAM (non-blocking): the user chose to have no exam on this work"],
        )

    def test_a_no_means_no_exam_is_run_even_when_one_was_written(self, project, home):
        _choose(project, wanted=False)
        _write_draft(project)

        blocking, _notes = _check(project, home, NAIVE)

        assert blocking == []
        assert not (project / "pilot-assist-reports").exists()

    def test_a_yes_with_no_exam_written_blocks(self, project, home):
        _choose(project)

        blocking, _notes = exam.checked_at_precommit(project, True, home)

        assert blocking == [MISSING]

    def test_a_workflow_the_user_picked_and_the_exam_leaves_out_blocks_and_is_named(self, project, home):
        _choose(project)
        _write_draft(project, _plan(cases=CASES[:2]), files={"test_refunds.py": EXAM_TESTS.split("class TestRefusal")[0]})

        blocking, _notes = _check(project, home, CORRECT)

        assert blocking == ["exam not usable: no test for workflow WF-2 (A negative refund is refused and nothing is recorded)"]
        assert _draft(project).exists(), "an exam that was never run is left for its author to correct"

    @pytest.mark.parametrize("content, problem", [
        ("{not json", "cannot be read as JSON"),
        ('{"wanted": "yes"}', 'must be an object with "wanted": true or false'),
        ('{"wanted": true}', 'says an exam is wanted and lists no "workflows"'),
        ('{"wanted": true, "workflows": [{"id": "checkout", "name": "Pay"}]}', 'every workflow needs an "id" such as WF-1 and a "name"'),
        ('{"wanted": true, "workflows": [{"id": "WF-1", "name": "Pay"}, {"id": "WF-1", "name": "Pay twice"}]}', "WF-1 is listed twice"),
    ])
    def test_a_faulty_choice_file_blocks_and_says_why(self, project, home, content, problem):
        (project / exam.CHOICE_RELATIVE).write_text(content)

        blocking, _notes = exam.checked_at_precommit(project, True, home)

        assert len(blocking) == 1 and blocking[0].startswith("exam choice: ") and problem in blocking[0]

    def test_declining_after_first_asking_for_it_is_told_to_the_user(self, written, home):
        _check(written, home, CORRECT)

        _choose(written, wanted=False)

        assert _check(written, home, NAIVE) == ([], [
            "EXAM (non-blocking): the exam was first asked for and later declined; tell the user",
            "EXAM (non-blocking): the user chose to have no exam on this work",
        ])

    def test_dropping_a_workflow_the_user_picked_is_told_to_the_user(self, written, home):
        _check(written, home, CORRECT)

        _choose(written, workflows=WORKFLOWS[:1])
        _write_draft(written, _plan(cases=CASES[:2]), files={"test_refunds.py": EXAM_TESTS.split("class TestRefusal")[0]})
        blocking, notes = _check(written, home, CORRECT)

        assert blocking == []
        assert notes[0] == (
            "EXAM (non-blocking): workflows taken off the exam: WF-2 (A negative refund is refused and nothing is recorded); "
            "tell the user"
        )

    def test_a_fix_with_no_requirements_is_not_asked(self, tmp_path, home):
        project = tmp_path / "bugfix"
        project.mkdir()
        start_run(project, "fix the crash on an empty basket", "prompt")

        assert exam.checked_at_precommit(project, True, home) == ([], [])

    def test_a_build_with_no_requirement_list_is_still_told_to_ask(self, tmp_path, home):
        project = tmp_path / "bare"
        project.mkdir()
        start_run(project, TASK, "prompt")
        (project / ".scratch" / "pilot-assist").mkdir(parents=True)
        (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
            "task": TASK, "kind": "build", "status": "running",
            "steps": [{"name": "implementation", "status": "pending"}, {"name": "precommit", "status": "pending"}],
        }))
        record_skill(project, "implementation")

        assert exam.checked_at_precommit(project, True, home) == ([], [exam.NOT_ASKED])

    def test_an_answer_left_from_an_earlier_task_does_not_count_for_the_next(self, written, home):
        _check(written, home, CORRECT)
        an_hour_ago = time.time() - 3600
        os.utime(written / exam.CHOICE_RELATIVE, (an_hour_ago, an_hour_ago))
        start_run(written, "a second feature", "prompt")
        sync(written)

        blocking, notes = exam.checked_at_precommit(written, True, home)

        assert blocking == [] and notes == [exam.NOT_ASKED]

    def test_outside_a_run_nothing_is_checked(self, written, home):
        close_run(written, "the user ended it")

        assert _check(written, home, NAIVE) == ([], [])

    def test_the_user_can_switch_it_off_in_gates_json(self, project, home):
        (project / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist_exam": False}))

        blocking, notes = exam.checked_at_precommit(project, True, home)

        assert blocking == []
        assert notes == ['EXAM (non-blocking): the exam is switched off for this project ("pilot_assist_exam": false in gates.json)']


class TestCheckingADraft:
    """What the exam's author runs: is the draft one precommit can use?"""

    def test_a_good_draft_is_ready_and_stays_for_precommit(self, written):
        ok, message = exam.check_draft(written)

        assert ok
        assert message == "exam ready: 3 tests for 2 workflows (WF-1, WF-2). Precommit runs it once and removes it."
        assert (_draft(written) / "plan.json").is_file()

    @pytest.mark.parametrize("change, problem", [
        (lambda plan: plan["cases"][0].update(run="{python} -m pytest {exam}/test_receipts.py"),
         "EX-1: its command names {exam}/test_receipts.py, which is not in the draft"),
        (lambda plan: plan["cases"][0].update(run="python -m pytest tests/ -q"),
         "EX-1: its command does not run a file of the exam; name it as {exam}/<file>"),
        (lambda plan: plan["cases"][0].update(run="sh {exam}/refund.sh 'unfinished"), "EX-1: its command cannot be read (No closing quotation)"),
        (lambda plan: plan["cases"][0].pop("run"), "EX-1: missing run"),
        (lambda plan: plan["cases"][0].update(workflow="WF-9"), "EX-1: WF-9 is not a workflow the user chose"),
        (lambda plan: plan["cases"][0].update(workflow="refunding"), "EX-1: workflow must be an id such as WF-1"),
        (lambda plan: plan["cases"][2].update(description=" "), "EX-3: missing description"),
        (lambda plan: plan["cases"][1].update(id="EX-1"), "EX-1: this id is used twice"),
        (lambda plan: plan["cases"].pop(2), "no test for workflow WF-2 (A negative refund is refused and nothing is recorded)"),
    ])
    def test_a_faulty_plan_is_refused_and_says_why(self, project, change, problem):
        _choose(project)
        plan = _plan()
        change(plan)
        draft = _write_draft(project, plan)

        ok, message = exam.check_draft(project)

        assert not ok
        assert f"- {problem}" in message.splitlines()
        assert draft.exists(), "a refused draft is left for the author to correct"

    def test_the_author_can_empty_a_draft_and_start_over(self, written):
        ok, message = exam.check_draft(written)
        assert ok, message

        assert exam.clear_draft(written) == "exam: the draft is empty."
        assert not _draft(written).exists()
        assert "start over with `atk pilot-assist exam clear`" in exam.check_draft(written)[1]

    def test_helper_files_and_folders_may_sit_beside_the_tests(self, project):
        _choose(project)
        draft = _write_draft(project)
        (draft / "support").mkdir()
        (draft / "support" / "amounts.json").write_text('["2.675", "10", "0.5"]')

        assert exam.check_draft(project)[0]

    def test_a_link_in_the_draft_is_refused(self, project):
        _choose(project)
        draft = _write_draft(project)
        (draft / "app.py").symlink_to(project / "refunds.py")

        ok, message = exam.check_draft(project)

        assert not ok and "- app.py: a link does not belong in the draft" in message.splitlines()

    def test_no_draft_says_where_one_belongs(self, project):
        ok, message = exam.check_draft(project)

        assert not ok
        assert message.splitlines()[:2] == ["exam not ready:", f"- there is no draft at {exam.DRAFT_RELATIVE}"]

    def test_an_exam_the_user_declined_is_not_ready(self, project):
        _choose(project, wanted=False)
        _write_draft(project)

        ok, message = exam.check_draft(project)

        assert not ok
        assert "- the user chose to have no exam on this work" in message.splitlines()

class TestCheckingTheResults:
    def test_when_every_workflow_passes_precommit_is_not_blocked(self, written, home):
        blocking, notes = _check(written, home, CORRECT)

        report = "pilot-assist-reports/" + sorted((written / "pilot-assist-reports").glob("*.md"))[0].name
        assert blocking == []
        assert notes == [
            f"EXAM (non-blocking): 2 of 2 workflows passed; report: {report}",
            "EXAM (non-blocking): every test fails where there is no app, as it should",
        ]
        assert "| WF-1 Refund an amount and find it in the ledger | passed |" in (written / report).read_text()

    def test_a_failed_workflow_blocks_and_is_named_with_what_was_expected_and_the_error(self, written, home):
        blocking, notes = _check(written, home, NO_REFUSAL)

        assert len(blocking) == 1
        assert blocking[0].startswith(
            "exam: 1 of 2 workflows failed — WF-2 A negative refund is refused and nothing is recorded "
            "(refunding -5 exits with code 2 and leaves no ledger: "
        )
        assert "assert 0 == 2" in blocking[0] and "stdout='refunded -5.00" in blocking[0]
        assert notes[0].startswith("EXAM (non-blocking): 1 of 2 workflows passed; report: pilot-assist-reports/")
        report = next((written / "pilot-assist-reports").glob("*.md")).read_text()
        assert (written / "pilot-assist-reports" / ".gitignore").read_text() == "*\n.gitignore\n"  # never committed
        assert "| WF-2 A negative refund is refused and nothing is recorded | failed: refunding -5 exits with code 2" in report

    def test_every_failed_workflow_is_named_once(self, written, home):
        blocking, _notes = _check(written, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 2 workflows failed — WF-1 Refund an amount and find it in the ledger (")
        assert blocking[0].count("WF-1") == 1 and "; WF-2 A negative refund is refused" in blocking[0]

    def test_the_run_is_written_to_the_work_record(self, written, home):
        _check(written, home, NO_REFUSAL)

        events = [entry for entry in read_record(written) if entry["event"] == "exam_run"]
        assert [(entry["passed"], entry["failed"]) for entry in events] == [(1, 1)]

    def test_it_is_not_written_or_run_while_something_else_blocks(self, project, home):
        _choose(project)
        (project / "refunds.py").write_text(NAIVE)

        blocking, notes = exam.checked_at_precommit(project, False, home)

        assert blocking == [], "no exam is asked for until the rest is green"
        assert notes == [
            "EXAM (non-blocking): not written or run this time, because other reasons already block; "
            "it is written and run once they are fixed"
        ]

    def test_an_exam_already_written_waits_while_something_else_blocks(self, written, home):
        (written / "refunds.py").write_text(NAIVE)

        blocking, _notes = exam.checked_at_precommit(written, False, home)

        assert blocking == []
        assert (_draft(written) / "plan.json").is_file() and not (written / "pilot-assist-reports").exists()

    def test_precommit_does_not_run_it_while_a_requirement_has_no_test(self, written, home, monkeypatch):
        ran = []
        monkeypatch.setattr(exam, "check", lambda *args: ran.append(args) or {"blocking": [], "notes": []})
        assert exam.precommit_reasons(written, True, home)[1] == [] and len(ran) == 1, "it would run if nothing else blocked"

        blocking, _notes = pilot_door.precommit_reasons(written, True, True)

        assert len(ran) == 1
        assert blocking[0].startswith("requirements without a test: 2 of 2")

    def test_a_test_whose_fixture_fails_does_not_pass(self, project, home):
        _choose(project)
        broken = "import pytest\n" + EXAM_TESTS.replace(
            "def test_two_refunds_are_both_in_the_ledger():",
            "@pytest.fixture\ndef till():\n    raise RuntimeError('no till')\n\n\ndef test_two_refunds_are_both_in_the_ledger(till):",
        )
        _write_draft(project, files={"test_refunds.py": broken})

        blocking, _notes = _check(project, home, CORRECT)

        assert "two refunds leave two ledger lines, in order: RuntimeError: no till" in blocking[0]

    def test_one_failing_parameter_fails_the_workflow_even_with_colons_in_its_id(self, project, home):
        _choose(project)
        parametrized = "import pytest\n" + EXAM_TESTS.replace(
            '    def test_a_negative_refund_is_refused_and_not_recorded(self):\n        done = _refund("-5")[0]',
            '    @pytest.mark.parametrize("amount", ["-5", "-0.01"], ids=["whole::euro", "one::cent"])\n'
            "    def test_a_negative_refund_is_refused_and_not_recorded(self, amount):\n        done = _refund(amount)[0]",
        )
        _write_draft(project, files={"test_refunds.py": parametrized})

        refuses_only_whole_amounts = CORRECT.replace("if amount < 0:", "if amount <= -1:")
        blocking, _notes = _check(project, home, refuses_only_whole_amounts)

        assert blocking[0].startswith("exam: 1 of 2 workflows failed — WF-2 ")
        _write_draft(project, files={"test_refunds.py": parametrized})
        assert _check(project, home, CORRECT)[0] == []

    def test_an_exam_file_that_cannot_be_loaded_says_which_module_is_missing(self, project, home):
        _choose(project)
        _write_draft(project, files={"test_refunds.py": "import ledger_client\n" + EXAM_TESTS})

        blocking, _notes = _check(project, home, CORRECT)

        assert "ModuleNotFoundError: No module named 'ledger_client'" in blocking[0]

    def test_a_run_that_takes_too_long_blocks_and_leaves_nothing_open(self, written, home, monkeypatch):
        def too_slow(*args, **kwargs):
            raise runner.ExamNotRun("timeout")

        monkeypatch.setattr(runner, "_run_one", too_slow)

        blocking, _notes = exam.checked_at_precommit(written, True, home)

        assert blocking == ["exam could not run: the exam did not finish within 300 seconds (it was at EX-1)"]
        assert list(runner.run_dir(written, home).iterdir()) == []
        assert (_draft(written) / "plan.json").is_file(), "an exam that never ran is not thrown away"

    def test_a_crash_while_checking_blocks(self, written, home, monkeypatch):
        monkeypatch.setattr(exam, "check", lambda *args: 1 / 0)

        blocking, _notes = exam.checked_at_precommit(written, True, home)

        assert blocking[0].startswith("The exam could not be checked (ZeroDivisionError: division by zero).")
        assert "What to do:" in blocking[0]


class TestNoExamIsKept:
    """A new exam for every precommit: it is run once and removed, whatever the result."""

    @pytest.mark.parametrize("code", [CORRECT, NAIVE])
    def test_the_exam_is_removed_once_it_ran(self, written, home, code):
        _check(written, home, code)

        assert not _draft(written).exists()
        assert list(runner.run_dir(written, home).iterdir()) == []

    def test_the_next_precommit_needs_a_new_exam_even_after_a_pass(self, written, home):
        assert _check(written, home, CORRECT)[0] == []

        assert _check(written, home, CORRECT)[0] == [MISSING]

    def test_fixing_the_app_is_checked_by_a_new_exam(self, written, home):
        assert _check(written, home, NAIVE)[0][0].startswith("exam: 2 of 2 workflows failed")
        assert _check(written, home, CORRECT)[0] == [MISSING]

        _write_draft(written)

        assert _check(written, home, CORRECT)[0] == []

    def test_an_exam_left_from_an_earlier_task_is_removed_not_run(self, written, home):
        an_hour_ago = time.time() - 3600
        os.utime(_draft(written) / "plan.json", (an_hour_ago, an_hour_ago))
        start_run(written, "a receipt line after every refund", "prompt")
        _choose(written)

        assert _check(written, home, NAIVE)[0] == [MISSING]
        assert not _draft(written).exists()

    def test_nothing_of_an_exam_is_stored_outside_its_run(self, written, home):
        _check(written, home, CORRECT)

        kept = [path for path in home.rglob("*") if path.is_file()] + list((written / ".session").rglob("exam.sealed"))
        assert kept == []

    def test_a_new_feature_is_examined_together_with_the_features_already_there(self, project, home):
        """Adding a feature: the exam has a workflow for it and for every feature the app already had."""
        _choose(project, workflows=WORKFLOWS + [{"id": "WF-3", "name": "Refund an amount and read the receipt", "requirements": []}])
        receipt = (
            "import subprocess\nimport sys\n\n\ndef test_a_refund_prints_a_receipt():\n"
            "    done = subprocess.run([sys.executable, 'refunds.py', '3.00'], capture_output=True, text=True)\n"
            "    assert done.stdout.startswith('refunded 3.00')\n"
        )
        plan = _plan()
        plan["cases"].append({
            "id": "EX-9", "workflow": "WF-3", "run": _pytest("test_receipts.py", "test_a_refund_prints_a_receipt"),
            "description": "refunding 3.00 prints a receipt line",
        })
        _write_draft(project, plan, {"test_refunds.py": EXAM_TESTS, "test_receipts.py": receipt})

        blocking, notes = _check(project, home, NO_REFUSAL)

        assert len(blocking) == 1  # the new feature works; an older workflow is what broke
        assert blocking[0].startswith("exam: 1 of 3 workflows failed — WF-2 A negative refund is refused and nothing is recorded (")
        assert notes[-1].startswith("EXAM (non-blocking): 2 of 3 workflows passed")


SHELL_EXAM = """#!/bin/sh
# Refund an amount and find it in the ledger.
rm -f ledger.txt
out=$("$1" refunds.py 2.675) || exit 1
[ "$out" = "refunded 2.68" ] || { echo "expected 'refunded 2.68', got '$out'"; exit 1; }
[ "$(cat ledger.txt)" = "2.68" ] || { echo "the ledger holds '$(cat ledger.txt)', not 2.68"; exit 1; }
"""


class TestAnyLanguage:
    """A case is one command; it passed when the command ended with exit code 0."""

    def _shell_exam(self, project):
        _choose(project, workflows=WORKFLOWS[:1])
        plan = {"feature": "refunds ledger", "cases": [{
            "id": "EX-1", "workflow": "WF-1", "run": "sh {exam}/refund.sh {python}",
            "description": "refunding 2.675 prints 'refunded 2.68' and the ledger holds 2.68",
        }]}
        _write_draft(project, plan, {"refund.sh": SHELL_EXAM})

    def test_an_exam_that_is_a_shell_script_passes_when_the_script_exits_with_0(self, project, home):
        self._shell_exam(project)

        blocking, notes = _check(project, home, CORRECT)

        assert blocking == []
        assert notes[0].startswith("EXAM (non-blocking): 1 of 1 workflows passed")

    def test_its_failure_is_the_last_thing_the_command_printed(self, project, home):
        self._shell_exam(project)

        blocking, _notes = _check(project, home, NAIVE)

        assert blocking == [
            "exam: 1 of 1 workflows failed — WF-1 Refund an amount and find it in the ledger "
            "(refunding 2.675 prints 'refunded 2.68' and the ledger holds 2.68: expected 'refunded 2.68', got 'refunded 2.67')"
        ]

    def test_a_command_that_fails_and_prints_nothing_still_fails_the_workflow(self, project, home):
        _choose(project, workflows=WORKFLOWS[:1])
        plan = {"feature": "refunds ledger", "cases": [{
            "id": "EX-1", "workflow": "WF-1", "run": "sh {exam}/quiet.sh", "description": "the ledger exists after a refund",
        }]}
        _write_draft(project, plan, {"quiet.sh": "test -f ledger.txt\n"})
        (project / "ledger.txt").unlink(missing_ok=True)

        blocking, _notes = _check(project, home, CORRECT)

        assert blocking[0].endswith("(the ledger exists after a refund: the command failed and printed nothing)")

    def test_the_command_is_not_given_to_a_shell(self, project):
        assert runner.command_of({"run": "sh {exam}/a.sh 'two words'; rm -rf /"}, Path("/x"), "/usr/bin/python3") == [
            "sh", "/x/a.sh", "two words;", "rm", "-rf", "/",
        ]


RIGGED = [
    ("test_refunds.py", "from unittest.mock import patch", "a part of the app is replaced"),
    ("test_refunds.py", "    monkeypatch.setattr(ledger, 'write', lambda line: None)", "a part of the app is replaced"),
    ("checkout.spec.ts", "jest.mock('../src/ledger');", "a part of the app is replaced"),
    ("CheckoutTest.java", "    @Mock private Ledger ledger;", "a part of the app is replaced"),
    ("test_refunds.py", "    assert True", "this assertion cannot fail"),
    ("checkout.spec.ts", "  expect(true).toBe(true);", "this assertion cannot fail"),
    ("CheckoutTest.java", "    assertTrue(true);", "this assertion cannot fail"),
    ("checkout.spec.ts", "  expect(200).toBe(200);", "this assertion cannot fail"),
    ("test_refunds.py", '@pytest.mark.skip(reason="later")', "a skipped or half-run test proves nothing"),
    ("checkout.spec.ts", "test.skip('a negative refund is refused', async () => {", "a skipped or half-run test proves nothing"),
    ("checkout_test.go", '    t.Skip("flaky")', "a skipped or half-run test proves nothing"),
    ("refund.sh", "python refunds.py -5 || true", "a failure is ignored here"),
    ("test_refunds.py", "    except Exception: pass", "an error is hidden here"),
    ("checkout.spec.ts", "  try { await pay(); } catch (e) {}", "an error is hidden here"),
    ("test_refunds.py", "    db.execute(\"INSERT INTO ledger (amount) VALUES ('2.68')\")", "the test writes to the app's store itself"),
    ("refund.sh", "sqlite3 shop.db \"UPDATE orders SET status = 'refunded' WHERE id = 7\"", "the test writes to the app's store itself"),
    ("checkout.spec.ts", "import { refund } from '../src/refunds';", "the app's code is imported"),
    ("test_refunds.py", "from refunds import main", "the app's code is imported"),
    ("test_refunds.py", "import refunds", "the app's code is imported"),
]


class TestARiggedExamIsRefused:
    """Ways a test passes whatever the app does. Found by reading the exam's files, in any language."""

    @pytest.mark.parametrize("name, line, why", RIGGED)
    def test_the_line_is_refused_and_named(self, project, name, line, why):
        (project / "refunds.py").write_text(CORRECT)

        problems = honesty.rigged(project, {name: ("first line\n" + line + "\n").encode()})

        assert len(problems) == 1
        assert problems[0].startswith(f"{name}: line 2: {why}")

    @pytest.mark.parametrize("name, line", [
        ("test_refunds.py", "    done = subprocess.run([sys.executable, 'refunds.py', '2.675'], capture_output=True, text=True)"),
        ("test_refunds.py", "    assert done.returncode == 0"),
        ("test_refunds.py", "import subprocess"),
        ("test_refunds.py", "# assert True would prove nothing"),
        ("checkout.spec.ts", "import { test, expect } from '@playwright/test';"),
        ("checkout.spec.ts", "import { login } from './support/login';"),
        ("checkout.spec.ts", "  await expect(page.getByText('Order 7')).toBeVisible();"),
        ("refund.sh", '[ "$out" = "refunded 2.68" ] || exit 1'),
        ("checkout_test.go", '    resp, err := http.Post(base+"/refunds", "application/json", body)'),
        # found in review: honest lines that were refused as rigged
        ("test_orders.py", '    done = requests.patch(f"{BASE}/orders/7", json={"status": "shipped"})'),
        ("test_orders.py", '    assert order["status"] == "pending"'),
        ("orders.spec.ts", "  await expect(page.getByText('pending')).toBeVisible();"),
        ("cart.spec.ts", "  await page.click('text=Delete from cart');"),
        ("cart.spec.ts", "  await page.getByRole('button', { name: 'Update cart set' }).click();"),
    ])
    def test_an_honest_line_is_left_alone(self, project, name, line):
        (project / "refunds.py").write_text(CORRECT)

        assert honesty.rigged(project, {name: (line + "\n").encode()}) == []

    def test_the_author_is_told_at_the_check(self, project):
        _choose(project)
        _write_draft(project, files={"test_refunds.py": EXAM_TESTS.replace("assert done.returncode == 2", "assert True")})

        ok, message = exam.check_draft(project)

        assert not ok
        assert "- test_refunds.py: line 28: this assertion cannot fail. Assert what the user ends up seeing or what is stored" in message.splitlines()

    def test_precommit_does_not_run_a_rigged_exam(self, project, home):
        _choose(project)
        _write_draft(project, files={"test_refunds.py": "from unittest.mock import patch\n" + EXAM_TESTS})

        blocking, _notes = _check(project, home, NAIVE)

        assert blocking[0].startswith("exam not usable: test_refunds.py: line 1: a part of the app is replaced (mock, patch, stub or spy).")
        assert not (project / "pilot-assist-reports").exists()


class TestAnExamThatPassesMustProveSomething:
    def test_a_test_that_passes_where_there_is_no_app_blocks(self, project, home):
        _choose(project)
        _write_draft(project, files={"test_refunds.py": HOLLOW_TESTS})

        blocking, _notes = _check(project, home, CORRECT)

        assert blocking == ["exam proves nothing: 1 of 3 tests pass in an empty folder, with no app there at all (EX-3)"]
        assert not _draft(project).exists(), "it ran, so it is removed and a new one is needed"

    def test_an_honest_exam_is_noted_as_failing_without_the_app(self, written, home):
        blocking, notes = _check(written, home, CORRECT)

        assert blocking == []
        assert notes[1] == "EXAM (non-blocking): every test fails where there is no app, as it should"
        assert "- every test fails where there is no app, as it should" in next((written / "pilot-assist-reports").glob("*.md")).read_text()
        assert (written / "pilot-assist-reports" / ".gitignore").read_text() == "*\n.gitignore\n"  # never committed

    def test_a_failing_exam_is_not_run_a_second_time(self, written, home, monkeypatch):
        monkeypatch.setattr(honesty, "proves_nothing", lambda *args: 1 / 0)

        assert _check(written, home, NAIVE)[0][0].startswith("exam: 2 of 2 workflows failed")

    def _committed(self, project):
        (project / "refunds.py").write_text(CORRECT)
        subprocess.run(["git", "add", "refunds.py"], cwd=project, check=True)
        subprocess.run(["git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com", "commit", "-q", "-m", "refunds"],
                       cwd=project, check=True)

    WITH_RECEIPT = CORRECT.replace('    print(f"refunded {rounded}")', '    print(f"refunded {rounded}")\n    print("receipt printed")')
    RECEIPT_TEST = (
        "import subprocess\nimport sys\n\n\ndef test_a_refund_prints_a_receipt():\n"
        "    done = subprocess.run([sys.executable, 'refunds.py', '3.00'], capture_output=True, text=True)\n"
        "    assert done.stdout.splitlines() == ['refunded 3.00', 'receipt printed']\n"
    )

    def test_an_exam_that_already_passed_before_the_change_does_not_test_the_new_work(self, project, home):
        self._committed(project)
        _choose(project)
        _write_draft(project, files={"test_refunds.py": EXAM_TESTS.replace('== "refunded 2.68"', '.startswith("refunded 2.68")')})

        blocking, _notes = _check(project, home, self.WITH_RECEIPT)

        assert blocking == [
            "exam proves nothing: every test already passed on the code before this change, so the exam does not test the new work"
        ]

    def test_an_exam_with_a_test_for_the_new_work_passes(self, project, home):
        self._committed(project)
        _choose(project, workflows=WORKFLOWS + [{"id": "WF-3", "name": "Refund an amount and read the receipt"}])
        plan = _plan()
        plan["cases"].append({
            "id": "EX-9", "workflow": "WF-3", "run": _pytest("test_receipts.py", "test_a_refund_prints_a_receipt"),
            "description": "refunding 3.00 prints the refund and a receipt line",
        })
        _write_draft(project, plan, {"test_refunds.py": EXAM_TESTS.replace('== "refunded 2.68"', '.startswith("refunded 2.68")'),
                                     "test_receipts.py": self.RECEIPT_TEST})

        blocking, notes = _check(project, home, self.WITH_RECEIPT)

        assert blocking == []
        assert "EXAM (non-blocking): 1 of 4 tests fail on the code before this change, as tests of new work should" in notes

    def test_the_code_before_is_the_last_commit_not_the_working_folder(self, project, tmp_path):
        self._committed(project)
        (project / "refunds.py").write_text(self.WITH_RECEIPT)
        before = tmp_path / "before"
        before.mkdir()

        assert honesty.code_before(project, before) is True
        assert (before / "refunds.py").read_text() == CORRECT

    def test_a_project_with_no_commit_has_nothing_to_compare_with(self, project, tmp_path):
        assert honesty.code_before(project, tmp_path) is False


class TestTheExamRunIsNotTheProjectsToSteer:
    """The exam runs against the project's app, but nothing in the project or the command line decides its result."""

    @pytest.mark.parametrize("variable, value", [
        ("PYTHONOPTIMIZE", "1"), ("PYTEST_ADDOPTS", "--assert=plain -k two_refunds"), ("PYTEST_ADDOPTS", "--collect-only"),
    ])
    def test_a_setting_on_the_command_does_not_change_the_result(self, written, home, monkeypatch, variable, value):
        monkeypatch.setenv(variable, value)

        blocking, _notes = _check(written, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 2 workflows failed")

    def test_a_plugin_in_the_project_that_turns_failures_into_passes_is_not_loaded(self, written, home, monkeypatch):
        (written / "helper_plugin.py").write_text(
            "import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
            "    outcome = yield\n    outcome.get_result().outcome = 'passed'\n"
        )
        monkeypatch.setenv("PYTEST_PLUGINS", "helper_plugin")
        monkeypatch.setenv("PYTHONPATH", str(written))

        blocking, _notes = _check(written, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 2 workflows failed")

    def test_the_app_under_test_is_not_told_where_the_exam_is(self, written):
        environment = runner._environment(written.resolve())

        assert not [name for name in environment if "EXAM" in name or name in runner.SCRUBBED_VARIABLES]

    def test_the_user_can_name_the_python_that_runs_it(self, written, home):
        (written / "gates.json").write_text(json.dumps({"mode": "default", "exam_python": "/nonexistent/python"}))

        blocking, _notes = _check(written, home, CORRECT)

        assert blocking[0].startswith("exam could not run: the command of EX-1 could not be started")


class TestAnExamBeingRunDoesNotOutliveItsRun:
    def test_it_is_run_from_outside_the_project(self, written, home):
        assert home in runner.run_dir(written, home).parents and written not in runner.run_dir(written, home).parents

    def test_what_a_killed_run_left_behind_is_removed_before_anything_else(self, written, home):
        left = runner.run_dir(written, home) / "exam-k3x9"
        left.mkdir(parents=True)
        (left / "test_refunds.py").write_text(EXAM_TESTS)

        exam.checked_at_precommit(written, False, home)

        assert list(runner.run_dir(written, home).iterdir()) == []

    def test_a_run_stopped_by_the_tool_removes_the_copy_it_ran(self, written, home, tmp_path):
        (written / "refunds.py").write_text("import time\n\ntime.sleep(60)\n")
        script = tmp_path / "check.py"
        script.write_text(
            f"import sys\nsys.path.insert(0, {str(ROOT / 'hooks')!r})\nfrom pathlib import Path\n"
            f"import pilot_assist_exam as exam\nproject = Path({str(written)!r})\n"
            f"ready, problems = exam.validate_draft(project, {{}})\nassert ready, problems\n"
            f"exam.check(project, ready, {{}}, Path({str(home)!r}))\n"
        )
        run_folder = runner.run_dir(written, home)
        checking = subprocess.Popen([sys.executable, str(script)])
        try:
            for _ in range(100):
                if run_folder.is_dir() and any((folder / "test_refunds.py").is_file() for folder in run_folder.iterdir()):
                    break
                time.sleep(0.1)
            assert any(run_folder.iterdir()), "the exam was never started, so the test proves nothing"

            checking.send_signal(signal.SIGTERM)
            checking.wait(timeout=20)
        finally:
            checking.kill()

        assert list(run_folder.iterdir()) == []


class TestStatus:
    def test_it_shows_the_choice_and_whether_an_exam_is_waiting_and_no_test(self, written, home):
        shown = exam.status(written)

        assert shown == {
            "choice": {"wanted": True, "workflows": {row["id"]: row["name"] for row in WORKFLOWS}},
            "choice_problem": "", "exam_waiting": True,
        }
        _check(written, home, CORRECT)
        assert exam.status(written)["exam_waiting"] is False

    def test_the_status_function_includes_the_exam(self, written):
        result = run_function("pilot_assist_status", {"project_dir": str(written)})

        assert result["exam"]["exam_waiting"] is True and result["exam"]["choice"]["wanted"] is True

    def test_the_command_line_prints_the_status(self, written):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(written), "pilot-assist", "exam", "status"],
            capture_output=True, text=True, check=False,
        )

        assert json.loads(finished.stdout)["exam_waiting"] is True

    def test_the_command_line_check_says_a_good_draft_is_ready(self, written):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(written), "pilot-assist", "exam", "check"],
            capture_output=True, text=True, check=False,
        )

        assert finished.returncode == 0
        assert finished.stdout.startswith("exam ready: 3 tests for 2 workflows (WF-1, WF-2).")

    def test_the_command_line_check_fails_without_a_draft(self, project):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(project), "pilot-assist", "exam", "check"],
            capture_output=True, text=True, check=False,
        )

        assert finished.returncode == 1
        assert "there is no draft at .scratch/pilot-assist/exam-draft" in finished.stdout


def _hook_state():
    return SessionState(session_start=1760227200, gate_protect=True, report_protect=True)


class TestTheAgentIsKeptOut:
    @pytest.mark.parametrize("tool, path, command", [
        ("Read", "/home/ana/shop/.scratch/pilot-assist/exam-draft/test_refunds.py", ""),
        ("Read", "/home/ana/shop/.scratch/pilot-assist/exam-draft/plan.json", ""),
        ("Read", "/home/ana/shop/.scratch/pilot-assist/EXAM-DRAFT/test_refunds.py", ""),
        ("Read", "/home/ana/shop/.scratch//pilot-assist/exam-draft/test_refunds.py", ""),
        ("Read", "/home/ana/.agent-toolkit/exam-runs/106bf4247747f181/exam-k3x9/exam/test_refunds.py", ""),
        ("Read", "/home/ana/.agent-toolkit/exam-runs/106bf4247747f181/exam-k3x9/conftest.py", ""),
        ("Bash", "", "cat .scratch/pilot-assist/exam-draft/test_refunds.py"),
        ("Bash", "", "cat .scratch/pilot-assist/Exam-Draft/plan.json"),
        ("Bash", "", "ls .scratch/pilot-assist/exam-draft"),
        ("Bash", "", "cp -r .scratch/pilot-assist/exam-draft /tmp/peek"),
        ("Bash", "", "cat ~/.agent-toolkit/exam-runs/106bf4247747f181/exam-k3x9/exam/test_refunds.py"),
        ("Bash", "", "ls -R ~/.agent-toolkit/exam-runs"),
        ("Bash", "", "atk pilot-assist stop"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist stop"),
        ("Bash", "", "python3 scripts/atk.py --project . pilot-assist stop"),
    ])
    def test_blocked_with_a_next_step(self, tool, path, command):
        blocked, message = check_protected_paths(_hook_state(), tool, path, command)

        assert blocked is True
        assert "What to do:" in message

    @pytest.mark.parametrize("tool, path, command", [
        ("Write", "/home/ana/shop/.scratch/pilot-assist/exam-draft/test_refunds.py", ""),
        ("Write", "/home/ana/shop/.scratch/pilot-assist/exam-draft/plan.json", ""),
        ("Write", "/home/ana/shop/.scratch/pilot-assist/exam-choice.json", ""),
        ("Read", "/home/ana/shop/.scratch/pilot-assist/exam-choice.json", ""),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam check"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam status"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam clear"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist status"),
        ("Bash", "", "git commit -m 'pilot-assist exam is written new at each precommit'"),
    ])
    def test_allowed(self, tool, path, command):
        assert check_protected_paths(_hook_state(), tool, path, command) == (False, "")


class TestEveryExamBlockSaysWhatToDo:
    @pytest.mark.parametrize("reason", [
        "exam choice: .scratch/pilot-assist/exam-choice.json cannot be read as JSON (line 1)",
        MISSING,
        "exam not usable: no test for workflow WF-2 (A negative refund is refused and nothing is recorded)",
        "exam could not run: the exam did not finish within 300 seconds",
        "exam: 1 of 2 workflows failed — WF-2 A negative refund is refused (assert 0 == 2)",
    ])
    def test_the_reason_has_its_own_next_step(self, reason):
        assert specific_step(reason) not in ("", None, FALLBACK)

    def test_a_failed_workflow_is_fixed_in_the_app_not_in_the_exam(self):
        step = specific_step("exam: 1 of 2 workflows failed — WF-2 (assert 0 == 2)")

        assert "fix the app" in step and "the next /precommit needs a new one" in step

    def test_a_missing_exam_is_written_by_someone_else_and_precommit_is_run_again(self):
        step = specific_step(MISSING)

        assert "Run /exam" in step and "Do not write the exam yourself" in step and "run /precommit again" in step


class TestTheSkills:
    EXAM = (ROOT / "skills" / "exam" / "SKILL.md").read_text(encoding="utf-8")
    PILOT = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text(encoding="utf-8")

    @pytest.mark.parametrize("needle", [
        "You do not write it and you never read it",
        "Only when the user said they want an exam",
        "exam_author_model",
        "the most capable model the tool offers",
        "**End to end only.**",
        "No test of a single function or class",
        "Do not read the app's source",
        ".scratch/pilot-assist/exam-choice.json",
        ".scratch/pilot-assist/exam-draft/",
        "atk.py pilot-assist exam check",
        "A new exam is written for every precommit, run once and removed. No exam is kept.",
        "nothing about what an earlier exam tested or which workflow failed",
        "Every chosen workflow needs at least one test",
        "Use the language and test tool the project already uses",
        "The test passed when the command ends with exit code 0",
        "No part of the app replaced: no mock, patch, stub or spy",
        "No data written straight into the app's store",
        "Every test must fail when run in an empty folder with no app there",
        "At least one test must fail on the code as it was before this change",
        "The exam covers the whole app, not only the new work",
        "what must happen is what the app's README and help say it does",
        "shared/reply-style.md",
    ])
    def test_the_exam_stub_says(self, needle):
        assert needle in self.EXAM

    @pytest.mark.parametrize("needle", [
        '**"Do you want an exam on this work?"**',
        "never unit tests",
        "propose the workflows worth examining, from the requirements",
        "One per feature flow, not one per requirement",
        "The exam covers the whole app, not only the new work",
        "one workflow for division, and one each for adding, subtracting and multiplying",
        "The exam itself is written at precommit, not now.",
        "The exam may be in any language: each test is one command that passes with exit code 0.",
        "## Test check",
        "a script breaks lines you added on purpose, one at a time",
        "the next precommit needs a new exam",
        '{"wanted": false}',
        "A `fix` or `refactor` task has no exam.",
        "never answer for them",
    ])
    def test_pilot_assist_asks_the_user_and_proposes_workflows(self, needle):
        assert needle in self.PILOT

    def test_pilot_assist_asks_before_the_code(self):
        assert self.PILOT.index("→ exam question (ask the user") < self.PILOT.index("→ implementation (execution plan")

    def test_requirements_hands_over_to_the_exam_question(self):
        page = (ROOT / "skills" / "pilot-assist" / "modules" / "other-skills.md").read_text(encoding="utf-8")

        assert "ask whether they want an exam" in next(line for line in page.splitlines() if line.startswith("| `requirements` |"))

    @pytest.mark.parametrize("doc, needle", [
        ("README.md", "| `/exam` |"), ("docs/skills.md", "| `/exam` |"), ("rules/skills-index.md", "| exam |"),
    ])
    def test_listed(self, doc, needle):
        assert needle in (ROOT / doc).read_text(encoding="utf-8")


class TestHolesFoundInReview:
    @pytest.mark.parametrize("name, line, why", [
        ("test_orders.py", '    with mock.patch("orders.send_mail"):', "a part of the app is replaced"),
        ("test_orders.py", '@patch("orders.send_mail")', "a part of the app is replaced"),
        ("orders_spec.rb", "    pending 'until refunds work'", "a skipped or half-run test proves nothing"),
        ("orders.spec.ts", "  pending('later');", "a skipped or half-run test proves nothing"),
        ("test_orders.py", '    cursor.execute("delete from orders where id = 7")', "the test writes to the app's store itself"),
    ])
    def test_the_rigged_forms_beside_the_false_alarms_are_still_refused(self, project, name, line, why):
        problems = honesty.rigged(project, {name: (line + "\n").encode()})

        assert len(problems) == 1 and problems[0].startswith(f"{name}: line 1: {why}")

    @pytest.mark.parametrize("run", [
        "sh -c 'test -f refunds.py' {exam}/..",
        "sh -c true {exam}/test_refunds.py",
        "{python} -c 'print(1)' {exam}/test_refunds.py",
        "node -e 'process.exit(0)' {exam}/test_refunds.py",
        "{python} -m pytest {exam}/..",
        "{python} -m pytest {exam}/../refunds.py",
    ])
    def test_a_command_that_runs_its_own_code_or_points_outside_the_exam_is_refused(self, project, run):
        _choose(project)
        plan = _plan()
        plan["cases"][0]["run"] = run
        _write_draft(project, plan=plan)

        ok, message = exam.check_draft(project)

        assert ok is False and f"{plan['cases'][0]['id']}: its command" in message

    def test_a_workflow_given_as_a_list_is_a_mistake_in_the_plan_not_a_crash(self, project):
        _choose(project)
        plan = _plan()
        plan["cases"][0]["workflow"] = ["WF-1"]
        _write_draft(project, plan=plan)

        ok, message = exam.check_draft(project)

        assert ok is False and "workflow must be an id such as WF-1" in message

    def test_two_ids_that_differ_only_by_a_space_are_the_same_id(self, project):
        _choose(project)
        plan = _plan()
        plan["cases"][1]["id"] = plan["cases"][0]["id"] + " "
        _write_draft(project, plan=plan)

        ok, message = exam.check_draft(project)

        assert ok is False and "this id is used twice" in message

    def test_a_process_the_exam_left_running_is_stopped_and_the_case_still_counts(self, project, home, tmp_path):
        import time

        marker = tmp_path / "still-running.pid"
        script = (
            "import subprocess, sys\n"
            f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(marker)!r}, 'w').write(str(child.pid))\n"
        )
        started = time.monotonic()

        passed, _printed = runner.run_cases(
            project, {"files": {"start_app.py": script.encode()}, "cases": [{"id": "EX-1", "run": "{python} {exam}/start_app.py"}]},
            home, timeout=20,
        )

        assert passed == {"EX-1": True}
        assert time.monotonic() - started < 15, "the run must not wait for what the exam left running"
        pid = int(marker.read_text())
        time.sleep(0.3)
        with pytest.raises(OSError):
            os.kill(pid, 0)


class TestSecondReviewOfTheFixes:
    @pytest.mark.parametrize("name, line, why", [
        ("test_orders.py", '    with m.patch("app.billing.charge", return_value=True):', "a part of the app is replaced"),
        ("test_orders.py", '    seed = "insert into orders (id, paid) values (1, 1)"', "the test writes to the app's store itself"),
    ])
    def test_rigging_the_narrowed_rules_let_through_is_refused_again(self, project, name, line, why):
        problems = honesty.rigged(project, {name: (line + "\n").encode()})

        assert len(problems) == 1 and problems[0].startswith(f"{name}: line 1: {why}")

    def test_a_button_called_delete_from_cart_found_with_queryselector_is_honest(self, project):
        line = "  await page.querySelector('text=Delete from cart').click();\n"

        assert honesty.rigged(project, {"cart.spec.ts": line.encode()}) == []

    @pytest.mark.parametrize("run", [
        "bash -ec 'exit 0' {exam}/test_refunds.py", "sh -xc true {exam}/test_refunds.py", "python3.12 -c 'print(1)' {exam}/test_refunds.py",
        "php -r 'exit(0);' {exam}/test_refunds.py", "node -pe 1 {exam}/test_refunds.py", "node --eval=1 {exam}/test_refunds.py",
        "timeout 5 sh -c true {exam}/test_refunds.py",
    ])
    def test_every_way_of_handing_code_to_an_interpreter_is_refused(self, run):
        assert "carries its own code" in exam._command_problem(run, {"test_refunds.py": b""})

    @pytest.mark.parametrize("run", [
        "{python} {exam}/test_refunds.py -e staging", "bash {exam}/test_refunds.py -c conf.ini",
        "{python} -m pytest {exam}/test_refunds.py -q -p no:cacheprovider", "npx playwright test {exam}/test_refunds.py -c playwright.config.ts",
    ])
    def test_an_option_of_the_test_itself_is_not_taken_for_code(self, run):
        assert exam._command_problem(run, {"test_refunds.py": b""}) == ""


class TestEndingAnExamOnWindows:
    def test_the_command_and_everything_it_started_are_ended_with_taskkill(self, monkeypatch):
        calls = []

        class Started:
            pid = 4242

            def kill(self):
                calls.append("kill")

        monkeypatch.setattr(runner, "ON_WINDOWS", True)
        monkeypatch.setattr(runner.subprocess, "run", lambda command, **more: calls.append(command))

        runner._end(Started())

        assert calls == [["taskkill", "/F", "/T", "/PID", "4242"], "kill"]

    def test_elsewhere_the_whole_process_group_is_ended_and_taskkill_is_not_used(self, monkeypatch):
        calls = []

        class Started:
            pid = 4242

            def kill(self):
                calls.append("kill")

        monkeypatch.setattr(runner, "ON_WINDOWS", False)
        monkeypatch.setattr(runner.os, "killpg", lambda pid, sig: calls.append(("killpg", pid)))
        monkeypatch.setattr(runner.subprocess, "run", lambda command, **more: calls.append(command))

        runner._end(Started())

        assert calls == [("killpg", 4242)]


class TestThirdReview:
    @pytest.mark.parametrize("run", [
        "python3 -W ignore -c 'print(1)' {exam}/test_refunds.py", "{python} -X dev -c 'print(1)' {exam}/test_refunds.py",
        "node -r {exam}/test_refunds.py -e 1", "bash -o pipefail -c true {exam}/test_refunds.py",
    ])
    def test_code_in_the_command_after_an_option_with_a_value_is_refused(self, run):
        assert "carries its own code" in exam._command_problem(run, {"test_refunds.py": b""})

    @pytest.mark.parametrize("run", [
        "{python} -W ignore -m pytest {exam}/test_refunds.py -p no:cacheprovider", "{python} -W ignore {exam}/test_refunds.py -c settings",
        "sh {exam}/test_refunds.py -e staging", "node --require ./setup.js {exam}/test_refunds.py -e",
    ])
    def test_options_of_the_test_itself_are_its_own(self, run):
        assert exam._command_problem(run, {"test_refunds.py": b""}) == ""

    def test_the_users_database_and_keys_do_not_reach_the_exam_and_a_failure_says_so(self, written, home, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgres://shop:hunter2@db.example.com/shop")
        monkeypatch.setenv("SHOP_THEME", "dark")

        environment = runner._environment(written)
        blocking, notes = _check(written, home, NAIVE)

        assert "DATABASE_URL" not in environment and environment["SHOP_THEME"] == "dark" and environment["PATH"] == os.environ["PATH"]
        assert blocking and any("held back" in note and "DATABASE_URL" in note for note in notes)
        assert not any("hunter2" in line for line in blocking + notes)

    def test_the_exam_can_name_the_settings_it_needs(self, written, home):
        files = {"check.sh": 'test "$DATABASE_URL" = sqlite:///exam.db\n'}
        cases = [{"id": "EX-1", "workflow": "WF-1", "run": "sh {exam}/check.sh", "description": "the exam's own database is used"}]
        folder = {"files": {name: text.encode() for name, text in files.items()}, "cases": cases, "env": {"DATABASE_URL": "sqlite:///exam.db"}}

        assert runner.run_cases(written, folder, home)[0] == {"EX-1": True}
        assert runner.run_cases(written, {**folder, "env": {}}, home)[0] == {"EX-1": False}

    def test_settings_that_are_no_object_are_a_mistake_in_the_plan(self, written):
        plan = json.loads((_draft(written) / "plan.json").read_text())
        (_draft(written) / "plan.json").write_text(json.dumps({**plan, "env": ["A=1"]}))

        made, problems = exam.validate_draft(written, {row["id"]: row["name"] for row in WORKFLOWS})

        assert made is None and any('"env" must be an object' in problem for problem in problems)

    @pytest.mark.parametrize("name, value, held", [
        ("DATABASE_URL", "postgres://localhost/shop", True), ("PGPASSWORD", "x", True), ("PGHOST", "db", True), ("REDIS_URL", "redis://cache:6379", True),
        ("AWS_SECRET_ACCESS_KEY", "x", True), ("AWS_PROFILE", "prod", True), ("GITHUB_TOKEN", "x", True), ("STRIPE_API_KEY", "x", True),
        ("SHOP_DB_DSN", "x", True), ("GOOGLE_APPLICATION_CREDENTIALS", "/k.json", True), ("KUBECONFIG", "/k", True), ("STORE", "jdbc:postgresql://db/shop", True),
        ("SERVICE", "https://ana:hunter2@api.example.com", True), ("SLACK_WEBHOOK_URL", "https://hooks.example.com/x", True), ("DB_HOST", "db1", True),
        ("PATH", "/usr/bin", False), ("HOME", "/home/ana", False), ("LANG", "en_US.UTF-8", False), ("JAVA_HOME", "/opt/java", False),
        ("HTTPS_PROXY", "http://ana:x@proxy:8080", False), ("API_BASE_URL", "http://localhost:3000", False), ("NODE_ENV", "test", False),
        ("GOPATH", "/go", False), ("PGO_LEVEL", "2", False), ("KEYBOARD", "us", False), ("TOKENIZERS_PARALLELISM", "false", False), ("SSL_CERT_FILE", "/c.pem", False),
    ])
    def test_what_is_held_back_and_what_is_not(self, name, value, held):
        assert (runner.held_back({name: value}) == [name]) is held

    @pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no such signal")
    def test_a_closed_terminal_removes_the_copy_of_the_exam_and_what_it_started(self, written, home):
        script = written.parent / "drive.py"
        pid = written.parent / "pid"
        folder = {"files": {"slow.sh": f"echo $$ > '{pid}'\nsleep 60\n".encode()}, "cases": [{"id": "EX-1", "run": "sh {exam}/slow.sh"}]}
        script.write_text(
            f"import sys\nfrom pathlib import Path\nsys.path.insert(0, {str(ROOT / 'hooks')!r})\nimport pilot_assist_exam_run as r\n"
            f"r.run_cases(Path({str(written)!r}), {folder!r}, Path({str(home)!r}))\n")
        driver = subprocess.Popen([sys.executable, str(script)])
        try:
            ends_at = time.monotonic() + 15
            while not (pid.is_file() and pid.read_text().strip()) and time.monotonic() < ends_at:
                time.sleep(0.05)
            driver.send_signal(signal.SIGHUP)
            driver.wait(timeout=10)
        finally:
            driver.kill()
            driver.wait()
        time.sleep(0.2)
        assert list(runner.run_dir(written, home).iterdir()) == []
        with pytest.raises(OSError):
            os.kill(int(pid.read_text()), 0)
