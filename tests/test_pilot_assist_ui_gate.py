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

import pilot_door  # noqa: E402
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
            "ui elements not described: 2 buttons, links or form controls were added — candidates.html (2) — and "
            "there is no .scratch/pilot-assist/ui-elements.json written in this run"
        ]

    def test_a_table_that_says_what_each_control_does_and_must_not_do_passes(self, project):
        (project / "candidates.html").write_text(PAGE)
        _table(project, ROW, dict(ROW, element="Candidate link", does="Opens the candidate's page", must_not="Change the candidate"))

        blocking, notes = ui_gate.checked_at_precommit(project)

        assert blocking == []
        assert notes[-1].startswith("UI GATE (non-blocking): 2 controls were added — candidates.html (2) — and 2 are described")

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

    @pytest.mark.parametrize("name, source, count", [
        ("src/App.js", "export const App = () => (\n  <button onClick={pay}>Pay</button>\n);\n", 1),
        ("src/pay.component.ts", "@Component({\n  template: `<button (click)=\"pay()\">Pay</button>`,\n})\nexport class Pay {}\n", 1),
        ("src/Nav.tsx", "export const Nav = () => (\n  <a\n    href=\"/orders\"\n  >\n    Orders\n  </a>\n);\n", 1),
        ("src/Form.tsx", "export const F = () => (\n  <form onSubmit={save}>\n    <TextField name=\"n\" />\n    <Select />\n    <Checkbox />\n    <Switch />\n    <NavLink to=\"/\">Home</NavLink>\n  </form>\n);\n", 6),
        ("src/Tap.tsx", "export const Tap = () => <Pressable onPress={go}><Text>Go</Text></Pressable>;\n", 1),
        ("src/Page.vue", "<template>\n  <router-link to=\"/orders\">Orders</router-link>\n  <form @submit.prevent=\"save\"></form>\n</template>\n", 2),
        ("views/pay.php", "<button type=\"submit\">Pay</button>\n", 1),
        ("views/pay.pug", "form(action='/pay')\n  button(type='submit') Pay\n", 2),
        ("lib/pay.dart", "ElevatedButton(onPressed: pay, child: const Text('Pay')),\n", 1),
        ("Sources/Pay.swift", "Button(\"Pay\") { pay() }\n", 1),
    ])
    def test_controls_are_found_in_the_usual_front_end_code(self, project, name, source, count):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(source)

        assert ui_gate.controls_added(project) == {name: count}

    @pytest.mark.parametrize("name, source", [
        ("web/page.html", "<!-- <button>old</button> -->\n<input type=\"hidden\" name=\"csrf\">\n"),
        ("docs/guide.html", "<a href=\"/install\">Install</a>\n"),
        ("emails/welcome.html", "<a href=\"https://shop.example/start\">Start</a>\n"),
        ("src/Button.stories.tsx", "export const Primary = () => <Button onClick={noop}>Pay</Button>;\n"),
        ("src/api.ts", "export function load(): Promise<Link> {\n  return fetch('/links');\n}\nconst picked: Array<Select> = [];\n"),
    ])
    def test_what_is_no_control_of_the_app_is_not_counted(self, project, name, source):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(source)

        assert ui_gate.controls_added(project) == {}

    def test_a_page_that_was_renamed_or_indented_again_adds_no_control(self, project):
        (project / "web").mkdir()
        (project / "web" / "old.html").write_text(PAGE)
        (project / "web" / "keep.html").write_text(PAGE)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "pages"], cwd=project, check=True)
        (project / "web" / "old.html").rename(project / "web" / "new.html")
        (project / "web" / "keep.html").write_text("".join("    " + line for line in PAGE.splitlines(keepends=True)))

        assert ui_gate.controls_added(project) == {}
        (project / "web" / "new.html").write_text(PAGE + "<button>Archive</button>\n")
        assert ui_gate.controls_added(project) == {"web/new.html": 1}

    def test_fewer_rows_than_buttons_and_links_block(self, project):
        (project / "candidates.html").write_text("".join(f"<button id=\"b{number}\">Do {number}</button>\n" for number in range(10)))
        _table(project, ROW)

        assert ui_gate.checked_at_precommit(project)[0] == [
            "ui elements: 10 buttons and links were added and the table describes 1; add a row for each one"
        ]

    @pytest.mark.parametrize("change, problem", [
        ({"does": "x", "must_not": "y"}, "row 1 (Score button) does not say in a sentence what it does"),
        ({"must_not": "Nothing."}, "row 1 (Score button) says nothing it must not do"),
        ({"must_not": "N/A"}, "row 1 (Score button) says nothing it must not do"),
        ({"must_not": "break"}, "row 1 (Score button) does not say in a sentence what it must not do"),
    ])
    def test_a_row_of_junk_blocks(self, project, change, problem):
        (project / "candidates.html").write_text("<button id=\"score\">Score</button>\n")
        _table(project, dict(ROW, **change))

        assert ui_gate.checked_at_precommit(project)[0] == ["ui elements: " + problem]

    def test_a_run_with_no_requirement_list_cannot_name_any_requirement(self, project):
        (project / ".scratch" / "pilot-assist" / "requirements.json").unlink()
        (project / "candidates.html").write_text("<button id=\"score\">Score</button>\n")
        _table(project, dict(ROW, requirement="whatever"))

        assert ui_gate.checked_at_precommit(project)[0] == [
            "ui elements: row 1 (Score button) names whatever, and this run has no requirement list; run /requirements"
        ]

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

        blocking, _notes = pilot_door.precommit_reasons(project, True, True)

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


class TestWhatABreakageMustNotGetPast:
    """Each of these passed with the code broken on purpose in the third review."""

    def test_a_crash_in_the_gate_blocks_and_is_not_read_as_no_control(self, project, monkeypatch):
        (project / "candidates.html").write_text(PAGE)
        monkeypatch.setattr(ui_gate, "controls_added", lambda project_dir: 1 / 0)

        blocking, notes = ui_gate.checked_at_precommit(project)

        assert notes == [] and len(blocking) == 1 and blocking[0].startswith("The UI gate could not be done (ZeroDivisionError")

    @pytest.mark.parametrize("source", [
        '<input name="email">\n', "<select name=\"plan\"></select>\n", "<textarea name=\"note\"></textarea>\n",
        '<form action="/pay"></form>\n', '<div role="button">Pay</div>\n',
    ])
    def test_each_kind_of_control_is_counted_on_its_own(self, project, source):
        (project / "page.html").write_text(source)

        assert ui_gate.controls_added(project) == {"page.html": 1}

    @pytest.mark.parametrize("tag", ["Button", "Link", "IconButton", "MenuItem"])
    def test_each_component_is_counted_on_its_own(self, project, tag):
        (project / "Page.tsx").write_text(f"export const P = () => <{tag}>Go</{tag}>;\n")

        assert ui_gate.controls_added(project) == {"Page.tsx": 1}

    def test_an_empty_table_and_a_table_in_a_test_file_do_not_pass(self, project):
        (project / "candidates.html").write_text(PAGE)
        (project / "tests").mkdir()
        (project / "tests" / "page.test.tsx").write_text("render(<Button onClick={go}>Go</Button>);\n")
        _table(project)

        blocking, _notes = ui_gate.checked_at_precommit(project)

        assert blocking[0].startswith("ui elements not described: 2 buttons, links or form controls were added — candidates.html (2)")
        assert 'must be an object with a list "elements" that holds a row for each control' in blocking[0]

    def test_a_requirement_taken_off_the_list_cannot_be_named(self, project):
        from pilot_assist_requirements import sync

        (project / "candidates.html").write_text("<button id=\"score\">Score</button>\n")
        requirements_file = project / ".scratch" / "pilot-assist" / "requirements.json"
        requirements_file.write_text(json.dumps({"feature": "scoring", "requirements": [
            {"id": "REQ-1", "text": "The score button recomputes the ATS score of a candidate"},
            {"id": "REQ-2", "text": "A candidate can be archived"},
        ]}))
        sync(project)
        requirements_file.write_text(json.dumps({"feature": "scoring", "requirements": [
            {"id": "REQ-1", "text": "The score button recomputes the ATS score of a candidate"},
        ]}))
        sync(project)
        _table(project, dict(ROW, requirement="REQ-2"))

        assert ui_gate.checked_at_precommit(project)[0] == [
            "ui elements: row 1 (Score button) names REQ-2, which is not on the requirement list"
        ]

    @pytest.mark.parametrize("setting", ["false", 0, None, ""])
    def test_only_false_switches_the_gate_off(self, project, setting):
        (project / "candidates.html").write_text(PAGE)
        (project / "gates.json").write_text(json.dumps({"pilot_assist_ui_gate": setting}))

        assert ui_gate.checked_at_precommit(project)[0] != []

    def test_an_endpoint_in_a_remark_is_no_endpoint(self, project):
        (project / "api.py").write_text("# @app.get('/old')\ndef old():\n    return {}\n")

        assert ui_gate.endpoints_added(project) == {}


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

    def test_endpoints_added_are_counted_for_the_app_check(self, project):
        (project / "api.py").write_text(
            'from flask import Flask\n\napp = Flask(__name__)\n\n\n@app.route("/score", methods=["POST"])\ndef score():\n    return {"score": 72}\n'
            '\n\n@app.get("/health")\ndef health():\n    return {"ok": True}\n'
        )

        assert ui_gate.endpoints_added(project) == {"api.py": 2}
        assert ui_gate.checked_at_precommit(project) == ([], [])

    def test_no_control_and_no_endpoint_is_nothing_to_say(self, project):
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


class TestEndpointsOfMoreFrameworks:
    """Found in review: endpoints of these were not counted, so the app was never started and asked."""

    @pytest.mark.parametrize("name, line", [
        ("api.go", '\tmux.HandleFunc("/refunds", refunds)'), ("api.go", '\tmux.HandleFunc("POST /refunds", refunds)'), ("api.go", '\thttp.Handle("/refunds", h)'),
        ("api.go", '\tr.Get("/refunds", list)'), ("api.go", '\tr.Post("/refunds", create)'), ("api.go", '\tr.HandleFunc("/refunds", h).Methods("POST")'),
        ("api.ts", "  fastify.post('/refunds', create)"), ("api.ts", "fastify.route({ method: 'POST', url: '/refunds', handler })"),
        ("api.ts", "ordersRouter.get('/refunds', list)"), ("api.ts", "router.route('/refunds').post(create)"),
        ("api.rs", '#[post("/refunds")]'), ("api.rs", '        .route("/refunds", post(create))'),
        ("refunds.controller.ts", "  @Post()"), ("refunds.controller.ts", "  @Get(':id')"), ("Refunds.java", "    @POST"), ("Api.kt", '    post("/refunds") {'),
        ("Program.cs", 'app.MapPost("/refunds", Create);'), ("api.py", 'app.router.add_post("/refunds", create)'), ("urls.py", '    re_path(r"^refunds/$", views.refunds),'),
        ("urls.py", '    url(r"^refunds/$", views.refunds),'),
    ])
    def test_it_is_counted_once(self, project, name, line):
        (project / name).write_text(line + "\n")

        assert ui_gate.endpoints_added(project) == {name: 1}

    @pytest.mark.parametrize("name, line", [
        ("client.ts", "  return axios.post('/refunds', body)"), ("client.ts", "  return api.get('/refunds', { params })"), ("client.ts", "  return this.http.post('/refunds', body)"),
        ("client.go", '\tresp, err := client.Post("/refunds", "application/json", body)'), ("client.go", '\tresp, err := http.Get("https://api.example.com")'),
        ("client.go", '\tvalue, ok := cache.Get("/refunds", now)'), ("Api.kt", '    @POST("refunds") suspend fun refund(@Body r: Refund)'),
        ("client.py", '    return session.post("/refunds", json=body)'), ("Api.java", "    @Path(\"id\") String id"), ("map.ts", "const x = lookup.get('/refunds')"),
    ])
    def test_a_call_to_someone_elses_is_not(self, project, name, line):
        (project / name).write_text(line + "\n")

        assert ui_gate.endpoints_added(project) == {}


def test_a_browser_script_that_answers_a_request_adds_no_endpoint():
    assert not ui_gate.ENDPOINT.search('  await page.route("/api/users", handler);')
    assert not ui_gate.ENDPOINT.search('  await context.route("/api/users", (route) => route.abort());')
    assert ui_gate.ENDPOINT.search('        .route("/refunds", post(create))')
    assert ui_gate.ENDPOINT.search('    let app = Router::new().route("/refunds", post(create));')
