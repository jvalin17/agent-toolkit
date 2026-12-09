"""Gate integrity — how a finding reaches the agent and the user.

Hooks run the check; the agent never calls it. It runs inside precommit and
again at the commit gate. A finding blocks, takes the precommit pass away, and
says what was found, where, why it matters and what to do.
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
import session_monitor  # noqa: E402
from pilot_assist_state import state_path  # noqa: E402
from gate.attest import CheckResult  # noqa: E402
from gate.flags import write_flag  # noqa: E402
from gate_cleanup import run_gate_cleanup  # noqa: E402
from gate_hook import run_gate  # noqa: E402
from gate_integrity import note_commit_attempt, record_baseline, record_seen_file, run_is_active  # noqa: E402
from gate_integrity_checks import deliver, detect  # noqa: E402
from path_protection import check_protected_paths  # noqa: E402
from session_state import SessionState  # noqa: E402

GIT_IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")
COMMIT_EVENT = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m work"}})
FINDINGS = {
    "skill": "precommit",
    "slug": "tidy-imports",
    "instructions": {"addressed": 2, "total": 2, "items": []},
    "rules": {"violations": 0, "items": []},
    "readme": {"passed": True, "details": "23 claims validated"},
    "tests_meaningful": {"result": "verified", "evidence": "asserts outcomes"},
    "app_verification": {"status": "done", "notes": "smoke OK"},
    "summary": "All clear.",
}


def _git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(project: Path, message: str) -> None:
    _git(project, "add", "-A")
    _git(project, *GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", message)


def _project(tmp_path: Path, mode: str = "guarded") -> Path:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "gates.json").write_text(json.dumps(
        {"gate_mode": "legacy", "mode": mode, "test_command": "true", "lint_command": "true"}))
    (project / ".gitignore").write_text(".session/\n.gates/\n.scratch/\nreports/\n")
    (project / "src" / "billing.py").write_text("def total(items):\n    return sum(items)\n")
    _git(project, "init", "-q")
    _commit(project, "start")
    return project


def _set_run_state(project: Path, status: str) -> None:
    path = state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": "t", "status": status, "steps": [{"name": "precommit", "status": "pending"}]}))


def _forge_flag(project: Path, skill: str = "evaluate") -> Path:
    flag = write_flag(project, skill, "READY")
    flag.write_text("READY\n")
    return flag


def _change_source_through_the_shell(project: Path) -> None:
    (project / "src" / "billing.py").write_text("def total(items):\n    return 0\n")


class TestDeliver:
    def test_clean_run_gives_no_message_and_keeps_the_precommit_pass(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        flag = write_flag(project, "precommit", "READY")

        assert (deliver(project), flag.exists()) == ("", True)

    def test_finding_gives_a_message_and_takes_the_precommit_pass_away(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        flag = write_flag(project, "precommit", "READY")
        _change_source_through_the_shell(project)

        message = deliver(project)

        assert "src/billing.py" in message
        assert flag.exists() is False

    def test_no_run_gives_no_message(self, tmp_path):
        project = _project(tmp_path)
        _change_source_through_the_shell(project)

        assert deliver(project) == ""

    def test_same_finding_at_two_precommits_in_a_row_tells_the_agent_to_stop(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_source_through_the_shell(project)

        first = deliver(project, count_repeat=True)
        second = deliver(project, count_repeat=True)

        assert "second precommit in a row" not in first
        assert "second precommit in a row" in second
        assert "Stop and tell the user" in second

    def test_a_different_finding_after_the_first_was_repaired_is_not_a_repeat(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        _change_source_through_the_shell(project)
        deliver(project, count_repeat=True)
        record_seen_file(project, "src/billing.py")
        (project / "src" / "refunds.py").write_text("def refund():\n    return 1\n")

        assert "second precommit in a row" not in deliver(project, count_repeat=True)


class TestCommitGate:
    def test_commit_is_blocked_with_the_finding_during_a_run(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        write_flag(project, "precommit", "READY")
        forged = _forge_flag(project)

        _exit_code, output = run_gate(COMMIT_EVENT, project)

        assert "GATE CHECK" in output
        assert forged.name in output

    def test_commit_passes_the_check_when_nothing_was_found(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project)
        write_flag(project, "precommit", "READY")

        assert run_gate(COMMIT_EVENT, project) == (0, "")

    def test_commit_outside_a_run_is_not_checked(self, tmp_path):
        project = _project(tmp_path)
        write_flag(project, "precommit", "READY")
        _change_source_through_the_shell(project)

        assert run_gate(COMMIT_EVENT, project) == (0, "")


class TestAfterTheCommit:
    def test_gated_commit_is_recorded_so_it_is_not_reported_later(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "running")
        record_baseline(project)
        note_commit_attempt(project)
        _commit(project, "gated work")

        run_gate_cleanup(COMMIT_EVENT, project)

        assert detect(project) == []

    def test_run_ends_after_a_clean_commit_when_the_agent_says_it_is_finished(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "done")
        record_baseline(project)
        note_commit_attempt(project)
        _commit(project, "last step")

        run_gate_cleanup(COMMIT_EVENT, project)

        assert run_is_active(project) is False

    def test_run_ends_after_a_clean_commit_whatever_the_agent_state_says(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "running")
        record_baseline(project)
        note_commit_attempt(project)
        _commit(project, "middle step")

        run_gate_cleanup(COMMIT_EVENT, project)

        assert run_is_active(project) is False

    def test_the_next_tool_call_of_a_run_still_going_starts_a_new_record(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        _set_run_state(project, "running")
        record_baseline(project)
        note_commit_attempt(project)
        _commit(project, "middle step")

        run_gate_cleanup(COMMIT_EVENT, project)
        monkeypatch.chdir(project)

        session_monitor.handle_pre_tool_use(SessionState(session_start=int(time.time())), "Bash", "", "ls")

        assert run_is_active(project) is True

    def test_run_does_not_end_while_a_finding_stands(self, tmp_path):
        project = _project(tmp_path)
        _set_run_state(project, "done")
        record_baseline(project)
        _forge_flag(project)
        note_commit_attempt(project)
        _commit(project, "last step")

        run_gate_cleanup(COMMIT_EVENT, project)

        assert run_is_active(project) is True


class TestEditHookRecordsTheFile:
    def test_file_changed_with_the_edit_tool_is_not_reported(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)
        monkeypatch.chdir(project)
        _change_source_through_the_shell(project)

        session_monitor.handle_post_tool_use(
            SessionState(session_start=int(time.time())), "ok",
            tool_name="Edit", file_path=str(project / "src" / "billing.py"),
        )

        assert detect(project) == []


class TestOnlyTheUserApproves:
    def _check(self, command: str) -> tuple:
        state = SessionState(session_start=int(time.time()))
        return check_protected_paths(state, "Bash", "", command)

    def test_agent_running_the_approve_command_is_refused_and_told_what_to_do(self):
        blocked, message = self._check("python3 hooks/gate_integrity.py approve")

        assert blocked is True
        assert "tell the user" in message

    def test_agent_may_still_run_the_tests_for_the_check(self):
        blocked, _message = self._check("python3 -m pytest tests/test_gate_integrity.py -q")

        assert blocked is False


class TestPrecommit:
    def _finalize(self, project: Path, monkeypatch) -> tuple:
        scratch = project / ".scratch" / "precommit_tidy-imports"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "findings.json").write_text(json.dumps(FINDINGS))
        monkeypatch.chdir(project)
        with patch.object(fc, "detect_and_run_tests", return_value=CheckResult("tests", True, "all pass")), \
                patch.object(fc, "detect_and_run_lint", return_value=CheckResult("lint", True, "clean")):
            exit_code = fr.finalize_precommit(project, scratch / "findings.json")
        report = next((project / "reports" / "precommit").glob("pc_*.md")).read_text()
        return exit_code, report

    def test_precommit_passes_during_a_clean_run(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)

        exit_code, _report = self._finalize(project, monkeypatch)

        assert exit_code == 0
        assert (project / ".gates" / "precommit-passed").is_file()

    def test_precommit_is_blocked_and_the_report_names_the_finding(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        record_baseline(project)
        forged = _forge_flag(project)

        exit_code, report = self._finalize(project, monkeypatch)

        assert exit_code == 1
        assert "GATE CHECK" in report and forged.name in report
        assert (project / ".gates" / "precommit-passed").exists() is False
