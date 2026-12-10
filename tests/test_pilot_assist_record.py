"""The work record of a /pilot-assist run: hooks write down what was done.

A run starts when a hook sees /pilot-assist invoked, not when the agent says so. Skills,
edits, test commands and commits are added by the hooks that see them; the agent reads the
record through run_function("pilot_assist_status") and cannot write it.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import gate_integrity
import pilot_assist_record as work_record
import session_monitor
from gate_cleanup import run_gate_cleanup
from gate_hook import _required_skills_for_action, load_gate_config
from path_protection import check_protected_paths
from pilot_assist_record import (
    RECORD_RELATIVE, RUN_RELATIVE, close_run, invoked_task, is_test_command, read_record, record_edit,
    run_is_open, start_run, summary,
)
from pilot_assist_state import run_is_going, state_path
from route_to_skill import run_route_to_skill
from session_monitor import SessionState, handle_post_tool_use
from skill_passed import run_skill_passed
from skill_pull import run_function, stamp_skill

GIT_IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")
COMMIT_EVENT = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m work"}})
TASK = "add CSV export to the invoices page"


def _git(project: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True).stdout.strip()


def _commit(project: Path, message: str) -> str:
    _git(project, "add", "-A")
    _git(project, *GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", message)
    return _git(project, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "gates.json").write_text(json.dumps(
        {"gate_mode": "legacy", "mode": "guarded", "test_command": "true", "lint_command": "true"}))
    (root / ".gitignore").write_text(".session/\n.gates/\n.scratch/\nreports/\n")
    (root / "src" / "invoices.py").write_text("def export_csv(rows):\n    return ''\n")
    _git(root, "init", "-q")
    _commit(root, "start")
    monkeypatch.chdir(root)
    return root


def _state() -> SessionState:
    return SessionState(session_start=time.time())


def _events(project: Path) -> list:
    return [entry["event"] for entry in read_record(project)]


def _prompt(text: str) -> str:
    return json.dumps({"prompt": text})


class TestWhatCountsAsAnInvocation:
    @pytest.mark.parametrize("prompt, task", [
        ("/pilot-assist add CSV export to the invoices page", TASK),
        ("  /pilot-assist   add CSV export to the invoices page  ", TASK),
        ("/agent-toolkit:pilot-assist add CSV export to the invoices page", TASK),
        ("/pilot-assist", ""),
        ("/pilot-assist auto\nadd CSV export to the invoices page", "auto " + TASK),
    ])
    def test_the_task_is_read_from_the_prompt(self, prompt, task):
        assert invoked_task(prompt) == task

    @pytest.mark.parametrize("prompt", [
        "", "run pilot-assist for me", "/pilot-assistant add export", "/pilot-assist-old x", "/precommit invoices",
        "please see /pilot-assist docs",
    ])
    def test_other_prompts_are_not_an_invocation(self, prompt):
        assert invoked_task(prompt) is None


class TestTheRunIsStartedByAHook:
    def test_the_users_prompt_starts_it_before_the_agent_writes_anything(self, project):
        assert run_is_open(project) is False

        code, output = run_route_to_skill(_prompt(f"/pilot-assist {TASK}"), project)

        assert (code, output) == (0, "")
        assert run_is_open(project) is True
        assert not state_path(project).exists()  # the agent's own plan file played no part
        first = read_record(project)[0]
        assert (first["event"], first["task"], first["source"], first["run"]) == ("run_started", TASK, "prompt", 1)

    def test_it_starts_even_when_skill_routing_is_switched_off(self, project):
        config = json.loads((project / "gates.json").read_text())
        (project / "gates.json").write_text(json.dumps({**config, "skill_routing": False}))

        run_route_to_skill(_prompt(f"/pilot-assist {TASK}"), project)

        assert run_is_open(project) is True

    def test_the_skill_tool_starts_it_with_the_task_from_its_arguments(self, project):
        run_skill_passed(json.dumps({"tool_input": {"skill": "agent-toolkit:pilot-assist", "args": TASK}}), project)

        assert _events(project) == ["run_started", "skill"]
        assert read_record(project)[0]["source"] == "skill"
        assert summary(project)["run"]["task"] == TASK

    def test_on_a_tool_with_no_skill_hook_the_stamp_call_starts_it(self, project):
        assert stamp_skill("pilot-assist", project)["ok"] is True
        assert stamp_skill("implementation", project)["ok"] is True

        entries = read_record(project)
        assert [(entry["event"], entry.get("name"), entry["source"]) for entry in entries] == [
            ("run_started", None, "stamp"), ("skill", "pilot-assist", "cli"), ("skill", "implementation", "cli"),
        ]

    def test_another_prompt_does_not_start_a_run(self, project):
        run_route_to_skill(_prompt("build the export button"), project)
        run_skill_passed(json.dumps({"tool_input": {"skill": "implementation"}}), project)

        assert run_is_open(project) is False
        assert not (project / RECORD_RELATIVE).exists()

    def test_invoking_it_again_keeps_the_run_and_notes_a_new_task(self, project):
        start_run(project, TASK)
        record_edit(project, str(project / "src" / "invoices.py"))

        start_run(project, TASK)
        start_run(project, "also export to Excel", source="prompt")

        assert _events(project) == ["run_started", "edit", "invoked_again"]
        assert read_record(project)[-1]["task"] == "also export to Excel"
        assert summary(project)["run"]["task"] == TASK

    def test_a_run_opened_by_a_hook_counts_as_going_for_the_gates(self, project):
        config = load_gate_config(project)
        assert run_is_going(project) is False
        assert _required_skills_for_action(config, "push", project) == []

        start_run(project, TASK)

        assert run_is_going(project) is True
        assert _required_skills_for_action(config, "push", project) == ["precommit"]

    def test_the_gate_starting_record_is_taken_for_a_run_the_agent_never_declared(self, project):
        start_run(project, TASK)

        gate_integrity.ensure_baseline(project)

        assert gate_integrity.run_is_active(project) is True


class TestWhatTheHooksWriteDown:
    def test_edits_are_recorded_with_source_and_test_files_told_apart(self, project):
        start_run(project, TASK)

        handle_post_tool_use(_state(), "ok", tool_name="Edit", file_path=str(project / "src" / "invoices.py"))
        handle_post_tool_use(_state(), "ok", tool_name="Write", file_path="tests/test_invoices.py")
        handle_post_tool_use(_state(), "ok", tool_name="Edit", file_path=str(project / "src" / "invoices.py"))

        edits = [(entry["file"], entry["test"]) for entry in read_record(project) if entry["event"] == "edit"]
        assert edits == [("src/invoices.py", False), ("tests/test_invoices.py", True), ("src/invoices.py", False)]
        result = summary(project)
        assert result["source_files_edited"] == ["src/invoices.py"]
        assert result["test_files_edited"] == ["tests/test_invoices.py"]

    def test_a_test_command_is_recorded_and_other_commands_are_not(self, project):
        start_run(project, TASK)

        for command in ("python3 -m pytest tests/ -q", "git status", "cat pytest.ini", "npm run test -- --watch=false"):
            handle_post_tool_use(_state(), "3 passed", tool_name="Bash", command=command)

        runs = [entry["command"] for entry in read_record(project) if entry["event"] == "test_run"]
        assert runs == ["python3 -m pytest tests/ -q", "npm run test -- --watch=false"]
        assert summary(project)["test_commands_run"] == 2

    def test_every_skill_run_during_a_run_is_recorded_in_order(self, project):
        start_run(project, TASK)

        for skill in ("requirements", "agent-toolkit:implementation", "precommit"):
            run_skill_passed(json.dumps({"tool_input": {"skill": skill}}), project)

        assert summary(project)["skills_run"] == ["requirements", "implementation", "precommit"]

    def test_nothing_is_written_when_no_run_is_open(self, project):
        handle_post_tool_use(_state(), "ok", tool_name="Edit", file_path=str(project / "src" / "invoices.py"))
        handle_post_tool_use(_state(), "ok", tool_name="Bash", command="pytest")

        assert not (project / ".session" / "pilot-assist").exists()
        assert summary(project) == {"run": None}

    def test_a_long_command_is_clipped_and_kept_on_one_line(self, project):
        start_run(project, TASK)

        work_record.record_command(project, "pytest tests/ -k '" + "x" * 900 + "'\n  --maxfail=1")

        raw = (project / RECORD_RELATIVE).read_text().splitlines()
        assert len(raw) == 2
        assert len(json.loads(raw[1])["command"]) == 300

    @pytest.mark.parametrize("command, expected", [
        ("pytest", True), ("python3 -m pytest tests/ -q", True), ("go test ./...", True), ("cargo test --all", True),
        ("npm test", True), ("yarn test", True), ("make test", True), ("./run-checks.sh", False),
        ("cat pytest.ini", False), ("pip install pytest-cov", False), ("echo latest", False), ("git log --grep=jest-config", False),
    ])
    def test_which_commands_count_as_a_test_run(self, command, expected):
        assert is_test_command(command) is expected

    def test_the_projects_own_test_command_counts(self):
        assert is_test_command("./run-checks.sh --fast", configured="./run-checks.sh") is True


class TestCommitsAndTheEndOfARun:
    def _gated_commit(self, project: Path, message: str) -> str:
        gate_integrity.note_commit_attempt(project)
        commit = _commit(project, message)
        run_gate_cleanup(COMMIT_EVENT, project)
        return commit

    def test_a_gated_commit_is_recorded_and_closes_the_run(self, project):
        start_run(project, TASK)
        gate_integrity.ensure_baseline(project)
        (project / "src" / "invoices.py").write_text("def export_csv(rows):\n    return 'id,total'\n")
        gate_integrity.record_seen_file(project, "src/invoices.py")

        commit = self._gated_commit(project, "Export invoices as CSV")

        result = summary(project)
        assert result["commits"] == [f"{commit[:7]} Export invoices as CSV"]
        assert result["run"]["status"] == "closed"
        assert _events(project)[-2:] == ["commit", "run_closed"]
        assert run_is_going(project) is False

    def test_work_after_the_commit_is_recorded_again_when_the_agents_plan_says_it_carries_on(self, project):
        start_run(project, TASK)
        close_run(project, "a commit went through the gate with nothing found")
        plan = state_path(project)
        plan.parent.mkdir(parents=True)
        plan.write_text(json.dumps({"task": TASK, "status": "running", "steps": [{"name": "verify", "status": "pending"}]}))

        assert record_edit(project, "src/invoices.py") is True

        entries = read_record(project)
        assert [(entry["event"], entry.get("source")) for entry in entries] == [("run_started", "carried_on"), ("edit", None)]
        assert entries[0]["run"] == 2

    def test_work_after_the_commit_is_not_recorded_when_nothing_says_the_run_carries_on(self, project):
        start_run(project, TASK)
        close_run(project, "done")

        assert record_edit(project, "src/invoices.py") is False
        assert _events(project) == ["run_started", "run_closed"]


class TestTheAgentReadsItAndCannotWriteIt:
    def test_the_status_function_returns_what_was_done(self, project):
        start_run(project, TASK)
        run_skill_passed(json.dumps({"tool_input": {"skill": "implementation"}}), project)
        record_edit(project, "src/invoices.py")
        work_record.record_suite(project, True, "212 passed")

        result = run_function("pilot_assist_status", {"project_dir": str(project)}, toolkit_root=ROOT)

        assert result["ok"] is True
        assert result["run"]["task"] == TASK and result["run"]["status"] == "open"
        assert result["skills_run"] == ["implementation"]
        assert result["source_files_edited"] == ["src/invoices.py"]
        assert result["last_suite"]["passed"] is True and result["last_suite"]["summary"] == "212 passed"

    def test_the_status_function_says_so_when_there_is_no_run(self, project):
        result = run_function("pilot_assist_status", {"project_dir": str(project)}, toolkit_root=ROOT)

        assert result["ok"] is True and result["run"] is None
        assert "No /pilot-assist run" in result["hint"]

    @pytest.mark.parametrize("tool, path, command", [
        ("Write", ".session/pilot-assist/work.jsonl", ""),
        ("Edit", ".session/pilot-assist/run.json", ""),
        ("Bash", "", "echo '{}' >> .session/pilot-assist/work.jsonl"),
        ("Bash", "", "rm -rf .session/pilot-assist"),
    ])
    def test_the_agent_cannot_write_or_remove_the_record(self, project, tool, path, command):
        state = _state()

        blocked, message = check_protected_paths(state, tool, path, command)

        assert blocked is True
        assert ".session/ is hook-managed" in message


class TestRecordingNeverBreaksAHook:
    def test_unreadable_lines_in_the_record_are_skipped(self, project):
        start_run(project, TASK)
        with (project / RECORD_RELATIVE).open("a") as handle:
            handle.write("{not json\n[1, 2]\n" + json.dumps({"no_event": True}) + "\n")
        record_edit(project, "src/invoices.py")

        assert _events(project) == ["run_started", "edit"]

    def test_a_broken_run_file_reads_as_no_run(self, project):
        start_run(project, TASK)
        (project / RUN_RELATIVE).write_text("{not json")

        assert run_is_open(project) is False
        assert summary(project) == {"run": None}

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
    def test_a_record_folder_that_cannot_be_written_stops_nothing(self, project):
        start_run(project, TASK)
        folder = project / ".session" / "pilot-assist"
        (project / RECORD_RELATIVE).chmod(0o400)
        folder.chmod(0o500)
        try:
            assert record_edit(project, "src/invoices.py") is False
            _after, warning = handle_post_tool_use(
                _state(), "ok", tool_name="Edit", file_path=str(project / "src" / "invoices.py"))
            assert warning in ("", None)
        finally:
            folder.chmod(0o755)
            (project / RECORD_RELATIVE).chmod(0o644)

    def test_the_record_stops_growing_at_its_size_limit(self, project, monkeypatch):
        start_run(project, TASK)
        monkeypatch.setattr(work_record, "MAX_RECORD_BYTES", 200)
        record_edit(project, "src/invoices.py")
        size = (project / RECORD_RELATIVE).stat().st_size

        assert size > 200
        assert record_edit(project, "src/invoices.py") is False
        assert (project / RECORD_RELATIVE).stat().st_size == size
