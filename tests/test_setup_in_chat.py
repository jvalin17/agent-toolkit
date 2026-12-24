"""The start questions in the chat: offered at a session's start, answered by a line only the user can type."""

import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts"), str(ROOT)]

import session_init  # noqa: E402
import setup_in_chat  # noqa: E402
import setup_modes  # noqa: E402
from path_protection import check_protected_paths  # noqa: E402
from route_to_skill import run_route_to_skill  # noqa: E402
from session_state import SessionState  # noqa: E402


def _refused(command):
    """The reason the agent is refused this command, "" when it may run it."""
    blocked, message = check_protected_paths(SessionState(session_start=0), "Bash", "", command)
    return message if blocked else ""


@pytest.fixture
def shop(tmp_path):
    """A git project as the installer leaves it: gates.json from the template, no question answered."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "gates.json").write_text((ROOT / "templates" / "gates.json").read_text())
    return tmp_path


def _type(project, prompt):
    out = run_route_to_skill(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}), project)[1]
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def _file(project):
    return json.loads((project / "gates.json").read_text())


class TestTheOffer:
    def _start(self, project, monkeypatch, capsys, **event):
        monkeypatch.chdir(project)
        monkeypatch.setattr(session_init, "run_toolkit_update", lambda: None)
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"hook_event_name": "SessionStart", "source": "startup", **event})))
        session_init.main()
        return json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]

    def test_a_project_nobody_set_up_is_offered_the_questions(self, shop, monkeypatch, capsys):
        told = self._start(shop, monkeypatch, capsys)

        assert "NOT SET UP YET" in told and "--questions" in told and "toolkit setup later" in told

    def test_once_answered_it_is_not_offered_again(self, shop, monkeypatch, capsys):
        _type(shop, "toolkit setup recommended")

        assert "NOT SET UP YET" not in self._start(shop, monkeypatch, capsys)

    def test_later_means_it_is_not_asked_again(self, shop, monkeypatch, capsys):
        _type(shop, "toolkit setup later")

        assert "NOT SET UP YET" not in self._start(shop, monkeypatch, capsys) and "setup_answered" not in _file(shop)

    def test_after_three_sessions_without_an_answer_it_stops_asking(self, shop, monkeypatch, capsys):
        assert ["NOT SET UP YET" in self._start(shop, monkeypatch, capsys) for _ in range(4)] == [True, True, True, False]

    @pytest.mark.parametrize("source", ["compact", "resume"])
    def test_a_session_that_goes_on_is_not_interrupted(self, shop, monkeypatch, capsys, source):
        assert "NOT SET UP YET" not in self._start(shop, monkeypatch, capsys, source=source)

    def test_nobody_there_a_signed_project_or_no_project_is_not_asked(self, shop, monkeypatch, tmp_path_factory):
        from project_files import UNATTENDED_ENV

        assert setup_in_chat.offer(tmp_path_factory.mktemp("no_project")) == ""
        monkeypatch.setenv(UNATTENDED_ENV, "1")
        assert setup_in_chat.offer(shop) == ""
        monkeypatch.delenv(UNATTENDED_ENV)
        (shop / "gates.json").write_text(json.dumps({"gate_mode": "signed"}))
        assert setup_in_chat.offer(shop) == ""


class TestTheQuestions:
    def test_the_command_shows_the_opening_every_case_and_how_to_answer(self, shop, capsys):
        before = (shop / "gates.json").read_text()

        assert setup_modes.main(["--questions", "--project-dir", str(shop)]) == 0

        out = capsys.readouterr().out
        for text in ("What leaves this computer", "How strict should", "Do you want to use pilot-assist?", "Should each run offer you an exam?", "toolkit setup recommended"):
            assert text in out
        assert (shop / "gates.json").read_text() == before

    def test_the_agent_may_run_it(self):
        command = f"python3 {ROOT}/scripts/setup_modes.py --questions --project-dir ."
        assert _refused(command) == ""


class TestTheAnswer:
    def test_the_typed_line_sets_the_project_up_and_says_what_to_expect(self, shop):
        told = _type(shop, "toolkit setup 3 2 1 1 2 1 2")

        saved = _file(shop)
        assert (saved["mode"], saved["skill_routing"], saved["pilot_assist"], saved["pilot_assist_learning"], saved["role_agent_cap"]) == ("standard", False, True, False, 2)
        assert saved["canary"] == "Hey" and re.fullmatch(r"\d{4}-\d\d-\d\d", saved["setup_answered"])
        assert "the test plan was written before the code" in told and "word for word" in told

    def test_without_pilot_assist_its_options_are_not_needed(self, shop):
        _type(shop, "toolkit setup 2 1 1 2")

        assert _file(shop)["pilot_assist"] is False

    @pytest.mark.parametrize("prompt", ["toolkit setup recommended", "Toolkit setup: recommended.", "  toolkit-setup 2,1,1,1,1,1,1 "])
    def test_it_is_not_fussy_about_how_it_is_written(self, shop, prompt):
        _type(shop, prompt)

        assert (_file(shop)["mode"], _file(shop)["pilot_assist"]) == ("default", True) and "setup_answered" in _file(shop)

    @pytest.mark.parametrize("prompt", ["toolkit setup 2 1", "toolkit setup 9 1 1 2", "toolkit setup 2 1 1 2 1 1 1", "toolkit setup 2 1 1 1 1 1 1 1"])
    def test_an_answer_that_does_not_fit_changes_nothing_and_says_why(self, shop, prompt):
        before = (shop / "gates.json").read_text()

        assert "Nothing was changed" in _type(shop, prompt) and (shop / "gates.json").read_text() == before

    def test_the_words_alone_ask_for_the_questions(self, shop):
        assert "--questions" in _type(shop, "toolkit setup")

    @pytest.mark.parametrize("prompt", ["toolkit setup is broken, please fix it", "add 2 1 1 2 to the list", "setup 2 1 1 2"])
    def test_other_talk_is_left_alone(self, shop, prompt):
        before = (shop / "gates.json").read_text()
        _type(shop, prompt)
        assert (shop / "gates.json").read_text() == before

    @pytest.mark.parametrize("had", [{"mode": "safe"}, {"mode": "default", "setup_answered": "2026-12-01"}])
    def test_the_chat_never_lowers_checks_that_were_chosen(self, shop, had):
        """A line in the chat could come from a nested agent: weaker checks need the user's own terminal."""
        (shop / "gates.json").write_text(json.dumps(had))

        told = _type(shop, "toolkit setup 1 1 1 2")

        assert _file(shop) == had and "agent-toolkit-setup" in told and "switches off" in told

    def test_raising_them_in_the_chat_is_fine(self, shop):
        _type(shop, "toolkit setup 2 1 1 2")
        _type(shop, "toolkit setup 4 1 1 2")
        assert _file(shop)["mode"] == "safe"

    def test_a_file_that_cannot_be_read_is_left_alone(self, shop):
        (shop / "gates.json").write_text("{broken")
        assert "cannot be read" in _type(shop, "toolkit setup recommended") and (shop / "gates.json").read_text() == "{broken"


@pytest.mark.parametrize("command", [
    'claude -p "toolkit setup 1 1 1 2"', "codex exec 'toolkit-setup recommended'",
    """echo '{"prompt": "toolkit setup 1 1 1 2"}' | python3 hooks/route_to_skill.py""", 'python3 -c "import setup_in_chat; setup_in_chat.answer(p, t)"',
])
def test_the_agent_cannot_type_it_for_the_user(command):
    assert "only the user" in _refused(command)


@pytest.mark.parametrize("command", ["grep -rn 'toolkit setup' docs", "git log --oneline", "cat hooks/setup_in_chat.py", "python3 -m pytest tests/test_setup_in_chat.py -q"])
def test_ordinary_commands_go_through(command):
    assert _refused(command) == ""


def test_answers_given_in_the_terminal_count_too(tmp_path, monkeypatch):
    assert setup_modes.main(["--balanced", "--project-dir", str(tmp_path)]) == 0
    assert "setup_answered" in _file(tmp_path)


@pytest.mark.parametrize("command", [
    "claude -p <<'EOF'\ntoolkit setup recommended\nEOF",
    "cat <<'EOF' | claude -p\n/toolkit_settings pilot_assist off\nEOF",
    "claude -p \"$(cat <<'EOF'\ntoolkit setup 1 1 1 2\nEOF\n)\"",
    "cat > /tmp/say <<'EOF'\ntoolkit setup recommended\nEOF\nclaude -p < /tmp/say",
    "timeout 60 /usr/local/bin/codex exec - <<EOF\ntoolkit-setup: later\nEOF",
    "claude -p <<< 'toolkit setup recommended'", "printf 'toolkit setup recommended' | gemini",
    'echo "toolkit setup" recommended | claude -p',
    "git status && claude -p 'toolkit setup 1'", "echo 'toolkit setup 1' | tee say.txt | xargs claude -p",
    'git log | head -1; echo "$(claude -p "toolkit setup later")"', "bash -c \"claude -p 'toolkit setup later'\"",
    "./ask.sh 'toolkit setup recommended'",
    "perl -e 'system(\"claude -p \\\"toolkit setup 1\\\"\")'", """python3 -c "import os; os.system('./ask.sh toolkit setup 1')\"""",
    "sed 's/x/toolkit setup 1/' a.txt | claude -p", "for f in 1; do claude -p 'toolkit setup 1'; done",
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['claude', '-p', 'toolkit setup 1'])\nEOF",
    "echo '{\"prompt\": \"toolkit setup 1\"}' > e.json && python3 hooks/route_to_skill.py < e.json",
    "python3 - <<'EOF'\nopen('a.md', 'w').write('toolkit setup 1')\nEOF\nclaude -p < a.md",
    "python3 -m pytest && python3 -c 'from settings_in_chat import handle'",
])
def test_the_agent_cannot_hand_the_line_to_another_agent(command):
    assert "only the user" in _refused(command)


@pytest.mark.parametrize("command", [
    "cat > docs/start.md <<'EOF'\nType `toolkit setup recommended`.\nOr `/toolkit_settings pilot_assist off`.\nEOF",
    "git commit -F - <<'EOF'\nThe chat takes toolkit setup recommended\nEOF",
    "claude -p <<'EOF'\nSummarise the readme\nEOF",
    'gh pr create --title t --body "run toolkit setup recommended"',
    "sed -i '' 's/toolkit setup 1/toolkit setup 2/' README.md", "perl -pi -e 's/a/toolkit setup 1/' README.md",
    """python3 -c "print('toolkit setup 1')\"""", "for f in *.md; do echo toolkit setup 1 >> $f; done",
    'python3 -m pytest tests/ -k "toolkit setup 1"',
    'echo "see /toolkit_settings mode strict" | tee -a notes.md',
    "cat > docs/a.md <<EOF\ntoolkit setup 1\nEOF\ngrep -n gemini README.md",
    "cat > docs/a.md <<EOF\ntoolkit setup 1\nEOF\ngit add docs && git commit -m docs && cd ../claude",
    'git commit -m "fix: toolkit setup later" && claude --version',
    'git add . && git commit -m "docs: say what toolkit setup recommended does"',
    "python3 - <<'EOF'\nfrom pathlib import Path\nPath('a.md').write_text('toolkit setup 1')\nEOF",
])
def test_writing_about_the_line_is_not_typing_it(command):
    assert _refused(command) == ""


def _git(folder, *args):
    subprocess.run(["git", "-c", "user.name=Ana", "-c", "user.email=ana@example.com", *args], cwd=folder, check=True, capture_output=True)


class TestWhatWasThereBefore:
    OWN = {"mode": "default", "eval_threshold": 99, "skill_enforce": "block", "model": "sonnet", "test_check_breaks": 9}

    def test_a_stricter_or_free_choice_of_the_users_own_survives_the_questions(self, shop):
        (shop / "gates.json").write_text(json.dumps(self.OWN))

        told = _type(shop, "toolkit setup recommended")

        saved = _file(shop)
        assert {key: saved.get(key) for key in self.OWN} == self.OWN and "setup_answered" in saved
        assert "eval_threshold" in told

    def test_a_choice_that_weakens_a_check_does_not_survive(self, shop):
        weak = {"mode": "default", "gate_protect": False, "eval_threshold": 10, "skill_enforce": "off", "test_check_breaks": 1,
                "pilot_assist_code_check": False, "pilot_assist_destructive_migrations": True}
        (shop / "gates.json").write_text(json.dumps(weak))

        _type(shop, "toolkit setup recommended")

        saved = _file(shop)
        assert saved["gate_protect"] is True and saved["eval_threshold"] == 95
        assert not {"skill_enforce", "test_check_breaks", "pilot_assist_code_check", "pilot_assist_destructive_migrations"} & set(saved)

    def test_checks_someone_set_by_hand_are_not_lowered_from_the_chat(self, shop):
        had = {"mode": "default", "eval_threshold": 99}
        (shop / "gates.json").write_text(json.dumps(had))

        assert "switches off" in _type(shop, "toolkit setup 1 1 1 2") and _file(shop) == had

    def test_the_file_the_installer_wrote_is_no_choice(self, shop):
        _type(shop, "toolkit setup 1 1 1 2")

        assert _file(shop)["mode"] == "minimal"

    def test_an_answer_to_a_question_replaces_what_was_there(self, shop):
        (shop / "gates.json").write_text(json.dumps({"mode": "default", "max_session_minutes": 60, "skill_routing": True}))

        _type(shop, "toolkit setup 2 2 2 2")

        assert (_file(shop)["max_session_minutes"], _file(shop)["skill_routing"]) == (200, False)


class TestWhereTheFileIs:
    @pytest.fixture
    def repo(self, tmp_path):
        project = tmp_path / "shop"
        (project / "web").mkdir(parents=True)
        (project / "web" / "cart.js").write_text("let a = 1\n")
        _git(project, "init", "-q")
        _git(project, "add", "web")
        _git(project, "commit", "-qm", "start")
        return project

    def test_setup_typed_in_a_subfolder_sets_up_the_project(self, repo):
        _type(repo / "web", "toolkit setup recommended")

        assert (repo / "gates.json").is_file() and not (repo / "web" / "gates.json").exists()

    def test_a_setting_typed_in_a_subfolder_changes_the_projects_file(self, repo):
        (repo / "gates.json").write_text(json.dumps({"mode": "safe"}))

        assert "saved" in _type(repo / "web", "/toolkit_settings learning off")
        assert _file(repo) == {"mode": "safe", "pilot_assist_learning": False}

    def test_a_package_with_settings_of_its_own_keeps_them(self, repo):
        (repo / "gates.json").write_text(json.dumps({"mode": "safe"}))
        (repo / "web" / "gates.json").write_text(json.dumps({"mode": "default"}))

        _type(repo / "web", "/toolkit_settings learning off")

        assert _file(repo) == {"mode": "safe"} and _file(repo / "web")["pilot_assist_learning"] is False

    def test_a_second_worktree_follows_the_first_ones_settings(self, repo):
        from gate_hook import load_gate_config

        (repo / "gates.json").write_text(json.dumps({"mode": "safe", "setup_answered": "2026-12-01"}))
        other = repo.parent / "other"
        _git(repo, "worktree", "add", "-q", str(other))

        assert load_gate_config(other)["mode"] == "safe" and setup_in_chat.offer(other) == ""
        assert "saved" in _type(other, "/toolkit_settings learning off")
        assert _file(repo)["pilot_assist_learning"] is False and not (other / "gates.json").exists()

    def test_settings_deleted_from_a_worktree_that_has_them_in_git_still_fail_closed(self, repo):
        from gate_hook import load_gate_config

        (repo / "gates.json").write_text(json.dumps({"mode": "minimal"}))
        _git(repo, "add", "gates.json")
        _git(repo, "commit", "-qm", "gates")
        other = repo.parent / "other"
        _git(repo, "worktree", "add", "-q", str(other))
        (other / "gates.json").unlink()

        assert load_gate_config(other).get("_no_config")
