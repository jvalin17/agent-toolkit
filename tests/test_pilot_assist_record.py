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
sys.path.insert(0, str(ROOT / "scripts"))

import gate_integrity
import pilot_assist_record as work_record
import session_monitor
from gate_cleanup import run_gate_cleanup
from gate_hook import _required_skills_for_action, load_gate_config
from path_protection import check_protected_paths
from pilot_assist_record import (
    PREVIOUS_RECORD_RELATIVE, RECORD_RELATIVE, RUN_RELATIVE, close_run, invoked_task, is_test_command, read_record, record_edit,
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

    @pytest.mark.parametrize("source", ["skill", "stamp", "plan"])
    def test_the_agent_invoking_it_again_keeps_the_run_and_notes_the_new_task(self, project, source):
        start_run(project, TASK)
        record_edit(project, str(project / "src" / "invoices.py"))

        start_run(project, TASK, source=source)
        start_run(project, "", source=source)
        start_run(project, "also export to Excel", source=source)

        assert _events(project) == ["run_started", "edit", "invoked_again"]
        assert read_record(project)[-1]["task"] == "also export to Excel"
        assert summary(project)["run"]["task"] == TASK

    def test_the_user_typing_a_new_task_ends_the_old_run_and_starts_a_new_one(self, project):
        """Found in review: a new task typed over an open run used to keep the old task and its list."""
        run_route_to_skill(_prompt(f"/pilot-assist {TASK}"), project)
        record_edit(project, str(project / "src" / "invoices.py"))

        run_route_to_skill(_prompt("/pilot-assist add an Excel export"), project)

        assert summary(project)["run"]["task"] == "add an Excel export"
        assert _events(project) == ["run_started"]
        assert read_record(project)[0]["run"] == 2
        previous = [json.loads(line)["event"] for line in (project / PREVIOUS_RECORD_RELATIVE).read_text().splitlines()]
        assert previous == ["run_started", "edit", "run_closed"]

    def test_the_user_typing_the_same_task_again_keeps_the_run(self, project):
        run_route_to_skill(_prompt(f"/pilot-assist {TASK}"), project)
        record_edit(project, str(project / "src" / "invoices.py"))

        run_route_to_skill(_prompt(f"/pilot-assist {TASK}"), project)

        assert _events(project) == ["run_started", "edit"]

    @pytest.mark.parametrize("word", ["stop", "Stop", "end"])
    def test_the_user_can_end_the_run_by_typing_stop(self, project, word):
        run_route_to_skill(_prompt(f"/pilot-assist {TASK}"), project)

        run_route_to_skill(_prompt(f"/pilot-assist {word}"), project)

        assert run_is_open(project) is False
        assert read_record(project)[-1]["reason"] == "the user ended it"

    def test_typing_stop_with_no_run_open_starts_nothing(self, project):
        run_route_to_skill(_prompt("/pilot-assist stop"), project)

        assert not (project / RUN_RELATIVE).exists()

    def test_a_run_nothing_was_written_to_for_a_week_is_closed_when_next_looked_at(self, project):
        """Found in review: an abandoned run stayed open for good, so every later push needed precommit."""
        start_run(project, TASK)
        long_ago = time.time() - 8 * 24 * 3600
        os.utime(project / RECORD_RELATIVE, (long_ago, long_ago))

        assert run_is_open(project) is False
        assert run_is_going(project) is False
        assert read_record(project)[-1]["reason"] == "nothing was recorded for a week"
        assert record_edit(project, "src/invoices.py") is False

    def test_a_run_written_to_six_days_ago_is_still_open(self, project):
        start_run(project, TASK)
        recent = time.time() - 6 * 24 * 3600
        os.utime(project / RECORD_RELATIVE, (recent, recent))

        assert run_is_open(project) is True

    def test_a_new_run_starts_with_an_empty_record_however_big_the_last_one_was(self, project, monkeypatch):
        """Found in review: past the size limit a new run could not be written and the old run was read instead."""
        start_run(project, TASK)
        monkeypatch.setattr(work_record, "MAX_RECORD_BYTES", 150)
        for _ in range(5):
            record_edit(project, "src/invoices.py")
        close_run(project, "done")

        assert start_run(project, "add an Excel export", source="prompt") is True

        assert _events(project) == ["run_started"]
        assert summary(project)["run"]["task"] == "add an Excel export"
        assert summary(project)["source_files_edited"] == []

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
        # found in review: missed
        (".venv/bin/pytest -q", True), ("./gradlew test", True), ("mvn clean test", True), ("python manage.py test billing", True),
        ("CI=1 npx jest --ci", True), ("cd web && npm run test:unit", True), ("poetry run pytest", True),
        # found in review: wrongly counted
        ("pip install pytest", False), ("grep -rn pytest .", False), ("git commit -m 'fix jest config'", False),
        ("npm run build", False), ("python3 scripts/report.py", False), ("go build ./...", False),
    ])
    def test_which_commands_count_as_a_test_run(self, command, expected):
        assert is_test_command(command) is expected

    def test_the_projects_own_test_command_is_recorded_as_a_test_run(self, project):
        config = json.loads((project / "gates.json").read_text())
        (project / "gates.json").write_text(json.dumps({**config, "test_command": "./run-checks.sh"}))
        start_run(project, TASK)

        handle_post_tool_use(_state(), "ok", tool_name="Bash", command="./run-checks.sh --fast")

        assert [entry["command"] for entry in read_record(project) if entry["event"] == "test_run"] == ["./run-checks.sh --fast"]

    def test_a_test_command_of_true_does_not_make_every_command_a_test_run(self, project):
        start_run(project, TASK)

        handle_post_tool_use(_state(), "ok", tool_name="Bash", command="echo true && ls")

        assert summary(project)["test_commands_run"] == 0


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

    def _plan(self, project: Path, status: str = "running") -> None:
        plan = state_path(project)
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text(json.dumps({"task": TASK, "status": status, "steps": [{"name": "verify", "status": "pending"}]}))

    def test_a_gated_commit_does_not_close_the_run_while_the_agents_plan_has_steps_left(self, project):
        """Found in review: an early commit closed the run, and the work after it was no longer compared."""
        start_run(project, TASK)
        self._plan(project)
        gate_integrity.ensure_baseline(project)
        record_edit(project, "src/invoices.py")

        commit = self._gated_commit(project, "WIP: skeleton")
        record_edit(project, "src/totals.py")

        result = summary(project)
        assert result["run"]["status"] == "open"
        assert result["commits"] == [f"{commit[:7]} WIP: skeleton"]
        assert result["source_files_edited"] == ["src/invoices.py", "src/totals.py"]  # work before the commit is kept
        assert _events(project).count("run_started") == 1

    def test_the_run_closes_at_the_commit_once_the_plan_is_complete(self, project):
        start_run(project, TASK)
        self._plan(project, status="complete")
        gate_integrity.ensure_baseline(project)

        self._gated_commit(project, "Export invoices as CSV")

        assert summary(project)["run"]["status"] == "closed"

    def test_a_plan_the_agent_wrote_opens_a_run_when_no_hook_saw_the_invocation(self, project):
        self._plan(project)

        assert record_edit(project, "src/invoices.py") is True

        entries = read_record(project)
        assert [(entry["event"], entry.get("source")) for entry in entries] == [("run_started", "plan"), ("edit", None)]

    def test_work_after_the_commit_is_not_recorded_when_nothing_says_the_run_carries_on(self, project):
        start_run(project, TASK)
        close_run(project, "done")

        assert record_edit(project, "src/invoices.py") is False
        assert _events(project) == ["run_started", "run_closed"]


class TestToolsWithoutHooks:
    def test_a_commit_through_the_command_line_gate_is_recorded_and_ends_the_run(self, project):
        import atk

        start_run(project, TASK)
        (project / "src" / "invoices.py").write_text("def export_csv(rows):\n    return 'id,total'\n")
        _git(project, "add", "-A")
        _git(project, *GIT_IDENTITY, "commit", "-q", "-m", "Export invoices as CSV")

        atk._note_commit_for_pilot_assist(project)

        result = summary(project)
        assert result["commits"] == [f"{_git(project, 'rev-parse', 'HEAD')[:7]} Export invoices as CSV"]
        assert result["run"]["status"] == "closed"

    def test_the_user_can_end_the_run_from_the_command_line(self, project, capsys):
        import atk

        start_run(project, TASK)

        assert atk.main(["--project", str(project), "pilot-assist", "stop"]) == 0
        assert atk.main(["--project", str(project), "pilot-assist", "stop"]) == 0

        assert capsys.readouterr().out.splitlines() == ["pilot-assist: the run is ended.", "pilot-assist: no run is open."]
        assert run_is_open(project) is False

    def test_in_developer_mode_a_stamp_call_records_nothing(self, project, monkeypatch):
        """Found in review: the stamp call had no developer-mode check and opened a run in the toolkit's own repo."""
        import skill_pull

        monkeypatch.setenv("AGENT_TOOLKIT_DEV", "1")
        monkeypatch.setattr("dev_mode.is_on", lambda hook_file, environ=None, cwd=None: True)

        skill_pull._record_for_pilot_assist(project, "pilot-assist")

        assert not (project / ".session").exists()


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


@pytest.mark.parametrize("command, expected", [
    ("npx playwright test", True), ("playwright test e2e/refund.spec.ts", True), ("npx playwright install", False), ("npx cypress run", True),
    ("deno test", True), ("deno run app.ts", False), ("npm --prefix web test", True), ("pnpm --filter web run test:unit", True),
    ("npm --prefix test install", False), ("cargo nextest run", True),
])
def test_more_ways_to_run_tests(command, expected):
    assert is_test_command(command) is expected


@pytest.mark.parametrize("prompt, task", [
    ("$pilot-assist refund an invoice", "refund an invoice"), ("$pilot-assist", ""), ("pilot-assist: refund an invoice", "refund an invoice"),
    ("Pilot-assist:", ""), ("pilot-assist is slow, why?", None), ("$pilot-assistant x", None), ("run pilot-assist: x", None),
    ("/user:pilot-assist refund an invoice", "refund an invoice"), ("/local:pilot-assist", ""),
])
def test_the_ways_other_tools_write_the_command(prompt, task):
    """Codex calls a skill with $name, Grok puts where it is from in front; any tool can refuse a slash command it does not know."""
    assert invoked_task(prompt) == task


def _write_plan(project, task=TASK, status="running"):
    path = state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": task, "status": status, "steps": [
        {"name": "requirements", "status": "done"}, {"name": "implementation", "status": "pending"}]}))


def _type(project, text):
    return run_route_to_skill(_prompt(text), project)[1]


class TestStopSticks:
    """Found in review: the agent's plan still said `running`, so the next edit opened the run again."""

    def test_an_edit_after_stop_opens_nothing_until_the_user_types_the_command(self, project):
        _type(project, f"/pilot-assist {TASK}")
        _write_plan(project)
        _type(project, "/pilot-assist stop")

        assert not record_edit(project, str(project / "src" / "invoices.py"))
        assert not run_is_open(project) and not run_is_going(project)
        assert "PILOT-ASSIST ACTIVE" not in _type(project, "what is left to do in this project?")

        assert "PILOT-ASSIST ACTIVE" in _type(project, "/pilot-assist")
        assert run_is_open(project) and record_edit(project, str(project / "src" / "invoices.py"))

    def test_a_run_no_hook_saw_start_can_be_stopped_too(self, project):
        _write_plan(project)

        _type(project, "/pilot-assist stop")

        assert not record_edit(project, str(project / "src" / "invoices.py")) and not run_is_going(project)


class TestAnotherTaskWhileOneIsUnfinished:
    """SKILL.md Step 0: the user is asked first. Found in review: the first run was closed before the question."""

    def _two_tasks(self, project):
        _type(project, f"/pilot-assist {TASK}")
        _write_plan(project)
        work_record.record_skill(project, "requirements")
        return _type(project, "/pilot-assist add an Excel export")

    def test_the_first_run_stays_and_the_agent_is_told_to_ask(self, project):
        told = self._two_tasks(project)

        assert TASK in told and "add an Excel export" in told and "`/pilot-assist new`" in told
        assert summary(project)["run"] == {**summary(project)["run"], "task": TASK, "status": "open"}
        assert _events(project) == ["run_started", "skill"]

    @pytest.mark.parametrize("answer", ["/pilot-assist new", "new", "Start the new one.", "/pilot-assist add an Excel export"])
    def test_the_answer_new_starts_the_second_task(self, project, answer):
        self._two_tasks(project)

        told = _type(project, answer)

        assert "add an Excel export" in told
        assert summary(project)["run"]["task"] == "add an Excel export" and read_record(project)[0]["run"] == 2

    @pytest.mark.parametrize("answer", ["/pilot-assist", "first", "finish the first one", "/pilot-assist resume"])
    def test_the_answer_first_goes_on_with_the_first(self, project, answer):
        self._two_tasks(project)
        _type(project, answer)
        _type(project, "new")  # the question is over: this word no longer switches

        assert summary(project)["run"]["task"] == TASK and read_record(project)[0]["run"] == 1

    def test_the_command_still_starts_the_new_one_after_other_talk(self, project):
        self._two_tasks(project)
        _type(project, "how far is the first one?")
        _type(project, "/pilot-assist new")

        assert summary(project)["run"]["task"] == "add an Excel export"

    def test_new_with_nothing_waiting_is_the_command_alone(self, project):
        _type(project, f"/pilot-assist {TASK}")
        _type(project, "/pilot-assist new")

        assert summary(project)["run"]["task"] == TASK

    def test_when_nobody_is_there_to_answer_the_task_that_was_typed_is_started(self, project, monkeypatch):
        monkeypatch.setenv("AGENT_TOOLKIT_UNATTENDED", "1")
        self._two_tasks(project)

        assert summary(project)["run"]["task"] == "add an Excel export"


class TestTheRunFile:
    def test_it_is_replaced_in_one_step(self, project, monkeypatch):
        start_run(project, TASK, "prompt")
        seen = []
        replace = os.replace
        monkeypatch.setattr(os, "replace", lambda old, new: (seen.append(json.loads(Path(old).read_text())["status"]), replace(old, new)))

        close_run(project, "done")

        assert seen == ["closed"] and [path.name for path in (project / RUN_RELATIVE).parent.glob("run*")] == ["run.json"]

    @pytest.mark.parametrize("content", ["", '{"status": "op', "[]"])
    def test_one_that_cannot_be_read_does_not_make_the_plan_open_a_new_run(self, project, content):
        start_run(project, TASK, "prompt")
        record_edit(project, str(project / "src" / "invoices.py"))
        _write_plan(project)
        (project / RUN_RELATIVE).write_text(content)

        assert not record_edit(project, str(project / "src" / "totals.py"))

        assert _events(project) == ["run_started", "edit"] and not (project / PREVIOUS_RECORD_RELATIVE).exists()
        assert run_is_going(project)  # by the plan: the checks stay

        start_run(project, "a second task", "prompt")  # the user's own word still starts one, numbered on
        assert read_record(project)[0]["run"] == 2


class TestOnlyTheProjectsFilesAreRecorded:
    def test_a_file_outside_the_project_is_no_work_on_it(self, project, tmp_path):
        start_run(project, TASK, "prompt")

        assert not record_edit(project, str(tmp_path / "notes.txt")) and not record_edit(project, "/etc/hosts")
        assert _events(project) == ["run_started"]


class TestAStatusThatIsNotAWord:
    def test_no_hook_crashes_on_it(self, project):
        start_run(project, TASK, "prompt")
        _write_plan(project, status=["running"])

        assert _type(project, "/pilot-assist") is not None and _type(project, "what is next?") is not None
        import pilot_door
        assert pilot_door.resume(project) == "" and pilot_door.skill_ran(project, "verify", {}) == ""
        assert pilot_door.work_done(project, "Edit", str(project / "src" / "invoices.py"), "") == ""
