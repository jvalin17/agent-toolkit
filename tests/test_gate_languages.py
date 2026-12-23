"""The gate re-runs the tests of a Rust, Go, Java, Kotlin, Scala, Swift or Dart project by itself."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hooks"))

import gate.attest as attest
from gate.attest import CheckResult, detect_and_run_lint, detect_and_run_tests
from gate.command_policy import TRUSTED_RUNNERS, _runner_name, check_command
from languages import PROJECT_MARKERS, suggested_commands


@pytest.fixture
def ran(monkeypatch):
    """The commands the gate tried to run, with none really run."""
    commands = []

    def record(cmd, cwd, timeout=600):
        commands.append(list(cmd))
        return CheckResult(name=" ".join(cmd), passed=True, detail="")

    outside_pytest(monkeypatch)
    monkeypatch.setattr(attest, "run_command", record)
    monkeypatch.setattr(attest.shutil, "which", lambda name: "/usr/bin/" + name)
    return commands


class _OsOutsidePytest:
    """The `os` module as the gate sees it when no test run is in progress.

    pytest sets PYTEST_CURRENT_TEST again before each test body, so removing it in a fixture does not last.
    """

    def __init__(self):
        import os
        self._os = os

    @property
    def environ(self):
        return {key: value for key, value in self._os.environ.items() if key != "PYTEST_CURRENT_TEST"}

    def __getattr__(self, name):
        return getattr(self._os, name)


def outside_pytest(monkeypatch):
    monkeypatch.setattr(attest, "os", _OsOutsidePytest())


def make(tmp_path, *names):
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        if name in ("mvnw", "gradlew"):
            path.chmod(0o755)
    return tmp_path


class TestTheGateRunsEachLanguagesTests:
    @pytest.mark.parametrize("files,command", [
        (["Cargo.toml"], ["cargo", "test"]),
        (["go.mod"], ["go", "test", "./..."]),
        (["pom.xml"], ["mvn", "-q", "test"]),
        (["pom.xml", "mvnw"], ["./mvnw", "-q", "test"]),
        (["build.gradle.kts", "gradlew"], ["./gradlew", "test"]),
        (["build.gradle"], ["gradle", "test"]),
        (["build.sbt"], ["sbt", "test"]),
        (["Package.swift"], ["swift", "test"]),
        (["pubspec.yaml"], ["dart", "test"]),
    ])
    def test_the_project_file_decides_the_test_command(self, tmp_path, ran, files, command):
        result = detect_and_run_tests(make(tmp_path, *files), {})

        assert ran == [command] and result.passed is True

    def test_a_flutter_project_runs_flutter_test(self, tmp_path, ran):
        (tmp_path / "pubspec.yaml").write_text("name: shop\ndependencies:\n  flutter:\n    sdk: flutter\n")

        detect_and_run_tests(tmp_path, {})

        assert ran == [["flutter", "test"]]

    def test_test_command_for_a_project_with_no_known_file_is_none(self, tmp_path):
        assert attest._test_command_for(tmp_path) is None
        assert attest._test_command_for(make(tmp_path, "go.mod")) == ["go", "test", "./..."]

    def test_a_command_in_gates_json_still_wins(self, tmp_path, ran, monkeypatch):
        seen = []
        monkeypatch.setattr(attest, "_run_repo_command", lambda custom, cwd, key: seen.append(custom) or CheckResult("x", True, ""))

        detect_and_run_tests(make(tmp_path, "Cargo.toml"), {"test_command": "cargo test --workspace"})

        assert seen == ["cargo test --workspace"] and ran == []

    def test_a_python_project_is_run_as_before(self, tmp_path, ran):
        make(tmp_path, "pyproject.toml", "Cargo.toml")

        detect_and_run_tests(tmp_path, {})

        assert ran == [[sys.executable, "-m", "pytest", "-q"]]

    def test_a_folder_with_no_project_file_is_still_skipped(self, tmp_path, ran):
        result = detect_and_run_tests(tmp_path, {})

        assert ran == [] and result.passed is True and "no test runner detected" in result.detail

    def test_a_failing_run_fails_the_gate(self, tmp_path, monkeypatch):
        outside_pytest(monkeypatch)
        monkeypatch.setattr(attest, "run_command", lambda cmd, cwd, timeout=600: CheckResult("cargo test", False, "1 failed"))

        result = detect_and_run_tests(make(tmp_path, "Cargo.toml"), {})

        assert (result.passed, result.detail) == (False, "1 failed")

    def test_a_wrapper_that_cannot_be_run_gives_way_to_the_tool_on_the_path(self, tmp_path, ran):
        make(tmp_path, "pom.xml", "mvnw")
        (tmp_path / "mvnw").chmod(0o644)

        detect_and_run_tests(tmp_path, {})

        assert ran == [["mvn", "-q", "test"]]

    def test_a_command_that_cannot_be_started_is_a_failed_check_not_a_crash(self, tmp_path, monkeypatch):
        def refuse(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(attest.subprocess, "run", refuse)

        result = attest.run_command(["./gradlew", "test"], tmp_path)

        assert result.passed is False and "Permission denied" in result.detail

    def test_a_tool_that_is_not_installed_is_reported_and_skipped_as_before(self, tmp_path, monkeypatch):
        outside_pytest(monkeypatch)
        monkeypatch.setattr(attest.shutil, "which", lambda name: None)
        monkeypatch.setattr(attest, "run_command", lambda *a, **k: pytest.fail("must not be run"))

        result = detect_and_run_tests(make(tmp_path, "Package.swift"), {})

        assert result.passed is True
        assert result.detail == "swift is not installed — tests skipped; set test_command in gates.json to make them count"

    def test_go_gets_go_vet_as_its_lint_and_others_stay_unconfigured(self, tmp_path, ran):
        detect_and_run_lint(make(tmp_path, "go.mod"), {})
        other = tmp_path / "rust"
        other.mkdir()
        result = detect_and_run_lint(make(other, "Cargo.toml"), {})

        assert ran == [["go", "vet", "./..."]] and "no linter configured" in result.detail


class TestCommandsTheGateAccepts:
    @pytest.mark.parametrize("argv", [
        ["cargo", "test"], ["cargo", "clippy", "--all-targets", "--", "-D", "warnings"], ["go", "test", "./..."],
        ["go", "vet", "./..."], ["mvn", "-q", "test"], ["./mvnw", "-q", "verify"], ["./gradlew", "test"],
        ["sbt", "test"], ["flutter", "test"], ["dart", "test"], ["dart", "analyze"], ["swift", "test"],
        ["dbt", "test"], ["dbt", "parse"],
    ])
    def test_test_and_lint_commands_of_each_language_are_accepted(self, argv):
        assert check_command(argv) == (True, "")

    @pytest.mark.parametrize("command", [
        "sbt run", "sbt Compile/run", "sbt Test/runMain evil.Main", "sbt compile:run", "sbt core/run", "sbt ~run",
        "sbt bgRun", "sbt consoleQuick", "sbt +publish", "sbt publishSigned", "sbt release", "sbt new evil/t.g8",
        "sbt -sbt-jar evil.jar test", "sbt @file", "sbt -Dsbt.boot.properties=x test",
        "dart run tool/x.dart", "dart bin/evil.dart", "dart fix --apply", "dart format .", "dart publish",
        "dart pub get", "dart compile exe bin/x.dart",
        "flutter run", "flutter pub get", "flutter packages get", "flutter build apk", "flutter clean",
        "flutter downgrade", "flutter channel beta", "flutter config --no-analytics", "flutter drive",
        "dbt run", "dbt build", "dbt seed", "dbt snapshot", "dbt run-operation drop_all", "dbt docs serve",
        "dbt docs generate", "dbt compile", "dbt show --inline x", "dbt debug", "dbt init x", "dbt deps",
        "dbt --project-dir x run", "dbt test --target prod", "dbt test -t prod", "dbt test --profiles-dir .",
        "dbt test --profile other", "dbt test --store-failures", "dbt", "sbt", "flutter", "dart",
        "cargo run", "./mvnw exec:java",
    ])
    def test_anything_but_a_test_or_a_check_is_refused(self, command):
        assert check_command(command.split())[0] is False

    @pytest.mark.parametrize("argv", [
        ["sbt", "runMain evil.Main"], ["sbt", "set every x := 1", "test"], ["sbt", "testOnly *Spec; run"],
        ["dart", "test", "a b"], ["flutter", "test", "--name", "a b"], ["dbt", "test", "--select", "a b"],
    ])
    def test_an_argument_with_a_space_in_it_cannot_carry_a_second_command(self, argv):
        assert check_command(argv)[0] is False

    @pytest.mark.parametrize("argv", [
        ["sbt", "test"], ["sbt", "compile", "test"], ["sbt", "Test/compile"], ["sbt", "scalafmtCheckAll"],
        ["sbt", "testOnly *TotalSpec"], ["sbt", "testOnly com.shop.TotalSpec com.shop.CartSpec"],
        ["dbt", "test", "--select", "run"], ["dbt", "--no-use-colors", "test"], ["dbt", "parse"], ["dbt", "ls"],
        ["flutter", "test", "--name", "run"], ["flutter", "analyze"], ["dart", "test", "test/total_test.dart"],
        ["dart", "analyze", "--fatal-infos"],
    ])
    def test_tests_and_checks_are_accepted_whatever_their_arguments_are_called(self, argv):
        assert check_command(argv) == (True, "")

    def test_the_refusal_says_what_is_accepted(self):
        _, reason = check_command(["dbt", "run"])
        assert reason == "dbt run is not a test or check command (accepted: list, ls, parse, test)"

    def test_only_the_two_known_wrappers_may_be_given_as_a_path(self):
        assert _runner_name("./mvnw") == "./mvnw" and _runner_name("./gradlew") == "./gradlew"
        assert _runner_name("./run-tests") is None and _runner_name("../mvnw") is None

    def test_the_databricks_cli_is_not_a_runner(self):
        assert "databricks" not in TRUSTED_RUNNERS

    @pytest.mark.parametrize("marker", [marker for marker, *_ in PROJECT_MARKERS])
    def test_every_command_the_doctor_suggests_is_one_the_gate_accepts(self, tmp_path, marker):
        (tmp_path / marker).write_text("")
        _, test_command, lint_command = suggested_commands(tmp_path)

        assert check_command(test_command.split()) == (True, ""), test_command
        assert check_command(lint_command.split()) == (True, ""), lint_command
