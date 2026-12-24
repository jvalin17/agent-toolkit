"""Pilot-assist uses the toolkit; the toolkit does not depend on pilot-assist.

The shared code reaches it through one file, hooks/pilot_door.py, and the other
skills do not mention it. With its files deleted, everything else still works.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OWN_SKILLS = {"pilot-assist", "exam", "learning"}
NAMES_IT = re.compile(r"^\s*(?:from|import)\s+pilot_assist", re.MULTILINE)


def _is_its_own(path: Path) -> bool:
    return path.name.startswith("pilot_assist")


def test_shared_code_reaches_it_only_through_the_door():
    found = [
        str(path.relative_to(ROOT)) for folder in ("hooks", "gate", "scripts", "functions", "toolkit_mcp", "roles", "agent_toolkit")
        for path in (ROOT / folder).rglob("*.py")
        if not _is_its_own(path) and path.name != "pilot_door.py" and NAMES_IT.search(path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_the_other_skills_do_not_mention_it():
    found = [
        str(path.relative_to(ROOT)) for path in (ROOT / "skills").rglob("*.md")
        if path.relative_to(ROOT).parts[1] not in OWN_SKILLS and re.search(r"pilot.?assist", path.read_text(encoding="utf-8"), re.IGNORECASE)
    ]
    assert found == []


@pytest.fixture(scope="module")
def without(tmp_path_factory):
    """A copy of the toolkit with every file of pilot-assist taken out."""
    copy = tmp_path_factory.mktemp("without") / "toolkit"
    leave = shutil.ignore_patterns(".git", ".venv", "__pycache__", ".session", ".scratch", ".gates", "reports", "demos", "memory")
    shutil.copytree(ROOT, copy, ignore=leave, symlinks=True)
    for path in [*copy.glob("hooks/pilot_assist*"), *copy.glob("functions/pilot_assist*")]:
        path.unlink()
    for skill in OWN_SKILLS:
        shutil.rmtree(copy / "skills" / skill)
    return copy


@pytest.fixture
def shop(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "ana@example.com"], ["config", "user.name", "Ana"]):
        subprocess.run(["git", *args], cwd=project, check=True)
    (project / "gates.json").write_text(json.dumps({"mode": "default"}))
    (project / "price.py").write_text("def total(a, b):\n    return a + b\n")
    (project / "test_price.py").write_text("from price import total\n\n\ndef test_total():\n    assert total(40, 7) == 47\n")
    (project / "requirements.txt").write_text("")
    return project


def _env(project):
    import os

    kept = {key: value for key, value in os.environ.items() if not key.startswith(("AGENT_TOOLKIT", "CLAUDE", "PYTEST"))}
    return {**kept, "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(project.parent)}  # its signing key goes there


def _hook(toolkit, name, project, **event):
    return subprocess.run(
        [sys.executable, str(toolkit / "hooks" / name)], input=json.dumps(event), cwd=project, env=_env(project), capture_output=True, text=True, timeout=60,
    )


class TestWithItsFilesDeleted:
    def test_every_hook_of_a_session_runs_without_a_complaint(self, without, shop):
        edit = {"tool_name": "Edit", "tool_input": {"file_path": str(shop / "price.py")}}
        for name, event in (
            ("route_to_skill.py", {"hook_event_name": "UserPromptSubmit", "prompt": "build a refund page"}),
            ("route_to_skill.py", {"hook_event_name": "UserPromptSubmit", "prompt": "/pilot-assist build a refund page"}),
            ("session_monitor.py", {"hook_event_name": "PreToolUse", **edit}),
            ("session_monitor.py", {"hook_event_name": "PostToolUse", **edit, "tool_response": "ok"}),
            ("skill_passed.py", {"hook_event_name": "PostToolUse", "tool_name": "Skill", "tool_input": {"skill": "implementation"}}),
        ):
            done = _hook(without, name, shop, **event)
            assert done.returncode == 0 and "Traceback" not in done.stderr and "pilot" not in done.stderr.lower(), (name, done.stderr)
            assert "PILOT-ASSIST" not in done.stdout

    def test_a_commit_is_still_held_until_precommit_passed(self, without, shop):
        commit = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git commit -m refunds"}}

        held = _hook(without, "gate_hook.py", shop, **commit)
        passed = "from pathlib import Path; import finalize_checks; finalize_checks._write_gate_flag(Path('.').resolve(), 'precommit')"
        subprocess.run([sys.executable, "-c", passed], cwd=shop, env={**_env(shop), "PYTHONPATH": str(without / "hooks")}, check=True)
        let_through = _hook(without, "gate_hook.py", shop, **commit)

        assert '"deny"' in held.stdout and "precommit" in held.stdout
        assert let_through.returncode == 0 and "deny" not in let_through.stdout, let_through.stdout

    @pytest.mark.parametrize("skill,findings", [
        ("precommit", {
            "slug": "refunds", "instructions": {"addressed": 1, "total": 1, "items": []}, "rules": {"violations": 0, "items": []},
            "readme": {"passed": True, "details": ""}, "tests_meaningful": {"result": "verified", "evidence": "test_total"},
            "app_verification": {"status": "na", "notes": "a library"}, "reviewer_gate": {"required": False, "passed": True}, "summary": "ok",
        }),
        ("reviewer", {"slug": "refunds", "topic": "prices", "findings": {"high": 0, "medium": 0, "low": 0}, "areas_reviewed": ["code"], "summary": "ok"}),
    ])
    def test_a_report_is_still_made(self, without, shop, skill, findings):
        path = shop / ".scratch" / f"{skill}_refunds" / "findings.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"skill": skill, **findings}))

        done = subprocess.run(
            [sys.executable, str(without / "hooks" / "finalize_report.py"), skill, str(path)], cwd=shop, env=_env(shop), capture_output=True, text=True, timeout=120,
        )

        assert done.returncode in (0, 1) and "Traceback" not in done.stderr, done.stderr
        assert "report_path" in done.stdout

    def test_the_commands_and_the_start_questions_leave_it_out(self, without, shop):
        run = lambda *args: subprocess.run([sys.executable, *map(str, args)], cwd=shop, env=_env(shop), capture_output=True, text=True, timeout=60)  # noqa: E731

        assert run(without / "scripts" / "atk.py", "status").returncode == 0
        assert "pilot-assist" not in run(without / "scripts" / "atk.py", "--help").stdout
        asked = run(without / "scripts" / "setup_modes.py", "--questions")
        assert asked.returncode == 0 and "Do you want to use pilot-assist?" not in asked.stdout and "toolkit setup 2 1 1 " in asked.stdout
