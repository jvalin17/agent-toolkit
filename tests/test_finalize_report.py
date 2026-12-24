"""Tests for hooks/finalize_report.py — the hook-owned report writer.

Covers:
- findings.json schema validation (precommit)
- mechanical re-run wired through gate/attest helpers
- gate decision: mechanical failures override agent claims
- report file actually written into reports/<skill>/
- exit codes (0 ready, 1 blocked, 2 validation)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "finalize_report.py"

# Allow direct import of the module's pure functions (no CLI).
sys.path.insert(0, str(REPO_ROOT / "hooks"))
sys.path.insert(0, str(REPO_ROOT))

import finalize_checks as fc
import finalize_report as fr  # noqa: E402
from gate.attest import CheckResult  # noqa: E402


# --- Fixtures -------------------------------------------------------------


@pytest.fixture
def valid_findings() -> dict:
    return {
        "skill": "precommit",
        "slug": "tidy-imports",
        "instructions": {"addressed": 2, "total": 2, "items": []},
        "rules": {"violations": 0, "items": []},
        "readme": {"passed": True, "details": "23 claims validated"},
        "tests_meaningful": {"result": "verified", "evidence": "asserts outcomes"},
        "app_verification": {"status": "done", "notes": "smoke OK"},
        "summary": "All clear.",
    }


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """A bare project root with a minimal gates.json."""
    (tmp_path / "gates.json").write_text(
        json.dumps({"gate_mode": "legacy", "test_command": "true", "lint_command": "true"})
    )
    return tmp_path


def _write_findings(project_dir: Path, slug: str, findings: dict) -> Path:
    scratch = project_dir / ".scratch" / f"precommit_{slug}"
    scratch.mkdir(parents=True, exist_ok=True)
    p = scratch / "findings.json"
    p.write_text(json.dumps(findings))
    return p


# --- Schema validation ----------------------------------------------------


class TestSchemaValidation:
    def test_accepts_valid_findings(self, valid_findings):
        assert fr._validate_precommit_findings(valid_findings) is valid_findings

    def test_rejects_wrong_skill(self, valid_findings):
        valid_findings["skill"] = "evaluate"
        with pytest.raises(SystemExit) as exc:
            fr._validate_precommit_findings(valid_findings)
        assert exc.value.code == 2

    def test_rejects_missing_required_key(self, valid_findings):
        del valid_findings["rules"]
        with pytest.raises(SystemExit):
            fr._validate_precommit_findings(valid_findings)

    def test_rejects_bad_slug(self, valid_findings):
        valid_findings["slug"] = "Has Caps and Spaces"
        with pytest.raises(SystemExit):
            fr._validate_precommit_findings(valid_findings)

    def test_rejects_addressed_exceeds_total(self, valid_findings):
        valid_findings["instructions"] = {"addressed": 5, "total": 3}
        with pytest.raises(SystemExit):
            fr._validate_precommit_findings(valid_findings)

    def test_rejects_unknown_tests_meaningful_result(self, valid_findings):
        valid_findings["tests_meaningful"]["result"] = "great"
        with pytest.raises(SystemExit):
            fr._validate_precommit_findings(valid_findings)

    def test_rejects_unknown_app_verification_status(self, valid_findings):
        valid_findings["app_verification"]["status"] = "yes"
        with pytest.raises(SystemExit):
            fr._validate_precommit_findings(valid_findings)

    def test_rejects_wrong_type(self, valid_findings):
        valid_findings["readme"]["passed"] = "true"  # string, not bool
        with pytest.raises(SystemExit):
            fr._validate_precommit_findings(valid_findings)


# --- Gate decision (mechanical truth wins) --------------------------------


class TestDecideGate:
    def test_ready_when_everything_passes(self, valid_findings):
        ready, reasons = fr._decide_precommit(
            valid_findings,
            CheckResult("tests", True),
            CheckResult("lint", True),
        )
        assert ready is True
        assert reasons == []

    def test_blocks_on_test_failure_regardless_of_findings(self, valid_findings):
        ready, reasons = fr._decide_precommit(
            valid_findings,
            CheckResult("tests", False, "3 failed"),
            CheckResult("lint", True),
        )
        assert ready is False
        assert any("test re-run failed" in r for r in reasons)

    def test_blocks_on_lint_failure(self, valid_findings):
        ready, reasons = fr._decide_precommit(
            valid_findings,
            CheckResult("tests", True),
            CheckResult("lint", False),
        )
        assert ready is False
        assert any("lint re-run failed" in r for r in reasons)

    def test_blocks_on_unaddressed_instructions(self, valid_findings):
        valid_findings["instructions"] = {"addressed": 1, "total": 3}
        ready, reasons = fr._decide_precommit(
            valid_findings,
            CheckResult("tests", True),
            CheckResult("lint", True),
        )
        assert ready is False
        assert any("instructions" in r for r in reasons)

    def test_blocks_on_rule_violations(self, valid_findings):
        valid_findings["rules"]["violations"] = 2
        ready, _ = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True)
        )
        assert ready is False

    def test_blocks_on_failed_readme(self, valid_findings):
        valid_findings["readme"]["passed"] = False
        ready, _ = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True)
        )
        assert ready is False

    def test_blocks_on_sloppy_tests(self, valid_findings):
        valid_findings["tests_meaningful"]["result"] = "sloppy"
        ready, _ = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True)
        )
        assert ready is False

    def test_blocks_on_pending_app_verification(self, valid_findings):
        valid_findings["app_verification"]["status"] = "pending"
        ready, _ = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True)
        )
        assert ready is False

    def test_blocks_when_app_verification_done_but_no_server_evidence(self, valid_findings):
        """Agent says 'done' but session audit shows no server was started."""
        valid_findings["app_verification"]["status"] = "done"
        audit = {
            "available": True,
            "server_started": False,
            "http_request_made": False,
            "role_agents_spawned": 0,
            "tdd_order_respected": True,
        }
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit=audit,
        )
        assert ready is False
        assert any("app verification" in r.lower() and "no server" in r.lower() for r in reasons)

    def test_passes_when_app_verification_done_with_server_evidence(self, valid_findings):
        """Agent says 'done' and audit confirms server + HTTP activity."""
        valid_findings["app_verification"]["status"] = "done"
        audit = {
            "available": True,
            "server_started": True,
            "http_request_made": True,
            "role_agents_spawned": 2,
            "tdd_order_respected": True,
        }
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit=audit,
        )
        assert ready is True

    def test_blocks_when_tdd_order_violated_in_tdd_mode(self, valid_findings):
        """TDD ordering blocks when mode has tdd enabled, skips when not."""
        audit = {
            "available": True,
            "server_started": True,
            "http_request_made": True,
            "role_agents_spawned": 2,
            "tdd_order_respected": False,
        }
        # Mode with TDD (default) → blocks
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit=audit, config={"mode": "default"},
        )
        assert ready is False
        assert any("tdd" in r.lower() for r in reasons)

        # Mode without TDD (minimal) → does not block
        ready2, reasons2 = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit=audit, config={"mode": "minimal"},
        )
        assert ready2 is True
        assert not any("tdd" in r.lower() for r in reasons2)

    def test_app_verification_na_skips_server_check(self, valid_findings):
        """When app_verification is 'na', server check is skipped."""
        valid_findings["app_verification"]["status"] = "na"
        audit = {
            "available": True,
            "server_started": False,
            "http_request_made": False,
            "role_agents_spawned": 0,
            "tdd_order_respected": True,
        }
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit=audit,
        )
        assert ready is True

    def test_audit_unavailable_does_not_block(self, valid_findings):
        """When session log can't be read, don't block (graceful degradation)."""
        audit = {"available": False}
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit=audit,
        )
        assert ready is True

    def test_blocks_on_untested_functions_in_diff(self, valid_findings):
        """New functions in diff without tests → block."""
        untested = ["src/foo.py: new function 'calculate_total' has no corresponding test"]
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            untested_functions=untested,
        )
        assert ready is False
        assert any("tdd" in r.lower() for r in reasons)

    def test_passes_when_no_untested_functions(self, valid_findings):
        """Empty untested list → no block."""
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            untested_functions=[],
        )
        assert ready is True

    def test_blocks_when_precommit_not_in_session_skills(self, valid_findings):
        """Hand-written findings without /precommit Skill invocation → block."""
        audit = {
            "available": True,
            "skills_invoked": ["implementation"],
            "skill_count": 1,
            "agents_without_model": 0,
            "warnings": [],
        }
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit_skills=audit,
        )
        assert ready is False
        assert any("precommit" in r.lower() and "skill" in r.lower() for r in reasons)

    def test_passes_when_precommit_in_session_skills(self, valid_findings):
        """Findings with /precommit in JSONL → passes."""
        audit = {
            "available": True,
            "skills_invoked": ["implementation", "precommit"],
            "skill_count": 2,
            "agents_without_model": 0,
            "warnings": [],
        }
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit_skills=audit,
        )
        assert ready is True

    def test_passes_when_skill_audit_unavailable(self, valid_findings):
        """When session log can't be read, don't block (graceful degradation)."""
        audit = {"available": False}
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            session_audit_skills=audit,
        )
        assert ready is True

    def test_blocks_on_noqa_in_test_files(self, valid_findings):
        """noqa additions in test files → block."""
        noqa_warnings = ["tests/test_foo.py: added '# noqa' suppression in test file"]
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            noqa_in_tests=noqa_warnings,
        )
        assert ready is False
        assert any("noqa" in r.lower() for r in reasons)

    def test_passes_when_no_noqa_in_tests(self, valid_findings):
        """No noqa in test files → no block."""
        ready, reasons = fr._decide_precommit(
            valid_findings, CheckResult("tests", True), CheckResult("lint", True),
            noqa_in_tests=[],
        )
        assert ready is True


# --- Test plan integration ------------------------------------------------


class TestCheckTestPlans:
    def test_no_plans_no_block(self, tmp_path):
        """No test plan files → no block."""
        result = fr._check_test_plans(tmp_path)
        assert result["blocked"] is False
        assert result["plans"] == []

    def test_valid_plan_with_coverage_passes(self, tmp_path):
        """Test plan with all cases covered → not blocked, plan in list."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()

        # Create test file
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_auth.py").write_text("def test_login():\n    pass\n")

        plan = {
            "feature": "auth",
            "cases": [{"id": "TC1", "description": "Login works",
                       "test_file": "tests/test_auth.py", "test_name": "test_login"}],
            "edge_cases": [],
            "created_at": "2026-09-13",
        }
        (scratch / "test-plan_auth.json").write_text(json.dumps(plan))

        result = fr._check_test_plans(tmp_path)
        assert result["blocked"] is False
        assert len(result["plans"]) == 1

    def test_plan_with_missing_coverage_blocks(self, tmp_path):
        """Test plan with uncovered cases → blocked."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()

        plan = {
            "feature": "auth",
            "cases": [{"id": "TC1", "description": "Login works",
                       "test_file": "tests/test_auth.py", "test_name": "test_login"}],
            "edge_cases": [],
            "created_at": "2026-09-13",
        }
        (scratch / "test-plan_auth.json").write_text(json.dumps(plan))

        result = fr._check_test_plans(tmp_path)
        assert result["blocked"] is True
        assert any("TC1" in r for r in result["reasons"])

    def test_invalid_plan_blocks(self, tmp_path):
        """Malformed test plan → blocked."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()
        (scratch / "test-plan_bad.json").write_text(json.dumps({"cases": []}))

        result = fr._check_test_plans(tmp_path)
        assert result["blocked"] is True


class TestRequireTestPlan:
    """Block commit if source files were edited but no test plan exists."""

    def test_blocks_when_source_edited_no_plan(self, tmp_path):
        """Source files in diff, no test plan anywhere → blocked."""
        diff = "diff --git a/src/foo.py b/src/foo.py\n+def new_func(): pass\n"
        result = fr._require_test_plan(tmp_path, diff)
        assert result["blocked"] is True
        assert any("test plan" in r.lower() for r in result["reasons"])

    def test_passes_when_plan_exists_in_scratch(self, tmp_path):
        """Source files in diff, test plan in .scratch → not blocked."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()
        (scratch / "test-plan_foo.json").write_text('{"feature":"foo","cases":[]}')

        diff = "diff --git a/src/foo.py b/src/foo.py\n+def new_func(): pass\n"
        result = fr._require_test_plan(tmp_path, diff)
        assert result["blocked"] is False

    def test_passes_when_summary_in_project_state(self, tmp_path):
        """Source files in diff, test plan summary in project-state → not blocked."""
        state = tmp_path / "project-state.md"
        state.write_text("# Project\n\n## Test Plans\n\n### foo (2026-09-14)\n- TC1: test\n")

        diff = "diff --git a/src/foo.py b/src/foo.py\n+def new_func(): pass\n"
        result = fr._require_test_plan(tmp_path, diff)
        assert result["blocked"] is False

    def test_passes_when_only_test_files_changed(self, tmp_path):
        """Only test files in diff → not blocked (no source changes)."""
        diff = "diff --git a/tests/test_foo.py b/tests/test_foo.py\n+def test_x(): pass\n"
        result = fr._require_test_plan(tmp_path, diff)
        assert result["blocked"] is False

    def test_passes_when_only_config_changed(self, tmp_path):
        """Only config/docs in diff → not blocked."""
        diff = "diff --git a/README.md b/README.md\n+update\n"
        result = fr._require_test_plan(tmp_path, diff)
        assert result["blocked"] is False

    def test_passes_when_only_hooks_changed(self, tmp_path):
        """Hook files are exempt from test plan requirement."""
        diff = "diff --git a/hooks/my_hook.py b/hooks/my_hook.py\n+code\n"
        result = fr._require_test_plan(tmp_path, diff)
        assert result["blocked"] is False


class TestCleanupTestPlans:
    def test_deletes_plan_and_appends_summary(self, tmp_path):
        """On success: plan file deleted, summary in project-state.md."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()

        plan = {
            "feature": "auth",
            "cases": [{"id": "TC1", "description": "Login",
                       "test_file": "tests/test_auth.py", "test_name": "test_login"}],
            "edge_cases": ["empty password"],
            "created_at": "2026-09-13",
        }
        plan_file = scratch / "test-plan_auth.json"
        plan_file.write_text(json.dumps(plan))

        state = tmp_path / "project-state.md"
        state.write_text("# Project\n\nSome content.\n")

        fr._cleanup_test_plans(tmp_path, [plan])

        # Plan file deleted
        assert not plan_file.exists()

        # Summary appended
        content = state.read_text()
        assert "## Test Plans" in content
        assert "auth" in content
        assert "TC1" in content
        assert "test_login" in content
        assert "empty password" in content

    def test_compresses_old_entries(self, tmp_path):
        """When > 10 test plan entries, older ones are archived."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()

        state = tmp_path / "project-state.md"
        # Create 12 existing entries
        entries = "\n\n## Test Plans\n\n"
        for i in range(12):
            entries += f"### feature-{i} (2026-01-{i+1:02d})\n- TC1: Test {i}\n\n"
        state.write_text(f"# Project\n{entries}")

        plan = {
            "feature": "new-feature",
            "cases": [{"id": "TC1", "description": "Works",
                       "test_file": "tests/test_new.py", "test_name": "test_works"}],
            "edge_cases": [],
            "created_at": "2026-09-13",
        }
        (scratch / "test-plan_new.json").write_text(json.dumps(plan))

        fr._cleanup_test_plans(tmp_path, [plan])

        content = state.read_text()
        assert "archived" in content
        # Should keep last 10, not all 13
        assert content.count("### ") <= 11  # 10 old + 1 new
        assert "new-feature" in content

    def test_appends_to_existing_test_plans_section(self, tmp_path):
        """If ## Test Plans already exists, append without duplicating header."""
        scratch = tmp_path / ".scratch"
        scratch.mkdir()

        plan = {
            "feature": "new-feature",
            "cases": [{"id": "TC1", "description": "Works",
                       "test_file": "tests/test_new.py", "test_name": "test_works"}],
            "edge_cases": [],
            "created_at": "2026-09-13",
        }
        (scratch / "test-plan_new.json").write_text(json.dumps(plan))

        state = tmp_path / "project-state.md"
        state.write_text("# Project\n\n## Test Plans\n\n### old (2026-01-01)\n- TC0: Old test\n")

        fr._cleanup_test_plans(tmp_path, [plan])

        content = state.read_text()
        assert content.count("## Test Plans") == 1
        assert "new-feature" in content
        assert "old" in content


# --- End-to-end: hook writes report into reports/ --------------------------


class TestEndToEnd:
    def test_writes_report_and_returns_ready(
        self, project_dir: Path, valid_findings: dict, monkeypatch
    ):
        findings_path = _write_findings(project_dir, valid_findings["slug"], valid_findings)
        monkeypatch.chdir(project_dir)

        # Stub mechanical checks to pass without invoking real subprocesses
        with patch.object(
            fc, "detect_and_run_tests",
            return_value=CheckResult("tests", True, "all pass"),
        ), patch.object(
            fc, "detect_and_run_lint",
            return_value=CheckResult("lint", True, "clean"),
        ):
            exit_code = fr.finalize_precommit(project_dir, findings_path)

        assert exit_code == 0
        # Report file exists in the expected place
        reports = list((project_dir / "reports" / "precommit").glob("pc_*.md"))
        assert len(reports) == 1
        text = reports[0].read_text()
        assert "READY TO COMMIT" in text
        assert "writer: hooks/finalize_report.py" in text
        assert valid_findings["slug"] in reports[0].name

        gate_flag = project_dir / ".gates" / "precommit-passed"
        assert gate_flag.is_file()
        assert "READY" in gate_flag.read_text()

    def test_does_not_write_gate_when_blocked(
        self, project_dir: Path, valid_findings: dict, monkeypatch
    ):
        findings_path = _write_findings(project_dir, valid_findings["slug"], valid_findings)
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests",
            return_value=CheckResult("python3 -m pytest", False, "1 failed"),
        ), patch.object(
            fc, "detect_and_run_lint",
            return_value=CheckResult("lint", True, "clean"),
        ):
            exit_code = fr.finalize_precommit(project_dir, findings_path)

        assert exit_code == 1
        assert not (project_dir / ".gates" / "precommit-passed").exists()

    def test_writes_blocked_report_when_tests_fail(
        self, project_dir: Path, valid_findings: dict, monkeypatch
    ):
        findings_path = _write_findings(project_dir, valid_findings["slug"], valid_findings)
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests",
            return_value=CheckResult("python3 -m pytest", False, "1 failed"),
        ), patch.object(
            fc, "detect_and_run_lint",
            return_value=CheckResult("lint", True, "clean"),
        ):
            exit_code = fr.finalize_precommit(project_dir, findings_path)

        assert exit_code == 1
        reports = list((project_dir / "reports" / "precommit").glob("pc_*.md"))
        assert len(reports) == 1
        text = reports[0].read_text()
        assert "[x] BLOCKED" in text
        assert "test re-run failed" in text

    def test_invalid_findings_exits_2(self, project_dir: Path, monkeypatch):
        findings_path = _write_findings(
            project_dir, "bogus", {"skill": "precommit"}  # missing required keys
        )
        monkeypatch.chdir(project_dir)
        with pytest.raises(SystemExit) as exc:
            fr.finalize_precommit(project_dir, findings_path)
        assert exc.value.code == 2

    def test_missing_findings_file_exits_2(self, project_dir: Path, monkeypatch):
        monkeypatch.chdir(project_dir)
        with pytest.raises(SystemExit) as exc:
            fr.finalize_precommit(project_dir, project_dir / "nope.json")
        assert exc.value.code == 2

    def test_main_resolves_project_from_scratch_not_cwd(
        self, project_dir: Path, valid_findings: dict, monkeypatch, tmp_path: Path
    ):
        findings_path = _write_findings(project_dir, valid_findings["slug"], valid_findings)
        elsewhere = tmp_path / "wrong-cwd"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)

        with patch.object(
            fc, "detect_and_run_tests",
            return_value=CheckResult("tests", True, "ok"),
        ) as mock_tests, patch.object(
            fc, "detect_and_run_lint",
            return_value=CheckResult("lint", True, "ok"),
        ):
            exit_code = fr.main(
                ["finalize_report.py", "precommit", str(findings_path)]
            )

        assert exit_code == 0
        mock_tests.assert_called_once()
        assert mock_tests.call_args[0][0] == project_dir


# --- CLI: invoked as subprocess (proves the actual entry point works) -----


class TestAnOlderPassDoesNotOutliveALaterRun:
    """A pass says the code as it is now was checked. A later run that does not pass must leave none."""

    PASSING = CheckResult("tests", True, "all pass")
    FAILING = CheckResult("python3 -m pytest", False, "1 failed")
    CLEAN = CheckResult("lint", True, "clean")

    def _run(self, project_dir: Path, findings_path: Path, tests: CheckResult) -> int:
        with patch.object(fc, "detect_and_run_tests", return_value=tests), \
                patch.object(fc, "detect_and_run_lint", return_value=self.CLEAN):
            return fr.finalize_precommit(project_dir, findings_path)

    def _pass_once(self, project_dir: Path, valid_findings: dict, monkeypatch) -> tuple:
        findings_path = _write_findings(project_dir, valid_findings["slug"], valid_findings)
        monkeypatch.chdir(project_dir)
        assert self._run(project_dir, findings_path, self.PASSING) == 0
        gate_flag = project_dir / ".gates" / "precommit-passed"
        assert gate_flag.is_file()
        return findings_path, gate_flag

    def test_a_pass_then_a_failing_precommit_leaves_no_pass(
        self, project_dir: Path, valid_findings: dict, monkeypatch
    ):
        findings_path, gate_flag = self._pass_once(project_dir, valid_findings, monkeypatch)

        exit_code = self._run(project_dir, findings_path, self.FAILING)

        assert exit_code == 1
        assert not gate_flag.exists()

    def test_a_pass_then_an_unreadable_findings_file_leaves_no_pass(
        self, project_dir: Path, valid_findings: dict, monkeypatch
    ):
        findings_path, gate_flag = self._pass_once(project_dir, valid_findings, monkeypatch)
        findings_path.write_text('{"skill": "precommit", "slug": ')

        with pytest.raises(SystemExit) as stopped:
            self._run(project_dir, findings_path, self.PASSING)

        assert stopped.value.code == 2
        assert not gate_flag.exists()

    def test_a_passing_precommit_still_writes_the_pass(
        self, project_dir: Path, valid_findings: dict, monkeypatch
    ):
        findings_path, gate_flag = self._pass_once(project_dir, valid_findings, monkeypatch)

        exit_code = self._run(project_dir, findings_path, self.PASSING)

        assert exit_code == 0
        assert gate_flag.read_text().startswith("READY ")


class TestCLI:
    def test_unsupported_skill_rejected(self, tmp_path: Path):
        findings = tmp_path / "f.json"
        findings.write_text("{}")
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "deploy", str(findings)],
            capture_output=True, text=True, cwd=tmp_path,
        )
        assert result.returncode == 2
        assert "not yet supported" in result.stderr

    def test_bad_usage_rejected(self, tmp_path: Path):
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH)],
            capture_output=True, text=True, cwd=tmp_path,
        )
        assert result.returncode == 2
        assert "usage:" in result.stderr

    def test_precommit_writes_report_via_cli(
        self, project_dir: Path, valid_findings: dict
    ):
        findings_path = _write_findings(project_dir, valid_findings["slug"], valid_findings)
        # Use `true` for both commands — they exit 0 reliably.
        # (gates.json fixture already sets this.)
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "precommit", str(findings_path)],
            capture_output=True, text=True, cwd=project_dir,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload["ready_to_commit"] is True
        assert payload["report_path"].startswith("reports/precommit/pc_")
        # File exists
        assert (project_dir / payload["report_path"]).is_file()


# --- Evaluate skill -------------------------------------------------------


EVAL_DIMENSIONS = {
    "completeness": 92,
    "code_quality": 82,
    "security": 91,
    "test_quality": 94,
    "efficiency": 84,
}


@pytest.fixture
def valid_evaluate_findings() -> dict:
    return {
        "skill": "evaluate",
        "slug": "repo-eval",
        "topic": "agent-toolkit",
        "dimensions": dict(EVAL_DIMENSIONS),
        "summary": "Solid repo; evaluate gate unlock needed.",
    }


def _write_evaluate_findings(project_dir: Path, slug: str, findings: dict) -> Path:
    scratch = project_dir / ".scratch" / f"evaluate_{slug}"
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / "findings.json"
    path.write_text(json.dumps(findings))
    return path


class TestDecidePrecommitHelpers:
    """The precommit decision is the sum of independent reason lists."""

    def test_findings_reasons_each_field(self, valid_findings):
        import finalize_precommit as fp

        assert fp._findings_reasons(valid_findings) == []
        valid_findings["instructions"] = {"addressed": 2, "total": 3}
        valid_findings["rules"]["violations"] = 1
        valid_findings["readme"]["passed"] = False
        valid_findings["tests_meaningful"]["result"] = "sloppy"
        valid_findings["app_verification"]["status"] = "pending"
        reasons = fp._findings_reasons(valid_findings)
        assert reasons == [
            "instructions: 2/3 addressed",
            "rules: 1 violation(s)",
            "readme: validation failed",
            "test quality: sloppy tests detected",
            "app verification: still pending",
        ]

    def test_session_audit_reasons(self, valid_findings):
        import finalize_precommit as fp

        assert fp._session_audit_reasons(valid_findings, None, {}) == []
        assert fp._session_audit_reasons(valid_findings, {"available": False}, {}) == []

        valid_findings["app_verification"]["status"] = "done"
        audit = {"available": True, "server_started": False, "http_request_made": False,
                 "tdd_order_respected": False, "skill_adherence": {"hollow": ["implementation"]}}
        reasons = fp._session_audit_reasons(valid_findings, audit, {"mode": "default"})
        assert any(r.startswith("app verification: no server/HTTP activity") for r in reasons)
        assert any(r.startswith("TDD violation") for r in reasons)
        assert any("hollow skill invocation: implementation" in r for r in reasons)

    def test_mode_minimal_skips_tdd_and_plan_reasons(self, valid_findings):
        import finalize_precommit as fp

        audit = {"available": True, "server_started": True,
                 "tdd_order_respected": False, "test_plan_before_source": False}
        assert fp._session_audit_reasons(valid_findings, audit, {"mode": "minimal"}) == []

    def test_skill_invocation_and_diff_reasons(self):
        import finalize_precommit as fp

        assert fp._skill_invocation_reasons({"available": True, "skills_invoked": ["precommit"]}) == []
        assert fp._skill_invocation_reasons({"available": True, "skills_invoked": ["explore"]})[0].startswith(
            "precommit skill not invoked"
        )
        reasons = fp._diff_reasons(["src/billing.py: compute_total"], ["tests/test_billing.py:12"])
        assert reasons[0].startswith("TDD: 1 new function(s) without tests")
        assert reasons[1].startswith("noqa in tests: 1 suppression(s)")


class TestModuleLayout:
    def test_finalize_modules_under_500_lines(self):
        for name in ("finalize_report.py", "finalize_precommit.py", "finalize_checks.py"):
            lines = (REPO_ROOT / "hooks" / name).read_text().count("\n")
            assert lines < 500, f"{name} has {lines} lines"

    def test_test_facing_names_still_resolve(self):
        for name in ("_decide_precommit", "finalize_precommit", "_check_test_plans",
                     "_check_skill_stamp", "_check_stamps", "_check_review_depth",
                     "_maybe_spot_check", "_spot_check_files", "_require_test_plan",
                     "_cleanup_test_plans", "_decide_evaluate", "_decide_reviewer", "_decide_assess"):
            assert callable(getattr(fr, name)), name


class TestEvaluateSchemaValidation:
    def test_accepts_valid_findings(self, valid_evaluate_findings):
        assert fr._validate_evaluate_findings(valid_evaluate_findings) is valid_evaluate_findings

    def test_rejects_wrong_skill(self, valid_evaluate_findings):
        valid_evaluate_findings["skill"] = "precommit"
        with pytest.raises(SystemExit) as exc:
            fr._validate_evaluate_findings(valid_evaluate_findings)
        assert exc.value.code == 2

    def test_accepts_without_dimensions(self, valid_evaluate_findings):
        """Dimensions are now optional — mechanical scorer computes them."""
        del valid_evaluate_findings["dimensions"]
        result = fr._validate_evaluate_findings(valid_evaluate_findings)
        assert result["skill"] == "evaluate"

    def test_rejects_out_of_range_agent_dimension(self, valid_evaluate_findings):
        """Agent dimensions are validated: integers 0-100 only."""
        valid_evaluate_findings["dimensions"]["completeness"] = 999
        with pytest.raises(SystemExit) as excinfo:
            fr._validate_evaluate_findings(valid_evaluate_findings)
        assert excinfo.value.code == 2

    def test_rejects_unknown_agent_dimension(self, valid_evaluate_findings):
        valid_evaluate_findings["dimensions"]["vibes"] = 90
        with pytest.raises(SystemExit):
            fr._validate_evaluate_findings(valid_evaluate_findings)

    def test_accepts_findings_without_dimensions(self, valid_evaluate_findings):
        valid_evaluate_findings.pop("dimensions")
        assert fr._validate_evaluate_findings(valid_evaluate_findings)["slug"] == "repo-eval"


class TestEvaluateScore:
    def test_compute_weighted_overall(self):
        score = fr._compute_evaluate_score(EVAL_DIMENSIONS)
        # 92*0.3 + 82*0.25 + 91*0.2 + 94*0.15 + 84*0.1 = 89.3 -> 89
        assert score == 89

    def test_passes_at_threshold(self):
        dims = {k: 96 for k in EVAL_DIMENSIONS}
        passed, score, reasons = fr._decide_evaluate(
            dims,
            CheckResult("tests", True),
            CheckResult("lint", True),
            threshold=95,
        )
        assert passed is True
        assert score >= 95
        assert reasons == []

    def test_blocks_below_threshold(self):
        passed, score, reasons = fr._decide_evaluate(
            EVAL_DIMENSIONS,
            CheckResult("tests", True),
            CheckResult("lint", True),
            threshold=95,
        )
        assert passed is False
        assert score == 89
        assert any("below threshold" in r for r in reasons)

    def test_blocks_on_mechanical_test_failure(self):
        dims = {k: 100 for k in EVAL_DIMENSIONS}
        passed, _, reasons = fr._decide_evaluate(
            dims,
            CheckResult("tests", False, "fail"),
            CheckResult("lint", True),
            threshold=95,
        )
        assert passed is False
        assert any("test re-run failed" in r for r in reasons)


class TestEvaluateEndToEnd:
    HIGH_SCORES = {k: 96 for k in EVAL_DIMENSIONS}

    def test_writes_report_and_gate_when_passed(
        self, project_dir: Path, valid_evaluate_findings: dict, monkeypatch
    ):
        # Agent and mechanical both ≥ threshold — the merged score passes
        valid_evaluate_findings["dimensions"] = dict(self.HIGH_SCORES)
        (project_dir / "gates.json").write_text(
            json.dumps({"eval_threshold": 95, "test_command": "true", "lint_command": "true"})
        )
        findings_path = _write_evaluate_findings(
            project_dir, valid_evaluate_findings["slug"], valid_evaluate_findings
        )
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ), patch.object(
            fr, "score_codebase", return_value=dict(self.HIGH_SCORES)
        ):
            exit_code = fr.finalize_evaluate(project_dir, findings_path)

        assert exit_code == 0
        reports = list((project_dir / "reports" / "evaluate").glob("eval_*.md"))
        assert len(reports) == 1
        text = reports[0].read_text()
        assert "# Score: **" in text
        assert "writer: hooks/finalize_report.py" in text

        gate_flag = project_dir / ".gates" / "evaluate-passed"
        assert gate_flag.is_file()
        assert "PASSED" in gate_flag.read_text()

    def test_no_gate_when_below_threshold(
        self, project_dir: Path, valid_evaluate_findings: dict, monkeypatch
    ):
        low_scores = {k: 70 for k in EVAL_DIMENSIONS}
        (project_dir / "gates.json").write_text(
            json.dumps({"eval_threshold": 95, "test_command": "true", "lint_command": "true"})
        )
        findings_path = _write_evaluate_findings(
            project_dir, valid_evaluate_findings["slug"], valid_evaluate_findings
        )
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ), patch.object(
            fr, "score_codebase", return_value=low_scores
        ):
            exit_code = fr.finalize_evaluate(project_dir, findings_path)

        assert exit_code == 1
        assert not (project_dir / ".gates" / "evaluate-passed").exists()

    def _finalize(self, project_dir, findings, mechanical, monkeypatch):
        (project_dir / "gates.json").write_text(
            json.dumps({"eval_threshold": 95, "test_command": "true", "lint_command": "true"})
        )
        findings_path = _write_evaluate_findings(project_dir, findings["slug"], findings)
        monkeypatch.chdir(project_dir)
        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ), patch.object(
            fr, "score_codebase", return_value=dict(mechanical)
        ):
            exit_code = fr.finalize_evaluate(project_dir, findings_path)
        report = next((project_dir / "reports" / "evaluate").glob("eval_*.md")).read_text()
        return exit_code, report

    def test_agent_dimensions_can_lower_score(
        self, project_dir: Path, valid_evaluate_findings: dict, monkeypatch
    ):
        """An agent finding (e.g. forgeable stamps) the grep scorer cannot see must count."""
        valid_evaluate_findings["dimensions"] = {**self.HIGH_SCORES, "security": 58}
        exit_code, report = self._finalize(
            project_dir, valid_evaluate_findings, self.HIGH_SCORES, monkeypatch
        )
        assert exit_code == 1
        assert "| Security | 58% |" in report
        assert not (project_dir / ".gates" / "evaluate-passed").exists()

    def test_agent_dimensions_cannot_raise_score(
        self, project_dir: Path, valid_evaluate_findings: dict, monkeypatch
    ):
        valid_evaluate_findings["dimensions"] = {k: 100 for k in EVAL_DIMENSIONS}
        low = {k: 70 for k in EVAL_DIMENSIONS}
        exit_code, report = self._finalize(project_dir, valid_evaluate_findings, low, monkeypatch)
        assert exit_code == 1
        assert "| Security | 70% |" in report
        assert "# Score: **" in report

    def test_findings_without_dimensions_use_mechanical(
        self, project_dir: Path, valid_evaluate_findings: dict, monkeypatch
    ):
        valid_evaluate_findings.pop("dimensions")
        exit_code, report = self._finalize(
            project_dir, valid_evaluate_findings, self.HIGH_SCORES, monkeypatch
        )
        assert exit_code == 0
        assert "| Security | 96% |" in report

    def test_invalid_agent_dimension_rejected(
        self, project_dir: Path, valid_evaluate_findings: dict, monkeypatch
    ):
        valid_evaluate_findings["dimensions"] = {**self.HIGH_SCORES, "security": 140}
        with pytest.raises(SystemExit) as excinfo:
            self._finalize(project_dir, valid_evaluate_findings, self.HIGH_SCORES, monkeypatch)
        assert excinfo.value.code == 2

    def test_main_evaluate_via_cli(self, project_dir: Path, valid_evaluate_findings: dict):
        (project_dir / "gates.json").write_text(
            json.dumps({"eval_threshold": 95, "test_command": "true", "lint_command": "true"})
        )
        findings_path = _write_evaluate_findings(
            project_dir, valid_evaluate_findings["slug"], valid_evaluate_findings
        )
        # CLI runs score_codebase on the tmp project which has no code — will get low scores
        # That's expected; this test verifies the CLI plumbing works
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "evaluate", str(findings_path)],
            capture_output=True,
            text=True,
            cwd=project_dir,
        )
        # Will be exit 1 (score below threshold) but should not crash
        payload = json.loads(result.stdout)
        assert "score" in payload
        assert "passed" in payload
        assert isinstance(payload["score"], int)


# --- Reviewer skill -----------------------------------------------------


@pytest.fixture
def valid_reviewer_findings() -> dict:
    return {
        "skill": "reviewer",
        "slug": "auth-module",
        "topic": "auth module",
        "findings": {"high": 0, "medium": 1, "low": 2},
        "areas_reviewed": ["code quality", "tests"],
        "summary": "One medium finding; no high severity.",
    }


def _write_reviewer_findings(project_dir: Path, slug: str, findings: dict) -> Path:
    scratch = project_dir / ".scratch" / f"reviewer_{slug}"
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / "findings.json"
    path.write_text(json.dumps(findings))
    return path


class TestReviewerSchemaValidation:
    def test_accepts_valid_findings(self, valid_reviewer_findings):
        assert fr._validate_reviewer_findings(valid_reviewer_findings) is valid_reviewer_findings

    def test_rejects_wrong_skill(self, valid_reviewer_findings):
        valid_reviewer_findings["skill"] = "assess"
        with pytest.raises(SystemExit) as exc:
            fr._validate_reviewer_findings(valid_reviewer_findings)
        assert exc.value.code == 2

    def test_rejects_negative_high_count(self, valid_reviewer_findings):
        valid_reviewer_findings["findings"]["high"] = -1
        with pytest.raises(SystemExit):
            fr._validate_reviewer_findings(valid_reviewer_findings)


class TestReviewerDecision:
    def test_passes_with_no_high_severity(self, valid_reviewer_findings):
        passed, reasons = fr._decide_reviewer(
            valid_reviewer_findings,
            CheckResult("tests", True),
            CheckResult("lint", True),
        )
        assert passed is True
        assert reasons == []

    def test_blocks_on_high_severity(self, valid_reviewer_findings):
        valid_reviewer_findings["findings"]["high"] = 2
        passed, reasons = fr._decide_reviewer(
            valid_reviewer_findings,
            CheckResult("tests", True),
            CheckResult("lint", True),
        )
        assert passed is False
        assert any("high-severity" in r for r in reasons)

    def test_blocks_on_mechanical_failure(self, valid_reviewer_findings):
        passed, reasons = fr._decide_reviewer(
            valid_reviewer_findings,
            CheckResult("tests", False, "fail"),
            CheckResult("lint", True),
        )
        assert passed is False
        assert any("test re-run failed" in r for r in reasons)


class TestReviewerEndToEnd:
    def test_writes_report_and_gate_when_passed(
        self, project_dir: Path, valid_reviewer_findings: dict, monkeypatch
    ):
        findings_path = _write_reviewer_findings(
            project_dir, valid_reviewer_findings["slug"], valid_reviewer_findings
        )
        # Stamp must exist for reviewer to pass
        stamps_dir = project_dir / ".gates" / "stamps"
        stamps_dir.mkdir(parents=True, exist_ok=True)
        (stamps_dir / "reviewer").write_text('{"skill":"reviewer","timestamp":"2026-10-10T00:00:00Z"}')
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ):
            exit_code = fr.finalize_reviewer(project_dir, findings_path)

        assert exit_code == 0
        reports = list((project_dir / "reports" / "reviewer").glob("review_*.md"))
        assert len(reports) == 1
        text = reports[0].read_text()
        assert "PASSED" in text
        assert "writer: hooks/finalize_report.py" in text

        gate_flag = project_dir / ".gates" / "reviewer-passed"
        assert gate_flag.is_file()
        assert "PASSED" in gate_flag.read_text()

    def test_no_gate_when_high_severity(
        self, project_dir: Path, valid_reviewer_findings: dict, monkeypatch
    ):
        valid_reviewer_findings["findings"]["high"] = 1
        findings_path = _write_reviewer_findings(
            project_dir, valid_reviewer_findings["slug"], valid_reviewer_findings
        )
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ):
            exit_code = fr.finalize_reviewer(project_dir, findings_path)

        assert exit_code == 1
        assert not (project_dir / ".gates" / "reviewer-passed").exists()
        reports = list((project_dir / "reports" / "reviewer").glob("review_*.md"))
        assert "BLOCKED" in reports[0].read_text()
        assert "PASSED —" not in reports[0].read_text()


# --- Assess skill -------------------------------------------------------


@pytest.fixture
def valid_assess_findings() -> dict:
    return {
        "skill": "assess",
        "slug": "api-layer",
        "topic": "API layer fitness",
        "findings": {"fix_now": 0, "consider": 2, "good": 4},
        "summary": "Architecture fit for current scale.",
    }


def _write_assess_findings(project_dir: Path, slug: str, findings: dict) -> Path:
    scratch = project_dir / ".scratch" / f"assess_{slug}"
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / "findings.json"
    path.write_text(json.dumps(findings))
    return path


class TestAssessSchemaValidation:
    def test_accepts_valid_findings(self, valid_assess_findings):
        assert fr._validate_assess_findings(valid_assess_findings) is valid_assess_findings

    def test_rejects_wrong_skill(self, valid_assess_findings):
        valid_assess_findings["skill"] = "reviewer"
        with pytest.raises(SystemExit) as exc:
            fr._validate_assess_findings(valid_assess_findings)
        assert exc.value.code == 2

    def test_rejects_negative_fix_now(self, valid_assess_findings):
        valid_assess_findings["findings"]["fix_now"] = -1
        with pytest.raises(SystemExit):
            fr._validate_assess_findings(valid_assess_findings)


class TestAssessDecision:
    def test_passes_with_no_critical(self, valid_assess_findings):
        passed, reasons = fr._decide_assess(
            valid_assess_findings,
            CheckResult("tests", True),
            CheckResult("lint", True),
        )
        assert passed is True
        assert reasons == []

    def test_blocks_on_fix_now(self, valid_assess_findings):
        valid_assess_findings["findings"]["fix_now"] = 1
        passed, reasons = fr._decide_assess(
            valid_assess_findings,
            CheckResult("tests", True),
            CheckResult("lint", True),
        )
        assert passed is False
        assert any("fix_now" in r or "critical" in r for r in reasons)


class TestAssessEndToEnd:
    def test_writes_report_and_gate_when_passed(
        self, project_dir: Path, valid_assess_findings: dict, monkeypatch
    ):
        findings_path = _write_assess_findings(
            project_dir, valid_assess_findings["slug"], valid_assess_findings
        )
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ):
            exit_code = fr.finalize_assess(project_dir, findings_path)

        assert exit_code == 0
        reports = list((project_dir / "reports" / "assess").glob("assess_*.md"))
        assert len(reports) == 1
        text = reports[0].read_text()
        assert "PASSED" in text
        assert "writer: hooks/finalize_report.py" in text

        gate_flag = project_dir / ".gates" / "assess-passed"
        assert gate_flag.is_file()
        assert "PASSED" in gate_flag.read_text()

    def test_no_gate_when_critical(
        self, project_dir: Path, valid_assess_findings: dict, monkeypatch
    ):
        valid_assess_findings["findings"]["fix_now"] = 2
        findings_path = _write_assess_findings(
            project_dir, valid_assess_findings["slug"], valid_assess_findings
        )
        monkeypatch.chdir(project_dir)

        with patch.object(
            fc, "detect_and_run_tests", return_value=CheckResult("tests", True)
        ), patch.object(
            fc, "detect_and_run_lint", return_value=CheckResult("lint", True)
        ):
            exit_code = fr.finalize_assess(project_dir, findings_path)

        assert exit_code == 1
        assert not (project_dir / ".gates" / "assess-passed").exists()
        reports = list((project_dir / "reports" / "assess").glob("assess_*.md"))
        assert "BLOCKED" in reports[0].read_text()
        assert "[!!]" in reports[0].read_text()


class TestStampVerification:
    """Stamp checks — finalize verifies skill stamps before trusting agent claims."""

    def test_blocks_reviewer_claimed_without_stamp(self, project_dir, valid_findings):
        """Precommit blocks when findings claim reviewer_called but no stamp exists."""
        valid_findings["reviewer_gate"] = {
            "code_changed": True,
            "reviewer_called": True,
            "called_by_precommit": False,
            "issues_found": 0,
            "blocked": False,
        }
        stamp_issues = fr._check_stamps(project_dir, valid_findings)
        assert any("reviewer" in i.lower() and "stamp" in i.lower() for i in stamp_issues)

    def test_passes_reviewer_claimed_with_stamp(self, project_dir, valid_findings):
        """No stamp issue when reviewer stamp exists and reviewer_called is true."""
        valid_findings["reviewer_gate"] = {
            "code_changed": True,
            "reviewer_called": True,
            "called_by_precommit": False,
            "issues_found": 0,
            "blocked": False,
        }
        stamps_dir = project_dir / ".gates" / "stamps"
        stamps_dir.mkdir(parents=True, exist_ok=True)
        (stamps_dir / "reviewer").write_text('{"skill":"reviewer","timestamp":"2026-10-10T00:00:00Z"}')
        stamp_issues = fr._check_stamps(project_dir, valid_findings)
        assert not any("reviewer" in i.lower() for i in stamp_issues)

    def test_reviewer_blocks_without_stamp(self, project_dir):
        """Reviewer finalize blocks when no reviewer stamp exists."""
        stamp_issues = fr._check_skill_stamp(project_dir, "reviewer")
        assert len(stamp_issues) > 0
        assert any("reviewer" in i.lower() for i in stamp_issues)

    @staticmethod
    def _write_stamp(project_dir, skill, content):
        stamps_dir = project_dir / ".gates" / "stamps"
        stamps_dir.mkdir(parents=True, exist_ok=True)
        (stamps_dir / skill).write_text(content)

    def test_rejects_non_json_stamp(self, project_dir):
        """A stamp that is not the hook's JSON format is treated as forged."""
        self._write_stamp(project_dir, "reviewer", "cli_stamp\n")
        stamp_issues = fr._check_skill_stamp(project_dir, "reviewer")
        assert len(stamp_issues) == 1
        assert "unreadable" in stamp_issues[0].lower()

    def test_rejects_cli_stamp_on_claude_code(self, project_dir, monkeypatch):
        """On Claude Code the hook writes stamps; a cli-sourced stamp is a bypass."""
        monkeypatch.setenv("CLAUDECODE", "1")
        monkeypatch.delenv("AGENT_TOOLKIT_TOOL", raising=False)
        self._write_stamp(
            project_dir, "reviewer",
            '{"skill":"reviewer","timestamp":"2026-10-12T00:00:00+00:00","source":"cli"}',
        )
        stamp_issues = fr._check_skill_stamp(project_dir, "reviewer")
        assert len(stamp_issues) == 1
        assert "cli" in stamp_issues[0].lower()
        assert "claude code" in stamp_issues[0].lower()

    def test_accepts_cli_stamp_on_other_host(self, project_dir, monkeypatch):
        """Cursor and friends have no Skill hook, so cli stamps are their only option."""
        monkeypatch.delenv("CLAUDECODE", raising=False)
        monkeypatch.setenv("AGENT_TOOLKIT_TOOL", "cursor")
        self._write_stamp(
            project_dir, "reviewer",
            '{"skill":"reviewer","timestamp":"2026-10-12T00:00:00+00:00","source":"cli"}',
        )
        assert fr._check_skill_stamp(project_dir, "reviewer") == []

    def test_rejects_stamp_for_different_skill(self, project_dir):
        """A hook stamp copied from another skill does not count."""
        self._write_stamp(
            project_dir, "reviewer",
            '{"skill":"implementation","timestamp":"2026-10-12T00:00:00+00:00"}',
        )
        stamp_issues = fr._check_skill_stamp(project_dir, "reviewer")
        assert len(stamp_issues) == 1
        assert "implementation" in stamp_issues[0]

    def test_check_stamps_rejects_forged_reviewer_stamp(self, project_dir, valid_findings, monkeypatch):
        """_check_stamps applies the same content validation as _check_skill_stamp."""
        monkeypatch.setenv("CLAUDECODE", "1")
        monkeypatch.delenv("AGENT_TOOLKIT_TOOL", raising=False)
        valid_findings["reviewer_gate"] = {
            "code_changed": True,
            "reviewer_called": True,
            "called_by_precommit": False,
            "issues_found": 0,
            "blocked": False,
        }
        self._write_stamp(project_dir, "reviewer", "cli_stamp\n")
        stamp_issues = fr._check_stamps(project_dir, valid_findings)
        assert any("reviewer" in i.lower() and "unreadable" in i.lower() for i in stamp_issues)

    def test_blocks_execution_plan_deleted(self, project_dir, valid_findings):
        """Precommit blocks when execution plan stamp exists but file is missing."""
        # Simulate: implementation was invoked (stamp exists) but plan file deleted
        stamps_dir = project_dir / ".gates" / "stamps"
        stamps_dir.mkdir(parents=True, exist_ok=True)
        (stamps_dir / "implementation").write_text('{"skill":"implementation","timestamp":"2026-10-10T00:00:00Z"}')
        # No .scratch/execution-plan.json — it was deleted
        stamp_issues = fr._check_stamps(project_dir, valid_findings)
        assert any("execution plan" in i.lower() for i in stamp_issues)


class TestReviewDepthCheck:
    """Review depth verification — safe/standard modes only."""

    def test_depth_blocks_no_role_agents_safe(self):
        """Safe mode blocks when reviewer stamp exists but no role agents spawned."""
        audit = {"available": True, "role_agents_spawned": 0}
        issues = fr._check_review_depth(audit, "safe", reviewer_stamp=True)
        assert len(issues) > 0
        assert any("role" in i.lower() and "agent" in i.lower() for i in issues)

    def test_depth_passes_with_role_agents_safe(self):
        """Safe mode passes when role agents were spawned."""
        audit = {"available": True, "role_agents_spawned": 2}
        issues = fr._check_review_depth(audit, "safe", reviewer_stamp=True)
        assert len(issues) == 0

    def test_depth_skipped_in_default_mode(self):
        """Default mode does not enforce review depth."""
        audit = {"available": True, "role_agents_spawned": 0}
        issues = fr._check_review_depth(audit, "default", reviewer_stamp=True)
        assert len(issues) == 0

    def test_depth_blocks_in_standard_mode(self):
        """Standard mode also enforces review depth."""
        audit = {"available": True, "role_agents_spawned": 0}
        issues = fr._check_review_depth(audit, "standard", reviewer_stamp=True)
        assert len(issues) > 0


class TestRandomSpotCheck:
    """Random spot checks on changed files — safe/standard modes only."""

    def test_spot_check_finds_swallowed_exception(self, tmp_path):
        """Detects bare except:pass in changed files."""
        src = tmp_path / "src" / "app.py"
        src.parent.mkdir(parents=True)
        src.write_text("try:\n    do_thing()\nexcept:\n    pass\n")
        warnings = fr._spot_check_files([str(src)])
        assert any("swallowed" in w.lower() or "except" in w.lower() for w in warnings)

    def test_spot_check_finds_todo_in_error(self, tmp_path):
        """Detects TODO/FIXME in error handling paths."""
        src = tmp_path / "src" / "handler.py"
        src.parent.mkdir(parents=True)
        src.write_text("except ValueError:\n    # TODO: handle this properly\n    raise\n")
        warnings = fr._spot_check_files([str(src)])
        assert any("todo" in w.lower() for w in warnings)

    def test_spot_check_clean_code(self, tmp_path):
        """No warnings for clean code."""
        src = tmp_path / "src" / "clean.py"
        src.parent.mkdir(parents=True)
        src.write_text("def greet(name: str) -> str:\n    return f'Hello {name}'\n")
        warnings = fr._spot_check_files([str(src)])
        assert len(warnings) == 0

    def test_spot_check_skipped_default_mode(self):
        """Default mode does not run spot checks."""
        warnings = fr._maybe_spot_check([], "default", force=True)
        assert len(warnings) == 0

    def test_spot_check_runs_in_safe_mode(self, tmp_path):
        """Safe mode runs spot checks."""
        src = tmp_path / "src" / "bad.py"
        src.parent.mkdir(parents=True)
        src.write_text("except:\n    pass\n")
        warnings = fr._maybe_spot_check([str(src)], "safe", force=True)
        assert len(warnings) > 0


class TestAnOlderPassOfTheOtherGatesDoesNotOutliveALaterRun:
    """The same rule as for precommit, for evaluate, reviewer and assess."""

    PASSING = CheckResult("tests", True, "all pass")
    FAILING = CheckResult("python3 -m pytest", False, "1 failed")
    CLEAN = CheckResult("lint", True, "clean")

    def _run(self, skill: str, project_dir: Path, findings_path: Path, tests: CheckResult, force_pass: bool = False) -> int:
        handler = getattr(fr, f"finalize_{skill}")
        with patch.object(fc, "detect_and_run_tests", return_value=tests), \
                patch.object(fc, "detect_and_run_lint", return_value=self.CLEAN), \
                patch.object(fc, "_check_skill_stamp", return_value=[]), \
                patch.object(fc, "_check_review_depth", return_value=[]):
            if force_pass and skill == "evaluate":  # the score of an empty project is below the threshold
                with patch.object(fr, "_decide_evaluate", return_value=(True, 97, [])):
                    return handler(project_dir, findings_path)
            return handler(project_dir, findings_path)

    def _pass_once(self, skill: str, project_dir: Path, request, monkeypatch) -> tuple:
        findings = request.getfixturevalue(f"valid_{skill}_findings")
        writer = {"evaluate": _write_evaluate_findings, "reviewer": _write_reviewer_findings, "assess": _write_assess_findings}
        findings_path = writer[skill](project_dir, findings["slug"], findings)
        monkeypatch.chdir(project_dir)
        assert self._run(skill, project_dir, findings_path, self.PASSING, force_pass=True) == 0
        gate_flag = project_dir / ".gates" / f"{skill}-passed"
        assert gate_flag.is_file()
        return findings_path, gate_flag

    @pytest.mark.parametrize("skill", ["evaluate", "reviewer", "assess"])
    def test_a_pass_then_a_failing_run_leaves_no_pass(self, skill: str, project_dir: Path, request, monkeypatch):
        findings_path, gate_flag = self._pass_once(skill, project_dir, request, monkeypatch)

        exit_code = self._run(skill, project_dir, findings_path, self.FAILING)

        assert exit_code == 1
        assert not gate_flag.exists()

    @pytest.mark.parametrize("skill", ["evaluate", "reviewer", "assess"])
    def test_a_pass_then_an_unreadable_findings_file_leaves_no_pass(
        self, skill: str, project_dir: Path, request, monkeypatch
    ):
        findings_path, gate_flag = self._pass_once(skill, project_dir, request, monkeypatch)
        findings_path.write_text('{"skill": "' + skill + '", "slug": ')

        with pytest.raises(SystemExit) as stopped:
            self._run(skill, project_dir, findings_path, self.PASSING)

        assert stopped.value.code == 2
        assert not gate_flag.exists()

    @pytest.mark.parametrize("skill", ["reviewer", "assess"])
    def test_a_passing_run_still_writes_the_pass(self, skill: str, project_dir: Path, request, monkeypatch):
        findings_path, gate_flag = self._pass_once(skill, project_dir, request, monkeypatch)

        assert self._run(skill, project_dir, findings_path, self.PASSING) == 0
        assert gate_flag.is_file()
