#!/usr/bin/env python3
"""Tests for Bash source-write detection — invalidates precommit on Bash file edits."""

import json
from pathlib import Path

import pytest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from session_monitor import _detect_bash_source_write  # noqa: E402


class TestBashSourceWriteDetection:
    """Detect Bash commands that write to source files."""

    def test_sed_inplace_detected(self):
        assert _detect_bash_source_write("sed -i 's/old/new/g' src/app.py")

    def test_echo_redirect_detected(self):
        assert _detect_bash_source_write('echo "code" > src/app.py')

    def test_cat_heredoc_redirect_detected(self):
        assert _detect_bash_source_write("cat << 'EOF' > src/handler.ts")

    def test_tee_detected(self):
        assert _detect_bash_source_write("tee src/utils.py")

    def test_cp_to_source_detected(self):
        assert _detect_bash_source_write("cp backup.py src/app.py")

    def test_patch_detected(self):
        assert _detect_bash_source_write("patch < fix.patch")

    def test_mv_to_source_detected(self):
        assert _detect_bash_source_write("mv old.py src/new.py")

    # Non-source writes — should NOT trigger
    def test_echo_without_redirect_ignored(self):
        assert not _detect_bash_source_write('echo "hello world"')

    def test_git_commands_ignored(self):
        assert not _detect_bash_source_write("git commit -m 'feat'")
        assert not _detect_bash_source_write("git push origin main")
        assert not _detect_bash_source_write("git status")

    def test_write_to_markdown_ignored(self):
        assert not _detect_bash_source_write('echo "text" > README.md')

    def test_write_to_json_ignored(self):
        assert not _detect_bash_source_write('echo "{}" > config.json')

    def test_pytest_ignored(self):
        assert not _detect_bash_source_write("python3 -m pytest tests/ -q")

    def test_ls_ignored(self):
        assert not _detect_bash_source_write("ls -la src/")

    def test_cat_read_ignored(self):
        assert not _detect_bash_source_write("cat src/app.py")

    def test_write_to_scratch_ignored(self):
        assert not _detect_bash_source_write('echo "{}" > .scratch/state.json')

    def test_write_to_hooks_ignored(self):
        assert not _detect_bash_source_write("sed -i 's/x/y/' hooks/init.py")


class TestBashPrecommitInvalidation:
    """Bash source writes clear precommit-passed flag."""

    def test_sed_clears_precommit(self, tmp_path):
        gates_dir = tmp_path / ".gates"
        gates_dir.mkdir()
        (gates_dir / "precommit-passed").write_text("READY")
        (tmp_path / "gates.json").write_text('{"mode": "default"}')

        from session_monitor import _invalidate_precommit_on_bash
        _invalidate_precommit_on_bash("sed -i 's/old/new/' src/app.py", tmp_path)
        assert not (gates_dir / "precommit-passed").exists()

    def test_safe_command_keeps_precommit(self, tmp_path):
        gates_dir = tmp_path / ".gates"
        gates_dir.mkdir()
        (gates_dir / "precommit-passed").write_text("READY")
        (tmp_path / "gates.json").write_text('{"mode": "default"}')

        from session_monitor import _invalidate_precommit_on_bash
        _invalidate_precommit_on_bash("python3 -m pytest tests/ -q", tmp_path)
        assert (gates_dir / "precommit-passed").is_file()

    def test_skipped_in_minimal_mode(self, tmp_path):
        gates_dir = tmp_path / ".gates"
        gates_dir.mkdir()
        (gates_dir / "precommit-passed").write_text("READY")
        (tmp_path / "gates.json").write_text('{"mode": "minimal"}')

        from session_monitor import _invalidate_precommit_on_bash
        _invalidate_precommit_on_bash("sed -i 's/old/new/' src/app.py", tmp_path)
        assert (gates_dir / "precommit-passed").is_file()


class TestAnEditCancelsThePass:
    """A pass is for the files as they were when precommit ran: an edit after it means precommit runs again."""

    @pytest.fixture
    def passed(self, tmp_path, monkeypatch):
        (tmp_path / ".gates").mkdir()
        (tmp_path / ".gates" / "precommit-passed").write_text("READY")
        (tmp_path / "gates.json").write_text('{"mode": "default"}')
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def _after(self, tool, file_path):
        from session_monitor import handle_post_tool_use
        from session_state import SessionState

        return handle_post_tool_use(SessionState(session_start="2026-12-23T20:00:00Z"), "ok", tool_name=tool, file_path=str(file_path))[1] or ""

    @pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit", "NotebookEdit"])
    def test_every_edit_tool_cancels_it_and_says_so(self, passed, tool):
        told = self._after(tool, passed / "src" / "app.py")

        assert not (passed / ".gates" / "precommit-passed").exists()
        assert "app.py" in told and "/precommit" in told

    @pytest.mark.parametrize("name", ["tests/test_app.py", "package.json", "web/page.vue", "db/1_users.sql", "scripts/build.sh", "hooks/pre.py", "Dockerfile"])
    def test_any_file_that_can_change_what_the_project_does(self, passed, name):
        self._after("Edit", name)
        assert not (passed / ".gates" / "precommit-passed").exists()

    @pytest.mark.parametrize("name", ["README.md", "docs/notes.txt", ".scratch/precommit_a/findings.json", ".session/state.json", "../elsewhere/app.py"])
    def test_notes_the_toolkits_own_files_and_other_projects_leave_it(self, passed, name):
        assert self._after("Write", name) == ""
        assert (passed / ".gates" / "precommit-passed").is_file()

    def test_reading_leaves_it(self, passed):
        self._after("Read", passed / "src" / "app.py")
        assert (passed / ".gates" / "precommit-passed").is_file()

    def test_with_no_pass_there_is_nothing_to_say(self, passed):
        (passed / ".gates" / "precommit-passed").unlink()
        assert self._after("Edit", passed / "src" / "app.py") == ""

    @pytest.mark.parametrize("mode, stays", [("minimal", True), ("tdd", True), ("guarded", False), ("standard", False), ("safe", False)])
    def test_in_every_mode_that_asks_for_a_precommit(self, passed, mode, stays):
        (passed / "gates.json").write_text(json.dumps({"mode": mode}))
        self._after("Edit", passed / "src" / "app.py")
        assert (passed / ".gates" / "precommit-passed").is_file() is stays

    def test_bash_does_the_same_in_guarded_mode(self, passed):
        from session_monitor import _invalidate_precommit_on_bash

        (passed / "gates.json").write_text('{"mode": "guarded"}')
        _invalidate_precommit_on_bash("sed -i 's/old/new/' src/app.py", passed)
        assert not (passed / ".gates" / "precommit-passed").exists()


@pytest.mark.parametrize("name, cancelled", [
    ("requirements.txt", True), ("requirements/dev.txt", True), ("CMakeLists.txt", True), ("data/rates.txt", True), ("requirements.in", True),
    ("README.md", False), ("docs/start.rst", False), ("docs/notes.txt", False), ("LICENSE.txt", False), ("CHANGELOG.txt", False),
])
def test_only_notes_leave_the_pass_in_place(tmp_path, name, cancelled):
    from session_monitor import _invalidate_precommit_on_edit

    (tmp_path / "gates.json").write_text('{"mode": "default"}')
    flag = tmp_path / ".gates" / "precommit-passed"
    flag.parent.mkdir()
    flag.write_text("x")

    _invalidate_precommit_on_edit("Edit", name, tmp_path)

    assert flag.exists() is not cancelled
