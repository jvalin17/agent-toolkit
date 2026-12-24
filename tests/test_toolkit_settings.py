"""One list of settings: the code reads nothing that is not in it, the guide is made from it, the start questions use it."""

import importlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts"), str(ROOT)]

import settings_guide  # noqa: E402
import setup_modes  # noqa: E402
import setup_modes_io  # noqa: E402
import toolkit_settings as listed  # noqa: E402

BY_KEY = {one.key: one for one in listed.SETTINGS}
# Read from another file than gates.json (hosts/*.json), or put into the settings by the loader.
NOT_SETTINGS = {"hooks", "id", "stamp_mode", "bootstrap", "rules_targets", "pull"}
READS = re.compile(
    r"""get_config_value\(\s*(?:config|load_gate_config\(\w+\)),\s*"([a-z_]+)"|^CONFIG_[A-Z]+ = "([a-z_]+)"|\b(?:config|cfg)\.get\("([a-z][a-z_]+)\"""", re.MULTILINE,
)


def _read_in_code():
    found = {}
    for folder in ("hooks", "gate", "scripts"):
        for path in (ROOT / folder).rglob("*.py"):
            for match in READS.finditer(path.read_text()):
                found.setdefault(next(filter(None, match.groups())), path.name)
    return {key: name for key, name in found.items() if key not in NOT_SETTINGS}


class TestTheList:
    def test_every_setting_the_code_reads_is_in_it(self):
        missing = {key: name for key, name in _read_in_code().items() if key not in BY_KEY}
        assert not missing

    def test_it_lists_nothing_the_code_does_not_read(self):
        code = "\n".join(path.read_text() for folder in ("hooks", "gate") for path in (ROOT / folder).rglob("*.py") if path.name != "toolkit_settings.py")
        code += "\n".join(path.read_text() for path in (ROOT / "skills").rglob("SKILL.md"))  # exam_author_model is read by the agent
        assert [key for key in BY_KEY if not re.search(rf"\b{key}\b", code)] == []

    @pytest.mark.parametrize("module, constant, key", [
        ("pilot_assist_exam_run", "DEFAULT_TIMEOUT_SECONDS", "exam_timeout_seconds"), ("pilot_assist_roles", "DEFAULT_CAP", "role_agent_cap"),
        ("pilot_assist_test_check", "DEFAULT_BREAKS", "test_check_breaks"), ("pilot_assist_test_check", "DEFAULT_SECONDS", "test_check_seconds"),
        ("pilot_assist_decisions", "DEFAULT_FOLDER", "pilot_assist_logs"),
        ("pilot_assist_learning", "DEFAULT_NOTES", "pilot_assist_notes"), ("pilot_assist_feature_log", "DEFAULT_LOG", "pilot_assist_feature_log"),
        ("session_state", "DEFAULT_COMPACT_AT_MINUTES", "compact_at_minutes"), ("session_state", "DEFAULT_MAX_SESSION_MINUTES", "max_session_minutes"),
    ])
    def test_the_default_is_the_one_the_code_uses(self, module, constant, key):
        assert BY_KEY[key].default == getattr(importlib.import_module(module), constant)

    @pytest.mark.parametrize("key", ["canary", "eval_threshold", "continue", "model", "role_context", "roles_max", "skill_routing", "gate_protect", "report_protect"])
    def test_a_default_given_where_it_is_read_is_the_listed_one(self, key):
        given = set()
        for path in (ROOT / "hooks").glob("*.py"):
            given |= set(re.findall(r'get_config_value\(config, "%s", ([^)]+)\)' % key, path.read_text()))
        assert given == {repr(BY_KEY[key].default).replace("'", '"')}

    def test_each_one_says_what_it_does_in_a_sentence(self):
        assert [one.key for one in listed.SETTINGS if len(one.what.split()) < 4 or one.group not in listed.GROUPS] == []


class TestTheGuide:
    def test_it_is_what_the_list_says(self):
        assert settings_guide.guide_text() == (ROOT / "docs" / "configuration.md").read_text(), "run: python3 scripts/settings_guide.py"

    def test_it_names_every_setting_with_its_default(self):
        text = (ROOT / "docs" / "configuration.md").read_text()
        assert [one.key for one in listed.SETTINGS if f"| `{one.key}` |" not in text] == []
        assert '| `canary` | `"Hey"` |' in text


class TestStatus:
    def test_it_shows_what_is_set_and_what_is_left_at_its_default(self, tmp_path, capsys):
        (tmp_path / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist_learning": False}))

        setup_modes_io.show_status(tmp_path)

        out = capsys.readouterr().out
        assert re.search(r"pilot_assist_learning +off\b", out) and re.search(r"roles_max +4 +\(default\)", out)


def _start(monkeypatch, project, strict=("2",), route="1", session="1", pilot="1", learning="1", exam="1", agents="1", rest=("n",), save="yes"):
    """Run the start questions with these answers. Asking for more than was given fails the test."""
    parts = [learning, exam, agents] if pilot != "2" else []
    given = iter([*strict, route, session, pilot, *parts, *rest, save])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(given))
    return setup_modes.interactive_wizard(project)


def _file(project):
    return json.loads((project / "gates.json").read_text())


class TestTheStartQuestions:
    def test_a_few_answers_set_the_project_up(self, tmp_path, monkeypatch, capsys):
        _start(monkeypatch, tmp_path)

        assert (_file(tmp_path)["mode"], _file(tmp_path)["pilot_assist_learning"], _file(tmp_path)["max_session_minutes"]) == ("default", True, 0)

    def test_each_case_says_what_will_happen_and_what_it_costs(self, tmp_path, monkeypatch, capsys):
        _start(monkeypatch, tmp_path)

        out = capsys.readouterr().out
        assert out.count("What you will notice:") >= 12 and out.count("Good for:") >= 4

    @pytest.mark.parametrize("answer, said, not_said", [
        ("1", "Nothing stops a commit or a push", "is refused until its test"),
        ("2", "Code is refused until its test", "A push is refused"),
        ("3", "the test plan was written before the code", "A push is refused"),
        ("4", "A push is refused until /reviewer passes", "Nothing stops"),
    ])
    def test_it_ends_with_what_to_expect_from_these_answers(self, tmp_path, monkeypatch, capsys, answer, said, not_said):
        _start(monkeypatch, tmp_path, strict=answer)

        expect = capsys.readouterr().out.split("What to expect")[1]
        assert said in expect and not_said not in expect

    def test_learning_off_is_said_and_set(self, tmp_path, monkeypatch, capsys):
        _start(monkeypatch, tmp_path, learning="2")

        assert _file(tmp_path)["pilot_assist_learning"] is False
        assert "waits for you after each slab" not in capsys.readouterr().out.split("What to expect")[1]

    def test_a_wrong_answer_is_asked_again(self, tmp_path, monkeypatch, capsys):
        _start(monkeypatch, tmp_path, strict=("9", "lots", "3"))

        assert _file(tmp_path)["mode"] == "standard" and "Type a number from 1 to 4" in capsys.readouterr().out

    def test_enter_takes_the_recommended_answer(self, tmp_path, monkeypatch):
        _start(monkeypatch, tmp_path, strict=("",), route="", session="", pilot="", learning="", exam="", agents="", rest=("",))

        assert (_file(tmp_path)["mode"], _file(tmp_path)["pilot_assist_learning"]) == ("default", True)

    @pytest.mark.parametrize("last", ["no", "", "maybe"])
    def test_nothing_is_written_without_a_yes(self, tmp_path, monkeypatch, last):
        assert _start(monkeypatch, tmp_path, save=last) is None
        assert not (tmp_path / "gates.json").exists()

    def test_what_the_project_had_is_kept(self, tmp_path, monkeypatch):
        """It used to put a signed project back to legacy gates and drop its roles and commands."""
        had = {"gate_mode": "signed", "profile": "strict", "mode": "default", "roles_add": ["dba"], "test_command": "pytest -q", "canary": "Ahoy", "cleanup_keep": ["NOTES.md"]}
        (tmp_path / "gates.json").write_text(json.dumps(had))

        _start(monkeypatch, tmp_path, strict="3")

        assert {key: _file(tmp_path)[key] for key in had if key != "mode"} == {key: value for key, value in had.items() if key != "mode"}

    def test_signed_gates_are_not_promised_the_modes_rules(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "gates.json").write_text(json.dumps({"gate_mode": "signed", "profile": "strict"}))
        _start(monkeypatch, tmp_path, strict="1")

        expect = capsys.readouterr().out.split("What to expect")[1]
        assert "strict" in expect and "Nothing stops a commit or a push" not in expect

    def test_a_file_that_cannot_be_read_is_left_alone(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "gates.json").write_text("{broken")

        assert _start(monkeypatch, tmp_path) is None
        assert (tmp_path / "gates.json").read_text() == "{broken" and "cannot be read" in capsys.readouterr().out

    def test_every_other_setting_can_be_gone_through(self, tmp_path, monkeypatch, capsys):
        rest = [one for one in listed.SETTINGS if one.asked]
        answers = ["" for _ in rest]
        answers[[one.key for one in rest].index("eval_threshold")] = "90"

        _start(monkeypatch, tmp_path, rest=("y", *answers))

        assert _file(tmp_path)["eval_threshold"] == 90 and "roles_max" not in _file(tmp_path)  # untouched: the default stays the code's

    def test_a_refused_command_is_not_taken(self, tmp_path, monkeypatch, capsys):
        rest = [one.key for one in listed.SETTINGS if one.asked]
        answers = ["" for _ in rest]
        answers[rest.index("test_command")] = "rm -rf /"

        _start(monkeypatch, tmp_path, rest=("y", *answers))

        assert "test_command" not in _file(tmp_path) and "not set" in capsys.readouterr().out

    @pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
    def test_leaving_in_the_middle_changes_nothing(self, tmp_path, monkeypatch, stop):
        def leave(_prompt=""):
            raise stop

        monkeypatch.setattr("builtins.input", leave)
        assert setup_modes.main(["--project-dir", str(tmp_path)]) == 1
        assert not (tmp_path / "gates.json").exists()

    def test_the_options_of_pilot_assist_are_asked_only_when_it_is_wanted(self, tmp_path, monkeypatch, capsys):
        _start(monkeypatch, tmp_path, pilot="2")

        out = capsys.readouterr().out
        assert _file(tmp_path)["pilot_assist"] is False and "pilot_assist_learning" not in _file(tmp_path)
        assert "teach you" not in out and "/pilot-assist is off" in out.split("What to expect")[1]
        assert "after each slab" not in out.split("What to expect")[1]

    def test_its_options_are_saved_and_said(self, tmp_path, monkeypatch, capsys):
        _start(monkeypatch, tmp_path, exam="2", agents="2")

        saved = _file(tmp_path)
        assert (saved["pilot_assist"], saved["pilot_assist_exam"], saved["role_agent_cap"]) == (True, False, 2)
        expect = capsys.readouterr().out.split("What to expect")[1]
        assert "commits without asking" in expect and "asks before a push" in expect and "exam" not in expect

    def test_it_opens_with_what_the_toolkit_does_before_any_question(self, tmp_path, monkeypatch, capsys):
        """The user, 2026-12-24: "i want to show transparency to users at start itself"."""
        monkeypatch.setattr("builtins.input", lambda _prompt="": (_ for _ in ()).throw(EOFError))
        setup_modes.main(["--project-dir", str(tmp_path)])

        opening = capsys.readouterr().out.split("How strict")[0]
        for told in ("can refuse", "What it reads", "What it writes", "What it adds once you answer", "What leaves this computer", "What it costs", "What it cannot do", "How to switch it off"):
            assert told in opening, told
        for place in (".session/", ".gates/", "reports/", ".scratch/", "gates.json"):
            assert place in opening, place

    def test_the_toolkit_comes_first_and_pilot_assist_is_one_part_of_it(self, tmp_path, monkeypatch, capsys):
        """The user, 2026-12-24: "its not just pilot assist": the choices are for the whole toolkit."""
        _start(monkeypatch, tmp_path, route="2", pilot="2")

        out = capsys.readouterr().out
        places = [out.index(text) for text in ("What is in it", "Part 1: the toolkit", "How strict", "pick the skill", "Should a long session", "Part 2: pilot-assist", "use pilot-assist?")]
        assert places == sorted(places) and _file(tmp_path)["skill_routing"] is False
        assert "You choose the skill yourself" in out.split("What to expect")[1]

    def test_what_is_in_it_counts_what_is_there(self):
        from setup_modes_data import OPENING

        told = dict(OPENING)["What is in it"]
        skills = len([one for one in (ROOT / "skills").iterdir() if (one / "SKILL.md").is_file()])
        roles = len([one for one in (ROOT / "roles").iterdir() if (one / "role.md").is_file()])
        assert f"{skills} skills" in told and f"{roles} expert" in told

    def test_no_hook_goes_online(self):
        """The opening says the hooks send nothing. The app check asks the project's own app, on this machine."""
        online = re.compile(r"^\s*(?:import|from)\s+(?:httpx|requests|aiohttp|http\.client|urllib\.request|urllib3|socket|ftplib|smtplib)\b", re.MULTILINE)
        found = {path.name for path in (ROOT / "hooks").rglob("*.py") if online.search(path.read_text())}
        assert found == {"pilot_assist_app_check.py"}

    def test_what_may_go_online_is_said(self):
        """Every script that can reach the network is named in the opening, or is run only by the user's own hand."""
        from setup_modes_data import OPENING

        told = dict(OPENING)
        reaches = re.compile(r"^(?!\s*#).*(?:\bgit\b[^#\n]*\b(?:pull|clone|fetch)\b|\bcurl\b|\bgh secret\b|httpx\.(?:get|post)|pip3? install)", re.MULTILINE)
        found = {path.name for folder in ("scripts", "roles", ".") for path in (ROOT / folder).glob("*.*") if path.suffix in (".py", ".sh") and reaches.search(path.read_text())}
        by_hand = {"setup.sh", "setup-signed-gates.sh", "bootstrap.sh", "bootstrap-books.sh", "demo-modes.sh", "check-wheel.sh", "doctor.py"}
        assert found - by_hand == {"update.sh", "learn.py", "bootstrap-project-gates.sh"}
        assert all(name in told["What leaves this computer"] for name in ("AGENT_TOOLKIT_AUTO_PULL", "roles/learn.py", "signed gates"))

    def test_what_is_put_into_a_project_and_the_home_folder_is_said(self):
        from setup_modes_data import OPENING

        text = " ".join(told for _title, told in OPENING)
        script = (ROOT / "scripts" / "bootstrap-project-gates.sh").read_text()
        for place in (".agent-toolkit", ".gate/", ".github/workflows", ".gitignore", "gates.json"):
            assert place in script and place in text, place
        assert "~/.claude" in text and "~/.agent-toolkit" in text


def test_a_preset_keeps_what_is_a_matter_of_taste(tmp_path):
    (tmp_path / "gates.json").write_text(json.dumps({"pilot_assist_learning": False, "canary": "Ahoy", "pilot_assist_code_check": False}))

    setup_modes_io.apply_preset("lockdown", tmp_path)

    kept = _file(tmp_path)
    assert (kept["pilot_assist_learning"], kept["canary"]) == (False, "Ahoy") and "pilot_assist_code_check" not in kept  # a check switched off does not survive
