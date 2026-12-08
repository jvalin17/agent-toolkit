"""The precommit scans see everything that differs from the last commit, staged or not."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from finalize_precommit import _collect_diff_checks

SOURCE = "def retry_budget(attempts):\n    return max(0, 3 - attempts)\n"
# The marker is joined here so this file does not itself read as a suppression.
SUPPRESSED_TEST = "import billing  # " + "noqa: F401\n\n\ndef test_total():\n    assert billing\n"


def _git(project: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=Ana", "-c", "user.email=ana@example.com", *args],
                   cwd=project, check=True, capture_output=True)


@pytest.fixture
def project(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "notes.md").write_text("Billing notes\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "Start")
    return tmp_path


def test_unstaged_changes_are_scanned_when_something_else_is_staged(project):
    """A staged rename used to be the whole diff: it has no added lines, so nothing was checked."""
    _git(project, "mv", "notes.md", "billing-notes.md")
    (project / "app").mkdir()
    (project / "app" / "billing.py").write_text(SOURCE)
    (project / "tests").mkdir()
    (project / "tests" / "test_billing.py").write_text(SUPPRESSED_TEST)
    _git(project, "add", "-N", "app", "tests")

    found = _collect_diff_checks(project)

    assert len(found["noqa_in_tests"]) == 1
    assert any("retry_budget" in warning for warning in found["untested"])


def test_staged_changes_are_scanned(project):
    (project / "app").mkdir()
    (project / "app" / "billing.py").write_text(SOURCE)
    _git(project, "add", "-A")

    assert any("retry_budget" in warning for warning in _collect_diff_checks(project)["untested"])


def test_a_staged_file_edited_again_is_scanned_as_it_is_now(project):
    (project / "tests").mkdir()
    (project / "tests" / "test_billing.py").write_text("def test_total():\n    assert 2 + 2 == 4\n")
    _git(project, "add", "-A")
    (project / "tests" / "test_billing.py").write_text(SUPPRESSED_TEST)

    assert len(_collect_diff_checks(project)["noqa_in_tests"]) == 1


def test_a_project_with_no_commit_yet_falls_back_to_what_is_staged(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "billing.py").write_text(SOURCE)
    _git(tmp_path, "add", "-A")

    assert any("retry_budget" in warning for warning in _collect_diff_checks(tmp_path)["untested"])


def test_nothing_changed_means_nothing_found(project):
    found = _collect_diff_checks(project)

    assert (found["diff_text"].strip(), found["untested"], found["noqa_in_tests"]) == ("", [], [])
