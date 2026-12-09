"""The install lines in the README say what the code does."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from host_config import list_hosts, load_host_config

README = (ROOT / "README.md").read_text(encoding="utf-8")
OTHER_LLMS = (ROOT / "docs" / "other-llms.md").read_text(encoding="utf-8")
SETUP = (ROOT / "setup.sh").read_text(encoding="utf-8")
HOST_NAMES = {"cursor": "Cursor", "codex-cli": "Codex", "grok-build": "Grok", "windsurf": "Windsurf", "gemini": "Gemini"}


def _hooks(host: str) -> str:
    return load_host_config(host)["hooks"]


class TestHostsAreDescribedAsTheyAre:
    @pytest.mark.parametrize("document", [README, OTHER_LLMS], ids=["README", "other-llms"])
    def test_no_line_promises_hooks_on_a_host_that_has_none(self, document):
        """Windsurf was listed beside Cursor as having structural hooks; its host file says cli_only."""
        cli_only = [HOST_NAMES[host] for host in HOST_NAMES if _hooks(host) == "cli_only"]
        wrong = [line for line in document.splitlines()
                 if re.search(r"structural hooks", line, re.IGNORECASE) and any(name in line for name in cli_only)]

        assert wrong == []

    def test_every_host_without_hooks_is_named_where_the_cli_gate_is_explained(self):
        heading = next(line for line in OTHER_LLMS.splitlines() if line.startswith("### ") and "CLI-only" in line)

        assert [name for host, name in HOST_NAMES.items() if _hooks(host) == "cli_only" and name not in heading] == []

    def test_the_hosts_listed_for_the_hook_install_all_have_hooks(self):
        line = next(line for line in OTHER_LLMS.splitlines() if line.startswith("Hosts:"))
        listed = re.findall(r"`([a-z-]+)`", line)

        assert listed and all(host in list_hosts() and _hooks(host) == "structural" for host in listed)

    def test_the_cli_only_note_names_a_command_that_exists(self):
        source = (ROOT / "scripts" / "install_host_hooks.py").read_text(encoding="utf-8")

        assert "atk.py wrap" not in source


class TestTheInstallerIsPinned:
    def _ref(self) -> str:
        return re.search(r'^AGENT_TOOLKIT_REF="\$\{AGENT_TOOLKIT_REF:-([^}"]+)\}"$', SETUP, re.MULTILINE).group(1)

    def test_the_setup_script_names_a_release_not_a_branch(self):
        assert re.fullmatch(r"v\d+\.\d+\.\d+", self._ref())

    def test_no_install_line_fetches_from_the_main_branch(self):
        assert "/main/setup.sh" not in README and "/main/setup.sh" not in SETUP

    def test_the_readme_fetches_the_release_the_setup_script_installs(self):
        fetched = re.findall(r"raw\.githubusercontent\.com/jvalin17/agent-toolkit/([^/]+)/setup\.sh", README)

        assert fetched == [self._ref()]

    def _run_setup(self, tmp_path, **env):
        """Run setup.sh with a stand-in `git` that records its arguments and makes the folder."""
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(
            '#!/bin/bash\nprintf "%s\\n" "$@" > "$GIT_LOG"\n[ -n "$GIT_FAILS" ] && exit 128\n'
            'for last; do :; done\nmkdir -p "$last/roles"\necho "print(\'configured\')" > "$last/roles/context.py"\n')
        (bin_dir / "git").chmod(0o755)
        project = tmp_path / "project"
        project.mkdir()
        home = tmp_path / "home"
        home.mkdir()
        script = tmp_path / "setup.sh"  # a copy outside the toolkit, as when it is piped from curl
        script.write_text(SETUP)
        result = subprocess.run(
            ["bash", str(script)], cwd=project, capture_output=True, text=True,
            env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(home), "GIT_LOG": str(tmp_path / "git.log"), **env})
        log = tmp_path / "git.log"
        return result, (log.read_text().split("\n")[:-1] if log.exists() else [])

    def test_it_clones_the_pinned_release(self, tmp_path):
        result, git_args = self._run_setup(tmp_path)

        assert result.returncode == 0, result.stderr
        assert git_args[:5] == ["clone", "--depth", "1", "--branch", self._ref()]
        assert git_args[-1] == str(tmp_path / "home" / ".agent-toolkit")

    def test_another_release_can_be_asked_for(self, tmp_path):
        _, git_args = self._run_setup(tmp_path, AGENT_TOOLKIT_REF="v9.9.9")

        assert git_args[3:5] == ["--branch", "v9.9.9"]

    def test_a_failed_download_says_so_and_stops(self, tmp_path):
        result, _ = self._run_setup(tmp_path, GIT_FAILS="1")

        assert result.returncode == 1
        assert f"Could not download agent-toolkit {self._ref()}" in result.stdout + result.stderr
        assert "Done" not in result.stdout


class TestPytestAtTheRepositoryRoot:
    def test_plain_pytest_collects_only_the_toolkit_tests(self):
        """`pytest` with no path used to stop on the demo projects' tests."""
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
            cwd=ROOT, capture_output=True, text=True)
        collected = [line for line in result.stdout.splitlines() if "::" in line]

        assert result.returncode == 0, result.stdout[-600:]
        assert collected and all(line.startswith("tests/") for line in collected)
