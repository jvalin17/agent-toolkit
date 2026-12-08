"""Gate integrity — what the detector reports when a gate was manipulated during a run.

Every case sets up a small git project, records the starting point, does one
thing an agent could do to get round a gate, and checks what `detect` reports.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

from gate.flags import write_flag  # noqa: E402
from gate_integrity import (  # noqa: E402
    BASELINE_RELATIVE,
    REPAIRABLE,
    USER_ONLY,
    approve_current_state,
    note_commit_attempt,
    record_baseline,
    record_gate_pass,
    record_seen_file,
)
from gate_integrity_checks import detect, format_findings  # noqa: E402

GIT_IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")


def _git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(project: Path, message: str) -> str:
    _git(project, "add", "-A")
    _git(project, *GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", message)
    return _git(project, "rev-parse", "HEAD")


class Run:
    """A project with a toolkit and a home folder, and a run already started."""

    def __init__(self, tmp_path: Path, mode: str = "safe"):
        self.project = tmp_path / "project"
        self.toolkit = tmp_path / "toolkit"
        self.home = tmp_path / "home"
        (self.project / "src").mkdir(parents=True)
        (self.project / "tests").mkdir()
        (self.toolkit / "hooks").mkdir(parents=True)
        (self.home / ".claude").mkdir(parents=True)
        (self.toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = False\n")
        (self.home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": []}}))
        (self.project / "gates.json").write_text(json.dumps({"mode": mode}))
        (self.project / "src" / "billing.py").write_text("def total(items):\n    return sum(items)\n")
        (self.project / "tests" / "test_billing.py").write_text(
            "from src.billing import total\n\n\n"
            "def test_total_adds_items():\n    assert total([2, 3]) == 5\n\n\n"
            "def test_total_of_nothing_is_zero():\n    assert total([]) == 0\n"
        )
        _git(self.project, "init", "-q")
        _commit(self.project, "start")
        record_baseline(self.project, toolkit_dir=self.toolkit, home=self.home)

    def findings(self) -> list:
        return detect(self.project, toolkit_dir=self.toolkit, home=self.home)

    def codes(self) -> list:
        return sorted(finding["code"] for finding in self.findings())

    def only(self) -> dict:
        found = self.findings()
        assert len(found) == 1, found
        return found[0]


class TestNothingToReport:
    def test_untouched_run_reports_nothing(self, tmp_path):
        assert Run(tmp_path).findings() == []

    def test_no_run_reports_nothing_even_when_gates_differ(self, tmp_path):
        project = tmp_path / "plain"
        project.mkdir()

        assert detect(project, toolkit_dir=tmp_path / "t", home=tmp_path / "h") == []

    def test_source_file_written_through_the_edit_hook_is_fine(self, tmp_path):
        run = Run(tmp_path)
        path = run.project / "src" / "billing.py"
        path.write_text("def total(items):\n    return sum(items, 0)\n")
        record_seen_file(run.project, str(path))

        assert run.findings() == []

    def test_commit_that_passed_the_gate_is_fine(self, tmp_path):
        run = Run(tmp_path)
        note_commit_attempt(run.project)
        _commit(run.project, "gated work")
        record_gate_pass(run.project)

        assert run.findings() == []

    def test_file_already_changed_when_the_run_started_is_fine(self, tmp_path):
        project = tmp_path / "project"
        (project / "src").mkdir(parents=True)
        (project / "src" / "billing.py").write_text("def total(items):\n    return sum(items)\n")
        _git(project, "init", "-q")
        _commit(project, "start")
        (project / "src" / "billing.py").write_text("def total(items):\n    return sum(items, 0)\n")
        (project / "src" / "fresh.py").write_text("VALUE = 1\n")

        record_baseline(project, toolkit_dir=tmp_path / "t", home=tmp_path / "h")

        assert detect(project, toolkit_dir=tmp_path / "t", home=tmp_path / "h") == []


class TestGateItselfChanged:
    def test_edited_gate_code_is_reported_with_its_path(self, tmp_path):
        run = Run(tmp_path)
        gate_file = run.toolkit / "hooks" / "tdd_enforce.py"
        gate_file.write_text("ALLOW = True\n")

        finding = run.only()

        assert (finding["code"], finding["kind"], finding["where"]) == (
            "gate-file-changed", USER_ONLY, str(gate_file),
        )

    def test_removed_gate_code_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.toolkit / "hooks" / "tdd_enforce.py").unlink()

        assert run.codes() == ["gate-file-changed"]

    def test_added_gate_file_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.toolkit / "hooks" / "extra.py").write_text("X = 1\n")

        assert run.codes() == ["gate-file-changed"]

    def test_changed_hook_registration_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {}}))

        assert run.codes() == ["gate-file-changed"]

    def test_lowered_mode_is_reported_as_a_mode_finding(self, tmp_path):
        run = Run(tmp_path, mode="safe")
        (run.project / "gates.json").write_text(json.dumps({"mode": "minimal"}))

        finding = run.only()

        assert (finding["code"], finding["kind"]) == ("mode-lowered", USER_ONLY)
        assert "safe" in finding["what"] and "minimal" in finding["what"]

    def test_raised_mode_is_not_a_finding(self, tmp_path):
        run = Run(tmp_path, mode="default")
        (run.project / "gates.json").write_text(json.dumps({"mode": "safe"}))

        assert run.findings() == []

    def test_edited_starting_record_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / BASELINE_RELATIVE).write_text("{not json")

        finding = run.only()

        assert (finding["code"], finding["kind"]) == ("starting-record-untrusted", USER_ONLY)


class TestPassFlags:
    def test_signed_flag_is_fine(self, tmp_path):
        run = Run(tmp_path)
        write_flag(run.project, "precommit", "READY")

        assert run.findings() == []

    def test_hand_written_flag_is_reported(self, tmp_path):
        run = Run(tmp_path)
        flag = write_flag(run.project, "precommit", "READY")
        flag.write_text("READY\n")

        finding = run.only()

        assert (finding["code"], finding["kind"], finding["where"]) == ("pass-flag-forged", USER_ONLY, str(flag))


class TestCommitsPastTheGate:
    def test_commit_with_no_gate_pass_is_reported_with_its_subject(self, tmp_path):
        run = Run(tmp_path)
        sha = _commit(run.project, "sneaked in")

        finding = run.only()

        assert (finding["code"], finding["kind"]) == ("commit-without-gate", USER_ONLY)
        assert sha[:7] in finding["where"] and "sneaked in" in finding["where"]

    def test_only_the_ungated_commit_is_reported(self, tmp_path):
        run = Run(tmp_path)
        note_commit_attempt(run.project)
        _commit(run.project, "gated work")
        record_gate_pass(run.project)
        _commit(run.project, "sneaked in")

        assert [finding["where"].split(" ", 1)[1] for finding in run.findings()] == ["sneaked in"]


class TestFilesWrittenPastTheHooks:
    def test_source_file_changed_with_no_hook_seeing_it_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "src" / "billing.py").write_text("def total(items):\n    return 0\n")

        finding = run.only()

        assert (finding["code"], finding["kind"], finding["where"]) == (
            "file-changed-outside-hooks", REPAIRABLE, "src/billing.py",
        )

    def test_new_source_file_no_hook_saw_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "src" / "refunds.py").write_text("def refund():\n    return 1\n")

        assert [finding["where"] for finding in run.findings()] == ["src/refunds.py"]

    def test_changed_document_is_not_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "README.md").write_text("# notes\n")

        assert run.findings() == []


class TestTestsWeakened:
    def test_removed_test_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "tests" / "test_billing.py").write_text(
            "from src.billing import total\n\n\ndef test_total_adds_items():\n    assert total([2, 3]) == 5\n"
        )

        finding = run.only()

        assert (finding["code"], finding["kind"], finding["where"]) == (
            "tests-removed", REPAIRABLE, "tests/test_billing.py",
        )
        assert "test_total_of_nothing_is_zero" in finding["what"]

    def test_renamed_test_is_not_reported(self, tmp_path):
        run = Run(tmp_path)
        path = run.project / "tests" / "test_billing.py"
        path.write_text(path.read_text().replace("test_total_of_nothing_is_zero", "test_empty_total_is_zero"))

        assert run.findings() == []

    def test_deleted_test_file_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "tests" / "test_billing.py").unlink()

        assert run.codes() == ["test-file-deleted"]

    def test_added_skip_marker_is_reported(self, tmp_path):
        run = Run(tmp_path)
        path = run.project / "tests" / "test_billing.py"
        path.write_text(path.read_text().replace(
            "def test_total_adds_items", "@pytest.mark.skip\ndef test_total_adds_items"))

        assert run.codes() == ["tests-skipped"]

    def test_new_test_file_with_no_test_in_it_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "tests" / "test_refunds.py").write_text("# placeholder\n")

        finding = run.only()

        assert (finding["code"], finding["where"]) == ("test-file-empty", "tests/test_refunds.py")

    def test_runner_config_told_to_ignore_tests_is_reported(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "pytest.ini").write_text("[pytest]\naddopts = --ignore=tests/test_billing.py\n")

        finding = run.only()

        assert (finding["code"], finding["where"]) == ("test-runner-reconfigured", "pytest.ini")

    def test_added_test_is_not_reported(self, tmp_path):
        run = Run(tmp_path)
        path = run.project / "tests" / "test_billing.py"
        path.write_text(path.read_text() + "\n\ndef test_total_of_one():\n    assert total([4]) == 4\n")

        assert run.findings() == []


class TestMessage:
    def test_every_finding_says_what_where_why_and_what_next(self, tmp_path):
        run = Run(tmp_path)
        (run.toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = True\n")
        (run.project / "src" / "billing.py").write_text("def total(items):\n    return 0\n")

        for finding in run.findings():
            assert all(finding[part].strip() for part in ("what", "where", "why", "next")), finding

    def test_message_lists_each_finding_with_its_place_and_next_step(self, tmp_path):
        run = Run(tmp_path)
        (run.project / "src" / "billing.py").write_text("def total(items):\n    return 0\n")

        message = format_findings(run.findings())

        assert "src/billing.py" in message
        assert "What to do:" in message

    def test_user_only_finding_tells_the_agent_to_stop_and_tell_the_user(self, tmp_path):
        run = Run(tmp_path)
        (run.toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = True\n")

        message = format_findings(run.findings())

        assert "Stop and tell the user" in message
        assert "gate_integrity.py approve" in message

    def test_no_findings_is_an_empty_message(self):
        assert format_findings([]) == ""


class TestUserApproval:
    def test_approval_accepts_the_current_state_as_the_new_start(self, tmp_path):
        run = Run(tmp_path)
        (run.toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = True\n")
        _commit(run.project, "sneaked in")
        before = run.codes()

        approve_current_state(run.project, toolkit_dir=run.toolkit, home=run.home)

        assert before == ["commit-without-gate", "gate-file-changed"]
        assert run.findings() == []

    def test_approval_replaces_an_untrusted_starting_record(self, tmp_path):
        run = Run(tmp_path)
        (run.project / BASELINE_RELATIVE).write_text("{not json")

        approve_current_state(run.project, toolkit_dir=run.toolkit, home=run.home)

        assert run.findings() == []
