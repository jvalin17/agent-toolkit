"""The toolkit puts nothing into a project until its user has set it up there."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")


@pytest.fixture
def shop(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text("node_modules/\n")
    return project


def _sync(project):
    """What runs before every skill, with a home folder of its own."""
    home = project.parent / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AGENT_TOOLKIT", "CLAUDE"))}
    done = subprocess.run(["bash", str(ROOT / "install.sh"), "--sync-only"], cwd=project, env={**env, "HOME": str(home)}, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return home


def _files(project):
    return sorted(path.name for path in project.iterdir() if path.name != ".git")


def test_a_project_nobody_set_up_is_left_as_it_is(shop):
    home = _sync(shop)

    assert _files(shop) == [".gitignore"] and (shop / ".gitignore").read_text() == "node_modules/\n"
    assert not (home / ".agent-toolkit" / "keys").exists()
    assert (home / ".claude" / "skills").is_dir()


def test_once_the_questions_are_answered_the_next_sync_adds_the_rest(shop):
    event = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "toolkit setup recommended"})
    env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_TOOLKIT")}
    subprocess.run([sys.executable, str(ROOT / "hooks" / "route_to_skill.py")], input=event, cwd=shop, env=env, text=True, check=True, capture_output=True)

    _sync(shop)

    assert {".agent-toolkit", ".github", "gates.json"} <= set(_files(shop))
    assert "setup_answered" in json.loads((shop / "gates.json").read_text())
    assert ".gates/" in (shop / ".gitignore").read_text()


@pytest.mark.parametrize("sign", [".agent-toolkit", "tracked gates.json"])
def test_a_project_that_has_it_already_is_kept_up_to_date(shop, sign):
    if sign == ".agent-toolkit":
        (shop / ".agent-toolkit").mkdir()
    else:
        (shop / "gates.json").write_text("{}")
        for args in (["add", "gates.json"], ["-c", "user.name=Ana", "-c", "user.email=ana@example.com", "commit", "-qm", "gates"]):
            subprocess.run(["git", *args], cwd=shop, check=True)
        (shop / "gates.json").unlink()

    _sync(shop)

    assert (shop / ".agent-toolkit" / "gate").is_dir() and (shop / "gates.json").is_file()
