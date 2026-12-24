"""Where the parts of /pilot-assist meet: the whole precommit, a second task, a finished run, a resumed one.

Each part has its own tests. These drive the real ``finalize_precommit`` and the real hook functions, because the
faults they guard against were never in one part: a check that ran after what it reads was deleted, a pass left
over from before, a second task judged by the first one's tests.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import finalize_checks as fc  # noqa: E402
import finalize_report as fr  # noqa: E402
import gate_cleanup  # noqa: E402
import gate_integrity  # noqa: E402
import pilot_assist_record as work_record  # noqa: E402
import pilot_assist_requirements as requirements  # noqa: E402
import pilot_assist_test_check as test_check  # noqa: E402
from finalize_checks import CheckResult  # noqa: E402
from next_steps import with_next_step  # noqa: E402

FINDINGS = {
    "skill": "precommit", "slug": "calculator", "instructions": {"addressed": 1, "total": 1, "items": []},
    "rules": {"violations": 0, "items": []}, "readme": {"passed": True, "details": "3 claims validated"},
    "tests_meaningful": {"result": "verified", "evidence": "asserts outcomes"},
    "app_verification": {"status": "done", "notes": "ran 7 / 2"}, "summary": "All clear.",
}
DIVIDE = "def divide(left, right):\n    return left / right\n"
TEST_DIVIDE = "from calc import divide\n\n\ndef test_divide():\n    # REQ-1\n    # REQ-2\n    assert divide(8, 2) == 4\n"


def _git(project, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com", *args],
        cwd=str(project), check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = tmp_path / "calculator"
    (project / "tests").mkdir(parents=True)
    (project / ".scratch" / "pilot-assist").mkdir(parents=True)
    (project / "calc.py").write_text("def add(left, right):\n    return left + right\n")
    (project / "tests" / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    (project / ".gitignore").write_text(".scratch/\n.session/\n.gates/\nreports/\npilot-assist-logs/\n")
    (project / "gates.json").write_text(json.dumps({"mode": "default", "test_command": "true", "pilot_assist_test_check": False, "pilot_assist_learning": False}))
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "calculator with add")
    monkeypatch.chdir(project)
    return project


def _list(project, *rows):
    (project / ".scratch" / "pilot-assist" / "requirements.json").write_text(json.dumps(
        {"feature": "calculator", "requirements": [{"id": key, "text": text} for key, text in rows]}
    ))


def _plan(project, *slabs, **more):
    (project / ".scratch" / "execution-plan.json").write_text(json.dumps({"feature": "calculator", "slabs": [
        {"name": name, "build_role": "backend", "review_roles": ["qa"], "skills": ["precommit"], "requirements": named, **more}
        for name, named in slabs
    ]}))


def _state(project, status, **more):
    path = project / ".scratch" / "pilot-assist" / "state.json"
    path.write_text(json.dumps({"task": "add division", "kind": "build", "status": status,
                                "steps": [{"name": "commit", "status": "done"}], **more}))


def _precommit(project, capsys, tests_pass=True):
    folder = project / ".scratch" / "precommit_calculator"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings.json").write_text(json.dumps(FINDINGS))
    _git(project, "add", "-A")
    capsys.readouterr()
    with patch.object(fc, "detect_and_run_tests", return_value=CheckResult("tests", tests_pass, "ran")), \
            patch.object(fc, "detect_and_run_lint", return_value=CheckResult("lint", True, "clean")), \
            patch.object(fc, "_check_session_audit", return_value={"available": True, "skills_invoked": ["precommit"], "warnings": []}), \
            patch.object(fc, "_get_session_action_audit", return_value={"available": False}), \
            patch("finalize_precommit._check_test_plans", return_value={"blocked": False, "reasons": [], "plans": []}):
        fr.finalize_precommit(project, folder / "findings.json")
    result = json.loads(capsys.readouterr().out)
    blocking = [reason for reason in result["blocking_reasons"] if "(non-blocking" not in reason]
    return result["ready_to_commit"], blocking


def _build_divide(project):
    (project / "calc.py").write_text("def add(left, right):\n    return left + right\n\n\n" + DIVIDE)
    (project / "tests" / "test_divide.py").write_text(TEST_DIVIDE)
    (project / ".scratch" / "test-plan_divide.json").write_text("{}")


def _commit_through_the_gate(project, message):
    gate_integrity.note_commit_attempt(project)
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", message)
    gate_cleanup.run_gate_cleanup(json.dumps({"tool_name": "Bash", "tool_input": {"command": f"git commit -m '{message}'"}}), project)


class TestThePlanIsReadBeforeItIsRemoved:
    def test_a_plan_with_a_gap_blocks_the_very_first_precommit(self, project, capsys):
        work_record.start_run(project, "add division", "prompt")
        _list(project, ("REQ-1", "Divide two numbers"), ("REQ-2", "Dividing by zero is refused"))
        _build_divide(project)
        _plan(project, ("division", []))

        ready, blocking = _precommit(project, capsys)

        assert not ready
        assert any(reason.startswith("plan gap: 2 of 2 requirements are built by no slab") for reason in blocking)

    def test_a_blocked_precommit_leaves_the_plan_where_it_is(self, project, capsys):
        work_record.start_run(project, "add division", "prompt")
        _list(project, ("REQ-1", "Divide two numbers"), ("REQ-2", "Dividing by zero is refused"))
        _build_divide(project)
        _plan(project, ("division", ["REQ-1", "REQ-2"]))
        (project / ".scratch" / "pilot-assist" / "exam-choice.json").write_text(
            json.dumps({"wanted": True, "workflows": [{"id": "WF-1", "name": "Divide two numbers"}]}))

        ready, blocking = _precommit(project, capsys)

        assert not ready and len(blocking) == 1 and blocking[0].startswith("exam missing")
        assert (project / ".scratch" / "execution-plan.json").is_file()

    def test_a_green_precommit_removes_it_and_a_second_one_before_the_commit_asks_for_neither_plan(self, project, capsys):
        _build_divide(project)
        _plan(project, ("division", ["REQ-1"]))
        stamps = project / ".gates" / "stamps"
        stamps.mkdir(parents=True)
        (stamps / "implementation").write_text(json.dumps({"skill": "implementation", "source": "hook"}))
        assert _precommit(project, capsys) == (True, [])
        assert not (project / ".scratch" / "execution-plan.json").exists()
        (project / ".scratch" / "test-plan_divide.json").unlink()  # what the clean-up of a green precommit does

        assert _precommit(project, capsys) == (True, [])

    def test_after_the_next_commit_the_plans_are_asked_for_again(self, project, capsys):
        _build_divide(project)
        assert _precommit(project, capsys) == (True, [])
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "division")
        (project / ".scratch" / "test-plan_divide.json").unlink()
        (project / "calc.py").write_text("def add(left, right):\n    return right + left\n\n\n" + DIVIDE)

        ready, blocking = _precommit(project, capsys)

        assert not ready and blocking[0].startswith("test plan required")

    def test_a_skill_run_in_an_earlier_session_of_the_same_run_counts_for_the_plan(self, project, capsys):
        work_record.start_run(project, "add division", "prompt")
        work_record.record_skill(project, "implementation")
        _list(project, ("REQ-1", "Divide two numbers"), ("REQ-2", "Dividing by zero is refused"))
        _build_divide(project)
        _plan(project, ("division", ["REQ-1", "REQ-2"]), skills=["implementation", "precommit"])

        assert _precommit(project, capsys) == (True, [])


class TestAPassDoesNotOutliveARedPrecommit:
    def test_a_red_precommit_takes_the_earlier_pass_away(self, project, capsys):
        _build_divide(project)
        assert _precommit(project, capsys)[0]
        assert (project / ".gates" / "precommit-passed").is_file()

        assert not _precommit(project, capsys, tests_pass=False)[0]

        assert not (project / ".gates" / "precommit-passed").exists()

    def test_findings_that_cannot_be_read_take_it_away_too(self, project, capsys):
        _build_divide(project)
        assert _precommit(project, capsys)[0]
        bad = project / ".scratch" / "precommit_calculator" / "findings.json"
        bad.write_text("{not json")

        with pytest.raises(SystemExit):
            fr.finalize_precommit(project, bad)

        assert not (project / ".gates" / "precommit-passed").exists()


class TestASecondTaskIsJudgedByItsOwnTests:
    def _first_task_done(self, project):
        work_record.start_run(project, "add division", "prompt")
        _list(project, ("REQ-1", "Divide two numbers"), ("REQ-2", "Dividing by zero is refused"))
        requirements.sync(project)
        _build_divide(project)
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "division")
        work_record.close_run(project, "done")

    def test_tags_from_before_the_run_do_not_cover_a_new_requirement_with_the_same_number(self, project):
        self._first_task_done(project)
        work_record.start_run(project, "add power", "prompt")
        _list(project, ("REQ-1", "Raise a number to a power"), ("REQ-2", "A negative exponent is refused"))

        blocking, _notes = requirements.precommit_reasons(project)

        assert len(blocking) == 1
        assert blocking[0].startswith("requirements without a test: 2 of 2")
        assert "REQ-1 is already used by tests from before this run (tests/test_divide.py::test_divide)" in blocking[0]
        assert "the next free number is REQ-3" in blocking[0]
        assert "REQ-3" not in with_next_step(blocking[0]).split("What to do:")[1] and "next free number" in with_next_step(blocking[0])

    def test_a_new_test_with_the_same_number_covers_it(self, project):
        self._first_task_done(project)
        work_record.start_run(project, "add power", "prompt")
        _list(project, ("REQ-1", "Raise a number to a power"))
        (project / "tests" / "test_power.py").write_text("def test_power():\n    # REQ-1\n    assert 2 ** 3 == 8\n")

        assert requirements.compare(project)["covered"] == {"REQ-1": ["tests/test_power.py::test_power"]}

    def test_the_same_requirement_carried_on_in_a_new_run_keeps_its_test(self, project):
        self._first_task_done(project)
        work_record.start_run(project, "finish division", "prompt")
        _list(project, ("REQ-1", "Divide two numbers"))

        assert requirements.compare(project)["covered"] == {"REQ-1": ["tests/test_divide.py::test_divide"]}

    def test_a_test_committed_during_the_run_counts(self, project):
        work_record.start_run(project, "add division", "prompt")
        _list(project, ("REQ-1", "Divide two numbers"), ("REQ-2", "Dividing by zero is refused"))
        _build_divide(project)
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "division")

        assert sorted(requirements.compare(project)["covered"]) == ["REQ-1", "REQ-2"]

    def test_in_another_language_a_shifted_line_is_still_the_same_old_test(self, project):
        old = "test('divides', () => {\n  // REQ-1\n  expect(divide(8, 2)).toBe(4)\n})\n"
        (project / "tests" / "divide.test.js").write_text(old)
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "js")
        work_record.start_run(project, "add power", "prompt")
        _list(project, ("REQ-1", "Raise a number to a power"))
        (project / "tests" / "divide.test.js").write_text("// a remark\n\n" + old)
        assert requirements.compare(project)["covered"] == {}

        (project / "tests" / "divide.test.js").write_text(old + "\ntest('power', () => {\n  // REQ-1\n  expect(power(2, 3)).toBe(8)\n})\n")

        assert requirements.compare(project)["covered"] == {"REQ-1": ["tests/divide.test.js:7"]}


class TestAFinishedRunIsOver:
    def _committed_run(self, project, status="running"):
        work_record.start_run(project, "add division", "prompt")
        _state(project, status, steps=[{"name": "commit", "status": "pending"}])
        gate_integrity.ensure_baseline(project)
        for name, text in (("calc.py", DIVIDE), ("tests/test_calc.py", TEST_DIVIDE)):
            (project / name).write_text(text)
            gate_integrity.record_seen_file(project, str(project / name))
            work_record.record_edit(project, str(project / name))
        _commit_through_the_gate(project, "division")

    def test_marking_the_plan_complete_after_a_gated_commit_ends_the_run(self, project):
        self._committed_run(project)
        assert work_record.run_is_open(project)

        _state(project, "complete")
        work_record.record_edit(project, str(project / ".scratch" / "pilot-assist" / "state.json"))

        assert not work_record.run_is_open(project)
        assert work_record.summary(project)["run"]["status"] == "closed"

    def test_the_same_task_typed_again_is_then_a_new_run(self, project):
        self._committed_run(project)
        _state(project, "complete")
        work_record.handle_prompt(project, "/pilot-assist add division")

        assert work_record._read_run(project)["number"] == 2 and work_record.run_is_open(project)

    def test_complete_with_no_gated_commit_or_with_later_source_edits_does_not_end_it(self, project):
        work_record.start_run(project, "add division", "prompt")
        _state(project, "complete")
        assert work_record.run_is_open(project)
        self._committed_run(project)
        work_record.record_edit(project, str(project / "calc.py"))
        _state(project, "complete")

        assert work_record.run_is_open(project)

    def test_the_agents_own_notes_are_not_recorded_as_source_files(self, project):
        work_record.start_run(project, "add division", "prompt")
        work_record.record_edit(project, str(project / ".scratch" / "execution-plan.json"))
        work_record.record_edit(project, str(project / "calc.py"))

        assert work_record.summary(project)["source_files_edited"] == ["calc.py"]


class TestResumingIsNotANewTask:
    @pytest.mark.parametrize("words", ["resume", "resume: read HANDOFF.md if it is there and carry on", "Resume"])
    def test_resume_keeps_the_open_run(self, project, words):
        work_record.start_run(project, "add division", "prompt")

        work_record.handle_prompt(project, f"/pilot-assist {words}")

        assert (work_record._read_run(project)["number"], work_record._read_run(project)["task"]) == (1, "add division")

    def test_resume_with_no_open_run_takes_the_task_from_the_plan(self, project):
        _state(project, "running", steps=[{"name": "implementation", "status": "pending"}])

        work_record.handle_prompt(project, "/pilot-assist resume")

        assert work_record._read_run(project)["task"] == "add division"

    def test_a_task_that_begins_with_the_word_is_a_task(self, project):
        work_record.handle_prompt(project, "/pilot-assist resume uploads after a lost connection")

        assert work_record._read_run(project)["task"] == "resume uploads after a lost connection"


class TestAKilledTestCheckIsPutBackFirst:
    def test_the_broken_line_is_restored_before_anything_is_judged(self, project, capsys):
        _build_divide(project)
        good = (project / "calc.py").read_bytes()
        broken = good.replace(b"left + right", b"left - right")
        test_check._write_note(project / test_check.RESTORE_RELATIVE, "calc.py", good, broken, time.time())
        (project / "calc.py").write_bytes(broken)
        seen = []

        with patch.object(fc, "_run_mechanical", side_effect=lambda *_: seen.append((project / "calc.py").read_bytes()) or (
                CheckResult("tests", True, "ran"), CheckResult("lint", True, "clean"))):
            _precommit(project, capsys)

        assert seen == [good]


class TestARenamedParameterIsNotANewFunction:
    def test_a_function_whose_line_only_changed_needs_no_new_test(self):
        from compliance_diff import check_diff_for_untested_functions

        diff = (
            "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n"
            "-def add(a, b):\n-    return a + b\n+def add(left, right):\n+    return left + right\n+def divide(left, right):\n+    return left / right\n"
        )

        assert check_diff_for_untested_functions(diff) == ["calc.py: new function 'divide' has no corresponding test"]


class TestThePluginRegistersTheHooksTheInstallerDoes:
    def _registered(self, settings):
        found = set()
        for event, entries in settings["hooks"].items():
            for entry in entries:
                for hook in entry["hooks"]:
                    script = hook["command"].replace('"', "").rsplit("/", 1)[-1]
                    if not script.startswith("update.sh"):  # updates the clone; a plugin is updated by the host
                        found.add((event, script))
        return found

    def test_every_hook_the_installer_registers_is_in_the_plugin(self, tmp_path):
        import shutil

        if not shutil.which("jq"):
            pytest.skip("install.sh needs jq to register hooks")
        home, project = tmp_path / "home", tmp_path / "project"
        home.mkdir()
        project.mkdir()
        env = {key: value for key, value in os.environ.items() if key != "AGENT_TOOLKIT_DEV"}
        done = subprocess.run(["bash", str(ROOT / "install.sh")], cwd=str(project), env={**env, "HOME": str(home)},
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        installed = json.loads((home / ".claude" / "settings.json").read_text())

        missing = self._registered(installed) - self._registered(json.loads((ROOT / "hooks" / "hooks.json").read_text()))

        assert done.returncode == 0, done.stderr
        assert ("PostToolUse", "session_monitor.py") in self._registered(installed)
        assert missing == set()


class TestTheRunsOwnFilesStayOutOfTheCommit:
    def test_git_add_all_leaves_the_run_record_out_in_a_project_that_does_not_ignore_it(self, project):
        (project / ".gitignore").unlink()
        work_record.start_run(project, "add division", "prompt")

        _git(project, "add", "-A")

        assert [name for name in _git(project, "diff", "--cached", "--name-only").splitlines() if name.startswith(".session")] == []


class TestTheUserIsNotAskedAboutAnExamForWorkTakenOffTheList:
    def test_a_list_whose_every_requirement_was_removed_builds_no_feature(self, project):
        import pilot_assist_exam as exam

        work_record.start_run(project, "tidy up", "prompt")
        _list(project, ("REQ-1", "Divide two numbers"))
        requirements.sync(project)
        assert exam._builds_a_feature(project)
        _list(project)
        requirements.sync(project)

        assert not exam._builds_a_feature(project)


class TestArithmeticIsBrokenToo:
    @pytest.mark.parametrize("line, becomes", [("    return left / right", "    return left * right"), ("    return base ** exponent", "    return base * exponent")])
    def test_division_and_power(self, line, becomes):
        assert [found[2] for found in test_check.breaks_of("calc.py", 1, line)] == [becomes]


class TestTheSkillsSayWhatTheCodeDoes:
    """Texts an honest agent followed to the letter and was then blocked for."""

    def _text(self, *parts):
        return " ".join(ROOT.joinpath("skills", *parts).read_text().split())

    def test_the_plan_of_a_run_lists_only_skills_due_before_the_commit(self):
        assert "In a `/pilot-assist` run write `\"skills\": [\"precommit\"]`" in self._text("implementation", "modules", "workflow.md")

    def test_a_run_builds_every_slab_and_then_makes_one_commit(self):
        assert "one commit, after the last slab" in self._text("implementation", "modules", "workflow.md")
        assert "one commit, after the last slab" in self._text("pilot-assist", "SKILL.md")

    def test_a_fix_writes_a_test_plan_before_the_code(self):
        assert ".scratch/test-plan_<slug>.json" in self._text("pilot-assist", "SKILL.md").split("| fix |")[1].split("| refactor |")[0]
        assert ".scratch/test-plan_<slug>.json" in self._text("debug_tool", "SKILL.md")

    def test_new_requirements_are_numbered_on_from_the_tests_that_are_there(self):
        assert "next_free_requirement" in self._text("pilot-assist", "SKILL.md")

    def test_the_exam_question_is_not_said_to_block(self):
        assert "blocks until it is answered" not in self._text("requirements", "SKILL.md")

    def test_the_time_limit_a_precommit_needs_is_named(self):
        assert "600000" in self._text("pilot-assist", "SKILL.md")

    def test_every_hard_rule_stands_under_hard_rules(self):
        rules = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text().split("## Hard rules")[1].split("\n## ")[0]
        assert [line.split(".")[0] for line in rules.splitlines() if line[:1].isdigit()] == [str(number) for number in range(1, 10)]

    def test_the_status_gives_the_next_free_requirement(self, project):
        from skill_pull import run_function

        _build_divide(project)
        work_record.start_run(project, "add power", "prompt")

        assert json.loads(json.dumps(run_function("pilot_assist_status", {"project_dir": str(project)})))["next_free_requirement"] == "REQ-3"
