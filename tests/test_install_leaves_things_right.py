"""What install.sh leaves behind: every hook at the first run, a project's gates.json as it was, and a word on what is not enforced.

Found by the review of 2026-12-24. Every run has a HOME of its own.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="install.sh needs jq to write settings")


def _install(home: Path, cwd: Path, *options: str) -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AGENT_TOOLKIT", "CLAUDE"))}
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    return subprocess.run(["bash", str(ROOT / "install.sh"), *options], cwd=cwd, env={**env, "HOME": str(home)},
                          capture_output=True, text=True, timeout=110)


def _hooks(home: Path) -> set:
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    return {
        (event, entry.get("matcher"), hook["command"], hook.get("timeout"))
        for event, entries in settings["hooks"].items() for entry in entries for hook in entry["hooks"]
    }


def test_the_first_install_registers_every_hook(tmp_path):
    """Without a settings file, "skill first" and "name a model" came only with the next sync."""
    shop = tmp_path / "shop"
    shop.mkdir()

    done = _install(tmp_path / "home", shop)
    first = _hooks(tmp_path / "home")
    _install(tmp_path / "home", shop)

    assert done.returncode == 0, done.stderr
    assert first == _hooks(tmp_path / "home")
    for name in ("gate_hook.py", "tdd_enforce.py", "skill_enforce.py", "taxonomy_enforce.py", "check_doc_write.sh", "session_monitor.py",
                 "skill_passed.py", "gate_cleanup.py", "route_to_skill.py", "deferral_detect.py", "canary_check.py", "session_init.py"):
        assert any(name in command for _event, _matcher, command, _timeout in first), name


def test_an_install_says_that_a_project_not_set_up_is_not_checked(tmp_path):
    """Somebody who upgrades had checks in every project until now."""
    shop = tmp_path / "shop"
    shop.mkdir()

    said = _install(tmp_path / "home", shop).stdout

    assert "Nothing is checked in a project before it is set up" in said


def test_the_sync_does_not_change_a_projects_settings(tmp_path):
    """It added settings that hold by default anyway, and left the file changed in git each time a new one came."""
    shop = tmp_path / "shop"
    shop.mkdir()
    settings = '{"mode": "default"}\n'
    (shop / "gates.json").write_text(settings, encoding="utf-8")
    git = ["git", "-c", "user.name=Ana", "-c", "user.email=ana@example.com"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "start"]):
        subprocess.run([*git, *command], cwd=shop, check=True, capture_output=True)

    done = _install(tmp_path / "home", shop, "--sync-only")

    assert done.returncode == 0, done.stderr
    assert (shop / "gates.json").read_text(encoding="utf-8") == settings
    assert (shop / ".agent-toolkit" / "gate").is_dir()


def _settings(home: Path, *commands: str) -> Path:
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": one, "timeout": 5} for one in commands]}]}}))
    return path


def test_hooks_of_a_moved_toolkit_are_pointed_to_where_it_is_now(tmp_path):
    """The step that does it ended with an error at every run, and nobody was told."""
    _settings(tmp_path / "home", "python3 /old/place/agent-toolkit/hooks/gate_hook.py", "python3 /old/place/agent-toolkit/hooks/tdd_enforce.py",
              "bash /old/place/agent-toolkit/hooks/check_doc_write.sh", "bash /old/place/agent-toolkit/update.sh || true")

    done = _install(tmp_path / "home", tmp_path, "--sync-only")
    commands = [command for _event, _matcher, command, _timeout in _hooks(tmp_path / "home")]

    assert done.returncode == 0, done.stderr
    assert [command for command in commands if "/old/place" in command] == []
    for one in (f"python3 {ROOT}/hooks/gate_hook.py", f"python3 {ROOT}/hooks/tdd_enforce.py", f"bash {ROOT}/hooks/check_doc_write.sh", f"bash {ROOT}/update.sh || true"):
        assert commands.count(one) == 1, one


def test_the_users_own_hooks_are_left_as_they_are(tmp_path):
    own = ("python3 /opt/team/hooks/gate.py", "python3 /opt/team/hooks/session_init.py", "bash /opt/team/update.sh || true", "bash /opt/team/navigate.sh",
           "cd /tmp && python3 /old/agent-toolkit/hooks/gate_hook.py", "/opt/team/update.sh", "bash /opt/team/update.sh --quiet", "/opt/team/hooks/check-doc-write.sh", "node /opt/team/session_init.py.js")
    _settings(tmp_path / "home", *own)

    _install(tmp_path / "home", tmp_path, "--sync-only")
    commands = [command for _event, _matcher, command, _timeout in _hooks(tmp_path / "home")]

    assert set(own) <= set(commands)
    assert f"bash {ROOT}/update.sh || true" in commands and f"python3 {ROOT}/hooks/session_init.py" in commands


def test_a_toolkit_in_a_folder_with_a_space_and_a_hook_without_a_command(tmp_path):
    path = _settings(tmp_path / "home", "python3 /old place/agent-toolkit/hooks/gate_hook.py", "bash /old place/agent-toolkit/hooks/tdd-enforce.sh")
    data = json.loads(path.read_text())
    data["hooks"]["Stop"] = [{"hooks": [{"type": "prompt", "prompt": "Is it done? \u00e9"}]}]
    data["model"] = "opus"
    path.write_text(json.dumps(data))

    done = _install(tmp_path / "home", tmp_path, "--sync-only")
    after = json.loads(path.read_text())
    commands = [hook.get("command", "") for entries in after["hooks"].values() for entry in entries for hook in entry["hooks"]]

    assert done.returncode == 0, done.stderr
    assert not [command for command in commands if "/old place" in command]
    assert commands.count(f"python3 {ROOT}/hooks/tdd_enforce.py") == 1
    assert after["model"] == "opus"
