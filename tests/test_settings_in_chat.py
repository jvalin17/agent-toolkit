"""/toolkit_settings: see the settings and change one in the middle of the work, by a line only the user can type."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts"), str(ROOT)]

import gate_integrity  # noqa: E402
import session_monitor  # noqa: E402
from gate_integrity_checks import detect  # noqa: E402
from path_protection import check_protected_paths  # noqa: E402
from route_to_skill import run_route_to_skill  # noqa: E402
from session_state import SessionState, load_state, save_state  # noqa: E402
from toolkit_settings import SETTINGS  # noqa: E402

HAD = {"mode": "default", "max_session_minutes": 200, "setup_answered": "2026-12-01", "test_command": "python3 -m pytest -q"}


@pytest.fixture
def shop(tmp_path):
    (tmp_path / "gates.json").write_text(json.dumps(HAD))
    return tmp_path


def _type(project, prompt):
    out = run_route_to_skill(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}), project)[1]
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def _file(project):
    return json.loads((project / "gates.json").read_text())


def test_alone_it_shows_what_can_be_changed_and_how_things_stand(shop):
    told = _type(shop, "/toolkit_settings")

    assert "max_session_minutes" in told and "200" in told and "pilot_assist_learning" in told
    assert "/toolkit_settings pilot_assist off" in told and _file(shop) == HAD


@pytest.mark.parametrize("prompt, key, value", [
    ("/toolkit_settings pilot_assist off", "pilot_assist", False), ("/toolkit-settings learning=off", "pilot_assist_learning", False),
    ("/agent-toolkit:toolkit_settings max_session_minutes 0", "max_session_minutes", 0), ("/toolkit_settings Skill Routing no", "skill_routing", False),
    ("/toolkit_settings role_context full", "role_context", "full"), ("/toolkit_settings canary Ahoy", "canary", "Ahoy"),
    ("/toolkit_settings mode safe", "mode", "safe"), ("/toolkit_settings eval_threshold 98", "eval_threshold", 98),
])
def test_one_setting_is_changed_and_the_rest_stays(shop, prompt, key, value):
    told = _type(shop, prompt)

    assert _file(shop) == {**HAD, key: value} and key in told and "saved" in told


def test_default_takes_a_setting_back(shop):
    _type(shop, "/toolkit_settings pilot_assist off")
    _type(shop, "/toolkit_settings pilot_assist default")

    assert _file(shop) == HAD


@pytest.mark.parametrize("prompt, says", [
    ("/toolkit_settings colour blue", "no setting"), ("/toolkit_settings pilot_assist maybe", "on or off"), ("/toolkit_settings max_session_minutes soon", "number"),
    ("/toolkit_settings role_agent_cap 0", "number"), ("/toolkit_settings role_context half", "pointer"), ("/toolkit_settings pilot_assist", "on or off"),
])
def test_what_does_not_fit_changes_nothing_and_says_what_would(shop, prompt, says):
    told = _type(shop, prompt)

    assert "Nothing was changed" in told and says in told and _file(shop) == HAD


@pytest.mark.parametrize("prompt, way", [
    ("/toolkit_settings gate_protect off", "agent-toolkit-setup"), ("/toolkit_settings secret_protect off", "agent-toolkit-setup"),
    ("/toolkit_settings pilot_assist_code_check off", "agent-toolkit-setup"), ("/toolkit_settings eval_threshold 10", "agent-toolkit-setup"),
    ("/toolkit_settings mode minimal", "/agent-toolkit-mode minimal"), ("/toolkit_settings test_command true", "agent-toolkit-setup"),
    ("/toolkit_settings pilot_assist_destructive_migrations on", "gates.json"), ("/toolkit_settings gate_protect default", "agent-toolkit-setup"),
])
def test_a_check_is_not_weakened_here_and_the_way_is_named(shop, prompt, way):
    told = _type(shop, prompt)

    assert _file(shop) == HAD and way in told and "Nothing was changed" in told


def test_a_project_that_is_not_set_up_gets_the_questions_and_no_file(tmp_path):
    assert "--questions" in _type(tmp_path, "/toolkit_settings pilot_assist off") and not (tmp_path / "gates.json").exists()


def test_a_file_that_cannot_be_read_is_left_alone(shop):
    (shop / "gates.json").write_text("{broken")
    assert "cannot be read" in _type(shop, "/toolkit_settings pilot_assist off") and (shop / "gates.json").read_text() == "{broken"


def test_every_setting_says_whether_the_chat_may_change_it():
    assert {one.chat for one in SETTINGS} == {"", "any", "stricter"}
    assert all(one.chat != "any" for one in SETTINGS if one.group in ("Strictness", "Protection", "Commands", "Teams and CI"))


class TestInTheMiddleOfARun:
    @pytest.fixture
    def run(self, shop, tmp_path_factory):
        from pilot_assist_record import start_run

        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=Ana", "-c", "user.email=ana@example.com", "commit", "-qm", "start"]):
            subprocess.run(["git", *args], cwd=shop, check=True)
        start_run(shop, "add refunds")
        gate_integrity.record_baseline(shop)
        assert detect(shop) == []
        return shop

    @pytest.mark.parametrize("prompt", ["/toolkit_settings learning off", "/toolkit_settings mode safe", "toolkit setup 4 1 2 1 1 1 1"])
    def test_what_the_user_typed_is_not_taken_for_tampering(self, run, prompt):
        _type(run, prompt)

        assert _file(run) != HAD and detect(run) == []

    def test_what_someone_else_changed_is_still_found_afterwards(self, run):
        (run / "gates.json").write_text(json.dumps({**HAD, "report_protect": False}))

        _type(run, "/toolkit_settings learning off")

        assert [found["code"] for found in detect(run)] == ["gate-file-changed"]


class TestTheOpenSession:
    def _call(self, project, monkeypatch, **state):
        monkeypatch.chdir(project)
        path = project / ".session" / "state.json"
        save_state(SessionState(session_start=1, **state), path)
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {}, "tool_response": "x"})))
        session_monitor.main()
        return load_state(path)

    def test_a_new_time_limit_counts_at_once(self, shop, monkeypatch):
        _type(shop, "/toolkit_settings max_session_minutes 0")

        assert self._call(shop, monkeypatch, max_session_minutes=200).max_session_minutes == 0

    def test_a_protection_goes_on_at_once_and_never_off_in_an_open_session(self, shop, monkeypatch):
        (shop / "gates.json").write_text(json.dumps({**HAD, "gate_protect": True, "report_protect": False}))

        state = self._call(shop, monkeypatch, gate_protect=False, report_protect=True)

        assert state.gate_protect is True and state.report_protect is True


@pytest.mark.parametrize("command", ['claude -p "/toolkit_settings pilot_assist_learning off"', "codex exec '/toolkit_settings mode=safe'", 'python3 -c "import settings_in_chat"'])
def test_the_agent_cannot_type_it_for_the_user(command):
    blocked, message = check_protected_paths(SessionState(session_start=0), "Bash", "", command)
    assert blocked and "only the user" in message


@pytest.mark.parametrize("command", ["python3 -m pytest tests/test_settings_in_chat.py -q", "cat hooks/toolkit_settings.py docs/configuration.md", "ruff check hooks/toolkit_settings.py"])
def test_ordinary_commands_go_through(command):
    assert check_protected_paths(SessionState(session_start=0), "Bash", "", command)[0] is False


def test_an_agent_that_runs_the_skill_changes_nothing():
    """The change is made by the hook that reads what the user types; the skill only says what to do with its answer."""
    stub = (ROOT / "skills" / "toolkit_settings" / "SKILL.md").read_text()
    assert "Never edit `gates.json` yourself" in stub and "user-invocable: true" in stub and "write_config" not in stub


@pytest.mark.parametrize("now, typed, saved", [
    ("block", "off", "block"), ("block", "remind", "block"), ("remind", "off", "remind"), ("remind", "block", "block"), (None, "remind", None), (None, "block", "block"),
])
def test_what_happens_without_a_skill_only_becomes_stricter(shop, now, typed, saved):
    had = {**HAD, **({"skill_enforce": now} if now else {})}
    (shop / "gates.json").write_text(json.dumps(had))

    _type(shop, f"/toolkit_settings skill_enforce {typed}")

    assert _file(shop).get("skill_enforce") == saved


def test_a_score_above_a_hundred_is_refused(shop):
    told = _type(shop, "/toolkit_settings eval_threshold 101")

    assert "from 0 to 100" in told and _file(shop) == HAD
