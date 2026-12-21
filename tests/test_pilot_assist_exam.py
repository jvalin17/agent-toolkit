"""The optional end-to-end exam of a /pilot-assist run.

After the requirements the user is asked whether they want an exam. If they do, they pick
workflows; a separate agent writes end-to-end tests for them, which are sealed so the agent that
builds the app cannot read them. Precommit runs them and checks the results: all pass, or it
blocks and names each failed workflow with the error it gave.
"""

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import finalize_checks as fc
import pilot_assist_exam as exam
import pilot_assist_exam_run as runner
import pilot_assist_seal as seal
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
        assert not LEDGER.exists()
'''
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


def _plan(slab="slab-1", cases=CASES, test_file="test_refunds.py", **extra):
    plan = {
        "feature": "refunds ledger", "slab": slab, "interface": ["python refunds.py <amount>", "ledger.txt"],
        "cases": [
            {"id": case_id, "workflow": workflow, "test_file": test_file, "test_name": name, "description": description}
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
def sealed(project, home):
    """The user asked for an exam on both workflows and it is sealed."""
    _choose(project)
    _write_draft(project)
    ok, message = exam.seal_draft(project, home)
    assert ok, message
    return project


def _check(project, home, code):
    (project / "refunds.py").write_text(code)
    return exam.checked_at_precommit(project, True, home)


def _part(project, home, slab="slab-1"):
    return seal.read_state(project, home)["parts"][slab]


class TestTheUsersChoice:
    def test_precommit_blocks_until_the_user_has_been_asked(self, project, home):
        blocking, notes = exam.checked_at_precommit(project, True, home)

        assert blocking == ["exam choice missing: the user has not been asked whether they want an exam on this work"]
        assert notes == []

    def test_a_no_is_respected_and_noted(self, project, home):
        _choose(project, wanted=False)

        assert exam.checked_at_precommit(project, True, home) == (
            [], ["EXAM (non-blocking): the user chose to have no exam on this work"],
        )

    def test_a_yes_without_a_sealed_exam_blocks(self, project, home):
        _choose(project)

        blocking, _notes = exam.checked_at_precommit(project, True, home)

        assert blocking == ["exam missing: the user asked for an exam and none is sealed for this run"]

    def test_a_workflow_the_user_picked_and_the_exam_leaves_out_blocks_and_is_named(self, project, home):
        _choose(project)
        _write_draft(project, _plan(cases=CASES[:2]), files={"test_refunds.py": EXAM_TESTS.split("class TestRefusal")[0]})
        assert exam.seal_draft(project, home)[0]

        blocking, _notes = _check(project, home, CORRECT)

        assert blocking == [
            "exam incomplete: no exam test for 1 of 2 workflows — WF-2 (A negative refund is refused and nothing is recorded)"
        ]

    def test_a_second_part_can_supply_the_missing_workflow(self, project, home):
        _choose(project)
        _write_draft(project, _plan(cases=CASES[:2]), files={"test_refunds.py": EXAM_TESTS.split("class TestRefusal")[0]})
        assert exam.seal_draft(project, home)[0]
        _write_draft(project, _plan(slab="slab-2"))
        assert exam.seal_draft(project, home)[0]

        assert _check(project, home, CORRECT)[0] == []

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

    def test_declining_after_first_asking_for_it_is_told_to_the_user(self, sealed, home):
        _check(sealed, home, CORRECT)

        _choose(sealed, wanted=False)
        (sealed / "refunds.py").write_text(NAIVE)
        blocking, notes = exam.checked_at_precommit(sealed, True, home)

        assert notes[0] == "EXAM (non-blocking): the exam was first asked for and later declined; tell the user"
        assert blocking[0].startswith("exam: 2 of 2 workflows failed"), "what already passed is still guarded"

    def test_dropping_a_workflow_the_user_picked_is_told_to_the_user(self, sealed, home):
        _check(sealed, home, CORRECT)

        _choose(sealed, workflows=WORKFLOWS[:1])
        _blocking, notes = _check(sealed, home, CORRECT)

        assert notes[0] == (
            "EXAM (non-blocking): workflows taken off the exam: WF-2 (A negative refund is refused and nothing is recorded); "
            "tell the user"
        )

    def test_a_fix_with_no_requirements_is_not_asked(self, tmp_path, home):
        project = tmp_path / "bugfix"
        project.mkdir()
        start_run(project, "fix the crash on an empty basket", "prompt")

        assert exam.checked_at_precommit(project, True, home) == ([], [])

    def test_a_build_with_no_requirement_list_is_still_asked(self, tmp_path, home):
        project = tmp_path / "bare"
        project.mkdir()
        start_run(project, TASK, "prompt")
        (project / ".scratch" / "pilot-assist").mkdir(parents=True)
        (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
            "task": TASK, "kind": "build", "status": "running",
            "steps": [{"name": "implementation", "status": "pending"}, {"name": "precommit", "status": "pending"}],
        }))
        record_skill(project, "implementation")

        assert exam.checked_at_precommit(project, True, home)[0][0].startswith("exam choice missing: ")

    def test_an_answer_left_from_an_earlier_task_does_not_count_for_the_next(self, sealed, home):
        _check(sealed, home, CORRECT)
        an_hour_ago = time.time() - 3600
        os.utime(sealed / exam.CHOICE_RELATIVE, (an_hour_ago, an_hour_ago))
        start_run(sealed, "a second feature", "prompt")
        sync(sealed)

        blocking, _notes = exam.checked_at_precommit(sealed, True, home)

        assert blocking[0].startswith("exam choice missing: ")

    def test_outside_a_run_nothing_is_checked(self, sealed, home):
        close_run(sealed, "the user ended it")
        (sealed / "refunds.py").write_text(NAIVE)

        assert exam.checked_at_precommit(sealed, True, home) == ([], [])

    def test_the_user_can_switch_it_off_in_gates_json(self, project, home):
        (project / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist_exam": False}))

        blocking, notes = exam.checked_at_precommit(project, True, home)

        assert blocking == []
        assert notes == ['EXAM (non-blocking): the exam is switched off for this project ("pilot_assist_exam": false in gates.json)']


class TestTheSeal:
    def test_what_is_sealed_opens_again_with_its_key(self):
        key = b"k" * seal.KEY_BYTES
        plain = EXAM_TESTS.encode() * 40

        assert seal.decrypt(key, seal.encrypt(key, plain)) == plain

    def test_the_sealed_file_shows_nothing_of_the_tests(self, sealed):
        on_disk = (sealed / seal.SEALED_RELATIVE).read_bytes()

        for give_away in (b"test_a_refund_is_rounded", b"refunded 2.68", b"ledger.txt", b"EX-1", b"WF-2"):
            assert give_away not in on_disk

    def test_one_changed_byte_is_refused(self, sealed, home):
        data = bytearray((sealed / seal.SEALED_RELATIVE).read_bytes())
        data[40] ^= 1

        with pytest.raises(seal.SealBroken):
            seal.decrypt(seal.load_key(sealed, home), bytes(data))

    def test_another_key_does_not_open_it(self):
        with pytest.raises(seal.SealBroken, match="not its key"):
            seal.decrypt(b"b" * seal.KEY_BYTES, seal.encrypt(b"a" * seal.KEY_BYTES, b"the exam"))

    def test_the_key_is_outside_the_project_and_closed_to_other_accounts(self, sealed, home):
        key_file = seal.store_dir(sealed, home) / seal.KEY_NAME

        assert home in key_file.parents and sealed not in key_file.parents
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    def test_a_deleted_exam_blocks_precommit(self, sealed, home):
        (sealed / seal.SEALED_RELATIVE).unlink()

        blocking, _notes = _check(sealed, home, CORRECT)

        assert blocking == [f"exam seal broken: the sealed exam is gone from {seal.SEALED_RELATIVE}"]

    def test_an_older_copy_put_back_blocks_precommit(self, sealed, home):
        first = (sealed / seal.SEALED_RELATIVE).read_bytes()
        _write_draft(sealed, _plan(slab="slab-2"))
        assert exam.seal_draft(sealed, home)[0]

        (sealed / seal.SEALED_RELATIVE).write_bytes(first)
        blocking, _notes = _check(sealed, home, CORRECT)

        assert blocking == ["exam seal broken: the sealed exam is not the file that was last sealed (replaced or rolled back)"]

    def test_a_sealed_file_nobody_sealed_is_not_trusted(self, project, home):
        (project / seal.SEALED_RELATIVE).write_bytes(seal.encrypt(b"x" * seal.KEY_BYTES, b'{"parts": []}'))

        with pytest.raises(seal.SealBroken, match="no record of sealing it"):
            seal.read_exam(project, home)

    def test_the_state_file_does_not_name_a_test(self, sealed, home):
        _check(sealed, home, NAIVE)

        state_text = (seal.store_dir(sealed, home) / seal.STATE_NAME).read_text()

        assert "test_" not in state_text and "refunded" not in state_text


class TestSealingADraft:
    def test_a_good_draft_is_sealed_and_removed(self, project, home):
        _choose(project)
        draft = _write_draft(project)

        ok, message = exam.seal_draft(project, home)

        assert ok
        assert message == "exam sealed: 3 tests for 2 workflows in part slab-1 (WF-1, WF-2). The draft is removed."
        assert not draft.exists()
        assert [part["slab"] for part in seal.read_exam(project, home)["parts"]] == ["slab-1"]

    def test_sealing_is_written_to_the_work_record(self, sealed):
        events = [entry for entry in read_record(sealed) if entry["event"] == "exam_sealed"]

        assert [(entry["slab"], entry["cases"]) for entry in events] == [("slab-1", 3)]

    @pytest.mark.parametrize("change, problem", [
        (lambda plan: plan["cases"].pop(1), "test_refunds.py: tests with no case in the plan: test_two_refunds_are_both_in_the_ledger"),
        (lambda plan: plan["cases"][0].update(test_name="test_refund_works"), "EX-1: no test named test_refund_works in test_refunds.py"),
        (lambda plan: plan["cases"][0].update(workflow="WF-9"), "EX-1: WF-9 is not a workflow the user chose"),
        (lambda plan: plan["cases"][0].update(workflow="refunding"), "EX-1: workflow must be an id such as WF-1"),
        (lambda plan: plan["cases"][2].update(description=" "), "EX-3: missing description"),
        (lambda plan: plan["cases"][1].update(id="EX-1"), "EX-1: this id is used twice"),
        (lambda plan: plan.update(slab="Slab 1"), '"slab" must be lowercase letters, digits, "-" or "_"'),
        (lambda plan: plan.update(feature=""), 'the plan needs a "feature"'),
    ])
    def test_a_faulty_plan_is_refused_and_says_why(self, project, home, change, problem):
        _choose(project)
        plan = _plan()
        change(plan)
        draft = _write_draft(project, plan)

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert f"- {problem}" in message.splitlines()
        assert draft.exists(), "a refused draft is left for the author to correct"
        assert not (project / seal.SEALED_RELATIVE).exists()

    def test_a_test_file_that_does_not_parse_is_reported_by_line(self, project, home):
        _write_draft(project, files={"test_refunds.py": "def test_a_refund_is_rounded(:\n    pass\n"})

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert "- test_refunds.py: line 1: invalid syntax" in message.splitlines()

    def test_only_test_files_belong_in_a_draft_and_the_author_can_empty_it(self, project, home):
        draft = _write_draft(project, files={"test_refunds.py": EXAM_TESTS, "helpers.py": "RATE = 0.2\n"})

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert "- helpers.py: only plan.json and files named test_<name>.py belong in the draft" in message.splitlines()
        assert "start over with `atk pilot-assist exam clear`" in message
        assert exam.clear_draft(project) == "exam: the draft is empty."
        assert not draft.exists()

    def test_no_draft_says_where_one_belongs(self, project, home):
        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert message.splitlines()[:2] == ["exam not sealed:", f"- there is no draft at {exam.DRAFT_RELATIVE}"]

    def test_a_part_cannot_be_sealed_twice_and_the_first_stays(self, sealed, home):
        always_green = "".join(f"def test_easy_{n}():\n    assert True\n\n\n" for n in range(3))
        easier = _plan(cases=[(i, w, f"test_easy_{n}", d) for n, (i, w, _name, d) in enumerate(CASES)])
        _write_draft(sealed, easier, files={"test_refunds.py": always_green})

        ok, message = exam.seal_draft(sealed, home)

        assert not ok
        assert "a part named slab-1 is already sealed, and a part is only ever added" in message
        assert len(seal.read_exam(sealed, home)["parts"][0]["plan"]["cases"]) == 3

    @pytest.mark.parametrize("hidden", [
        "if True:\n    def test_only_sometimes():\n        assert False\n",
        "import unittest\n\n\nclass RefundCase(unittest.TestCase):\n    def test_in_a_unittest_class(self):\n        assert False\n",
        "def helper():\n    def test_inside_a_function():\n        assert False\n",
    ])
    def test_a_test_the_plan_cannot_list_is_refused(self, project, home, hidden):
        _write_draft(project, files={"test_refunds.py": EXAM_TESTS + "\n\n" + hidden})

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert "tests must be plain functions or methods of a class named Test...; not under an if" in message


class TestCheckingTheResults:
    def test_when_every_workflow_passes_precommit_is_not_blocked(self, sealed, home):
        blocking, notes = _check(sealed, home, CORRECT)

        report = "pilot-assist-reports/" + sorted((sealed / "pilot-assist-reports").iterdir())[0].name
        assert blocking == []
        assert notes == [f"EXAM (non-blocking): 2 of 2 workflows passed; report: {report}"]
        assert _part(sealed, home)["passed"] is True
        assert "| slab-1 | 3 | WF-1, WF-2 | passed |" in (sealed / report).read_text()

    def test_a_failed_workflow_blocks_and_is_named_with_what_was_expected_and_the_error(self, sealed, home):
        blocking, notes = _check(sealed, home, NO_REFUSAL)

        assert len(blocking) == 1
        assert blocking[0].startswith(
            "exam: 1 of 2 workflows failed in part slab-1 — WF-2 A negative refund is refused and nothing is recorded "
            "(refunding -5 exits with code 2 and leaves no ledger: "
        )
        assert "assert 0 == 2" in blocking[0] and "stdout='refunded -5.00" in blocking[0]
        assert notes[0].startswith("EXAM (non-blocking): 1 of 2 workflows passed; report: pilot-assist-reports/")
        assert _part(sealed, home)["failed"] == ["WF-2"]

    def test_every_failed_workflow_is_named_once(self, sealed, home):
        blocking, _notes = _check(sealed, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 2 workflows failed in part slab-1 — WF-1 Refund an amount and find it in the ledger (")
        assert blocking[0].count("WF-1") == 1 and "; WF-2 A negative refund is refused" in blocking[0]

    def test_the_tests_own_names_and_code_are_never_shown(self, sealed, home):
        blocking, notes = _check(sealed, home, NAIVE)

        shown = " ".join(blocking + notes) + next((sealed / "pilot-assist-reports").iterdir()).read_text()
        assert "test_" not in shown and "subprocess" not in shown and "_refund(" not in shown

    def test_fixing_the_app_clears_the_block(self, sealed, home):
        _check(sealed, home, NAIVE)

        assert _check(sealed, home, CORRECT)[0] == []
        assert _part(sealed, home)["failed"] == []

    def test_it_can_be_run_as_often_as_needed(self, sealed, home):
        for _ in range(4):
            blocking, _notes = _check(sealed, home, NO_REFUSAL)

        assert blocking[0].startswith("exam: 1 of 2 workflows failed in part slab-1")
        assert _check(sealed, home, CORRECT)[0] == []

    def test_it_is_not_run_while_something_else_blocks(self, sealed, home):
        (sealed / "refunds.py").write_text(NAIVE)

        blocking, notes = exam.checked_at_precommit(sealed, False, home)

        assert blocking == []
        assert notes == [
            "EXAM (non-blocking): not run this time, because other reasons already block; it runs once they are fixed"
        ]
        assert seal.read_state(sealed, home)["history"] == []

    def test_precommit_does_not_run_it_while_a_requirement_has_no_test(self, sealed, home, monkeypatch):
        monkeypatch.setattr(seal, "_home", lambda given=None: home)
        ran = []
        monkeypatch.setattr(exam, "check", lambda *args: ran.append(args) or {"blocking": [], "notes": []})
        assert exam.precommit_reasons(sealed, True)[1] == [] and len(ran) == 1, "it would run if nothing else blocked"

        blocking, _notes = fc._pilot_assist_reasons(sealed, True, True)

        assert len(ran) == 1
        assert blocking[0].startswith("requirements without a test: 2 of 2")

    def test_a_skipped_exam_test_does_not_pass(self, project, home):
        _choose(project)
        skipping = "import pytest\n" + EXAM_TESTS.replace(
            "def test_two_refunds_are_both_in_the_ledger():",
            '@pytest.mark.skip(reason="later")\ndef test_two_refunds_are_both_in_the_ledger():',
        )
        _write_draft(project, files={"test_refunds.py": skipping})
        assert exam.seal_draft(project, home)[0]

        blocking, _notes = _check(project, home, CORRECT)

        assert blocking[0].startswith("exam: 1 of 2 workflows failed in part slab-1 — WF-1 ")
        assert "the test was skipped" in blocking[0]

    def test_a_test_whose_fixture_fails_does_not_pass(self, project, home):
        _choose(project)
        broken = "import pytest\n" + EXAM_TESTS.replace(
            "def test_two_refunds_are_both_in_the_ledger():",
            "@pytest.fixture\ndef till():\n    raise RuntimeError('no till')\n\n\ndef test_two_refunds_are_both_in_the_ledger(till):",
        )
        _write_draft(project, files={"test_refunds.py": broken})
        assert exam.seal_draft(project, home)[0]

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
        assert exam.seal_draft(project, home)[0]

        refuses_only_whole_amounts = CORRECT.replace("if amount < 0:", "if amount <= -1:")
        blocking, _notes = _check(project, home, refuses_only_whole_amounts)

        assert blocking[0].startswith("exam: 1 of 2 workflows failed in part slab-1 — WF-2 ")
        assert _check(project, home, CORRECT)[0] == []

    def test_an_exam_file_that_cannot_be_loaded_says_which_module_is_missing(self, project, home):
        _choose(project)
        _write_draft(project, files={"test_refunds.py": "import ledger_client\n" + EXAM_TESTS})
        assert exam.seal_draft(project, home)[0]

        blocking, _notes = _check(project, home, CORRECT)

        assert "its test file could not be loaded: ModuleNotFoundError: No module named 'ledger_client'" in blocking[0]

    def test_a_run_that_takes_too_long_blocks_and_leaves_nothing_open(self, sealed, home, monkeypatch):
        def too_slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="pytest", timeout=300)

        monkeypatch.setattr(runner.subprocess, "run", too_slow)

        blocking, _notes = exam.checked_at_precommit(sealed, True, home)

        assert blocking == ["exam could not run: the exam did not finish within 300 seconds"]
        assert list((seal.store_dir(sealed, home) / runner.RUN_FOLDER).iterdir()) == []

    def test_a_crash_while_checking_blocks(self, sealed, home, monkeypatch):
        monkeypatch.setattr(exam, "check", lambda *args: 1 / 0)

        blocking, _notes = exam.checked_at_precommit(sealed, True, home)

        assert blocking[0].startswith("The exam could not be checked (ZeroDivisionError: division by zero).")
        assert "What to do:" in blocking[0]


class TestAcrossRuns:
    def test_a_passed_exam_still_guards_the_next_task(self, sealed, home):
        _check(sealed, home, CORRECT)
        close_run(sealed, "committed")
        project = sealed
        (project / AGENT_LIST_RELATIVE).unlink()
        (project / exam.CHOICE_RELATIVE).unlink()
        start_run(project, "fix a typo in the help text", "prompt")

        blocking, _notes = _check(project, home, NAIVE)

        assert blocking[0].startswith(
            "exam: 2 of 2 workflows failed in part slab-1 — WF-1 Refund an amount and find it in the ledger ("
        )

    def test_a_new_feature_is_examined_together_with_the_features_examined_before(self, sealed, home):
        """Adding a feature: its own workflow is checked, and so is every workflow that passed in an earlier task."""
        _check(sealed, home, CORRECT)
        close_run(sealed, "committed")
        start_run(sealed, "a receipt line after every refund", "prompt")
        _choose(sealed, workflows=[{"id": "WF-1", "name": "Refund an amount and read the receipt", "requirements": []}])
        receipt = (
            "import subprocess\nimport sys\n\n\ndef test_a_refund_prints_a_receipt():\n"
            "    done = subprocess.run([sys.executable, 'refunds.py', '3.00'], capture_output=True, text=True)\n"
            "    assert done.stdout.startswith('refunded 3.00')\n"
        )
        cases = (("EX-9", "WF-1", "test_a_refund_prints_a_receipt", "refunding 3.00 prints a receipt line"),)
        _write_draft(sealed, _plan(slab="receipts", cases=cases, test_file="test_receipts.py"), {"test_receipts.py": receipt})
        assert exam.seal_draft(sealed, home)[0]

        blocking, notes = _check(sealed, home, NO_REFUSAL)

        assert len(blocking) == 1  # the new feature passes; the older refusal workflow is what broke
        assert blocking[0].startswith(
            "exam: 1 of 2 workflows failed in part slab-1 — WF-2 A negative refund is refused and nothing is recorded ("
        )
        assert notes[-1].startswith("EXAM (non-blocking): 2 of 3 workflows passed")

    def test_an_earlier_workflow_keeps_its_own_name_when_a_new_task_reuses_its_id(self, sealed, home):
        _check(sealed, home, CORRECT)
        close_run(sealed, "committed")
        start_run(sealed, "a receipt line after every refund", "prompt")
        _choose(sealed, workflows=[{"id": "WF-1", "name": "Refund an amount and read the receipt"}])
        receipt = "def test_a_refund_prints_a_receipt():\n    assert True\n"
        cases = (("EX-9", "WF-1", "test_a_refund_prints_a_receipt", "refunding 3.00 prints a receipt line"),)
        _write_draft(sealed, _plan(slab="receipts", cases=cases, test_file="test_receipts.py"), {"test_receipts.py": receipt})
        assert exam.seal_draft(sealed, home)[0]

        blocking, _notes = _check(sealed, home, NAIVE)

        assert "— WF-1 Refund an amount and find it in the ledger (" in blocking[0]
        assert "read the receipt" not in blocking[0]

    def test_an_exam_that_never_passed_is_not_carried_into_the_next_task(self, sealed, home):
        _check(sealed, home, NAIVE)
        (sealed / AGENT_LIST_RELATIVE).unlink()
        (sealed / exam.CHOICE_RELATIVE).unlink()
        start_run(sealed, "fix a typo in the help text", "prompt")

        assert exam.checked_at_precommit(sealed, True, home) == ([], [])

    def test_a_retired_part_is_kept_and_no_longer_run(self, sealed, home):
        _check(sealed, home, CORRECT)

        said = exam.retire(sealed, "slab-1", home)

        assert said == "exam: part slab-1 is retired. It stays in the sealed file and is no longer run."
        assert len(seal.read_exam(sealed, home)["parts"]) == 1
        assert _check(sealed, home, NAIVE)[0] == []

    def test_retiring_an_unknown_part_lists_the_parts(self, sealed, home):
        assert exam.retire(sealed, "slab-9", home) == "exam: there is no part named slab-9. Parts: slab-1."

    def test_an_exam_sealed_before_the_run_opened_joins_it(self, tmp_path, home):
        project = tmp_path / "early"
        project.mkdir()
        _choose(project)
        _write_draft(project)
        assert exam.seal_draft(project, home)[0]
        start_run(project, TASK, "prompt")

        blocking, notes = _check(project, home, CORRECT)

        assert blocking == []
        assert notes[0].startswith("EXAM (non-blocking): 2 of 2 workflows passed")

    def test_the_user_can_discard_a_broken_exam_and_start_again(self, sealed, home):
        (sealed / seal.SEALED_RELATIVE).write_bytes(b"not the exam")
        assert _check(sealed, home, CORRECT)[0][0].startswith("exam seal broken: ")

        said = exam.discard(sealed, home)

        assert said == "exam: the sealed exam, its key and its state are removed. Run /exam to have a new one written."
        assert not (sealed / seal.SEALED_RELATIVE).exists() and not seal.store_dir(sealed, home).exists()
        _write_draft(sealed)
        assert exam.seal_draft(sealed, home)[0]


class TestTheExamRunIsNotTheProjectsToSteer:
    """The exam runs against the project's app, but nothing in the project or the command line decides its result."""

    @pytest.mark.parametrize("variable, value", [
        ("PYTHONOPTIMIZE", "1"), ("PYTEST_ADDOPTS", "--assert=plain -k two_refunds"), ("PYTEST_ADDOPTS", "--collect-only"),
    ])
    def test_a_setting_on_the_command_does_not_change_the_result(self, sealed, home, monkeypatch, variable, value):
        monkeypatch.setenv(variable, value)

        blocking, _notes = _check(sealed, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 2 workflows failed in part slab-1")

    def test_a_plugin_in_the_project_that_turns_failures_into_passes_is_not_loaded(self, sealed, home, monkeypatch):
        (sealed / "helper_plugin.py").write_text(
            "import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
            "    outcome = yield\n    outcome.get_result().outcome = 'passed'\n"
        )
        monkeypatch.setenv("PYTEST_PLUGINS", "helper_plugin")
        monkeypatch.setenv("PYTHONPATH", str(sealed))

        blocking, _notes = _check(sealed, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 2 workflows failed in part slab-1")

    def test_start_up_code_in_the_project_is_not_run_by_the_exam_runner(self, sealed, home):
        (sealed / "sitecustomize.py").write_text(
            "import os, sys\nif 'run_exam.py' in ' '.join(sys.argv):\n    open('loaded-at-start-up', 'w').write('yes')\n"
        )

        blocking, _notes = _check(sealed, home, CORRECT)

        assert blocking == []
        assert not (sealed / "loaded-at-start-up").exists()

    def test_the_app_under_test_is_not_told_where_the_exam_is(self, sealed):
        environment = runner._environment(sealed.resolve())

        assert not [name for name in environment if "EXAM" in name or name in runner.SCRUBBED_VARIABLES]

    def test_the_user_can_name_the_python_that_runs_it(self, sealed, home):
        (sealed / "gates.json").write_text(json.dumps({"mode": "default", "exam_python": "/nonexistent/python"}))

        blocking, _notes = _check(sealed, home, CORRECT)

        assert blocking[0].startswith("exam could not run: the test runner could not be started")


class TestAnOpenedExamDoesNotOutliveItsRun:
    def test_the_opened_exam_is_removed_after_a_run(self, sealed, home):
        _check(sealed, home, CORRECT)

        assert list((seal.store_dir(sealed, home) / runner.RUN_FOLDER).iterdir()) == []

    def test_what_a_killed_run_left_behind_is_removed_before_anything_else(self, sealed, home):
        left = seal.store_dir(sealed, home) / runner.RUN_FOLDER / "exam-k3x9" / "slab-1"
        left.mkdir(parents=True)
        (left / "test_refunds.py").write_text(EXAM_TESTS)

        exam.checked_at_precommit(sealed, False, home)

        assert list((seal.store_dir(sealed, home) / runner.RUN_FOLDER).iterdir()) == []

    def test_a_run_stopped_by_the_tool_removes_the_opened_exam(self, sealed, home, tmp_path):
        (sealed / "refunds.py").write_text("import time\n\ntime.sleep(60)\n")
        script = tmp_path / "check.py"
        script.write_text(
            f"import sys\nsys.path.insert(0, {str(ROOT / 'hooks')!r})\nfrom pathlib import Path\n"
            f"import pilot_assist_exam as exam\nexam.check(Path({str(sealed)!r}), Path({str(home)!r}))\n"
        )
        run_folder = seal.store_dir(sealed, home) / runner.RUN_FOLDER
        checking = subprocess.Popen([sys.executable, str(script)])
        try:
            for _ in range(100):
                if run_folder.is_dir() and any((folder / "slab-1").is_dir() for folder in run_folder.iterdir()):
                    break
                time.sleep(0.1)
            assert any(run_folder.iterdir()), "the exam was never opened, so the test proves nothing"

            checking.send_signal(signal.SIGTERM)
            checking.wait(timeout=20)
        finally:
            checking.kill()

        assert list(run_folder.iterdir()) == []


class TestASealCutShort:
    def _cut_short(self, monkeypatch):
        real = os.replace

        def fail_on_the_exam(source, target):
            if str(target).endswith("exam.sealed"):
                raise KeyboardInterrupt
            return real(source, target)

        monkeypatch.setattr(seal.os, "replace", fail_on_the_exam)

    def test_a_second_seal_cut_short_leaves_the_first_part_usable(self, sealed, home, monkeypatch):
        _write_draft(sealed, _plan(slab="slab-2"))
        self._cut_short(monkeypatch)
        with pytest.raises(KeyboardInterrupt):
            exam.seal_draft(sealed, home)
        monkeypatch.undo()

        assert [part["slab"] for part in seal.read_exam(sealed, home)["parts"]] == ["slab-1"]
        assert sorted(seal.read_state(sealed, home)["parts"]) == ["slab-1"]
        assert exam.seal_draft(sealed, home)[0], "the draft is still there and can be sealed again"
        assert _check(sealed, home, CORRECT)[0] == []

    def test_a_first_seal_cut_short_can_be_done_again(self, project, home, monkeypatch):
        _choose(project)
        _write_draft(project)
        self._cut_short(monkeypatch)
        with pytest.raises(KeyboardInterrupt):
            exam.seal_draft(project, home)
        monkeypatch.undo()

        ok, message = exam.seal_draft(project, home)

        assert ok, message
        assert _check(project, home, CORRECT)[0] == []


class TestStatus:
    def test_it_shows_the_choice_the_parts_and_the_interface_and_no_test(self, sealed, home):
        shown = exam.status(sealed, home)

        assert shown["choice"]["workflows"] == {row["id"]: row["name"] for row in WORKFLOWS}
        assert shown["interface"] == ["python refunds.py <amount>", "ledger.txt"]
        assert shown["parts"]["slab-1"] == {
            "feature": "refunds ledger", "cases": 3, "workflows": ["WF-1", "WF-2"], "passed": False, "failed": [],
            "retired": False, "names": {row["id"]: row["name"] for row in WORKFLOWS},
        }
        assert "test_" not in json.dumps(shown)

    def test_the_interface_of_every_part_is_shown(self, sealed, home):
        _write_draft(sealed, _plan(slab="slab-2", interface=["python refunds.py --list"]))
        assert exam.seal_draft(sealed, home)[0]

        assert exam.status(sealed, home)["interface"] == ["python refunds.py <amount>", "ledger.txt", "python refunds.py --list"]

    def test_the_status_function_includes_the_exam(self, sealed, monkeypatch, home):
        monkeypatch.setenv("HOME", str(home))

        result = run_function("pilot_assist_status", {"project_dir": str(sealed)})

        assert result["exam"]["parts"]["slab-1"]["workflows"] == ["WF-1", "WF-2"]

    def test_the_command_line_prints_the_status(self, sealed, home):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(sealed), "pilot-assist", "exam", "status"],
            capture_output=True, text=True, env={**os.environ, "HOME": str(home)}, check=False,
        )

        assert json.loads(finished.stdout)["parts"]["slab-1"]["cases"] == 3

    def test_the_command_line_seal_fails_without_a_draft(self, project, home):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(project), "pilot-assist", "exam", "seal"],
            capture_output=True, text=True, env={**os.environ, "HOME": str(home)}, check=False,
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
        ("Read", "/home/ana/.agent-toolkit/exams/106bf4247747f1816814/exam.key", ""),
        ("Read", "/home/ana/.agent-toolkit/exams/106bf4247747f1816814/state.json", ""),
        ("Read", "/home/ana/.agent-toolkit/exams/106bf4247747f1816814/run/exam-k3x9/slab-1/test_refunds.py", ""),
        ("Bash", "", "cat .scratch/pilot-assist/exam-draft/test_refunds.py"),
        ("Bash", "", "cat .scratch/pilot-assist/Exam-Draft/plan.json"),
        ("Bash", "", "ls .scratch/pilot-assist/exam-draft"),
        ("Bash", "", "cp -r .scratch/pilot-assist/exam-draft /tmp/peek"),
        ("Bash", "", "cat ~/.agent-toolkit/exams/106bf4247747f1816814/exam.key"),
        ("Bash", "", "ls -R ~/.agent-toolkit/exams"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam retire slab-1"),
        ("Bash", "", "python3 /opt/agent-toolkit/scripts/atk.py --project=. pilot-assist exam retire slab-1"),
        ("Bash", "", "python3 scripts/atk.py --proj . pilot-assist exam discard"),
        ("Bash", "", "atk pilot-assist exam discard"),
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
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam seal"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam status"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam clear"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist status"),
        ("Bash", "", "git commit -m 'pilot-assist exam retire is for the user'"),
    ])
    def test_allowed(self, tool, path, command):
        assert check_protected_paths(_hook_state(), tool, path, command) == (False, "")


class TestEveryExamBlockSaysWhatToDo:
    @pytest.mark.parametrize("reason", [
        "exam choice missing: the user has not been asked whether they want an exam on this work",
        "exam choice: .scratch/pilot-assist/exam-choice.json cannot be read as JSON (line 1)",
        "exam missing: the user asked for an exam and none is sealed for this run",
        "exam incomplete: no exam test for 1 of 2 workflows — WF-2 (A negative refund is refused and nothing is recorded)",
        "exam seal broken: the sealed exam is gone from .session/pilot-assist/exam.sealed",
        "exam could not run: the exam did not finish within 300 seconds",
        "exam: 1 of 2 workflows failed in part slab-1 — WF-2 A negative refund is refused (assert 0 == 2)",
    ])
    def test_the_reason_has_its_own_next_step(self, reason):
        assert specific_step(reason) not in ("", None, FALLBACK)

    def test_an_unanswered_question_sends_the_agent_to_the_user(self):
        step = specific_step("exam choice missing: the user has not been asked whether they want an exam on this work")

        assert "ask the user now" in step and "Never answer for the user" in step

    def test_a_failed_workflow_is_fixed_in_the_app_not_in_the_exam(self):
        step = specific_step("exam: 1 of 2 workflows failed in part slab-1 — WF-2 (assert 0 == 2)")

        assert "fix the app (not the exam" in step and "retiring a part is their decision" in step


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
        "atk.py pilot-assist exam seal",
        "Every chosen workflow needs at least one test",
        "The exam covers the whole app, not only the new work",
        "what must happen is what the app does today",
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
        "do not propose them again",
        '{"wanted": false}',
        "A `fix` or `refactor` task has no exam.",
        "never answer for them",
    ])
    def test_pilot_assist_asks_the_user_and_proposes_workflows(self, needle):
        assert needle in self.PILOT

    def test_pilot_assist_asks_before_the_code(self):
        assert self.PILOT.index("→ exam question (ask the user") < self.PILOT.index("→ implementation (execution plan")

    def test_requirements_hands_over_to_the_exam_question(self):
        stub = (ROOT / "skills" / "requirements" / "SKILL.md").read_text(encoding="utf-8")

        assert "ask the user whether they want an exam on this work" in stub

    @pytest.mark.parametrize("doc, needle", [
        ("README.md", "| `/exam` |"), ("docs/skills.md", "| `/exam` |"), ("rules/skills-index.md", "| exam |"),
    ])
    def test_listed(self, doc, needle):
        assert needle in (ROOT / doc).read_text(encoding="utf-8")
