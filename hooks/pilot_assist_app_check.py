#!/usr/bin/env python3
"""The app check: when a run adds endpoints, precommit starts the app and asks it. No model.

Reading code cannot show that a service stays up or that an endpoint refuses
a visitor who is not logged in. So the agent says how to start the app and
what each endpoint is for, in ``.scratch/pilot-assist/app-check.json``:

    {"start": "{python} app.py --port {port}",
     "ready": "/health",
     "send": [{"method": "POST", "path": "/refunds", "json": {"amount": 30},
               "headers": {"Authorization": "Bearer test-user"}, "expect": 201}],
     "needs_login": [{"path": "/refunds"}],
     "open": [{"path": "/health", "why": "the load balancer asks it"}],
     "https": {"by": "hosting", "name": "Fly.io"}}

The app must answer ``ready``, take every request under ``send``, refuse every
one under ``needs_login`` when it comes without a login, and answer ``ready``
again afterwards. Every endpoint the run added is under ``needs_login`` or
``open``; what is open is told to the user. ``https`` says who encrypts the
traffic: the app (it is asked over https), a file of the project (the line
must be in it), or the hosting (which nothing here can show, so it is said).

Only this machine is ever asked: the address is built here from the port. The
app does not get the user's own database addresses, passwords and keys: what it
needs is named under ``"env"``, with a value for testing, or as
``{"NAME": "$NAME"}`` to hand on the user's own, which the user is told. An
app that cannot run here says ``{"cannot_run": "why"}``; that does not block,
and the user is told.

Standard library only.
"""

from __future__ import annotations

import json
import os
import shlex
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from project_files import agents_file
import pilot_assist_exam_run as runner

CHECK_RELATIVE = Path(".scratch") / "pilot-assist" / "app-check.json"
CONFIG_SWITCH = "pilot_assist_app_check"
HOST = "127.0.0.1"
PORT_PLACE = "{port}"
DEFAULT_WAIT_SECONDS = 30
MAX_WAIT_SECONDS = 300
REQUEST_SECONDS = 10
MAX_BODY = 200_000
MAX_LISTED = 8
REFUSED = (401, 403)
LOGIN_WORDS = ("login", "log-in", "signin", "sign-in", "sign_in", "auth", "sso")
WHO_ENCRYPTS = (
    '"https" must say who encrypts the traffic: {"by": "app"}, {"by": "file", "file": "nginx.conf", "line": "listen 443 ssl"} '
    'or {"by": "hosting", "name": "..."}'
)


class AppFault(Exception):
    """What the running app did wrong, in words for the agent and the user."""


# --- The description --------------------------------------------------------------------


def _is_path(value: object) -> bool:
    return isinstance(value, str) and value.startswith("/") and not value.startswith("//") and not any(c.isspace() for c in value)


def _rows(described: dict, key: str, problems: List[str]) -> List[dict]:
    rows = described.get(key, [])
    if not isinstance(rows, list):
        problems.append(f'"{key}" must be a list')
        return []
    good = []
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not _is_path(row.get("path")):
            problems.append(f'{key} {number}: "path" must be a path that starts with /')
        elif not isinstance(row.get("headers", {}), dict):
            problems.append(f'{key} {number} ({row["path"]}): "headers" must be an object')
        else:
            good.append(row)
    return good


def _https_problem(project_dir: Path, https: object) -> str:
    by = https.get("by") if isinstance(https, dict) else None
    if by == "app":
        return ""
    if by == "hosting":
        return "" if str(https.get("name") or "").strip() else '"https": name the hosting that encrypts ("name")'
    if by != "file":
        return WHO_ENCRYPTS
    name, line = str(https.get("file") or ""), str(https.get("line") or "").strip()
    try:
        path = (project_dir / name).resolve()
        path.relative_to(project_dir.resolve())
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return f'"https": there is no file {name or "(not named)"} in the project'
    return "" if line and line in text else f'"https": the line "{line}" is not in {name}'


def described_problems(project_dir: Path, described: dict, endpoints: int) -> List[str]:
    problems: List[str] = []
    if not isinstance(described.get("start"), str) or not described["start"].strip():
        problems.append('"start" must be the command that starts the app')
    else:
        try:
            shlex.split(described["start"])
        except ValueError as exc:
            problems.append(f'"start" cannot be read as a command ({exc})')
    if not _is_path(described.get("ready")):
        problems.append('"ready" must be a path that starts with /')
    port = described.get("port")
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536):
        problems.append('"port" must be a port number')
    settings = runner.settings_problem(described.get("env", {}))
    if settings:
        problems.append(settings)
    if not described.get("send"):
        problems.append('"send" must hold at least one simple request the app accepts')
    _rows(described, "send", problems)
    refused, open_rows = _rows(described, "needs_login", problems), _rows(described, "open", problems)
    for number, row in enumerate(refused, 1):
        if row.get("headers"):
            problems.append(f"needs_login {number} ({row['path']}): it is asked without a login, so it may not carry headers")
    for number, row in enumerate(open_rows, 1):
        if not str(row.get("why") or "").strip():
            problems.append(f'open {number} ({row["path"]}): say why everyone may use it ("why")')
    listed = {_label(row) for row in refused + open_rows}
    if len(listed) < endpoints:
        problems.append(f"{endpoints} endpoints were added and {len(listed)} are listed under needs_login or open; list every one")
    https = _https_problem(project_dir, described.get("https"))
    return problems + ([https] if https else [])


def _read(project_dir: Path) -> Tuple[Optional[dict], str]:
    """(the description, why there is none that can be used)."""
    try:
        described = json.loads((agents_file(project_dir, CHECK_RELATIVE)).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{CHECK_RELATIVE} cannot be read as JSON ({exc})"
    if not isinstance(described, dict):
        return None, f"{CHECK_RELATIVE} must be an object"
    if "cannot_run" in described and not str(described["cannot_run"] or "").strip():
        return None, '"cannot_run" must say why the app cannot run here'
    return described, ""


# --- Asking the app ---------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _label(row: dict) -> str:
    return f"{str(row.get('method') or 'GET').upper()} {row['path']}"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def _port_is_taken(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex((HOST, port)) == 0


def _ask(base: str, row: dict) -> Tuple[int, str, str]:
    """(status, body, where it was sent on to). Raises OSError when nothing answered."""
    headers = {str(key): str(value) for key, value in (row.get("headers") or {}).items()}
    data = None
    if "json" in row:
        data = json.dumps(row["json"]).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    elif "body" in row:
        data = str(row["body"]).encode("utf-8")
    request = urllib.request.Request(base + row["path"], data=data, headers=headers, method=str(row.get("method") or "GET").upper())
    # A certificate made for a test is signed by nobody, and only this machine is asked.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=REQUEST_SECONDS) as answer:
            return answer.status, answer.read(MAX_BODY).decode("utf-8", errors="replace"), ""
    except urllib.error.HTTPError as answer:
        with answer:
            return answer.code, answer.read(MAX_BODY).decode("utf-8", errors="replace"), answer.headers.get("Location") or ""
    except OSError:
        raise
    except Exception as exc:  # noqa: BLE001 — http.client's own errors: a broken answer is no answer
        raise OSError(str(exc) or type(exc).__name__) from exc


def _last_line(printed) -> str:
    size = printed.seek(0, os.SEEK_END)
    printed.seek(max(size - 4000, 0))
    lines = [line.strip() for line in printed.read().decode("utf-8", errors="replace").splitlines() if line.strip()]
    return lines[-1][:300] if lines else "(nothing)"


def _wait_until_ready(process, base: str, ready: str, seconds: float, printed) -> None:
    ends_at = time.monotonic() + seconds
    answered = ""
    while time.monotonic() < ends_at:
        if process.poll() is not None:
            raise AppFault(f"the app stopped before it answered; the last thing it printed: {_last_line(printed)}")
        try:
            status = _ask(base, {"path": ready})[0]
            if status < 400:
                return
            answered = f" with success (it answered {status})"
        except OSError:
            pass
        time.sleep(0.1)
    raise AppFault(f"the app did not answer GET {ready}{answered} within {seconds:g} seconds; the last thing it printed: {_last_line(printed)}")


def _send_fault(base: str, row: dict) -> str:
    label = _label(row)
    try:
        status, body, _onward = _ask(base, row)
    except OSError as exc:
        return f"{label} got no answer ({exc})"
    wanted = row.get("expect")
    if (status != wanted) if wanted is not None else status >= 400:
        return f"{label} answered {status} to a simple request, {wanted if wanted is not None else 'success'} was expected"
    contains = str(row.get("contains") or "")
    return "" if contains in body else f'{label} answered without "{contains}"'


def _login_fault(base: str, row: dict) -> str:
    label = _label(row)
    must = "it must answer 401 or 403, or send them to the login page"
    try:
        status, _body, onward = _ask(base, row)
    except OSError as exc:
        return f"{label} got no answer without a login ({exc})"
    if status in REFUSED:
        return ""
    if 300 <= status < 400:
        if any(word in onward.lower() for word in LOGIN_WORDS):
            return ""
        return f"{label} sent a visitor who is not logged in to {onward or 'nowhere'}; {must}"
    if status in (404, 405):
        return f"{label} does not exist in the running app (status {status}), so nothing shows that it needs a login"
    if status < 300:
        return f"{label} let in a visitor who is not logged in (status {status}); {must}"
    return f"{label} answered {status} to a visitor who is not logged in; {must}"


def run_app(project_dir: Path, described: dict) -> List[str]:
    """Start the app, ask it everything, stop it. Returns what went wrong."""
    with runner.stopping_cleanly():  # the app must be stopped whatever ends the check
        return _run_app(project_dir, described)


def _not_started(fault: str, described: dict) -> List[str]:
    missed = runner.what_was_held_back(described.get("env"), f'"env" in {CHECK_RELATIVE}')
    return [f"{fault} ({missed})" if missed else fault]


def _run_app(project_dir: Path, described: dict) -> List[str]:
    project_dir = Path(project_dir).resolve()
    port = described.get("port") or free_port()
    if _port_is_taken(port):
        return [f'port {port} is already in use, so the answers could come from something else; stop it, or leave "port" out']
    python = runner.python_for(project_dir)
    command = [word.replace(runner.PYTHON_PLACE, python).replace(PORT_PLACE, str(port)) for word in shlex.split(described["start"])]
    environment = {**runner._environment(project_dir), "PORT": str(port), **runner.named_settings(described.get("env"))[0]}
    base = f"{'https' if described['https'].get('by') == 'app' else 'http'}://{HOST}:{port}"
    try:
        wait = min(max(float(described.get("wait_seconds") or DEFAULT_WAIT_SECONDS), 1), MAX_WAIT_SECONDS)
    except (TypeError, ValueError):
        wait = DEFAULT_WAIT_SECONDS
    process = None
    try:
        with tempfile.TemporaryFile() as printed:
            try:
                process = subprocess.Popen(
                    command, cwd=str(project_dir), env=environment, stdin=subprocess.DEVNULL, stdout=printed,
                    stderr=subprocess.STDOUT, start_new_session=True,
                )
            except OSError as exc:
                return _not_started(f"the app could not be started ({exc})", described)
            try:
                _wait_until_ready(process, base, described["ready"], wait, printed)
            except AppFault as fault:
                return _not_started(str(fault), described)
            faults = [_send_fault(base, row) for row in described["send"]]
            faults += [_login_fault(base, row) for row in described.get("needs_login", [])]
            try:
                still_up = _ask(base, {"path": described["ready"]})[0] < 400
            except OSError:
                still_up = False
            if process.poll() is not None or not still_up:
                faults.append(f"the app stopped while it was being used; the last thing it printed: {_last_line(printed)}")
            return [fault for fault in faults if fault]
    finally:
        if process is not None:
            runner._end(process)
            process.wait()


# --- At precommit -----------------------------------------------------------------------


def _note(text: str) -> str:
    return f"APP CHECK (non-blocking): {text}"


def _encryption_note(https: Dict[str, str]) -> str:
    if https["by"] == "app":
        return _note("the app encrypts its traffic itself; it was asked over https")
    if https["by"] == "file":
        return _note(f"encryption is set up in {https['file']} ({https['line'].strip()})")
    return _note(f"encryption was not checked: {https['name']}")


def precommit_reasons(project_dir: Path, ready: bool) -> Tuple[List[str], List[str]]:
    from pilot_assist_code_check import _config
    from pilot_assist_exam import _written_in_this_run
    from pilot_assist_state import run_is_going
    from pilot_assist_ui_gate import endpoints_added

    project_dir = Path(project_dir)
    if not run_is_going(project_dir):
        return [], []
    endpoints = endpoints_added(project_dir)
    if not endpoints:
        return [], []
    if _config(project_dir).get(CONFIG_SWITCH) is False:
        return [], [_note(f'switched off for this project ("{CONFIG_SWITCH}": false in gates.json)')]
    total = sum(endpoints.values())
    if not (agents_file(project_dir, CHECK_RELATIVE)).is_file() or not _written_in_this_run(project_dir, CHECK_RELATIVE):
        where = ", ".join(f"{name} ({count})" for name, count in list(endpoints.items())[:MAX_LISTED])
        return [f"app check missing: this run adds {total} endpoints — {where} — and there is no {CHECK_RELATIVE} written in this run"], []
    described, problem = _read(project_dir)
    if described is None:
        return [f"app check not usable: {problem}"], []
    if "cannot_run" in described:
        return [], [_note(
            f"NOT CHECKED, tell the user: the app was not started ({' '.join(str(described['cannot_run']).split())}), so nothing shows "
            f"that it stays up or that its {total} new endpoints refuse a visitor who is not logged in"
        )]
    problems = described_problems(project_dir, described, total)
    if problems:
        return ["app check not usable: " + "; ".join(problems[:MAX_LISTED])], []
    if not ready:
        return [], [_note("not run this time, because other reasons already block")]
    faults = run_app(project_dir, described)
    if faults:
        return ["app check: " + "; ".join(faults[:MAX_LISTED])], []
    open_to_all = ", ".join(f"{_label(row)} ({' '.join(str(row['why']).split())})" for row in described.get("open", [])) or "nothing"
    sent = len(described["send"])
    handed_on = runner.named_settings(described.get("env"))[1]
    from_the_user = [_note(f"tell the user: the app was given {', '.join(handed_on)} from your own settings")] if handed_on else []
    return [], [
        _note(
            f"the app was started; it answered, took {sent} simple request{'s' if sent != 1 else ''}, refused "
            f"{len(described.get('needs_login', []))} without a login and stayed up. Open to everyone: {open_to_all}"
        ),
        _encryption_note(described["https"]),
    ] + from_the_user


def checked_at_precommit(project_dir: Path, ready: bool) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls. A crash here must read as "not checked", never as "passed"."""
    try:
        return precommit_reasons(project_dir, ready)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The app check could not be done ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []
