#!/usr/bin/env python3
"""Run the exam and say which of its cases passed. The same for every language.

A case is one command (``{python} -m pytest {exam}/test_checkout.py``,
``npx playwright test {exam}/checkout.spec.ts``, ``go test {exam}/...``,
``sh {exam}/checkout.sh``). It passed when the command ended with exit code 0.
What a failing command printed last is the error.

The exam's files are copied into a folder under the toolkit's home, never run
from the project; ``{exam}`` in a command stands for that folder and
``{python}`` for the project's Python. The commands run with the project as
their working folder, or with another folder when the caller wants to know
how the exam does without the app (an empty folder) or on the code before the
change.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, Optional, Tuple

RUN_FOLDER = "exam-runs"
DEFAULT_TIMEOUT_SECONDS = 300
EXAM_PLACE = "{exam}"
PYTHON_PLACE = "{python}"
# Settings that change what a test run means, or load code before it starts. The exam
# is run without them, whatever the command that started precommit set.
SCRUBBED_VARIABLES = (
    "PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_DEBUG",
    "PYTHONOPTIMIZE", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONHOME", "PYTHONBREAKPOINT", "PYTHONDEBUG",
    "NODE_OPTIONS", "JEST_WORKER_ID", "RUBYOPT", "JAVA_TOOL_OPTIONS", "GOFLAGS",
)
# What reaches a real database, a cloud account or a paid service: the user's shell often holds it, and a program a
# check starts could write there. It is held back unless the check's own "env" names it.
A_CREDENTIAL = re.compile(
    r"(?:^|_)(?:TOKEN|SECRET|SECRETS|PASSWORD|PASSWD|PASSPHRASE|PWD_FILE|CREDENTIALS?|API_?KEY|ACCESS_?KEY(?:_ID)?|SECRET_?KEY|PRIVATE_?KEY|"
    r"AUTH_?KEY|DSN|CONNECTION_?STRING|WEBHOOK(?:_URL)?)$|"
    r"(?:^|_)(?:DATABASE|DB|POSTGRES(?:QL)?|MYSQL|MARIADB|MONGO(?:DB)?|REDIS|RABBITMQ|AMQP|KAFKA|ELASTICSEARCH|CLICKHOUSE|SNOWFLAKE)"
    r"_(?:URL|URI|HOST|SERVER|PORT|USER|USERNAME|NAME|PASS|CONNECTION|BROKERS?|BOOTSTRAP_SERVERS)$|"
    r"^(?:PG(?:HOST(?:ADDR)?|PORT|USER|DATABASE|PASSFILE|SERVICE(?:FILE)?|PASSWORD)|KUBECONFIG)$|^(?:AWS|AZURE|ARM|CLOUDSDK)_",
    re.IGNORECASE,
)
A_CONNECTION = re.compile(
    r"^(?:jdbc:|(?:postgres(?:ql)?|mysql|mariadb|mongodb|rediss?|amqps?|mssql|sqlserver|oracle|cockroachdb|clickhouse|kafka)(?:\+\w+)?://)|"
    r"^[a-z][a-z0-9+.\-]*://[^/\s:@]*:[^@\s/]+@", re.IGNORECASE)
KEPT_ANYWAY = re.compile(r"^(?:https?|all|ftp|no)_proxy$", re.IGNORECASE)  # without it a program may reach nothing at all
MAX_OUTPUT_CHARS = 3000
PROJECT_PYTHONS = (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe")


class ExamNotRun(Exception):
    """The exam could not be run at all; nothing about the code was learned."""


def _home(home: Optional[Path] = None) -> Path:
    return Path(home) if home else Path.home()


def run_dir(project_dir: Path, home: Optional[Path] = None) -> Path:
    """Where this project's exam is copied to while it runs: outside the project, one folder per project."""
    name = hashlib.sha256(str(Path(project_dir).resolve()).encode("utf-8")).hexdigest()[:16]
    return _home(home) / ".agent-toolkit" / RUN_FOLDER / name


def clear_leftovers(project_dir: Path, home: Optional[Path] = None) -> None:
    """Remove any exam left by a run that was killed before it could tidy up."""
    base = run_dir(project_dir, home)
    if base.is_dir():
        for leftover in base.iterdir():
            shutil.rmtree(leftover, ignore_errors=True)


def python_for(project_dir: Path, configured: str = "") -> str:
    if configured:
        return configured
    for relative in PROJECT_PYTHONS:
        candidate = Path(project_dir) / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return sys.executable


def _inside(path: str, folder: Path) -> bool:
    try:
        Path(os.path.realpath(path or ".")).relative_to(folder)
        return True
    except ValueError:
        return False


def held_back(environment: Optional[Mapping[str, str]] = None) -> List[str]:
    """Names of the user's settings that hold a credential or say where a database is. Never their values."""
    source = os.environ if environment is None else environment
    return sorted(
        name for name, value in source.items()
        if value and not KEPT_ANYWAY.match(name) and (A_CREDENTIAL.search(name) or A_CONNECTION.search(value))
    )


def named_settings(named: Optional[dict]) -> Tuple[Dict[str, str], List[str]]:
    """(what a check's own "env" sets, the names it takes from the user's own settings: ``{"STRIPE_KEY": "$STRIPE_KEY"}``)."""
    settings: Dict[str, str] = {}
    handed_on: List[str] = []
    for name, value in (named or {}).items():
        if value == f"${name}":
            if name not in os.environ:
                continue  # settings_problem says so
            value = os.environ[name]
            handed_on.append(str(name))
        settings[str(name)] = str(value)
    return settings, sorted(handed_on)


def settings_problem(named: object) -> str:
    """Why this "env" cannot be used, or ""."""
    if named is None:
        return ""
    if not isinstance(named, dict):
        return '"env" must be an object'
    missing = [str(name) for name, value in named.items() if value == f"${name}" and name not in os.environ]
    return f'"env": {", ".join(missing)} is not set here, so it cannot be handed on' if missing else ""


def what_was_held_back(named: Optional[dict], where: str) -> str:
    """For the message of a program that failed: it may have missed one of these. "" when nothing was held back."""
    names = [name for name in held_back() if name not in (named or {})]
    if not names:
        return ""
    return (
        f"held back from it, so that a check never reaches a real database or account: {', '.join(names[:12])}"
        + (f" and {len(names) - 12} more" if len(names) > 12 else "") + f'; what it needs is named under {where}, with a value for testing'
    )


def _environment(project_dir: Path, named: Optional[dict] = None) -> Dict[str, str]:
    unwanted = set(held_back())
    environment = {key: value for key, value in os.environ.items() if key not in SCRUBBED_VARIABLES and key not in unwanted}
    kept = [entry for entry in environment.get("PYTHONPATH", "").split(os.pathsep) if entry and not _inside(entry, project_dir)]
    environment.pop("PYTHONPATH", None)
    if kept:
        environment["PYTHONPATH"] = os.pathsep.join(kept)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment.update(named_settings(named)[0])
    return environment


def command_of(case: dict, folder: Path, python: str) -> List[str]:
    """The case's command as a list of words, with the places filled in. No shell is involved."""
    words = shlex.split(str(case["run"]))
    return [word.replace(EXAM_PLACE, str(folder)).replace(PYTHON_PLACE, python) for word in words]


def _stop_cleanly(signum, frame):  # noqa: ARG001 — the signature a signal handler has
    raise SystemExit(143)


@contextlib.contextmanager
def stopping_cleanly() -> Iterator[None]:
    """Let what is inside tidy up when it is told to stop: by a tool that gives up on it, or by a terminal that is closed."""
    before = {}
    for name in ("SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is None or (name == "SIGHUP" and signal.getsignal(number) == signal.SIG_IGN):
            continue  # Windows has no SIGHUP; under nohup it is meant to be ignored
        try:
            before[number] = signal.signal(number, _stop_cleanly)
        except ValueError:  # not the main thread: nothing to install, the next run clears leftovers
            break
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler if handler is not None else signal.SIG_DFL)


ON_WINDOWS = os.name == "nt"


def _end(process: subprocess.Popen) -> None:
    """Stop the command and everything it started (a test may have started the app)."""
    if ON_WINDOWS:
        # Windows has no process groups to signal: taskkill /T ends the command and its children.
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            process.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        process.kill()


def _run_one(command: List[str], cwd: Path, environment: Dict[str, str], seconds: float, label: str) -> Tuple[bool, str]:
    # What the command prints goes to a file, not a pipe: a pipe stays open for as long as anything the
    # command started is still running, and the run would wait for that instead of for the command.
    with tempfile.TemporaryFile() as printed:
        try:
            process = subprocess.Popen(
                command, cwd=str(cwd), env=environment, stdin=subprocess.DEVNULL, stdout=printed, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            raise ExamNotRun(f"the command of {label} could not be started ({exc})") from exc
        try:
            code = process.wait(timeout=max(seconds, 1))
        except subprocess.TimeoutExpired:
            raise ExamNotRun("timeout") from None
        finally:
            # Always, also after a clean exit: a test may have started the app and left it running.
            _end(process)
            process.wait()
        size = printed.seek(0, os.SEEK_END)
        printed.seek(max(size - 4 * MAX_OUTPUT_CHARS, 0))
        output = printed.read().decode("utf-8", errors="replace")
    return code == 0, output[-MAX_OUTPUT_CHARS:]


class OutOfTime(Exception):
    """The command was stopped, with everything it started, because its time was up."""


# Started in the project, but reading the toolkit's modules first: a json.py of the project must not be loaded for ours.
ASK_ATTEST = (
    "import sys; sys.path[0] = sys.argv[1]; import json; from pathlib import Path; from gate import attest; ask = json.load(sys.stdin); "
    "here = Path(ask['project']); "
    "r = attest._run_repo_command(ask['command'], here, ask['key']) if 'command' in ask else attest.detect_and_run_tests(here, ask['config']); "
    "print(json.dumps([r.name, r.passed, r.detail]))"
)


def ask_attest(project_dir: Path, ask: dict, seconds: float, environment: Optional[Dict[str, str]] = None) -> Tuple[str, bool, str]:
    """(name, passed, detail) of the project's tests (``{"config"}``) or of a command of gates.json (``{"command", "key"}``).

    Run in a process of its own, so that it can be stopped with everything it started. Raises OutOfTime.
    """
    toolkit = str(Path(__file__).resolve().parent.parent)
    asked = json.dumps({**ask, "project": str(Path(project_dir).resolve())}, default=str).encode("utf-8")
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as printed, tempfile.TemporaryFile() as errors, stopping_cleanly():
        given.write(asked)
        given.seek(0)
        process = subprocess.Popen(
            [sys.executable, "-c", ASK_ATTEST, toolkit], cwd=str(project_dir), env=environment, stdin=given, stdout=printed, stderr=errors,
            start_new_session=True,
        )
        try:
            process.wait(timeout=max(seconds, 0.1))
        except subprocess.TimeoutExpired:
            raise OutOfTime() from None
        finally:
            _end(process)
            process.wait()
        printed.seek(0)
        errors.seek(0)
        try:
            name, passed, detail = json.loads(printed.read().decode("utf-8", errors="replace"))
        except ValueError:
            said = errors.read().decode("utf-8", errors="replace").strip().splitlines()
            raise RuntimeError(f"the command could not be run ({said[-1] if said else 'it said nothing'})") from None
        return name, bool(passed), detail


def run_cases(
    project_dir: Path, exam: dict, home: Optional[Path] = None, timeout: int = DEFAULT_TIMEOUT_SECONDS,
    python: str = "", cwd: Optional[Path] = None,
) -> Tuple[Dict[str, bool], Dict[str, str]]:
    """Run every case of this exam. Returns (passed per case id, what each failing command printed last).

    ``exam`` is ``{"files": {relative path: bytes}, "cases": [{"id", "run", ...}], "env": {name: value}}``.
    ``cwd`` is where the commands run; the project when not given.
    """
    with stopping_cleanly():  # the copy of the exam must be removed whatever ends the run
        return _run_cases(Path(project_dir).resolve(), exam, home, timeout, python, cwd)


def _run_cases(
    project_dir: Path, exam: dict, home: Optional[Path], timeout: int, python: str, cwd: Optional[Path],
) -> Tuple[Dict[str, bool], Dict[str, str]]:
    clear_leftovers(project_dir, home)
    base = run_dir(project_dir, home)
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="exam-", dir=str(base)))
    passed: Dict[str, bool] = {}
    printed: Dict[str, str] = {}
    try:
        for relative, data in exam["files"].items():
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        environment = _environment(project_dir, exam.get("env"))
        interpreter = python_for(project_dir, python)
        ends_at = time.monotonic() + timeout
        for case in exam["cases"]:
            try:
                ok, output = _run_one(
                    command_of(case, folder, interpreter), Path(cwd or project_dir), environment,
                    ends_at - time.monotonic(), case["id"],
                )
            except ExamNotRun as exc:
                if str(exc) == "timeout":
                    raise ExamNotRun(f"the exam did not finish within {timeout} seconds (it was at {case['id']})") from None
                raise
            passed[case["id"]] = ok
            if not ok:
                # The folder the exam was copied to is gone by now and says nothing.
                printed[case["id"]] = output.replace(str(folder) + os.sep, "").replace(str(folder), "")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return passed, printed
