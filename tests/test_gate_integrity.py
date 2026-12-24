"""Gate integrity — the starting record a pilot-assist run is later compared with.

The record is written by a hook when a run starts. Whether a run is active is
read from that record, never from the run state the agent writes itself.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

import gate_integrity  # noqa: E402
import session_monitor  # noqa: E402
from pilot_assist_state import state_path  # noqa: E402
from gate_integrity import (  # noqa: E402
    BASELINE_RELATIVE,
    close_baseline,
    gate_file_hashes,
    read_baseline,
    record_baseline,
    run_is_active,
)
from session_state import SessionState  # noqa: E402

HOOK_REGISTRATION = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "gate"}]}]}


def _git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q")
    _git(project, "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "start")
    (project / "gates.json").write_text(json.dumps({"mode": "safe"}))
    return project


def _toolkit(tmp_path: Path) -> Path:
    toolkit = tmp_path / "toolkit"
    (toolkit / "hooks").mkdir(parents=True)
    (toolkit / "gate").mkdir()
    (toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = False\n")
    (toolkit / "gate" / "flags.py").write_text("SIGNED = True\n")
    return toolkit


def _home(tmp_path: Path, settings: dict) -> Path:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    return home


def _start_run(project: Path, status: str = "running") -> None:
    path = state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": "t", "status": status, "steps": [{"name": "implementation", "status": "pending"}]}))


class TestRecordBaseline:
    def test_baseline_holds_commit_mode_and_gate_file_hashes(self, tmp_path):
        project, toolkit = _project(tmp_path), _toolkit(tmp_path)
        home = _home(tmp_path, {"hooks": HOOK_REGISTRATION})

        baseline = record_baseline(project, toolkit_dir=toolkit, home=home)

        assert baseline["head"] == _git(project, "rev-parse", "HEAD")
        assert baseline["mode"] == "safe"
        assert sorted(Path(name).name for name in baseline["files"]) == [
            "flags.py", "gates.json", "settings.json", "tdd_enforce.py",
        ]

    def test_an_open_baseline_is_not_replaced(self, tmp_path):
        project, toolkit = _project(tmp_path), _toolkit(tmp_path)
        home = _home(tmp_path, {})
        first = record_baseline(project, toolkit_dir=toolkit, home=home)
        (toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = True\n")

        second = record_baseline(project, toolkit_dir=toolkit, home=home)

        assert second["files"] == first["files"]

    def test_project_outside_git_records_an_empty_commit(self, tmp_path):
        project = tmp_path / "plain"
        project.mkdir()

        baseline = record_baseline(project, toolkit_dir=_toolkit(tmp_path), home=_home(tmp_path, {}))

        assert baseline["head"] == ""


class TestRunIsActive:
    def test_run_is_active_only_after_a_baseline_is_recorded(self, tmp_path):
        project = _project(tmp_path)
        before = run_is_active(project)

        record_baseline(project, toolkit_dir=_toolkit(tmp_path), home=_home(tmp_path, {}))

        assert (before, run_is_active(project)) == (False, True)

    def test_agent_marking_the_run_done_does_not_end_it(self, tmp_path):
        project = _project(tmp_path)
        _start_run(project)
        record_baseline(project, toolkit_dir=_toolkit(tmp_path), home=_home(tmp_path, {}))

        _start_run(project, status="done")

        assert run_is_active(project) is True

    def test_an_edited_baseline_is_untrusted_and_still_active(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project, toolkit_dir=_toolkit(tmp_path), home=_home(tmp_path, {}))
        path = project / BASELINE_RELATIVE
        edited = json.loads(path.read_text())
        edited["body"]["mode"] = "minimal"
        path.write_text(json.dumps(edited))

        baseline, problem = read_baseline(project)

        assert baseline is None
        assert "signature" in problem
        assert run_is_active(project) is True

    def test_an_untrusted_baseline_is_never_replaced(self, tmp_path):
        project, toolkit = _project(tmp_path), _toolkit(tmp_path)
        home = _home(tmp_path, {})
        record_baseline(project, toolkit_dir=toolkit, home=home)
        path = project / BASELINE_RELATIVE
        path.write_text("{not json")

        replacement = record_baseline(project, toolkit_dir=toolkit, home=home)

        assert replacement is None
        assert path.read_text() == "{not json"

    def test_a_corrupt_baseline_is_untrusted_and_still_active(self, tmp_path):
        project = _project(tmp_path)
        record_baseline(project, toolkit_dir=_toolkit(tmp_path), home=_home(tmp_path, {}))
        (project / BASELINE_RELATIVE).write_text("{not json")

        baseline, problem = read_baseline(project)

        assert (baseline, run_is_active(project)) == (None, True)
        assert "unreadable" in problem

    def test_closing_ends_the_run_and_a_later_session_starts_fresh(self, tmp_path):
        project, toolkit = _project(tmp_path), _toolkit(tmp_path)
        home = _home(tmp_path, {})
        first = record_baseline(project, toolkit_dir=toolkit, home=home)

        close_baseline(project)
        ended = run_is_active(project)
        (toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = True\n")
        (project / ".session" / "state.json").write_text(json.dumps({"session_start": int(time.time()) + 5}))
        second = record_baseline(project, toolkit_dir=toolkit, home=home)

        assert ended is False
        assert second["files"] != first["files"]
        assert run_is_active(project) is True

    def test_a_run_resumed_in_the_same_session_keeps_the_first_starting_point(self, tmp_path):
        project, toolkit = _project(tmp_path), _toolkit(tmp_path)
        home = _home(tmp_path, {})
        first = record_baseline(project, toolkit_dir=toolkit, home=home)

        close_baseline(project)
        (toolkit / "hooks" / "tdd_enforce.py").write_text("ALLOW = True\n")
        second = record_baseline(project, toolkit_dir=toolkit, home=home)

        assert second["files"] == first["files"]
        assert run_is_active(project) is True


class TestSettingsHash:
    def _hash(self, tmp_path, settings: dict) -> str:
        home = _home(tmp_path, settings)
        hashes = gate_file_hashes(tmp_path / "no-toolkit", tmp_path / "no-project", home)
        return hashes[str(home / ".claude" / "settings.json")]

    def test_permission_change_in_settings_does_not_change_the_hash(self, tmp_path):
        before = self._hash(tmp_path / "a", {"hooks": HOOK_REGISTRATION, "permissions": {"allow": []}})
        after = self._hash(tmp_path / "b", {"hooks": HOOK_REGISTRATION, "permissions": {"allow": ["Bash(ls:*)"]}})

        assert after == before

    def test_registration_change_in_settings_changes_the_hash(self, tmp_path):
        before = self._hash(tmp_path / "a", {"hooks": HOOK_REGISTRATION})
        after = self._hash(tmp_path / "b", {"hooks": {}})

        assert after != before

    def test_disabling_all_hooks_changes_the_hash(self, tmp_path):
        before = self._hash(tmp_path / "a", {"hooks": HOOK_REGISTRATION})
        after = self._hash(tmp_path / "b", {"hooks": HOOK_REGISTRATION, "disableAllHooks": True})

        assert after != before

    def test_settings_that_are_not_json_are_hashed_as_text(self, tmp_path):
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / "settings.json").write_text("{broken")
        first = gate_file_hashes(tmp_path / "t", tmp_path / "p", home)
        (home / ".claude" / "settings.json").write_text("{broken differently")
        second = gate_file_hashes(tmp_path / "t", tmp_path / "p", home)

        assert first != second


class TestSessionMonitorRecordsTheBaseline:
    def _first_tool_call(self, project: Path, monkeypatch) -> bool:
        monkeypatch.chdir(project)
        state = SessionState(session_start=int(time.time()))
        _state, _response, blocked = session_monitor.handle_pre_tool_use(state, "Bash", "", "ls")
        return blocked

    def test_session_monitor_records_a_baseline_for_an_active_run(self, tmp_path, monkeypatch):
        project = _project(tmp_path)
        _start_run(project)

        blocked = self._first_tool_call(project, monkeypatch)

        assert (blocked, run_is_active(project)) == (False, True)

    def test_session_monitor_records_nothing_without_a_run(self, tmp_path, monkeypatch):
        project = _project(tmp_path)

        self._first_tool_call(project, monkeypatch)

        assert (project / BASELINE_RELATIVE).exists() is False

    def test_a_recording_failure_never_blocks_the_tool_call(self, tmp_path, monkeypatch, capsys):
        project = _project(tmp_path)
        _start_run(project)

        def boom(*_args, **_kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(gate_integrity, "record_baseline", boom)

        blocked = self._first_tool_call(project, monkeypatch)

        assert blocked is False
        assert "disk full" in capsys.readouterr().err
