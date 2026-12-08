"""Tests for hooks/check_doc_write.sh — blocks writes outside project directory."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "hooks"))

HOOK_PATH = Path(__file__).parent.parent / "hooks" / "check_doc_write.sh"


def run_hook(file_path: str, cwd: str = None) -> subprocess.CompletedProcess:
    """Run check_doc_write.sh with a Write tool input on stdin."""
    payload = json.dumps({
        "tool_name": "Write",
        "tool_input": {"file_path": file_path, "content": "test"},
    })
    return subprocess.run(
        ["bash", str(HOOK_PATH)],
        input=payload,
        capture_output=True,
        text=True,
        cwd=cwd or os.getcwd(),
        timeout=5,
    )


class TestDocGuardHook:
    """check_doc_write.sh blocks writes outside the project directory."""

    def test_allows_write_inside_project(self, tmp_path):
        """Writes inside CWD are allowed (exit 0, no output)."""
        target = str(tmp_path / "src" / "main.py")
        (tmp_path / "src").mkdir()
        result = run_hook(target, cwd=str(tmp_path))
        assert result.returncode == 0
        # No blocking JSON output
        assert "block" not in result.stdout

    def test_blocks_write_outside_project(self, tmp_path):
        """Writes outside CWD are blocked with JSON decision."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside_file = str(tmp_path / "other" / "secret.txt")
        result = run_hook(outside_file, cwd=str(project_dir))
        assert result.returncode == 0  # Hook outputs JSON, doesn't exit non-zero
        output = json.loads(result.stdout)
        assert output["decision"] == "block"
        assert "outside" in output["reason"].lower()

    def test_allows_claude_config_writes(self, tmp_path):
        """Writes to ~/.claude/ are always allowed."""
        home = os.environ.get("HOME", "/tmp")
        target = f"{home}/.claude/memory/test.md"
        result = run_hook(target, cwd=str(tmp_path))
        assert result.returncode == 0
        assert "block" not in result.stdout

    def test_no_path_is_allowed(self, tmp_path):
        """Empty file_path doesn't crash — exits 0."""
        payload = json.dumps({
            "tool_name": "Write",
            "tool_input": {},
        })
        result = subprocess.run(
            ["bash", str(HOOK_PATH)],
            input=payload,
            capture_output=True,
            text=True,
            cwd=str(tmp_path),
            timeout=5,
        )
        assert result.returncode == 0

    def test_allows_write_in_git_root_from_subdirectory(self, tmp_path):
        """Writes to sibling dirs within git root are allowed (monorepo)."""
        # Set up a real git repo with a subdirectory
        subprocess.run(["git", "init", str(tmp_path)], capture_output=True)
        (tmp_path / "frontend").mkdir()
        (tmp_path / "tests" / "agents").mkdir(parents=True)
        target = str(tmp_path / "tests" / "agents" / "test_thing.py")
        # CWD is the subdirectory, target is sibling — should be allowed
        result = run_hook(target, cwd=str(tmp_path / "frontend"))
        assert result.returncode == 0
        assert "block" not in result.stdout

    def test_blocks_write_outside_git_root(self, tmp_path):
        """Writes outside git root are still blocked even with git detection."""
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], capture_output=True)
        (repo / "frontend").mkdir()
        outside = str(tmp_path / "other" / "file.txt")
        result = run_hook(outside, cwd=str(repo / "frontend"))
        assert result.returncode == 0
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_allows_write_inside_project_when_parent_dir_missing(self, tmp_path):
        """A new folder inside the project is still inside the project."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        target = str(project_dir / "new_dir" / "deeper" / "page.html")
        result = run_hook(target, cwd=str(project_dir))
        assert result.returncode == 0
        assert "block" not in result.stdout

    def test_blocks_dotdot_escape_through_missing_dir(self, tmp_path):
        """`..` after a folder that does not exist must not hide an outside target."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        target = f"{project_dir}/missing_dir/../../outside.txt"
        result = run_hook(target, cwd=str(project_dir))
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_blocks_dotdot_escape_through_existing_dir(self, tmp_path):
        """`..` through a real folder resolves to the outside target and is blocked."""
        project_dir = tmp_path / "project"
        (project_dir / "src").mkdir(parents=True)
        target = f"{project_dir}/src/../../outside.txt"
        result = run_hook(target, cwd=str(project_dir))
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_blocks_write_through_symlinked_dir(self, tmp_path):
        """A folder inside the project that links outside it is outside."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside_dir = tmp_path / "elsewhere"
        outside_dir.mkdir()
        (project_dir / "link").symlink_to(outside_dir, target_is_directory=True)
        target = str(project_dir / "link" / "file.txt")
        result = run_hook(target, cwd=str(project_dir))
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_blocks_write_to_symlinked_file(self, tmp_path):
        """A file inside the project that links to an outside file is outside."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside_file = tmp_path / "outside.txt"
        outside_file.write_text("x")
        (project_dir / "alias.txt").symlink_to(outside_file)
        result = run_hook(str(project_dir / "alias.txt"), cwd=str(project_dir))
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_blocks_sibling_dir_sharing_the_project_name_prefix(self, tmp_path):
        """/x/project-other is not inside /x/project."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (tmp_path / "project-other").mkdir()
        target = str(tmp_path / "project-other" / "file.txt")
        result = run_hook(target, cwd=str(project_dir))
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_blocks_notebook_edit_outside_project(self, tmp_path):
        """NotebookEdit names its target notebook_path; it is checked the same way."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        payload = json.dumps({
            "tool_name": "NotebookEdit",
            "tool_input": {"notebook_path": str(tmp_path / "other" / "n.ipynb")},
        })
        result = subprocess.run(
            ["bash", str(HOOK_PATH)],
            input=payload, capture_output=True, text=True,
            cwd=str(project_dir), timeout=5,
        )
        output = json.loads(result.stdout)
        assert output["decision"] == "block"

    def test_block_message_includes_file_path(self, tmp_path):
        """Block reason mentions the offending path for user clarity."""
        project_dir = tmp_path / "myproject"
        project_dir.mkdir()
        outside = "/etc/passwd"
        result = run_hook(outside, cwd=str(project_dir))
        output = json.loads(result.stdout)
        assert outside in output["reason"]


def _run(payload: str, cwd: Path, env: dict = None) -> subprocess.CompletedProcess:
    base = {key: value for key, value in os.environ.items() if key not in ("CLAUDE_PROJECT_DIR", "AGENT_TOOLKIT_DEV")}
    base.update(env or {})
    return subprocess.run(
        ["/bin/bash", str(HOOK_PATH)], input=payload, capture_output=True, text=True,
        cwd=str(cwd), timeout=10, env=base,
    )


def _write(path: str) -> str:
    return json.dumps({"tool_name": "Write", "tool_input": {"file_path": path, "content": "x"}})


def _bin_with(tmp_path: Path, *programs: str) -> str:
    """A folder holding only the named programs, to use as the whole PATH."""
    import shutil

    folder = tmp_path / "bin"
    folder.mkdir()
    for program in programs:
        (folder / program).symlink_to(shutil.which(program))
    return str(folder)


class TestDocGuardFailsClosed:
    """The guard must refuse when it cannot tell, and say so in valid JSON."""

    def test_blocks_outside_write_when_jq_is_not_installed(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        path = _bin_with(tmp_path, "python3", "dirname", "git")

        result = _run(_write(str(tmp_path / "other" / "notes.txt")), project, {"PATH": path})

        assert json.loads(result.stdout)["decision"] == "block"

    def test_blocks_input_that_is_not_json(self, tmp_path):
        result = _run('{"tool_name": "Write", "tool_input": {"file_path": "/etc/hos', tmp_path)

        output = json.loads(result.stdout)
        assert output["decision"] == "block"
        assert "could not be read" in output["reason"]

    def test_blocks_and_names_python_when_python_is_not_installed(self, tmp_path):
        path = _bin_with(tmp_path, "dirname")

        result = _run(_write(str(tmp_path / "src" / "app.py")), tmp_path, {"PATH": path})

        output = json.loads(result.stdout)
        assert output["decision"] == "block"
        assert "python3" in output["reason"]

    def test_a_path_with_quotes_still_gives_valid_json(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        target = str(tmp_path / 'the "other" place' / "it's.txt")

        output = json.loads(_run(_write(target), project).stdout)

        assert output["decision"] == "block"
        assert target in output["reason"]


class TestDocGuardNeverFailsOpen:
    """Whatever goes wrong inside the guard, the answer is a block, never silence."""

    def _outside(self, tmp_path: Path) -> bytes:
        return _write(str(tmp_path / "other" / "notes.txt")).encode()

    def _run_bytes(self, payload: bytes, cwd: Path, env: dict = None) -> subprocess.CompletedProcess:
        base = {key: value for key, value in os.environ.items() if key not in ("CLAUDE_PROJECT_DIR", "AGENT_TOOLKIT_DEV")}
        base.update(env or {})
        return subprocess.run(
            ["/bin/bash", str(HOOK_PATH)], input=payload, capture_output=True, cwd=str(cwd), timeout=10, env=base,
        )

    def test_input_that_is_not_utf8_is_blocked(self, tmp_path):
        result = self._run_bytes(b'{"tool_input": {"file_path": "/etc/\xff\xfe"}}', tmp_path, {"LC_ALL": "en_US.UTF-8"})

        assert json.loads(result.stdout)["decision"] == "block"

    def test_a_python_that_fails_is_blocked(self, tmp_path):
        folder = tmp_path / "bin"
        folder.mkdir()
        (folder / "python3").write_text("#!/bin/sh\nexit 1\n")
        (folder / "python3").chmod(0o755)
        (folder / "dirname").symlink_to("/usr/bin/dirname")
        project = tmp_path / "project"
        project.mkdir()

        result = self._run_bytes(self._outside(tmp_path), project, {"PATH": str(folder)})

        output = json.loads(result.stdout)
        assert output["decision"] == "block"
        assert "What to do:" in output["reason"]

    def test_a_working_folder_that_was_deleted_is_blocked(self, tmp_path):
        import check_doc_write

        def gone():
            raise FileNotFoundError("cwd was removed")

        printed = []
        check_doc_write.main(read=lambda: _write("/etc/hosts"), getcwd=gone, emit=printed.append)

        assert json.loads(printed[0])["decision"] == "block"

    def test_a_launch_folder_of_slash_opens_nothing(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()

        result = _run(_write(str(tmp_path / "other" / "notes.txt")), project, {"CLAUDE_PROJECT_DIR": "/"})

        assert json.loads(result.stdout)["decision"] == "block"


class TestDocGuardMessage:
    def test_block_says_what_to_do_next(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()

        reason = json.loads(_run(_write(str(tmp_path / "other" / "notes.txt")), project).stdout)["reason"]

        assert "What to do:" in reason
        assert "inside the project" in reason
        assert "ask the user" in reason


class TestDocGuardWhatCountsAsTheProject:
    def test_the_claude_folder_counts_before_it_exists(self, tmp_path):
        home = tmp_path / "home"
        home.mkdir()
        project = tmp_path / "project"
        project.mkdir()

        result = _run(_write(str(home / ".claude" / "memory" / "notes.md")), project, {"HOME": str(home)})

        assert result.stdout.strip() == ""

    def test_a_folder_beside_a_claude_folder_that_does_not_exist_is_still_outside(self, tmp_path):
        home = tmp_path / "home"
        home.mkdir()
        project = tmp_path / "project"
        project.mkdir()

        result = _run(_write(str(home / ".claude-other" / "notes.md")), project, {"HOME": str(home)})

        assert json.loads(result.stdout)["decision"] == "block"

    def test_the_folder_the_session_was_launched_in_counts_when_working_in_a_subfolder(self, tmp_path):
        project = tmp_path / "project"
        (project / "backend").mkdir(parents=True)

        result = _run(
            _write(str(project / "README.md")), project / "backend", {"CLAUDE_PROJECT_DIR": str(project)},
        )

        assert result.stdout.strip() == ""

    def test_a_launch_folder_does_not_open_anything_outside_it(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()

        result = _run(
            _write(str(tmp_path / "other" / "notes.txt")), project, {"CLAUDE_PROJECT_DIR": str(project)},
        )

        assert json.loads(result.stdout)["decision"] == "block"

    def test_the_project_spelled_in_another_letter_case_is_still_the_project(self, tmp_path):
        project = tmp_path / "Project"
        (project / "src").mkdir(parents=True)
        if not (tmp_path / "project").exists():
            pytest.skip("this file system tells upper and lower case apart")

        result = _run(_write(str(tmp_path / "project" / "src" / "app.py")), project)

        assert result.stdout.strip() == ""

    def test_the_project_folder_itself_is_not_a_file_inside_it(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()

        assert json.loads(_run(_write(str(project)), project).stdout)["decision"] == "block"
