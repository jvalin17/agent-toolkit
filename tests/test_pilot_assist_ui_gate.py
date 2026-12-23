"""The pilot-assist UI precision gate and infrastructure basics.

When a run adds buttons, links or form controls, the requirements must say for each what it does and
what it must not do. Plain http and personal data in logs are code-check findings; endpoints added
get a reminder about what only a running service can show.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import finalize_checks as fc  # noqa: E402
import pilot_assist_code_check as code_check  # noqa: E402
import pilot_assist_ui_gate as ui_gate  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
PAGE = '''<section>
  <h2>Candidates</h2>
  <button id="score" onclick="score()">Score</button>
  <a href="/candidates/7">Maria Garcia</a>
</section>
'''
ROW = {
    "element": "Score button", "does": "Recomputes the ATS score and updates the candidate row",
    "must_not": "Re-submit the application or alter earlier scores", "requirement": "REQ-1",
}


@pytest.fixture
def project(tmp_path):
    """A committed project with an open run and one requirement; nothing added yet."""
    project = tmp_path / "ats"
    (project / ".scratch" / "pilot-assist").mkdir(parents=True)
    (project / "README.md").write_text("# ATS\n")
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
    start_run(project, "score candidates", "prompt")
    (project / ".scratch" / "pilot-assist" / "requirements.json").write_text(json.dumps({"feature": "scoring", "requirements": [
        {"id": "REQ-1", "text": "The score button recomputes the ATS score of a candidate"},
    ]}))
    return project


def _table(project, *rows):
    (project / ".scratch" / "pilot-assist" / "ui-elements.json").write_text(json.dumps({"elements": list(rows)}))


class TestTheUiGate:
    def test_controls_added_with_no_table_block_and_say_where(self, project):
        (project / "candidates.html").write_text(PAGE)

        blocking, _notes = ui_gate.checked_at_precommit(project)

        assert blocking == [
            "ui elements not described: 3 buttons, links or form controls were added — candidates.html (3) — and "
            "there is no .scratch/pilot-assist/ui-elements.json written in this run"
        ]

    def test_a_table_that_says_what_each_control_does_and_must_not_do_passes(self, project):
        (project / "candidates.html").write_text(PAGE)
        _table(project, ROW, dict(ROW, element="Candidate link", does="Opens the candidate's page", must_not="Change the candidate"))

        blocking, notes = ui_gate.checked_at_precommit(project)

        assert blocking == []
        assert notes[-1].startswith("UI GATE (non-blocking): 3 controls were added — candidates.html (3) — and 2 are described")

    @pytest.mark.parametrize("change, problem", [
        ({"must_not": ""}, "ui elements: row 1 (Score button) does not say: must not"),
        ({"does": "  "}, "ui elements: row 1 (Score button) does not say: does"),
        ({"must_not": "nothing"}, "ui elements: row 1 (Score button) says nothing it must not do"),
        ({"must_not": "Recomputes the ATS score and updates the candidate row"}, "ui elements: row 1 (Score button) says nothing it must not do"),
        ({"requirement": "REQ-9"}, "ui elements: row 1 (Score button) names REQ-9, which is not on the requirement list"),
        ({"requirement": ""}, "ui elements: row 1 (Score button) does not say: requirement"),
    ])
    def test_a_row_that_is_not_precise_blocks_and_is_named(self, project, change, problem):
        (project / "candidates.html").write_text(PAGE)
        _table(project, dict(ROW, **change))

        assert ui_gate.checked_at_precommit(project)[0] == [problem]

    @pytest.mark.parametrize("name, source", [
        ("src/Score.tsx", "export const Score = () => <Button onClick={score}>Score</Button>;\n"),
        ("src/Score.vue", '<template>\n  <span @click="score">Score</span>\n</template>\n'),
        ("templates/score.erb", '<form action="/score" method="post">\n  <input type="submit" value="Score">\n</form>\n'),
    ])
    def test_controls_are_found_in_other_kinds_of_page(self, project, name, source):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(source)

        assert list(ui_gate.controls_added(project)) == [name]

    def test_a_page_with_no_control_or_a_control_that_was_there_before_asks_for_nothing(self, project):
        (project / "candidates.html").write_text(PAGE)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "page"], cwd=project, check=True)
        (project / "candidates.html").write_text(PAGE.replace("<h2>Candidates</h2>", "<h2>All candidates</h2>"))
        (project / "about.html").write_text("<p>About this app</p>\n")

        assert ui_gate.checked_at_precommit(project) == ([], [])

    def test_a_table_left_by_an_earlier_task_does_not_count(self, project):
        import os
        import time

        (project / "candidates.html").write_text(PAGE)
        _table(project, ROW)
        old = time.time() - 3600
        os.utime(project / ".scratch" / "pilot-assist" / "ui-elements.json", (old, old))

        assert ui_gate.checked_at_precommit(project)[0][0].startswith("ui elements not described: ")

    def test_it_reaches_precommit_and_has_a_next_step(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        (project / "candidates.html").write_text(PAGE)

        blocking, _notes = fc._pilot_assist_reasons(project, True, True)

        gate = [reason for reason in blocking if reason.startswith("ui elements")]
        assert len(gate) == 1
        step = specific_step(gate[0])
        assert step not in ("", None, FALLBACK) and "let them confirm or correct it" in step and "run /requirements and ask" in step

    def test_switched_off_and_outside_a_run(self, project):
        (project / "candidates.html").write_text(PAGE)
        (project / "gates.json").write_text(json.dumps({"pilot_assist_ui_gate": False}))

        assert ui_gate.checked_at_precommit(project) == ([], [
            'UI GATE (non-blocking): switched off for this project ("pilot_assist_ui_gate": false in gates.json)'
        ])
        close_run(project, "the user ended it")
        assert ui_gate.checked_at_precommit(project) == ([], [])


class TestInfrastructureBasics:
    @pytest.mark.parametrize("path, line, finding", [
        ("billing/client.py", '    reply = requests.post("http://payments.shopcorp.com/charge", json=charge)', "traffic over plain http"),
        ("web/api.ts", "const API_URL = 'http://api.shopcorp.com/v1';", "traffic over plain http"),
        ("billing/client.py", '    logger.info("charging card %s", card_number)', "personal data is written to a log"),
        ("billing/client.py", '    print(f"login for {user.email} with {password}")', "personal data is written to a log"),
        ("web/login.js", "  console.log('signup', { email, password });", "personal data is written to a log"),
    ])
    def test_the_flaw_is_found(self, path, line, finding):
        found = code_check.check_line(path, line)

        assert len(found) == 1 and found[0].startswith(finding), found

    @pytest.mark.parametrize("path, line", [
        ("billing/client.py", '    reply = requests.post("https://payments.shopcorp.com/charge", json=charge)'),
        ("billing/client.py", '    reply = requests.get("http://localhost:8040/health")'),
        ("web/icon.tsx", '  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'),
        ("billing/client.py", '    logger.info("password reset requested for user %s", user_id)'),
        ("web/login.js", "  console.log('Enter your password');"),
        ("billing/client.py", "    password = form.get_password()"),
    ])
    def test_sound_code_is_left_alone(self, path, line):
        assert code_check.check_line(path, line) == []

    def test_endpoints_added_get_a_reminder_that_blocks_nothing(self, project):
        (project / "api.py").write_text(
            'from flask import Flask\n\napp = Flask(__name__)\n\n\n@app.route("/score", methods=["POST"])\ndef score():\n    return {"score": 72}\n'
            '\n\n@app.get("/health")\ndef health():\n    return {"ok": True}\n'
        )

        blocking, notes = ui_gate.checked_at_precommit(project)

        assert blocking == []
        assert notes[0].startswith("INFRA (non-blocking): this run adds 2 endpoints — api.py (2). A script cannot show")
        assert "one without a login" in notes[0]

    def test_no_endpoint_no_reminder(self, project):
        (project / "score.py").write_text("def score(answers):\n    return sum(answers)\n")

        assert ui_gate.checked_at_precommit(project) == ([], [])


class TestTheSkillsSayIt:
    def test_pilot_assist_explains_the_table_and_the_basics(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "## UI elements" in text and ".scratch/pilot-assist/ui-elements.json" in text and '"pilot_assist_ui_gate": false' in text
        assert "## Infrastructure basics" in text and "not a penetration test" in text

    def test_implementation_asks_for_the_thinking_without_a_checklist(self):
        text = (ROOT / "skills" / "implementation" / "SKILL.md").read_text()

        assert "Not a checklist and not a gate" in text
        for question in ("What stays alive?", "Who else touches this?", "Is this computed again for nothing?"):
            assert question in text
