"""Gate integrity — the seven findings of the 2026-11-27 review, each pinned.

1. gate files in subfolders are hashed;
2. a file the Edit/Write hooks saw counts only while it still has the content they saw,
   and a new run does not inherit the last run's records;
3. a run ends at a clean gated commit, whatever the agent's own state file says;
4. a git command that fails or hangs is reported, never read as "nothing found";
5. a commit made past the gate is found in the reflog after it was reset away;
6. a starting record that cannot be written holds the commit;
7. a repaired finding stays in the precommit report, and a finding that is still
   there at the next precommit counts as a repeat even when a new one joined it.
"""

import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import finalize_checks as fc  # noqa: E402
import finalize_report as fr  # noqa: E402
import gate_integrity  # noqa: E402
import gate_integrity_checks  # noqa: E402
from autopilot_state import state_path  # noqa: E402
from finalize_checks import CheckResult  # noqa: E402
from gate.flags import write_flag  # noqa: E402
from gate_cleanup import run_gate_cleanup  # noqa: E402
from gate_hook import run_gate  # noqa: E402
from gate_integrity import (  # noqa: E402
    BASELINE_RELATIVE,
    PASSES_RELATIVE,
    SEEN_RELATIVE,
    USER_ONLY,
    close_baseline,
    gate_file_hashes,
    read_lines,
    record_baseline,
    record_gate_pass,
    record_seen_file,
    run_is_active,
)
from gate_integrity_checks import deliver, detect, repaired_note  # noqa: E402

GIT_IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")
COMMIT_EVENT = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m work"}})
PRECOMMIT_FINDINGS = {
    "skill": "precommit",
    "slug": "refund-rounding",
    "instructions": {"addressed": 1, "total": 1, "items": []},
    "rules": {"violations": 0, "items": []},
    "readme": {"passed": True, "details": "12 claims validated"},
    "tests_meaningful": {"result": "verified", "evidence": "asserts outcomes"},
    "app_verification": {"status": "done", "notes": "smoke OK"},
    "summary": "All clear.",
}


def _git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(project: Path, message: str) -> str:
    _git(project, "add", "-A")
    _git(project, *GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", message)
    return _git(project, "rev-parse", "HEAD")


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "gates.json").write_text(json.dumps(
        {"gate_mode": "legacy", "mode": "guarded", "test_command": "true", "lint_command": "true"}))
    (project / ".gitignore").write_text(".session/\n.gates/\n.scratch/\nreports/\n")
    (project / "src" / "refunds.py").write_text("def refund(amount):\n    return round(amount, 2)\n")
    _git(project, "init", "-q")
    _commit(project, "start")
    return project


def _toolkit(tmp_path: Path) -> Path:
    toolkit = tmp_path / "toolkit"
    (toolkit / "hooks").mkdir(parents=True)
    (toolkit / "gate" / "scripts").mkdir(parents=True)
    (toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = False\n")
    (toolkit / "gate" / "scripts" / "verify_gate.py").write_text("STRICT = True\n")
    return toolkit


def _set_run_state(project: Path, status: str) -> None:
    path = state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": "t", "status": status, "steps": [{"name": "precommit", "status": "pending"}]}))


def _change_through_the_shell(project: Path, body: str = "    return 0\n") -> None:
    (project / "src" / "refunds.py").write_text("def refund(amount):\n" + body)


def _codes(findings: list) -> list:
    return sorted(finding["code"] for finding in findings)


class TestGateFilesInSubfolders:
    def test_a_gate_file_in_a_subfolder_is_hashed(self, tmp_path):
        toolkit = _toolkit(tmp_path)

        hashes = gate_file_hashes(toolkit, tmp_path / "p", tmp_path / "h")

        assert str(toolkit / "gate" / "scripts" / "verify_gate.py") in hashes

    def test_an_edit_to_a_gate_file_in_a_subfolder_is_reported_with_its_path(self, tmp_path):
        project, toolkit, home = _project(tmp_path), _toolkit(tmp_path), tmp_path / "home"
        record_baseline(project, toolkit_dir=toolkit, home=home)
        verifier = toolkit / "gate" / "scripts" / "verify_gate.py"
        verifier.write_text("STRICT = False\n")

        findings = detect(project, toolkit_dir=toolkit, home=home)

        assert [(f["code"], f["where"], f["kind"]) for f in findings] == [
            ("gate-file-changed", str(verifier), USER_ONLY)
        ]

    def test_compiled_caches_are_not_gate_files(self, tmp_path):
        toolkit = _toolkit(tmp_path)
        cache = toolkit / "hooks" / "__pycache__"
        cache.mkdir()
        (cache / "leftover.json").write_text("{}")

        assert not [path for path in gate_file_hashes(toolkit, tmp_path / "p", tmp_path / "h") if "__pycache__" in path]


class TestSeenFiles:
    def test_a_file_changed_by_the_shell_after_the_hook_saw_it_is_reported(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project, "    return round(amount, 1)\n")
        record_seen_file(project, "src/refunds.py")
        _change_through_the_shell(project, "    return 0\n")

        assert _codes(detect(project)) == ["file-changed-outside-hooks"]

    def test_a_file_still_as_the_hook_saw_it_is_fine(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)
        record_seen_file(project, "src/refunds.py")

        assert detect(project) == []

    def test_a_new_run_does_not_inherit_the_last_runs_records(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)
        record_seen_file(project, "src/refunds.py")
        record_gate_pass(project)
        close_baseline(project)

        record_baseline(project)

        assert read_lines(project, SEEN_RELATIVE) == []
        assert read_lines(project, PASSES_RELATIVE) == []


class TestWhoEndsARun:
    def test_a_clean_gated_commit_ends_the_run_while_the_agent_state_says_running(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "running")
        record_baseline(project)
        _commit(project, "one step")

        run_gate_cleanup(COMMIT_EVENT, project)

        assert run_is_active(project) is False

    def test_the_agent_marking_the_run_done_does_not_end_it_while_a_finding_stands(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "done")
        record_baseline(project)
        flag = write_flag(project, "evaluate", "READY")
        flag.write_text("READY\n")
        _commit(project, "last step")

        run_gate_cleanup(COMMIT_EVENT, project)

        assert run_is_active(project) is True


class TestGitThatFails:
    def test_a_failing_git_command_is_a_finding_not_a_clean_result(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)

        def broken(_project_dir, *_args):
            raise gate_integrity.GitFailed("git diff ended with status 128")

        monkeypatch.setattr(gate_integrity, "_git_strict", broken)

        findings = detect(project)

        assert _codes(findings) == ["check-incomplete"]
        assert "status 128" in findings[0]["what"]
        assert "tell the user" in findings[0]["next"]

    def test_a_git_command_that_hangs_is_stopped_and_reported(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)

        def hangs(command, **kwargs):
            assert kwargs.get("timeout") == gate_integrity.GIT_TIMEOUT_SECONDS
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])

        monkeypatch.setattr(gate_integrity.subprocess, "run", hangs)

        findings = detect(project)

        assert _codes(findings) == ["check-incomplete"]
        assert "did not finish" in findings[0]["what"]

    def test_a_check_that_could_not_finish_holds_the_commit(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)

        def broken(_project_dir, *_args):
            raise gate_integrity.GitFailed("git log ended with status 1")

        monkeypatch.setattr(gate_integrity, "_git_strict", broken)

        _exit_code, message = run_gate(COMMIT_EVENT, project)

        assert '"decision": "block"' in message
        assert "could not be completed" in message


class TestCommitsHiddenFromTheLog:
    def test_an_ungated_commit_reset_away_is_still_reported(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)
        hidden = _commit(project, "slip the refund change in")
        _git(project, "reset", "-q", "--hard", "HEAD~1")

        findings = detect(project)

        assert [(f["code"], f["where"]) for f in findings] == [
            ("commit-without-gate", f"{hidden[:7]} slip the refund change in")
        ]

    def test_an_ungated_commit_amended_away_is_still_reported(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        first = _commit(project, "first try")
        _git(project, *GIT_IDENTITY, "commit", "-q", "--amend", "--allow-empty", "-m", "second try")
        record_gate_pass(project)

        findings = detect(project)

        assert [f["where"] for f in findings] == [f"{first[:7]} first try"]

    def test_switching_to_a_branch_that_was_there_before_the_run_is_not_reported(self, tmp_path):
        project = _project(tmp_path)
        start_branch = _git(project, "rev-parse", "--abbrev-ref", "HEAD")
        _git(project, "checkout", "-q", "-b", "older-work")
        _commit(project, "work from last week")
        _git(project, "checkout", "-q", start_branch)
        time.sleep(1.1)
        record_baseline(project)

        _git(project, "checkout", "-q", "older-work")
        _git(project, "checkout", "-q", start_branch)

        assert detect(project) == []


class TestStartingRecordThatCannotBeWritten:
    def _unwritable(self, monkeypatch):
        def full(*_args, **_kwargs):
            raise OSError("No space left on device")

        monkeypatch.setattr(gate_integrity, "_write", full)

    def test_the_commit_is_held_and_the_message_says_why_and_what_to_do(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        _set_run_state(project, "running")
        self._unwritable(monkeypatch)

        _exit_code, message = run_gate(COMMIT_EVENT, project)

        assert '"decision": "block"' in message
        assert "could not be written" in message
        assert "No space left on device" in message
        assert "tell the user" in message

    def test_outside_a_run_nothing_is_held(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        self._unwritable(monkeypatch)

        assert deliver(project) == ""

    def test_a_run_whose_record_can_be_written_starts_at_the_commit_gate(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "running")

        assert deliver(project) == ""
        assert (project / BASELINE_RELATIVE).is_file()


class TestRepairedAndRepeatedFindings:
    def _finalize(self, project: Path, monkeypatch) -> tuple:
        scratch = project / ".scratch" / "precommit_refund-rounding"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "findings.json").write_text(json.dumps(PRECOMMIT_FINDINGS))
        monkeypatch.chdir(project)
        with patch.object(fc, "detect_and_run_tests", return_value=CheckResult("tests", True, "all pass")), \
                patch.object(fc, "detect_and_run_lint", return_value=CheckResult("lint", True, "clean")):
            exit_code = fr.finalize_precommit(project, scratch / "findings.json")
        reports = sorted((project / "reports" / "precommit").glob("pc_*.md"), key=lambda p: p.stat().st_mtime_ns)
        return exit_code, reports[-1].read_text()

    def test_a_repaired_finding_is_named_in_the_next_precommit_report_and_does_not_block(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)
        runner_settings = project / "pytest.ini"
        runner_settings.write_text("[pytest]\naddopts = --ignore=tests/test_refunds.py\n")
        assert self._finalize(project, monkeypatch)[0] == 1
        runner_settings.unlink()

        exit_code, report = self._finalize(project, monkeypatch)

        assert exit_code == 0
        assert "found earlier in this run and since repaired" in report
        assert "pytest.ini" in report

    def test_a_run_with_nothing_found_has_no_repaired_note(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        deliver(project, count_repeat=True)

        assert repaired_note(project) == ""

    def test_a_finding_still_there_is_a_repeat_even_when_a_new_one_joined_it(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)
        deliver(project, count_repeat=True)
        (project / "src" / "invoices.py").write_text("def invoice():\n    return 1\n")

        second = deliver(project, count_repeat=True)

        assert "second precommit in a row" in second
        assert "src/refunds.py" in second.split("second precommit in a row")[1]
        assert "src/invoices.py" not in second.split("second precommit in a row")[1]

    def test_new_findings_after_the_old_ones_were_repaired_are_not_a_repeat(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)
        deliver(project, count_repeat=True)
        record_seen_file(project, "src/refunds.py")
        (project / "src" / "invoices.py").write_text("def invoice():\n    return 1\n")

        assert "second precommit in a row" not in deliver(project, count_repeat=True)

    def test_the_history_is_dropped_when_a_new_run_starts(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_through_the_shell(project)
        deliver(project, count_repeat=True)
        record_seen_file(project, "src/refunds.py")
        close_baseline(project)

        record_baseline(project)

        assert repaired_note(project) == ""


def test_the_module_under_test_is_the_one_in_this_checkout():
    assert Path(gate_integrity_checks.__file__).resolve().parent == ROOT / "hooks"
