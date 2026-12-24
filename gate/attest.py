"""Run mechanical checks and produce attestation.json (CI-owned facts)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gate.reports import skill_results_from_reports


# How the detail of a "tests" result starts when no test was run. Such a result does not block, and it is not a pass either.
NOT_RUN = re.compile(r"no test runner detected|skipped inside pytest|\S+ is not installed — tests skipped")


def not_run(detail: str) -> bool:
    return bool(NOT_RUN.match(str(detail)))


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Attestation:
    version: int
    repo: str
    commit_sha: str
    ref: str
    producer: str
    results: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "repo": self.repo,
            "commit_sha": self.commit_sha,
            "ref": self.ref,
            "producer": self.producer,
            "results": self.results,
        }


def git_head_sha(cwd: Path) -> str:
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        return "unknown"
    return out.stdout.strip()


def git_ref(cwd: Path) -> str:
    out = subprocess.run(
        ["git", "symbolic-ref", "-q", "HEAD"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode == 0:
        return out.stdout.strip()
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() if out.returncode == 0 else "unknown"


def git_repo_slug(cwd: Path) -> str:
    out = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        return "local/unknown"
    url = out.stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", url)
    if m:
        return m.group(1).removesuffix(".git")
    return url


def run_command(cmd: list[str], cwd: Path, timeout: int = 600) -> CheckResult:
    cmd = _normalize_python_cmd(cmd)
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",  # a tool may print in any encoding
            timeout=timeout,
        )
        ok = proc.returncode == 0
        detail = (proc.stderr or proc.stdout or "").strip()[:500]
        return CheckResult(name=" ".join(cmd), passed=ok, detail=detail)
    except (subprocess.TimeoutExpired, OSError) as exc:  # not found, not executable, not a program
        return CheckResult(name=" ".join(cmd), passed=False, detail=str(exc))


def detect_and_run_tests(cwd: Path, config: dict) -> CheckResult:
    # Recursion guard: if we're already inside a pytest run, do not re-invoke
    # pytest from attestation/finalize. Tests that exercise the real flow
    # should mock this function.
    custom = config.get("test_command")
    if custom:
        refusal = _refuse_untrusted(custom, "test_command")
        if refusal:
            return refusal
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return CheckResult(
            name="tests",
            passed=True,
            detail="skipped inside pytest to avoid recursive invocation",
        )
    if custom:
        return _run_repo_command(custom, cwd, "test_command")

    if (cwd / "pytest.ini").exists() or (cwd / "pyproject.toml").exists() or list(cwd.glob("**/test_*.py")):
        if (cwd / "pyproject.toml").exists() or (cwd / "requirements.txt").exists():
            return run_command([sys.executable, "-m", "pytest", "-q"], cwd)
    has_package = (cwd / "package.json").exists()
    if has_package and _has_npm_test_script(cwd):
        return run_command(["npm", "test", "--if-present"], cwd)
    # A package.json with no test script (a build step beside a PHP, Ruby or Go project) must not hide the project's tests.
    by_project_file = _test_command_for(cwd)
    if by_project_file:
        tool = by_project_file[0]
        if not _is_installed(cwd, tool):
            return CheckResult(name="tests", passed=True, detail=(
                f"{tool} is not installed — tests skipped; set test_command in gates.json to make them count"))
        return run_command(by_project_file, cwd)
    if has_package:
        return run_command(["npm", "test", "--if-present"], cwd)
    return CheckResult(name="tests", passed=True, detail="no test runner detected — skipped")


def _has_npm_test_script(cwd: Path) -> bool:
    """True when package.json names a test script, and when it cannot be read (npm is then asked, as before)."""
    try:
        scripts = json.loads((cwd / "package.json").read_text(encoding="utf-8")).get("scripts")
        script = str(scripts.get("test") or "").strip() if isinstance(scripts, dict) else ""
        return bool(script) and "no test specified" not in script  # what `npm init` writes is no test script
    except (OSError, ValueError, AttributeError):
        return True


def _can_run(wrapper: Path) -> bool:
    return wrapper.is_file() and os.access(wrapper, os.X_OK)


# Kinds of project with one usual command: (files that mark the project, the command).
OTHER_TEST_RUNNERS = (
    (("*.sln", "*.csproj", "*.fsproj"), ["dotnet", "test", "--nologo"]),
    (("mix.exs",), ["mix", "test"]),
    ((".rspec",), ["bundle", "exec", "rspec"]),
    (("phpunit.xml", "phpunit.xml.dist"), ["vendor/bin/phpunit"]),
)


def _is_installed(cwd: Path, program: str) -> bool:
    return (cwd / program).is_file() if "/" in program else shutil.which(program) is not None


def _test_command_for(cwd: Path) -> list[str] | None:
    """The test command of a project that is not Python or npm, from the file that marks it."""
    if (cwd / "Cargo.toml").exists():
        return ["cargo", "test"]
    if (cwd / "go.mod").exists():
        return ["go", "test", "./..."]
    if (cwd / "pom.xml").exists():
        return ["./mvnw" if _can_run(cwd / "mvnw") else "mvn", "-q", "test"]
    if (cwd / "build.gradle.kts").exists() or (cwd / "build.gradle").exists() or (cwd / "gradlew").exists():
        return ["./gradlew" if _can_run(cwd / "gradlew") else "gradle", "test"]
    if (cwd / "build.sbt").exists():
        return ["sbt", "test"]
    if (cwd / "Package.swift").exists():
        return ["swift", "test"]
    pubspec = cwd / "pubspec.yaml"
    if pubspec.exists():
        try:
            flutter = "sdk: flutter" in pubspec.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            flutter = False
        return ["flutter" if flutter else "dart", "test"]
    for markers, command in OTHER_TEST_RUNNERS:
        if any(next(cwd.glob(marker), None) for marker in markers):
            return list(command)
    return None


def detect_and_run_lint(cwd: Path, config: dict) -> CheckResult:
    custom = config.get("lint_command")
    if custom:
        return _run_repo_command(custom, cwd, "lint_command")

    if (cwd / "pyproject.toml").exists() or (cwd / "ruff.toml").exists():
        # .agent-toolkit/ holds the toolkit's own files, which install.sh puts into the project.
        return run_command([sys.executable, "-m", "ruff", "check", ".", "--extend-exclude", ".agent-toolkit"], cwd)
    if (cwd / "package.json").exists():
        return run_command(["npm", "run", "lint", "--if-present"], cwd)
    if (cwd / "go.mod").exists() and shutil.which("go") is not None:
        return run_command(["go", "vet", "./..."], cwd)  # ships with Go; other linters are named in gates.json
    return CheckResult(name="lint", passed=True, detail="no linter configured — skipped")


def _argv(custom) -> list[str]:
    argv = list(custom) if isinstance(custom, list) else str(custom).split()
    return [str(a) for a in argv]


def _refuse_untrusted(custom, key: str) -> CheckResult | None:
    """gates.json is repository-controlled; a hostile clone must not get code
    execution through the gate (see gate/command_policy.py). None = trusted."""
    from gate.command_policy import check_command

    argv = _argv(custom)
    ok, reason = check_command(argv)
    if ok:
        return None
    return CheckResult(
        name=" ".join(argv) or key,
        passed=False,
        detail=f"{key} not allowlisted — {reason}. Run it yourself or use a trusted runner.",
    )


def _run_repo_command(custom, cwd: Path, key: str) -> CheckResult:
    """Run a gates.json-supplied command only if gate.command_policy trusts it."""
    refusal = _refuse_untrusted(custom, key)
    if refusal:
        return refusal
    return run_command(_argv(custom), cwd)


def _normalize_python_cmd(cmd: list[str]) -> list[str]:
    """Use the active interpreter so venv python is used instead of system python3."""
    if not cmd:
        return cmd
    if cmd[0] in ("python3", "python"):
        return [sys.executable, *cmd[1:]]
    return cmd


def run_toolkit_hook_tests(cwd: Path) -> CheckResult | None:
    script = cwd / "tests" / "test-hooks.sh"
    if script.is_file():
        return run_command(["bash", str(script)], cwd)
    return None


def run_toolkit_gate_tests(cwd: Path) -> CheckResult | None:
    script = cwd / "tests" / "test_gate.py"
    if script.is_file():
        return run_command([sys.executable, "-m", "pytest", str(script), "-q"], cwd)
    return None


def build_attestation(
    project_root: Path,
    config: dict,
    producer: str = "agent-toolkit-gate",
) -> Attestation:
    cwd = project_root.resolve()
    test = detect_and_run_tests(cwd, config)
    lint = detect_and_run_lint(cwd, config)
    extra: list[CheckResult] = []
    if os.environ.get("AGENT_TOOLKIT_ATTEST_SKIP_HOOK_TESTS", "").lower() not in ("1", "true", "yes"):
        hook_tests = run_toolkit_hook_tests(cwd)
        if hook_tests:
            extra.append(hook_tests)
    if os.environ.get("AGENT_TOOLKIT_ATTEST_SKIP_GATE_TESTS", "").lower() not in ("1", "true", "yes"):
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            gate_tests = run_toolkit_gate_tests(cwd)
            if gate_tests:
                extra.append(gate_tests)

    precommit_checks = [test, lint] + extra
    precommit_passed = all(c.passed for c in precommit_checks)
    threshold = int(config.get("eval_threshold", 95))

    mechanical_precommit = {
        "passed": precommit_passed,
        "checks": [
            {"name": c.name, "passed": c.passed, "detail": c.detail}
            for c in precommit_checks
        ],
    }
    results = skill_results_from_reports(cwd, threshold, mechanical_precommit)

    return Attestation(
        version=1,
        repo=git_repo_slug(cwd),
        commit_sha=git_head_sha(cwd),
        ref=git_ref(cwd),
        producer=producer,
        results=results,
    )


def write_attestation(path: Path, attestation: Attestation) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(attestation.to_dict(), indent=2) + "\n", encoding="utf-8")


def load_attestation(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
