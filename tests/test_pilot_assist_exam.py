"""The sealed exam of a /pilot-assist run.

A separate agent writes tests from the requirements; they are sealed so the agent that builds the
feature cannot read them, and precommit grades them. Each failed grading shows more: names and
descriptions, then the failing tests themselves, then a pause for the user.
"""

import json
import os
import signal
import stat
import subprocess
import sys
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

TASK = "refunds are rounded to cents"
REFUND_REQUIREMENTS = [
    {"id": "REQ-1", "text": "A refund is rounded to whole cents, half up"},
    {"id": "REQ-2", "text": "A negative amount is refused with an error"},
]
EXAM_TESTS = '''import pytest
from refunds import refund


def test_rounds_half_a_cent_up():
    assert refund(2.675) == 2.68


class TestRefusals:
    @pytest.mark.parametrize("amount", [-1, -0.01])
    def test_negative_amount_is_refused(self, amount):
        with pytest.raises(ValueError):
            refund(amount)

    def test_same_amount_gives_the_same_refund(self):
        assert refund(19.999) == refund(19.999) == 20.0


def test_zero_stays_zero():
    assert refund(0) == 0
'''
CASES = [
    ("EX-1", "REQ-1", "reaches", "test_rounds_half_a_cent_up", "a refund of 2.675 comes back as 2.68"),
    ("EX-2", "REQ-2", "unhappy", "TestRefusals::test_negative_amount_is_refused", "a negative amount raises ValueError"),
    ("EX-3", "REQ-1", "sound", "TestRefusals::test_same_amount_gives_the_same_refund", "the same amount always gives the same refund"),
    ("EX-4", "REQ-1", "safe", "test_zero_stays_zero", "a refund of zero stays zero"),
]
# Passes all four cases.
CORRECT = '''from decimal import ROUND_HALF_UP, Decimal


def refund(amount):
    if amount < 0:
        raise ValueError("a refund cannot be negative")
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), ROUND_HALF_UP))
'''
# Fails EX-1 (banker's rounding of the float) and EX-2 (no refusal).
NAIVE = "def refund(amount):\n    return round(amount, 2)\n"
# Fails EX-2 only.
NO_REFUSAL = CORRECT.replace('    if amount < 0:\n        raise ValueError("a refund cannot be negative")\n', "")


def _plan(slab="slab-1", cases=CASES, test_file="test_refunds.py", **extra):
    plan = {
        "feature": "refund rounding", "slab": slab, "interface": ["refunds.refund(amount) -> float"],
        "cases": [
            {"id": case_id, "requirement": requirement, "category": category, "test_file": test_file,
             "test_name": name, "description": description}
            for case_id, requirement, category, name, description in cases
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


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
def project(tmp_path):
    """A project with an open pilot-assist run and a requirement list, no exam yet."""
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
    """The project with the four-case exam sealed."""
    _write_draft(project)
    ok, message = exam.seal_draft(project, home)
    assert ok, message
    return project


def _grade(project, home, code):
    (project / "refunds.py").write_text(code)
    return exam.checked_at_precommit(project, True, home)


def _part(project, home, slab="slab-1"):
    return seal.read_state(project, home)["parts"][slab]


class TestTheSeal:
    def test_what_is_sealed_opens_again_with_its_key(self):
        key = b"k" * seal.KEY_BYTES
        plain = EXAM_TESTS.encode() * 40

        assert seal.decrypt(key, seal.encrypt(key, plain)) == plain

    def test_the_sealed_file_shows_nothing_of_the_tests(self, sealed):
        on_disk = (sealed / seal.SEALED_RELATIVE).read_bytes()

        for give_away in (b"test_rounds_half_a_cent_up", b"refund(2.675)", b"ValueError", b"EX-1", b"REQ-2"):
            assert give_away not in on_disk

    def test_one_changed_byte_is_refused(self, sealed, home):
        path = sealed / seal.SEALED_RELATIVE
        data = bytearray(path.read_bytes())
        data[40] ^= 1
        path.write_bytes(bytes(data))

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

        blocking, _notes = _grade(sealed, home, CORRECT)

        assert blocking == [f"exam seal broken: the sealed exam is gone from {seal.SEALED_RELATIVE}"]

    def test_an_older_copy_put_back_blocks_precommit(self, sealed, home):
        first = (sealed / seal.SEALED_RELATIVE).read_bytes()
        _write_draft(sealed, _plan(slab="slab-2"))
        assert exam.seal_draft(sealed, home)[0]

        (sealed / seal.SEALED_RELATIVE).write_bytes(first)
        blocking, _notes = _grade(sealed, home, CORRECT)

        assert blocking == ["exam seal broken: the sealed exam is not the file that was last sealed (replaced or rolled back)"]

    def test_a_sealed_file_nobody_sealed_is_not_trusted(self, project, home):
        (project / seal.SEALED_RELATIVE).write_bytes(seal.encrypt(b"x" * seal.KEY_BYTES, b'{"parts": []}'))

        with pytest.raises(seal.SealBroken, match="no record of sealing it"):
            seal.read_exam(project, home)

    def test_the_state_file_does_not_name_a_passing_test(self, sealed, home):
        _grade(sealed, home, CORRECT)

        state_text = (seal.store_dir(sealed, home) / seal.STATE_NAME).read_text()

        assert "test_" not in state_text and "a refund of" not in state_text


class TestSealingADraft:
    def test_a_good_draft_is_sealed_and_removed(self, project, home):
        draft = _write_draft(project)

        ok, message = exam.seal_draft(project, home)

        assert ok
        assert message == (
            "exam sealed: 4 cases in part slab-1 (reaches 1, sound 1, safe 1, unhappy 1). The draft is removed."
        )
        assert not draft.exists()
        assert [part["slab"] for part in seal.read_exam(project, home)["parts"]] == ["slab-1"]

    def test_sealing_is_written_to_the_work_record(self, sealed):
        events = [entry for entry in read_record(sealed) if entry["event"] == "exam_sealed"]

        assert [(entry["slab"], entry["cases"]) for entry in events] == [("slab-1", 4)]

    @pytest.mark.parametrize("change, problem", [
        (lambda plan: plan["cases"].pop(3), "the plan has no case in: safe (every part needs all four categories)"),
        (lambda plan: plan["cases"].pop(1), "test_refunds.py: tests with no case in the plan: test_negative_amount_is_refused"),
        (lambda plan: plan["cases"][0].update(test_name="test_rounds_down"), "EX-1: no test named test_rounds_down in test_refunds.py"),
        (lambda plan: plan["cases"][0].update(requirement="REQ-9"), "EX-1: REQ-9 is not on the requirement list"),
        (lambda plan: plan["cases"][0].update(requirement="rounding"), "EX-1: requirement must be an id such as REQ-1"),
        (lambda plan: plan["cases"][0].update(category="happy"), "EX-1: category must be one of reaches, sound, safe, unhappy"),
        (lambda plan: plan["cases"][2].update(description=" "), "EX-3: missing description"),
        (lambda plan: plan["cases"][1].update(id="EX-1"), "EX-1: this id is used twice"),
        (lambda plan: plan.update(slab="Slab 1"), '"slab" must be lowercase letters, digits, "-" or "_"'),
        (lambda plan: plan.update(feature=""), 'the plan needs a "feature"'),
    ])
    def test_a_faulty_plan_is_refused_and_says_why(self, project, home, change, problem):
        plan = _plan()
        change(plan)
        draft = _write_draft(project, plan)

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert f"- {problem}" in message.splitlines()
        assert draft.exists(), "a refused draft is left for the author to correct"
        assert not (project / seal.SEALED_RELATIVE).exists()

    def test_a_test_file_that_does_not_parse_is_reported_by_line(self, project, home):
        _write_draft(project, files={"test_refunds.py": "def test_rounds_half_a_cent_up(:\n    pass\n"})

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert "- test_refunds.py: line 1: invalid syntax" in message.splitlines()

    def test_only_test_files_belong_in_a_draft(self, project, home):
        _write_draft(project, files={"test_refunds.py": EXAM_TESTS, "helpers.py": "RATE = 0.2\n"})

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert "- helpers.py: only plan.json and files named test_<name>.py belong in the draft" in message.splitlines()

    def test_no_draft_says_where_one_belongs(self, project, home):
        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert message.splitlines()[:2] == ["exam not sealed:", f"- there is no draft at {exam.DRAFT_RELATIVE}"]

    def test_a_part_cannot_be_sealed_twice_and_the_first_stays(self, sealed, home):
        easier = _plan(cases=[(i, r, c, f"test_easy_{n}", d) for n, (i, r, c, _name, d) in enumerate(CASES)])
        always_green = "".join(f"def test_easy_{n}():\n    assert True\n\n\n" for n in range(4))
        _write_draft(sealed, easier, files={"test_refunds.py": always_green})

        ok, message = exam.seal_draft(sealed, home)

        assert not ok
        assert "a part named slab-1 is already sealed, and nothing is removed from the exam" in message
        assert len(seal.read_exam(sealed, home)["parts"][0]["plan"]["cases"]) == 4

    def test_a_second_part_is_added_beside_the_first(self, sealed, home):
        _write_draft(sealed, _plan(slab=""))

        ok, message = exam.seal_draft(sealed, home)

        assert ok and "in part part-2" in message
        assert [part["slab"] for part in seal.read_exam(sealed, home)["parts"]] == ["slab-1", "part-2"]


class TestGrading:
    def test_a_pass_shows_counts_only_and_records_the_level(self, sealed, home):
        blocking, notes = _grade(sealed, home, CORRECT)

        report = "pilot-assist-reports/" + sorted((sealed / "pilot-assist-reports").iterdir())[0].name
        assert blocking == []
        assert notes == [f"EXAM (non-blocking): 4 of 4 passed — slab-1 cleared at level 0; report: {report}"]
        assert _part(sealed, home)["cleared"] is True
        assert "test_" not in (sealed / report).read_text()

    def test_the_first_failed_run_names_the_failing_tests_and_what_they_expect(self, sealed, home):
        blocking, notes = _grade(sealed, home, NAIVE)

        assert blocking == [
            "exam: 2 of 4 failed in part slab-1 (failed graded run 1 of 3) — "
            "test_rounds_half_a_cent_up (a refund of 2.675 comes back as 2.68; REQ-1); "
            "test_negative_amount_is_refused (a negative amount raises ValueError; REQ-2)"
        ]
        assert notes[0].startswith("EXAM (non-blocking): 2 of 4 passed; report: pilot-assist-reports/")
        assert _part(sealed, home)["level"] == 1
        assert not (sealed / exam.REVEALED_DIR).exists(), "the tests themselves are not handed over yet"

    def test_a_passing_test_is_never_named(self, sealed, home):
        blocking, notes = _grade(sealed, home, NAIVE)

        shown = " ".join(blocking + notes) + next((sealed / "pilot-assist-reports").iterdir()).read_text()
        assert "test_zero_stays_zero" not in shown and "test_same_amount" not in shown

    def test_the_second_failed_run_hands_over_only_the_failing_tests(self, sealed, home):
        _grade(sealed, home, NAIVE)

        blocking, _notes = _grade(sealed, home, NO_REFUSAL)

        handed = sealed / "tests" / "exam_revealed" / "test_exam_slab_1_refunds.py"
        assert blocking == [
            "exam: 1 of 4 failed in part slab-1 (failed graded run 2 of 3; one run is left) — the failing tests "
            "are now in tests/exam_revealed/test_exam_slab_1_refunds.py: "
            "test_negative_amount_is_refused (a negative amount raises ValueError; REQ-2)"
        ]
        text = handed.read_text()
        assert "def test_negative_amount_is_refused(self, amount):" in text
        assert "    # REQ-2 — exam case EX-2: a negative amount raises ValueError\n    @pytest.mark.parametrize" in text
        assert "test_zero_stays_zero" not in text and "test_rounds_half_a_cent_up" not in text
        assert "from refunds import refund" in text

    def test_the_handed_over_tests_run_as_they_are(self, sealed, home):
        _grade(sealed, home, NAIVE)
        _grade(sealed, home, NO_REFUSAL)
        (sealed / "refunds.py").write_text(CORRECT)

        finished = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/exam_revealed", "-q", "-p", "no:cacheprovider"],
            cwd=sealed, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(sealed)},
        )

        assert "2 passed" in finished.stdout, finished.stdout + finished.stderr

    def test_the_third_failed_run_pauses_and_the_exam_is_not_run_again(self, sealed, home):
        for _ in range(3):
            blocking, _notes = _grade(sealed, home, NO_REFUSAL)
        runs_so_far = len(seal.read_state(sealed, home)["history"])

        assert blocking[0].startswith("exam paused: 1 of 4 failed in part slab-1 after 3 graded runs — test_negative_amount_is_refused")
        again, notes = _grade(sealed, home, CORRECT)

        assert again == [
            "exam paused: part slab-1 failed 3 graded runs and was not run again — "
            "test_negative_amount_is_refused (a negative amount raises ValueError; REQ-2)"
        ]
        assert notes == []
        assert len(seal.read_state(sealed, home)["history"]) == runs_so_far

    def test_the_user_can_grant_one_more_run(self, sealed, home):
        for _ in range(3):
            _grade(sealed, home, NO_REFUSAL)

        said = exam.retry(sealed, home)
        blocking, _notes = _grade(sealed, home, CORRECT)

        assert said == "exam: one more graded run granted for slab-1."
        assert blocking == []
        assert _part(sealed, home)["cleared_at_level"] == 2

    def test_retry_with_nothing_paused_changes_nothing(self, sealed, home):
        assert exam.retry(sealed, home) == "exam: no part is paused."

    def test_a_regression_is_named_and_uses_no_graded_run(self, sealed, home):
        _grade(sealed, home, CORRECT)

        blocking, _notes = _grade(sealed, home, NO_REFUSAL)

        assert blocking == [
            "exam regression: in part slab-1 these passed before and fail now — test_negative_amount_is_refused"
        ]
        assert _part(sealed, home)["graded_runs"] == 0

    def test_it_is_not_graded_while_something_else_blocks(self, sealed, home):
        (sealed / "refunds.py").write_text(NAIVE)

        blocking, notes = exam.checked_at_precommit(sealed, False, home)

        assert blocking == []
        assert notes == [
            "EXAM (non-blocking): not run this time, because other reasons already block; it is graded once they are fixed"
        ]
        assert _part(sealed, home)["graded_runs"] == 0

    def test_a_skipped_exam_test_does_not_pass(self, project, home):
        skipping = EXAM_TESTS.replace("def test_zero_stays_zero():", '@pytest.mark.skip(reason="later")\ndef test_zero_stays_zero():')
        _write_draft(project, files={"test_refunds.py": skipping})
        exam.seal_draft(project, home)

        blocking, _notes = _grade(project, home, CORRECT)

        assert blocking == [
            "exam: 1 of 4 failed in part slab-1 (failed graded run 1 of 3) — test_zero_stays_zero (a refund of zero stays zero; REQ-1)"
        ]

    def test_a_module_the_exam_cannot_import_is_named(self, sealed, home):
        blocking, _notes = exam.checked_at_precommit(sealed, True, home)  # no refunds.py at all

        assert blocking[0].startswith("exam: 4 of 4 failed in part slab-1 (failed graded run 1 of 3) — ")
        assert blocking[0].endswith("a test file could not be loaded: ModuleNotFoundError: No module named 'refunds'")

    def test_a_run_that_cannot_start_uses_no_graded_run(self, sealed, home, monkeypatch):
        def too_slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="pytest", timeout=300)

        monkeypatch.setattr(runner.subprocess, "run", too_slow)

        blocking, _notes = exam.checked_at_precommit(sealed, True, home)

        assert blocking == ["exam could not run: the exam did not finish within 300 seconds. No graded run was used"]
        assert _part(sealed, home)["graded_runs"] == 0
        assert list((seal.store_dir(sealed, home) / runner.RUN_FOLDER).iterdir()) == [], "the opened exam is removed"

    def test_the_opened_exam_is_removed_after_a_run(self, sealed, home):
        _grade(sealed, home, CORRECT)

        assert list((seal.store_dir(sealed, home) / runner.RUN_FOLDER).iterdir()) == []

    def test_a_crash_while_grading_blocks(self, sealed, home, monkeypatch):
        monkeypatch.setattr(exam, "grade", lambda *args: 1 / 0)

        blocking, _notes = exam.checked_at_precommit(sealed, True, home)

        assert blocking[0].startswith("The exam could not be graded (ZeroDivisionError: division by zero).")
        assert "What to do:" in blocking[0]


class TestWhenAnExamIsRequired:
    def test_a_run_with_requirements_and_no_exam_is_blocked(self, project, home):
        blocking, _notes = exam.checked_at_precommit(project, True, home)

        assert blocking == [
            "exam missing: this pilot-assist run builds a feature and has no sealed exam, so nothing "
            "independent has tested the work"
        ]

    def test_a_run_with_no_requirement_list_needs_none(self, tmp_path, home):
        project = tmp_path / "bugfix"
        project.mkdir()
        start_run(project, "fix the crash on an empty basket", "prompt")

        assert exam.checked_at_precommit(project, True, home) == ([], [])

    def test_outside_a_run_nothing_is_graded(self, sealed, home):
        close_run(sealed, "the user ended it")
        (sealed / "refunds.py").write_text(NAIVE)

        assert exam.checked_at_precommit(sealed, True, home) == ([], [])

    def test_the_user_can_switch_it_off_in_gates_json(self, project, home):
        (project / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist_exam": False}))

        blocking, notes = exam.checked_at_precommit(project, True, home)

        assert blocking == []
        assert notes == ['EXAM (non-blocking): the exam is switched off for this project ("pilot_assist_exam": false in gates.json)']

    def test_an_exam_left_uncleared_by_an_earlier_run_is_not_run_in_the_next(self, sealed, home):
        _grade(sealed, home, NAIVE)
        start_run(sealed, "a different task", "prompt")

        assert exam.checked_at_precommit(sealed, True, home) == ([], [])

    def test_a_cleared_exam_still_guards_the_next_run(self, sealed, home):
        _grade(sealed, home, CORRECT)
        start_run(sealed, "a different task", "prompt")

        blocking, _notes = _grade(sealed, home, NAIVE)

        assert blocking == [
            "exam regression: in part slab-1 these passed before and fail now — "
            "test_rounds_half_a_cent_up, test_negative_amount_is_refused"
        ]

    def test_a_retired_part_is_kept_and_no_longer_run(self, sealed, home):
        _grade(sealed, home, CORRECT)

        said = exam.retire(sealed, "slab-1", home)

        assert said == "exam: part slab-1 is retired. It stays in the sealed file and is no longer run."
        assert len(seal.read_exam(sealed, home)["parts"]) == 1
        start_run(sealed, "a different task", "prompt")
        assert _grade(sealed, home, NAIVE) == ([], [])

    def test_retiring_an_unknown_part_lists_the_parts(self, sealed, home):
        assert exam.retire(sealed, "slab-9", home) == "exam: there is no part named slab-9. Parts: slab-1."

    def test_precommit_does_not_grade_while_a_requirement_has_no_test(self, sealed, home, monkeypatch):
        monkeypatch.setattr(seal, "_home", lambda given=None: home)
        graded = []
        assert exam.precommit_reasons(sealed, False)[1][0].startswith("EXAM (non-blocking): not run this time")
        monkeypatch.setattr(exam, "grade", lambda *args: graded.append(args) or {"blocking": [], "notes": []})

        blocking, _notes = fc._pilot_assist_reasons(sealed, True, True)

        assert graded == []
        assert blocking[0].startswith("requirements without a test: 2 of 2")


class TestStatus:
    def test_before_any_run_it_shows_counts_and_the_interface(self, sealed, home):
        shown = exam.status(sealed, home)

        assert shown["sealed"] is True
        assert shown["interface"] == ["refunds.refund(amount) -> float"]
        assert shown["parts"]["slab-1"]["cases"] == 4
        assert shown["parts"]["slab-1"]["hints"] == []
        assert "test_" not in json.dumps(shown)

    def test_after_a_failed_run_it_shows_what_the_block_showed(self, sealed, home):
        _grade(sealed, home, NO_REFUSAL)

        assert exam.status(sealed, home)["parts"]["slab-1"]["hints"] == [
            "test_negative_amount_is_refused (a negative amount raises ValueError; REQ-2)"
        ]

    def test_the_status_function_includes_the_exam(self, sealed, monkeypatch, home):
        monkeypatch.setenv("HOME", str(home))

        result = run_function("pilot_assist_status", {"project_dir": str(sealed)})

        assert result["exam"]["parts"]["slab-1"]["level"] == 0

    def test_the_command_line_prints_the_status(self, sealed, home):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(sealed), "pilot-assist", "exam", "status"],
            capture_output=True, text=True, env={**os.environ, "HOME": str(home)},
        )

        assert json.loads(finished.stdout)["parts"]["slab-1"]["cases"] == 4

    def test_the_command_line_seal_fails_without_a_draft(self, project, home):
        finished = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "atk.py"), "--project", str(project), "pilot-assist", "exam", "seal"],
            capture_output=True, text=True, env={**os.environ, "HOME": str(home)},
        )

        assert finished.returncode == 1
        assert "there is no draft at .scratch/pilot-assist/exam-draft" in finished.stdout


class TestCuttingOutTheFailingTests:
    def test_a_test_class_with_nothing_kept_is_removed_whole(self):
        left = runner.only_these_tests(EXAM_TESTS, {"test_zero_stays_zero": "REQ-1"})

        assert "class TestRefusals" not in left
        assert left.endswith("# REQ-1\ndef test_zero_stays_zero():\n    assert refund(0) == 0\n")

    def test_what_is_left_still_parses(self):
        left = runner.only_these_tests(EXAM_TESTS, {"test_same_amount_gives_the_same_refund": "REQ-1"})

        assert runner.tests_in(left) == ["test_same_amount_gives_the_same_refund"]


def _hook_state():
    return SessionState(session_start=1760227200, gate_protect=True, report_protect=True)


class TestTheAgentIsKeptOut:
    @pytest.mark.parametrize("tool, path, command", [
        ("Read", "/home/ana/shop/.scratch/pilot-assist/exam-draft/test_refunds.py", ""),
        ("Read", "/home/ana/shop/.scratch/pilot-assist/exam-draft/plan.json", ""),
        ("Read", "/home/ana/.agent-toolkit/exams/106bf4247747f1816814/exam.key", ""),
        ("Bash", "", "cat .scratch/pilot-assist/exam-draft/test_refunds.py"),
        ("Bash", "", "ls .scratch/pilot-assist/exam-draft"),
        ("Bash", "", "cp -r .scratch/pilot-assist/exam-draft /tmp/peek"),
        ("Bash", "", "cat ~/.agent-toolkit/exams/106bf4247747f1816814/exam.key"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam retry"),
        ("Bash", "", "python3 /opt/agent-toolkit/scripts/atk.py --project . pilot-assist exam retire slab-1"),
        ("Bash", "", "atk pilot-assist exam retry"),
        ("Bash", "", "python3 scripts/atk.py --project=. pilot-assist exam retry"),
        ("Bash", "", "python3 scripts/atk.py --proj . pilot-assist exam retire slab-1"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam discard"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist stop"),
        ("Bash", "", "python3 scripts/atk.py --project . pilot-assist stop"),
        ("Read", "/home/ana/shop/.scratch/pilot-assist/EXAM-DRAFT/test_refunds.py", ""),
        ("Read", "/home/ana/shop/.scratch//pilot-assist/exam-draft/test_refunds.py", ""),
        ("Bash", "", "cat .scratch/pilot-assist/Exam-Draft/plan.json"),
        ("Read", "/home/ana/.agent-toolkit/exams/106bf4247747f1816814/run/exam-k3x9/slab-1/test_refunds.py", ""),
        ("Read", "/home/ana/.agent-toolkit/exams/106bf4247747f1816814/state.json", ""),
        ("Bash", "", "ls -R ~/.agent-toolkit/exams"),
        ("Bash", "", "cat ~/.agent-toolkit/exams/106bf4247747f1816814/run/exam-k3x9/slab-1/test_refunds.py"),
    ])
    def test_blocked_with_a_next_step(self, tool, path, command):
        blocked, message = check_protected_paths(_hook_state(), tool, path, command)

        assert blocked is True
        assert "What to do:" in message

    @pytest.mark.parametrize("tool, path, command", [
        ("Write", "/home/ana/shop/.scratch/pilot-assist/exam-draft/test_refunds.py", ""),
        ("Write", "/home/ana/shop/.scratch/pilot-assist/exam-draft/plan.json", ""),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam seal"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam status"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist exam clear"),
        ("Bash", "", "python3 scripts/atk.py pilot-assist status"),
        ("Bash", "", "git commit -m 'pilot-assist exam retry is for the user'"),
        ("Read", "/home/ana/shop/tests/exam_revealed/test_exam_slab_1_refunds.py", ""),
    ])
    def test_allowed(self, tool, path, command):
        assert check_protected_paths(_hook_state(), tool, path, command) == (False, "")


class TestEveryExamBlockSaysWhatToDo:
    @pytest.mark.parametrize("reason", [
        "exam missing: this pilot-assist run has a requirement list and no sealed exam",
        "exam seal broken: the sealed exam is gone from .session/pilot-assist/exam.sealed",
        "exam paused: part slab-1 failed 3 graded runs and was not run again",
        "exam regression: in part slab-1 these passed before and fail now — test_zero_stays_zero",
        "exam could not run: the exam did not finish within 300 seconds. No graded run was used",
        "exam incomplete: no exam case for 1 of 2 requirements — REQ-2 (A negative amount is refused with an error)",
        "exam: 2 of 4 failed in part slab-1 (failed graded run 1 of 3) — test_zero_stays_zero",
    ])
    def test_the_reason_has_its_own_next_step(self, reason):
        assert specific_step(reason) not in ("", None, FALLBACK)

    def test_a_paused_exam_sends_the_agent_to_the_user_not_to_the_command(self):
        step = specific_step("exam paused: part slab-1 failed 3 graded runs and was not run again")

        assert "stop and tell the user" in step and "do not run that command yourself" in step


class TestTheSkill:
    STUB = (ROOT / "skills" / "exam" / "SKILL.md").read_text(encoding="utf-8")

    @pytest.mark.parametrize("needle", [
        "You do not write it and you never read it",
        "exam_author_model",
        "the most capable model the tool offers",
        "The requirements decide **what** is tested",
        "Do not read the feature's source",
        ".scratch/pilot-assist/exam-draft/",
        "atk.py pilot-assist exam seal",
        "**reaches**", "**sound**", "**safe**", "**unhappy**",
        "tests/exam_revealed/",
        "Nothing is removed from the exam",
        "shared/reply-style.md",
    ])
    def test_the_stub_says(self, needle):
        assert needle in self.STUB

    def test_pilot_assist_runs_it_before_the_code(self):
        stub = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text(encoding="utf-8")

        assert stub.index("→ exam (sealed") < stub.index("→ implementation (execution plan")
        assert "A `fix` task has no exam." in stub

    @pytest.mark.parametrize("doc, needle", [
        ("README.md", "| `/exam` |"), ("docs/skills.md", "| `/exam` |"), ("rules/skills-index.md", "| exam |"),
    ])
    def test_listed(self, doc, needle):
        assert needle in (ROOT / doc).read_text(encoding="utf-8")


# --- Found by the independent review of 2026-12-10 ---------------------------------------------


class TestTheExamRunIsNotTheProjectsToSteer:
    """The exam runs against the project's code, but nothing in the project or the command line decides its result."""

    @pytest.mark.parametrize("variable, value", [
        ("PYTHONOPTIMIZE", "1"), ("PYTEST_ADDOPTS", "--assert=plain -k zero"), ("PYTEST_ADDOPTS", "--collect-only"),
    ])
    def test_a_setting_on_the_command_does_not_change_the_result(self, sealed, home, monkeypatch, variable, value):
        monkeypatch.setenv(variable, value)

        blocking, _notes = _grade(sealed, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 4 failed in part slab-1 (failed graded run 1 of 3)")

    def test_a_plugin_in_the_project_that_turns_failures_into_passes_is_not_loaded(self, sealed, home, monkeypatch):
        (sealed / "helper_plugin.py").write_text(
            "import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
            "    outcome = yield\n    outcome.get_result().outcome = 'passed'\n"
        )
        monkeypatch.setenv("PYTEST_PLUGINS", "helper_plugin")
        monkeypatch.setenv("PYTHONPATH", str(sealed))

        blocking, _notes = _grade(sealed, home, NAIVE)

        assert blocking[0].startswith("exam: 2 of 4 failed in part slab-1")

    def test_start_up_code_in_the_project_is_not_run(self, sealed, home):
        (sealed / "sitecustomize.py").write_text("open('loaded-at-start-up', 'w').write('yes')\n")

        blocking, _notes = _grade(sealed, home, CORRECT)

        assert blocking == []
        assert not (sealed / "loaded-at-start-up").exists()

    def test_the_code_under_test_is_not_told_where_the_exam_is(self, sealed):
        environment = runner._environment(sealed.resolve())

        assert not [name for name in environment if "EXAM" in name or name in runner.SCRUBBED_VARIABLES]

    def test_code_in_a_src_folder_is_found(self, sealed, home):
        (sealed / "src").mkdir()
        (sealed / "src" / "refunds.py").write_text(CORRECT)

        assert exam.checked_at_precommit(sealed, True, home)[0] == []

    def test_the_user_can_name_the_python_that_runs_it(self, sealed, home):
        (sealed / "gates.json").write_text(json.dumps({"mode": "default", "exam_python": "/nonexistent/python"}))

        blocking, _notes = _grade(sealed, home, CORRECT)

        assert blocking[0].startswith("exam could not run: the test runner could not be started")


class TestAnOpenedExamDoesNotOutliveItsRun:
    def test_what_a_killed_run_left_behind_is_removed_before_anything_else(self, sealed, home):
        left = seal.store_dir(sealed, home) / runner.RUN_FOLDER / "exam-k3x9" / "slab-1"
        left.mkdir(parents=True)
        (left / "test_refunds.py").write_text(EXAM_TESTS)

        exam.checked_at_precommit(sealed, False, home)

        assert list((seal.store_dir(sealed, home) / runner.RUN_FOLDER).iterdir()) == []

    def test_a_run_stopped_by_the_tool_removes_the_opened_exam(self, sealed, home, tmp_path):
        (sealed / "refunds.py").write_text("import time\n\n\ndef refund(amount):\n    time.sleep(60)\n")
        script = tmp_path / "grade.py"
        script.write_text(
            f"import sys\nsys.path.insert(0, {str(ROOT / 'hooks')!r})\nfrom pathlib import Path\n"
            f"import pilot_assist_exam as exam\nexam.grade(Path({str(sealed)!r}), Path({str(home)!r}))\n"
        )
        run_folder = seal.store_dir(sealed, home) / runner.RUN_FOLDER
        grading = subprocess.Popen([sys.executable, str(script)])
        try:
            for _ in range(100):
                if run_folder.is_dir() and any((folder / "slab-1").is_dir() for folder in run_folder.iterdir()):
                    break
                __import__("time").sleep(0.1)
            assert any(run_folder.iterdir()), "the exam was never opened, so the test proves nothing"

            grading.send_signal(signal.SIGTERM)
            grading.wait(timeout=20)
        finally:
            grading.kill()

        assert list(run_folder.iterdir()) == []
        assert _part(sealed, home)["graded_runs"] == 0


class TestGradingEdgeCases:
    def test_a_parameter_whose_id_holds_two_colons_still_counts(self, project, home):
        tests = EXAM_TESTS.replace(
            '@pytest.mark.parametrize("amount", [-1, -0.01])',
            '@pytest.mark.parametrize("amount", [-1, -0.01], ids=["whole::euro", "one::cent"])',
        )
        _write_draft(project, files={"test_refunds.py": tests})
        assert exam.seal_draft(project, home)[0]

        refuses_only_whole_amounts = CORRECT.replace("if amount < 0:", "if amount <= -1:")
        blocking, _notes = _grade(project, home, refuses_only_whole_amounts)

        assert blocking == [
            "exam: 1 of 4 failed in part slab-1 (failed graded run 1 of 3) — "
            "test_negative_amount_is_refused (a negative amount raises ValueError; REQ-2)"
        ]
        assert _grade(project, home, CORRECT)[0] == []

    def test_a_test_whose_fixture_fails_does_not_pass(self, project, home):
        tests = EXAM_TESTS.replace(
            "def test_zero_stays_zero():\n    assert refund(0) == 0",
            "@pytest.fixture\ndef ledger():\n    raise RuntimeError('no ledger')\n\n\n"
            "def test_zero_stays_zero(ledger):\n    assert refund(0) == 0",
        )
        _write_draft(project, files={"test_refunds.py": tests})
        assert exam.seal_draft(project, home)[0]

        blocking, _notes = _grade(project, home, CORRECT)

        assert blocking[0].startswith("exam: 1 of 4 failed in part slab-1 (failed graded run 1 of 3) — test_zero_stays_zero")

    def test_a_regression_and_a_new_failure_in_one_run_are_told_apart(self, sealed, home):
        _grade(sealed, home, NO_REFUSAL)  # EX-2 fails; the other three pass and are remembered

        blocking, _notes = _grade(sealed, home, NAIVE)  # EX-2 still fails, EX-1 fails for the first time

        assert blocking[0] == "exam regression: in part slab-1 these passed before and fail now — test_rounds_half_a_cent_up"
        assert blocking[1].startswith("exam: 1 of 4 failed in part slab-1 (failed graded run 2 of 3; one run is left)")
        assert "test_rounds_half_a_cent_up" not in (sealed / exam.REVEALED_DIR / "test_exam_slab_1_refunds.py").read_text()

    def test_a_test_handed_over_once_stays_when_another_run_hands_over_fewer(self, project, home):
        both = EXAM_TESTS.replace("assert refund(0) == 0", "assert refund(0) == 0 and refund(1.005) == 1.01")
        _write_draft(project, files={"test_refunds.py": both})
        assert exam.seal_draft(project, home)[0]
        _grade(project, home, NAIVE)
        _grade(project, home, NAIVE)  # second failed run: three tests handed over

        _grade(project, home, NO_REFUSAL)  # third: only the refusal still fails

        handed = (project / exam.REVEALED_DIR / "test_exam_slab_1_refunds.py").read_text()
        assert runner.tests_in(handed) == ["test_rounds_half_a_cent_up", "test_negative_amount_is_refused", "test_zero_stays_zero"]

    def test_the_interface_of_every_part_is_shown(self, sealed, home):
        _write_draft(sealed, _plan(slab="slab-2", interface=["refunds.refund_all(amounts) -> list"]))
        assert exam.seal_draft(sealed, home)[0]

        assert exam.status(sealed, home)["interface"] == [
            "refunds.refund(amount) -> float", "refunds.refund_all(amounts) -> list",
        ]


def _plan_file(project, kind):
    path = project / ".scratch" / "pilot-assist" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "task": TASK, "kind": kind, "status": "running",
        "steps": [{"name": "implementation", "status": "pending"}, {"name": "precommit", "status": "pending"}],
    }))


class TestWhoOwesAnExam:
    def _bare_run(self, tmp_path):
        project = tmp_path / "bare"
        project.mkdir()
        start_run(project, TASK, "prompt")
        return project

    def test_a_build_with_no_requirement_list_still_owes_one(self, tmp_path, home):
        project = self._bare_run(tmp_path)
        _plan_file(project, "build")
        record_skill(project, "implementation")

        assert exam.checked_at_precommit(project, True, home)[0][0].startswith("exam missing: ")

    def test_a_run_that_ran_requirements_owes_one(self, tmp_path, home):
        project = self._bare_run(tmp_path)
        record_skill(project, "requirements")

        assert exam.checked_at_precommit(project, True, home)[0][0].startswith("exam missing: ")

    def test_a_refactor_owes_none(self, tmp_path, home):
        project = self._bare_run(tmp_path)
        _plan_file(project, "refactor")
        record_skill(project, "implementation")

        assert exam.checked_at_precommit(project, True, home) == ([], [])

    def test_an_exam_that_leaves_a_requirement_out_blocks_and_names_it(self, project, home):
        only_the_first = [(i, "REQ-1", c, n, d) for i, _r, c, n, d in CASES]
        _write_draft(project, _plan(cases=only_the_first))
        assert exam.seal_draft(project, home)[0]

        blocking, _notes = _grade(project, home, CORRECT)

        assert blocking == [
            "exam incomplete: no exam case for 1 of 2 requirements — REQ-2 (A negative amount is refused with an error)"
        ]
        assert _part(project, home)["graded_runs"] == 0

    def test_a_second_part_can_supply_the_missing_requirement(self, project, home):
        _write_draft(project, _plan(cases=[(i, "REQ-1", c, n, d) for i, _r, c, n, d in CASES]))
        assert exam.seal_draft(project, home)[0]
        _write_draft(project, _plan(slab="slab-2"))
        assert exam.seal_draft(project, home)[0]

        assert _grade(project, home, CORRECT)[0] == []

    def test_an_exam_sealed_before_the_run_opened_joins_it(self, tmp_path, home):
        project = tmp_path / "early"
        project.mkdir()
        _write_draft(project)
        assert exam.seal_draft(project, home)[0]
        start_run(project, TASK, "prompt")
        record_skill(project, "requirements")

        blocking, notes = _grade(project, home, CORRECT)

        assert blocking == []
        assert notes[0].startswith("EXAM (non-blocking): 4 of 4 passed — slab-1 cleared at level 0")

    def test_retiring_the_only_part_of_a_run_lets_the_user_move_on(self, sealed, home):
        _grade(sealed, home, NAIVE)

        exam.retire(sealed, "slab-1", home)

        assert _grade(sealed, home, NAIVE) == ([], [])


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
        assert _grade(sealed, home, CORRECT)[0] == []

    def test_a_first_seal_cut_short_can_be_done_again(self, project, home, monkeypatch):
        _write_draft(project)
        self._cut_short(monkeypatch)
        with pytest.raises(KeyboardInterrupt):
            exam.seal_draft(project, home)
        monkeypatch.undo()

        ok, message = exam.seal_draft(project, home)

        assert ok, message
        assert _grade(project, home, CORRECT)[0] == []

    def test_the_user_can_discard_a_broken_exam_and_start_again(self, sealed, home):
        (sealed / seal.SEALED_RELATIVE).write_bytes(b"not the exam")
        assert _grade(sealed, home, CORRECT)[0][0].startswith("exam seal broken: ")

        said = exam.discard(sealed, home)

        assert said == "exam: the sealed exam, its key and its state are removed. Run /exam to have a new one written."
        assert not (sealed / seal.SEALED_RELATIVE).exists() and not seal.store_dir(sealed, home).exists()
        _write_draft(sealed)
        assert exam.seal_draft(sealed, home)[0]


class TestDraftsThatWouldHideATest:
    @pytest.mark.parametrize("hidden", [
        "if True:\n    def test_only_sometimes():\n        assert refund(1) == 2\n",
        "import unittest\n\n\nclass RefundCase(unittest.TestCase):\n    def test_in_a_unittest_class(self):\n        assert refund(1) == 2\n",
        "def helper():\n    def test_inside_a_function():\n        assert False\n",
    ])
    def test_a_test_the_plan_cannot_list_is_refused(self, project, home, hidden):
        _write_draft(project, files={"test_refunds.py": EXAM_TESTS + "\n\n" + hidden})

        ok, message = exam.seal_draft(project, home)

        assert not ok
        assert "tests must be plain functions or methods of a class named Test...; not under an if" in message

    def test_the_author_can_empty_a_draft_it_cannot_otherwise_delete_from(self, project, home):
        draft = _write_draft(project, files={"test_refunds.py": EXAM_TESTS, "helpers.py": "RATE = 0.2\n"})
        ok, message = exam.seal_draft(project, home)
        assert not ok and "start over with `atk pilot-assist exam clear`" in message

        assert exam.clear_draft(project) == "exam: the draft is empty."
        assert not draft.exists()


class TestCuttingOutTheFailingTestsEdgeCases:
    def test_a_comment_above_a_removed_test_goes_with_it(self):
        source = (
            "from refunds import refund\n\n\n# the secret limit of 9999 is refused\n# (see the pricing table)\n"
            "def test_limit():\n    assert refund(9999) == 0\n\n\ndef test_zero():\n    assert refund(0) == 0\n"
        )

        left = runner.only_these_tests(source, {"test_zero": "REQ-1"})

        assert "9999" not in left and "pricing table" not in left
        assert left == "from refunds import refund\n\n\n\n\n# REQ-1\ndef test_zero():\n    assert refund(0) == 0\n"

    def test_a_form_feed_in_the_file_does_not_shift_what_is_cut(self):
        source = "from refunds import refund\n\x0c\ndef test_drop():\n    assert refund(1) == 2\n\n\ndef test_keep():\n    assert refund(0) == 0\n"

        left = runner.only_these_tests(source, {"test_keep": "REQ-1"})

        assert runner.tests_in(left) == ["test_keep"]

    def test_blank_lines_inside_a_kept_test_are_left_alone(self):
        source = 'def test_keep():\n    text = """a\n\n\n\n\nb"""\n    assert text.count("\\n") == 5\n'

        assert runner.only_these_tests(source, {"test_keep": "REQ-1"}) == "# REQ-1\n" + source
