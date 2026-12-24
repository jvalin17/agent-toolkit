"""The app check: a run that adds endpoints starts the app for real at precommit.

It must answer, take simple data, refuse a visitor who is not logged in, and still be up afterwards.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import pilot_door  # noqa: E402
import pilot_assist_app_check as app_check  # noqa: E402
import pilot_assist_exam_run as runner  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, handle_prompt, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")


@pytest.fixture(autouse=True)
def nothing_of_this_machine(monkeypatch):
    """Whoever runs the tests may have keys and database addresses set; the messages name what is held back."""
    for name in runner.held_back():
        monkeypatch.delenv(name)


SERVER = '''import json, os, ssl, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

# @app.get("/health")
class Shop(BaseHTTPRequestHandler):
    def _answer(self, status, body=b"{}", **headers):
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            return self._answer(200, b'{"ok": true}')
        if self.path == "/refunds":
            return self._answer(__ANONYMOUS__)
        if self.path == "/account":
            return self._answer(302, b"", Location="__REDIRECT__")
        self._answer(404)

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.headers.get("Authorization") != "Bearer test-user":
            return self._answer(401)
        self._answer(201, json.dumps({"refunded": sent["amount"]}).encode())
        __AFTER_POST__


server = HTTPServer(("127.0.0.1", int(os.environ.get("PORT", sys.argv[-1]))), Shop)
server.serve_forever()
'''
ROUTES = '''@app.get("/health")
def health(): ...


@app.get("/refunds")
def refunds(): ...


@app.post("/refunds")
def refund(): ...
'''
GOOD = {
    "start": "{python} server.py {port}",
    "ready": "/health",
    "send": [{"method": "POST", "path": "/refunds", "json": {"amount": 30}, "headers": {"Authorization": "Bearer test-user"},
              "expect": 201, "contains": "\"refunded\": 30"}],
    "needs_login": [{"path": "/refunds"}, {"method": "POST", "path": "/refunds", "json": {"amount": 1}}],
    "open": [{"path": "/health", "why": "the load balancer asks it whether the app is up"}],
    "https": {"by": "hosting", "name": "Fly.io terminates TLS"},
}


def _server(project, anonymous="401", redirect="/login", after_post="pass"):
    (project / "server.py").write_text(
        SERVER.replace("__ANONYMOUS__", anonymous).replace("__REDIRECT__", redirect).replace("__AFTER_POST__", after_post))


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "shop"
    (project / ".scratch" / "pilot-assist").mkdir(parents=True)
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    _server(project)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
    start_run(project, "refund an invoice", "prompt")
    (project / "api.py").write_text(ROUTES)
    return project


def _describe(project, **changes):
    described = {key: value for key, value in {**GOOD, **changes}.items() if value is not None}
    (project / app_check.CHECK_RELATIVE).write_text(json.dumps(described))


def _check(project, ready=True):
    return app_check.checked_at_precommit(project, ready)


class TestWhenItApplies:
    def test_endpoints_with_no_description_block_and_say_where(self, project):
        assert _check(project)[0] == [
            "app check missing: this run adds 3 endpoints — api.py (3) — and there is no .scratch/pilot-assist/app-check.json written in this run"
        ]

    def test_no_endpoint_no_check(self, project):
        (project / "api.py").write_text("def refund(amount):\n    return amount\n")

        assert _check(project) == ([], [])

    def test_no_run_no_check(self, project):
        close_run(project, "done")

        assert _check(project) == ([], [])

    def test_the_project_can_switch_it_off_and_that_is_said(self, project):
        (project / "gates.json").write_text(json.dumps({"pilot_assist_app_check": False}))

        assert _check(project) == ([], ['APP CHECK (non-blocking): switched off for this project ("pilot_assist_app_check": false in gates.json)'])

    def test_an_app_that_cannot_run_here_is_noted_for_the_user_and_does_not_block(self, project):
        (project / app_check.CHECK_RELATIVE).write_text(json.dumps({"cannot_run": "it needs the company's Oracle database"}))

        blocking, notes = _check(project)

        assert blocking == []
        assert "NOT CHECKED" in notes[0] and "it needs the company's Oracle database" in notes[0]

    def test_the_app_is_not_started_while_something_else_blocks(self, project):
        _describe(project, start="{python} -c \"open('started', 'w')\"")

        assert _check(project, ready=False) == ([], ["APP CHECK (non-blocking): not run this time, because other reasons already block"])
        assert not (project / "started").exists()


class TestADescriptionThatDoesNotSayEnough:
    @pytest.mark.parametrize("changes, problem", [
        ({"start": None}, '"start" must be the command that starts the app'),
        ({"ready": "health"}, '"ready" must be a path that starts with /'),
        ({"ready": "//evil.example/health"}, '"ready" must be a path that starts with /'),
        ({"send": []}, '"send" must hold at least one simple request the app accepts'),
        ({"needs_login": [{"path": "http://elsewhere.example/"}]}, 'needs_login 1: "path" must be a path that starts with /'),
        ({"needs_login": []}, "3 endpoints were added and 1 are listed under needs_login or open; list every one"),
        ({"open": [{"path": "/health"}]}, 'open 1 (/health): say why everyone may use it ("why")'),
        ({"https": None}, '"https" must say who encrypts the traffic'),
        ({"https": {"by": "nobody"}}, '"https" must say who encrypts the traffic'),
        ({"needs_login": [{"path": "/refunds", "headers": {"Authorization": "x"}}, {"method": "POST", "path": "/refunds"}]},
         "needs_login 1 (/refunds): it is asked without a login, so it may not carry headers"),
    ])
    def test_it_blocks_and_names_what_is_missing(self, project, changes, problem):
        _describe(project, **changes)

        blocking, _notes = _check(project)

        assert len(blocking) == 1 and blocking[0].startswith("app check not usable: ") and problem in blocking[0]

    @pytest.mark.parametrize("text", ["{", "[]", '"x"', '{"cannot_run": ""}'])
    def test_a_file_that_is_no_description_blocks(self, project, text):
        (project / app_check.CHECK_RELATIVE).write_text(text)

        assert _check(project)[0][0].startswith("app check not usable: ")


class TestTheAppIsStarted:
    def test_an_app_that_does_it_all_passes_and_the_user_is_told_what_is_open(self, project):
        _describe(project)

        blocking, notes = _check(project)

        assert blocking == []
        assert notes == [
            "APP CHECK (non-blocking): the app was started; it answered, took 1 simple request, refused 2 without a login and stayed up. "
            "Open to everyone: GET /health (the load balancer asks it whether the app is up)",
            "APP CHECK (non-blocking): encryption was not checked: Fly.io terminates TLS",
        ]

    def test_an_endpoint_open_to_a_stranger_blocks(self, project):
        _server(project, anonymous="200")
        _describe(project)

        assert _check(project)[0] == [
            "app check: GET /refunds let in a visitor who is not logged in (status 200); it must answer 401 or 403, or send them to the login page"
        ]

    def test_being_sent_to_the_login_page_is_a_refusal(self, project):
        _describe(project, needs_login=[{"path": "/account"}, {"path": "/refunds"}])

        assert _check(project)[0] == []

    def test_being_sent_anywhere_else_is_not(self, project):
        _server(project, redirect="/orders/7")
        _describe(project, needs_login=[{"path": "/account"}, {"path": "/refunds"}])

        assert "sent a visitor who is not logged in to /orders/7" in _check(project)[0][0]

    def test_an_endpoint_that_is_not_there_proves_nothing(self, project):
        _describe(project, needs_login=[{"path": "/refund"}, {"path": "/refunds"}])

        assert _check(project)[0] == ["app check: GET /refund does not exist in the running app (status 404), so nothing shows that it needs a login"]

    @pytest.mark.parametrize("change, said", [
        ({"headers": {}}, "app check: POST /refunds answered 401 to a simple request, 201 was expected"),
        ({"contains": "refunded in full"}, 'app check: POST /refunds answered without "refunded in full"'),
    ])
    def test_a_simple_request_that_goes_wrong_blocks(self, project, change, said):
        _describe(project, send=[{**GOOD["send"][0], **change}])

        assert _check(project)[0][0].startswith(said)

    def test_an_app_that_dies_on_the_first_request_did_not_stay_up(self, project):
        _server(project, after_post="self.wfile.flush(); os._exit(3)")
        _describe(project, needs_login=[{"path": "/refunds"}, {"path": "/account"}])

        assert any("the app stopped while it was being used" in reason for reason in _check(project)[0])

    def test_an_app_that_does_not_start_shows_what_it_printed(self, project):
        _describe(project, start="{python} -c \"raise SystemExit('DATABASE_URL is not set')\"")

        blocking = _check(project)[0]

        assert blocking == ["app check: the app stopped before it answered; the last thing it printed: DATABASE_URL is not set"]

    def test_an_app_that_never_answers_is_given_up_on(self, project):
        _describe(project, start="{python} -c \"import time; time.sleep(60)\"", wait_seconds=1)
        before = time.monotonic()

        assert _check(project)[0][0].startswith("app check: the app did not answer GET /health within 1 seconds")
        assert time.monotonic() - before < 15

    def test_a_command_that_is_not_there(self, project):
        _describe(project, start="no-such-program --port {port}")

        assert _check(project)[0][0].startswith("app check: the app could not be started")

    def test_nothing_is_left_running(self, project):
        port = app_check.free_port()
        _describe(project, start="{python} server.py", port=port)

        assert _check(project)[0] == []
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", port)) != 0

    def test_a_port_someone_else_is_using_is_not_taken_for_the_app(self, project):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            port = other.getsockname()[1]
            _describe(project, port=port)

            assert _check(project)[0] == [
                f"app check: port {port} is already in use, so the answers could come from something else; stop it, or leave \"port\" out"
            ]

    def test_the_settings_it_names_reach_the_app(self, project):
        _describe(project, start="{python} -c \"import os; raise SystemExit(os.environ['DATABASE_URL'])\"", env={"DATABASE_URL": "sqlite:///test.db"})

        assert _check(project)[0][0].endswith("sqlite:///test.db")


class TestEncryption:
    def test_a_file_that_holds_the_line_is_enough(self, project):
        (project / "nginx.conf").write_text("server {\n  listen 443 ssl;\n}\n")
        _describe(project, https={"by": "file", "file": "nginx.conf", "line": "listen 443 ssl"})

        blocking, notes = _check(project)

        assert blocking == [] and notes[1] == "APP CHECK (non-blocking): encryption is set up in nginx.conf (listen 443 ssl)"

    @pytest.mark.parametrize("https", [
        {"by": "file", "file": "nginx.conf", "line": "listen 443 ssl"},
        {"by": "file", "file": "../outside.conf", "line": "listen 443 ssl"},
        {"by": "file", "file": "api.py", "line": "listen 443 ssl"},
        {"by": "file", "file": "api.py", "line": ""},
    ])
    def test_a_file_that_does_not_is_not(self, project, https):
        (project.parent / "outside.conf").write_text("listen 443 ssl\n")
        _describe(project, https=https)

        assert _check(project)[0][0].startswith("app check not usable: ")

    @pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl to make a certificate")
    def test_an_app_that_encrypts_itself_is_asked_over_https(self, project):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "key.pem", "-out", "cert.pem",
                        "-days", "2", "-subj", "/CN=localhost"], cwd=project, check=True, capture_output=True)
        plain = (project / "server.py").read_text()
        _describe(project, https={"by": "app"}, wait_seconds=2)
        assert _check(project)[0][0].startswith("app check: the app did not answer GET /health")  # it speaks plain http

        (project / "server.py").write_text(plain.replace("server.serve_forever()", (
            "context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\ncontext.load_cert_chain('cert.pem', 'key.pem')\n"
            "server.socket = context.wrap_socket(server.socket, server_side=True)\nserver.serve_forever()")))
        _describe(project, https={"by": "app"}, wait_seconds=15)

        blocking, notes = _check(project)

        assert blocking == [] and notes[1] == "APP CHECK (non-blocking): the app encrypts its traffic itself; it was asked over https"


class TestInsidePrecommit:
    def test_it_is_part_of_precommit_and_a_crash_never_reads_as_passed(self, project, monkeypatch):
        handle_prompt(project, "/pilot-assist learning=off")

        blocking, _notes = pilot_door.precommit_reasons(project, True, True)
        assert any(reason.startswith("app check missing") for reason in blocking)

        monkeypatch.setattr(app_check, "precommit_reasons", lambda *_: 1 / 0)
        assert _check(project)[0][0].startswith("The app check could not be done (ZeroDivisionError")

    @pytest.mark.parametrize("reason", ["app check missing: x", "app check not usable: x", "app check: x"])
    def test_each_reason_has_its_own_next_step(self, reason):
        assert specific_step(reason) not in ("", None, FALLBACK)

    def test_the_skill_explains_the_file(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        for word in (".scratch/pilot-assist/app-check.json", '"needs_login"', '"cannot_run"', '"pilot_assist_app_check": false'):
            assert word in text


def test_a_description_from_an_earlier_run_does_not_count(project):
    _describe(project)
    old = time.time() - 3600
    os.utime(project / app_check.CHECK_RELATIVE, (old, old))

    reasons, _notes = _check(project)

    assert len(reasons) == 1 and reasons[0].startswith("app check missing")


def test_an_app_that_answers_only_with_errors_is_not_ready(project):
    server = project / "server.py"
    server.write_text(server.read_text().replace("self._answer(200, b'{\"ok\": true}')", "self._answer(500)"))
    _describe(project, wait_seconds=1)

    reasons, _notes = _check(project)

    assert len(reasons) == 1 and "it answered 500" in reasons[0]


def test_an_error_to_a_simple_request_blocks_without_an_expected_status(project):
    _describe(project, send=[{"path": "/no-such-page"}])

    reasons, _notes = _check(project)

    assert len(reasons) == 1 and "GET /no-such-page answered 404 to a simple request" in reasons[0]


@pytest.mark.parametrize("changes, said", [
    ({"port": 70000}, '"port" must be'), ({"env": ["A=1"]}, '"env" must be'), ({"start": "python3 'app.py"}, "cannot be read as a command"),
    ({"send": [{"path": "/refunds", "headers": "none"}]}, '"headers" must be'), ({"https": {"by": "hosting", "name": " "}}, "name the hosting"),
])
def test_a_description_with_a_mistake_says_which(project, changes, said):
    _describe(project, **changes)

    reasons, _notes = _check(project)

    assert len(reasons) == 1 and reasons[0].startswith("app check not usable") and said in reasons[0]


class TestTheUsersOwnSettingsDoNotReachTheApp:
    """Found in review: the app got the shell's DATABASE_URL and tokens, so a check could write to a real database."""

    PRINTS = "{python} -c \"import os; raise SystemExit(' '.join(sorted(k for k in os.environ if k.startswith(('DATABASE', 'STRIPE', 'SHOP_', 'PATH')))))\""

    @pytest.fixture(autouse=True)
    def shell(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgres://shop:hunter2@db.example.com/shop")
        monkeypatch.setenv("STRIPE_API_KEY", "not-a-real-key-9z")
        monkeypatch.setenv("SHOP_STORE", "mongodb://db.example.com/shop")
        monkeypatch.setenv("SHOP_THEME", "dark")

    def test_they_are_held_back_and_a_failed_start_says_which_without_their_values(self, project):
        _describe(project, start=self.PRINTS)

        said = _check(project)[0][0]

        assert "the last thing it printed: PATH SHOP_THEME" in said
        for name in ("DATABASE_URL", "SHOP_STORE", "STRIPE_API_KEY"):
            assert name in said.split("held back")[1]
        assert '"env"' in said and "hunter2" not in said and "not-a-real-key" not in said

    def test_the_file_can_hand_one_on_by_name_and_the_user_is_told(self, project):
        start = "{python} -c \"import os, sys; assert os.environ['STRIPE_API_KEY'] == 'not-a-real-key-9z'; sys.argv = ['server.py']; exec(open('server.py').read())\""
        _describe(project, start=start, env={"STRIPE_API_KEY": "$STRIPE_API_KEY"})

        blocking, notes = _check(project)

        assert blocking == []
        assert any("STRIPE_API_KEY" in note and "from your own settings" in note for note in notes)
        assert not any("not-a-real-key" in note for note in notes)

    def test_a_name_that_is_not_set_is_a_mistake_in_the_file(self, project):
        _describe(project, env={"SHOP_TOKEN": "$SHOP_TOKEN"})

        assert "SHOP_TOKEN is not set" in _check(project)[0][0]


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no such signal")
def test_a_closed_terminal_stops_the_app(project):
    port = app_check.free_port()
    described = {**GOOD, "start": "{python} server.py", "port": port, "ready": "/never", "wait_seconds": 30}
    script = project.parent / "drive.py"
    script.write_text(f"import sys\nsys.path.insert(0, {str(ROOT / 'hooks')!r})\nimport pilot_assist_app_check as a\na.run_app({str(project)!r}, {described!r})\n")
    driver = subprocess.Popen([sys.executable, str(script)])

    def listening():
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", port)) == 0

    try:
        ends_at = time.monotonic() + 15
        while not listening() and time.monotonic() < ends_at:
            time.sleep(0.05)
        assert listening()
        driver.send_signal(signal.SIGHUP)
        driver.wait(timeout=10)
    finally:
        driver.kill()
        driver.wait()
    time.sleep(0.2)
    assert not listening()
