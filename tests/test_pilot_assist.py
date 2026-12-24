"""/pilot-assist (called /autopilot until 2026-12-09) — one entry point that runs every required toolkit skill and keeps the agent in the loop.

Covers the state module, the hook wiring (resume context, enforce message, push-needs-precommit on
both the Claude hook and the CLI gate) and the skill stub + catalog entries. Host-neutral by design.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import pilot_assist_state  # noqa: E402
from pilot_assist_state import (  # noqa: E402
    LEGACY_STATE_RELATIVE, STATE_RELATIVE, current_step, is_active, push_requires, read_state, resume_context, state_path,
)
from gate_hook import _required_skills_for_action, load_gate_config  # noqa: E402
from route_to_skill import run_route_to_skill  # noqa: E402
from skill_enforce import NO_SKILL_MESSAGE  # noqa: E402

TOOLKIT_SKILLS = (
    "requirements", "architecture", "explore", "implementation", "debug_tool",
    "verify", "reviewer", "evaluate", "assess", "precommit",
)


def _write_state(project: Path, status: str = "running", steps=None) -> Path:
    path = state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "task": "add CSV export to the invoices page",
        "kind": "build",
        "auto": False,
        "status": status,
        "steps": steps or [
            {"name": "requirements", "status": "skipped", "reason": "requirements/invoices.md covers it"},
            {"name": "implementation", "status": "done"},
            {"name": "verify", "status": "pending"},
            {"name": "precommit", "status": "pending"},
            {"name": "commit", "status": "pending"},
        ],
        "updated_at": "2026-10-15T10:00:00Z",
    }
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


def _gates(project: Path, mode: str = "default") -> None:
    (project / "gates.json").write_text(json.dumps({"gate_mode": "legacy", "mode": mode}), encoding="utf-8")


class TestStateModule:
    def test_state_path_is_under_scratch(self, tmp_path):
        assert state_path(tmp_path) == tmp_path / STATE_RELATIVE
        assert STATE_RELATIVE.parts[0] == ".scratch"  # agent-writable, never a protected path

    def test_missing_file_is_not_active(self, tmp_path):
        assert read_state(tmp_path) is None
        assert is_active(tmp_path) is False

    def test_running_state_is_active_and_resumes_at_first_open_step(self, tmp_path):
        _write_state(tmp_path)
        state = read_state(tmp_path)
        assert is_active(tmp_path) is True
        assert current_step(state) == (3, 5, "verify")

    def test_paused_is_active_complete_is_not(self, tmp_path):
        _write_state(tmp_path, status="paused")
        assert is_active(tmp_path) is True
        _write_state(tmp_path, status="complete")
        assert is_active(tmp_path) is False

    @pytest.mark.parametrize("junk", ["", "{not json", "[]", '{"status": "running"}'])
    def test_malformed_or_stepless_state_is_ignored(self, tmp_path, junk):
        path = state_path(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text(junk, encoding="utf-8")
        assert is_active(tmp_path) is False

    def test_resume_context_names_task_step_and_rules(self, tmp_path):
        _write_state(tmp_path)
        text = resume_context(read_state(tmp_path))
        assert text.startswith("PILOT-ASSIST ACTIVE")
        assert "add CSV export to the invoices page" in text
        assert "step 3/5: verify" in text
        assert "/pilot-assist" in text
        assert str(STATE_RELATIVE) in text

    def test_push_requires_adds_precommit_only_while_active(self, tmp_path):
        assert push_requires(["evaluate"], tmp_path) == ["evaluate"]
        _write_state(tmp_path)
        assert push_requires(["evaluate"], tmp_path) == ["evaluate", "precommit"]
        assert push_requires(["precommit", "reviewer"], tmp_path) == ["precommit", "reviewer"]  # no duplicate


class TestStateLeftByTheOldName:
    """A run that was going under /autopilot carries on after the rename."""

    def _write_old(self, project: Path, status: str = "running") -> Path:
        new = _write_state(project, status=status)
        old = project / LEGACY_STATE_RELATIVE
        old.parent.mkdir(parents=True)
        new.replace(old)
        new.parent.rmdir()
        return old

    def _write_old_only(self, project: Path, status: str) -> Path:
        """Write the old place without touching a file already at the new one."""
        old = project / LEGACY_STATE_RELATIVE
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text(json.dumps({
            "task": "add CSV export to the invoices page", "status": status,
            "steps": [{"name": "precommit", "status": "done"}],
        }), encoding="utf-8")
        return old

    def test_the_old_file_is_moved_and_the_run_is_still_active(self, tmp_path):
        old = self._write_old(tmp_path)

        state = read_state(tmp_path)

        assert current_step(state) == (3, 5, "verify")
        assert is_active(tmp_path) is True
        assert state_path(tmp_path).is_file()
        assert not old.exists() and not old.parent.exists()

    def test_a_newer_file_at_the_new_place_wins_and_the_old_one_is_left(self, tmp_path):
        old = self._write_old(tmp_path, status="running")
        new = _write_state(tmp_path, status="complete")
        os.utime(old, (1_000_000, 1_000_000))
        os.utime(new, (2_000_000, 2_000_000))

        assert read_state(tmp_path)["status"] == "complete"
        assert is_active(tmp_path) is False
        assert old.is_file()

    def test_an_agent_still_writing_the_old_place_can_finish_its_run(self, tmp_path):
        """A session that loaded the skill before the rename marks the run complete where it always did."""
        self._write_old(tmp_path, status="running")
        assert is_active(tmp_path) is True  # first read moved the file
        new = state_path(tmp_path)
        os.utime(new, (1_000_000, 1_000_000))

        self._write_old_only(tmp_path, status="complete")

        assert is_active(tmp_path) is False
        assert push_requires([], tmp_path) == []
        assert read_state(tmp_path)["status"] == "complete"

    @pytest.mark.parametrize("junk", ["", "{not json", '{"status": "complete"}'])
    def test_junk_at_the_new_place_does_not_hide_a_running_old_run(self, tmp_path, junk):
        self._write_old(tmp_path, status="running")
        new = state_path(tmp_path)
        new.parent.mkdir(parents=True)
        new.write_text(junk, encoding="utf-8")
        os.utime(new, (4_000_000_000, 4_000_000_000))

        assert is_active(tmp_path) is True
        assert push_requires([], tmp_path) == ["precommit"]

    def test_junk_at_the_old_place_never_replaces_a_good_new_file(self, tmp_path):
        new = _write_state(tmp_path, status="running")
        os.utime(new, (1_000_000, 1_000_000))
        old = tmp_path / LEGACY_STATE_RELATIVE
        old.parent.mkdir(parents=True)
        old.write_text("{not json", encoding="utf-8")

        assert is_active(tmp_path) is True
        assert old.read_text(encoding="utf-8") == "{not json"

    def test_a_symlink_at_the_old_place_is_not_moved(self, tmp_path):
        target = _write_state(tmp_path / "elsewhere", status="running")
        old = tmp_path / LEGACY_STATE_RELATIVE
        old.parent.mkdir(parents=True)
        old.symlink_to(target)

        read_state(tmp_path)

        assert old.is_symlink() and target.is_file()
        assert not state_path(tmp_path).exists()

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can read any folder")
    @pytest.mark.parametrize("locked", [".scratch", ".scratch/pilot-assist", ".scratch/autopilot"])
    def test_a_folder_that_cannot_be_read_is_no_run_and_no_error(self, tmp_path, locked):
        _write_state(tmp_path, status="running")
        (tmp_path / LEGACY_STATE_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
        folder = tmp_path / locked
        folder.chmod(0o000)
        try:
            assert read_state(tmp_path) is None or isinstance(read_state(tmp_path), dict)
            code, _output = run_route_to_skill(json.dumps({"prompt": "ok go on"}), tmp_path)
            assert code == 0
            if locked != ".scratch/autopilot":
                assert is_active(tmp_path) is False
        finally:
            folder.chmod(0o755)

    def test_other_files_in_the_old_folder_are_kept(self, tmp_path):
        old = self._write_old(tmp_path)
        (old.parent / "notes.txt").write_text("kept by the user\n", encoding="utf-8")

        read_state(tmp_path)

        assert (old.parent / "notes.txt").read_text(encoding="utf-8") == "kept by the user\n"
        assert not old.exists()

    def test_an_old_file_that_cannot_be_moved_is_still_read(self, tmp_path, monkeypatch):
        self._write_old(tmp_path)

        def refuse(self, target):
            raise PermissionError("read-only folder")

        monkeypatch.setattr(Path, "replace", refuse)

        assert current_step(read_state(tmp_path)) == (3, 5, "verify")

    def test_the_resumed_run_is_told_the_new_name_and_place(self, tmp_path):
        self._write_old(tmp_path)

        text = resume_context(read_state(tmp_path))

        assert "/pilot-assist" in text and str(STATE_RELATIVE) in text
        assert "autopilot" not in text.lower()

    def test_push_still_needs_precommit_for_a_run_started_under_the_old_name(self, tmp_path):
        self._write_old(tmp_path)

        assert push_requires([], tmp_path) == ["precommit"]


class TestTheOldNameIsGone:
    """`/pilot-assist` replaces `/autopilot` outright: no alias, no leftover mention."""

    ALLOWED = frozenset({"hooks/pilot_assist_state.py", "tests/test_pilot_assist.py"})  # the migration and its tests

    def test_no_tracked_file_mentions_the_old_name(self):
        import subprocess

        listed = subprocess.run(
            ["git", "grep", "-l", "-i", "autopilot"], cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        ).stdout.split()

        assert sorted(set(listed) - self.ALLOWED) == []

    def test_the_old_skill_folder_and_module_do_not_exist(self):
        assert not (ROOT / "skills" / "autopilot").exists()
        assert not (ROOT / "hooks" / "autopilot_state.py").exists()

    def test_the_skill_folder_matches_the_name_it_declares(self):
        head = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text(encoding="utf-8").splitlines()[:3]
        assert "name: pilot-assist" in head


class TestRoutingHook:
    def _ctx(self, output: str) -> str:
        return json.loads(output)["hookSpecificOutput"]["additionalContext"]

    def test_plain_prompt_while_active_gets_resume_context(self, tmp_path):
        _write_state(tmp_path)
        code, output = run_route_to_skill(json.dumps({"prompt": "ok go on"}), tmp_path)
        assert code == 0
        assert self._ctx(output).startswith("PILOT-ASSIST ACTIVE")

    def test_build_prompt_while_active_resumes_before_routing(self, tmp_path):
        _write_state(tmp_path)
        _, output = run_route_to_skill(json.dumps({"prompt": "build the export button"}), tmp_path)
        ctx = self._ctx(output)
        assert ctx.index("PILOT-ASSIST ACTIVE") < ctx.index("SKILL ROUTING")

    def test_slash_prompt_while_active_is_left_alone(self, tmp_path):
        _write_state(tmp_path)
        code, output = run_route_to_skill(json.dumps({"prompt": "/precommit invoices"}), tmp_path)
        assert (code, output) == (0, "")

    def test_no_resume_context_when_inactive(self, tmp_path):
        code, output = run_route_to_skill(json.dumps({"prompt": "ok go on"}), tmp_path)
        assert (code, output) == (0, "")

    @pytest.mark.parametrize("prompt", [
        "build a settings page", "fix the crash on login", "refactor the payment module", "quick fix the typo",
    ])
    def test_code_change_intents_point_at_pilot_assist(self, tmp_path, prompt):
        _, output = run_route_to_skill(json.dumps({"prompt": prompt}), tmp_path)
        assert "/pilot-assist" in self._ctx(output)

    def test_explore_intent_does_not_push_pilot_assist(self, tmp_path):
        _, output = run_route_to_skill(json.dumps({"prompt": "walk me through this repo"}), tmp_path)
        assert "/pilot-assist" not in self._ctx(output)


class TestEnforceMessage:
    def test_no_skill_block_names_pilot_assist_first(self):
        first_bullet = next(line for line in NO_SKILL_MESSAGE.splitlines() if line.startswith("- "))
        assert "/pilot-assist" in first_bullet


class TestPushNeedsPrecommit:
    def test_claude_gate_hook_default_mode(self, tmp_path):
        _gates(tmp_path, "default")
        config = load_gate_config(tmp_path)
        assert _required_skills_for_action(config, "push", tmp_path) == []
        _write_state(tmp_path)
        assert _required_skills_for_action(config, "push", tmp_path) == ["precommit"]
        assert _required_skills_for_action(config, "commit", tmp_path) == ["precommit"]

    def test_claude_gate_hook_safe_mode_keeps_mode_skills(self, tmp_path):
        _gates(tmp_path, "safe")
        _write_state(tmp_path)
        config = load_gate_config(tmp_path)
        assert _required_skills_for_action(config, "push", tmp_path) == ["reviewer", "precommit"]

    def test_gemini_cli_gate_matches(self, tmp_path):
        from atk import _required_for

        _gates(tmp_path, "default")
        assert _required_for(tmp_path, "push") == []
        _write_state(tmp_path)
        assert _required_for(tmp_path, "push") == ["precommit"]

    def test_complete_state_lifts_the_extra_requirement(self, tmp_path):
        _gates(tmp_path, "default")
        _write_state(tmp_path, status="complete")
        assert _required_skills_for_action(load_gate_config(tmp_path), "push", tmp_path) == []


class TestSkillStub:
    STUB = ROOT / "skills" / "pilot-assist" / "SKILL.md"

    def _lines(self):
        return [line for line in self.STUB.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_stub_exists_and_stays_short(self):
        assert self.STUB.is_file()
        assert len(self._lines()) <= 120

    def test_frontmatter_is_user_invocable(self):
        head = "\n".join(self._lines()[:6])
        assert "name: pilot-assist" in head
        assert "user-invocable: true" in head
        assert "disable-model-invocation: false" in head

    def test_stub_names_every_toolkit_skill_and_no_others(self):
        text = self.STUB.read_text(encoding="utf-8")
        for skill in TOOLKIT_SKILLS:
            assert skill in text, skill
        assert "Toolkit skills only" in text

    def test_stub_covers_every_host(self):
        text = self.STUB.read_text(encoding="utf-8")
        for needle in ("Claude Code", "Cursor", "Windsurf", "Codex", "Grok", "Gemini",
                       "get_skill", "stamp_skill", "toolkit_pull.py", "atk.py"):
            assert needle in text, needle

    def test_stub_sends_the_agent_to_the_reply_rules(self):
        text = self.STUB.read_text(encoding="utf-8")
        assert text.count("shared/reply-style.md") == 2  # once for every message, once for the final report
        assert text.index("## Talking to the user") < text.index("## Pauses")

    def test_stub_states_the_three_promises(self):
        text = self.STUB.read_text(encoding="utf-8")
        assert str(STATE_RELATIVE) in text                      # stays in the loop across sessions
        assert "fresh `/precommit`" in text and "push" in text   # push always behind precommit
        assert "execution-plan.json" in text and "findings.json" in text  # the two re-work traps


class TestCatalog:
    @pytest.mark.parametrize("doc, needle", [
        ("README.md", "`/pilot-assist`"),
        ("docs/skills.md", "`/pilot-assist`"),
        ("docs/workflow.md", "/pilot-assist"),
        ("rules/skills-index.md", "| pilot-assist |"),
    ])
    def test_listed(self, doc, needle):
        assert needle in (ROOT / doc).read_text(encoding="utf-8"), f"{doc} lacks {needle}"

    def test_readme_counts_agree(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        count = len(list((ROOT / "skills").glob("*/SKILL.md")))
        assert f"**{count} skills**" in readme
        assert f"{count} skills" in (ROOT / ".claude-plugin" / "plugin.json").read_text()
        assert f"(19 / {count} / 9)" in readme
        assert f"### Skills ({count})" in readme
        assert "14 skills" not in readme and "Skills (14)" not in readme


class TestStubDescribesTheRecordAndTheRequirementList:
    STUB = ROOT / "skills" / "pilot-assist" / "SKILL.md"

    def test_the_stub_says_how_to_read_the_record_and_that_it_cannot_be_written(self):
        text = self.STUB.read_text(encoding="utf-8")
        assert 'run_function("pilot_assist_status", {"project_dir": "."})' in text
        assert "you cannot write it" in text

    def test_the_stub_says_only_the_strictest_mode_sends_the_agent_back(self):
        text = self.STUB.read_text(encoding="utf-8")
        assert "only the strictest mode (`safe`) sends you back to the step" in text
        assert "stop and return to it" not in text

    def test_the_stubs_example_list_is_one_the_hooks_accept(self, tmp_path):
        from pilot_assist_requirements import AGENT_LIST_RELATIVE, read_agent_list

        text = self.STUB.read_text(encoding="utf-8")
        example = next(line for line in text.splitlines() if line.startswith('{"feature"'))
        path = tmp_path / AGENT_LIST_RELATIVE
        path.parent.mkdir(parents=True)
        path.write_text(example, encoding="utf-8")

        listed, feature, problem = read_agent_list(tmp_path)

        assert (listed, feature, problem) == ({"REQ-1": "Export the invoices on screen as a CSV file"}, "<slug>", "")
        assert str(AGENT_LIST_RELATIVE) in text

    @pytest.mark.parametrize("skill", ["requirements", "implementation"])
    def test_the_skills_that_write_requirements_and_tests_know_about_the_ids(self, skill):
        text = (ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
        page = (ROOT / "skills" / "pilot-assist" / "modules" / "other-skills.md").read_text(encoding="utf-8")
        assert "REQ-1" in text and f"| `{skill}` |" in page


class TestOnePipelineAutoModeIsGone:
    """Auto mode was folded into pilot-assist (2026-12-23): one pipeline, with what was worth keeping."""

    def test_the_old_protocol_and_its_setting_are_gone(self):
        import json as _json

        assert not (ROOT / "shared" / "orchestrator.md").exists()
        # The committed file: on a pull request CI puts the base branch's gates.json over the one in the folder.
        committed = subprocess.run(["git", "show", "HEAD:gates.json"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
        assert "auto" not in _json.loads(committed)
        for name in ("hooks/gates.json", "templates/gates.json"):
            assert "auto" not in _json.loads((ROOT / name).read_text())
        for path in list((ROOT / "skills").rglob("*.md")) + list((ROOT / "shared").glob("*.md")) + list((ROOT / "docs").glob("*.md")) + [ROOT / "README.md"]:
            text = path.read_text(encoding="utf-8")
            assert "orchestrator.md" not in text and "G-AUTO-1" not in text, path

    def test_nothing_the_user_reads_or_runs_still_speaks_of_an_orchestrator_or_the_auto_setting(self):
        for name in ("docs/README.md", "docs/workflow.md", "shared/project-state-template.md"):
            assert "orchestrator" not in (ROOT / name).read_text(encoding="utf-8").lower(), name
        assert "'auto'" not in (ROOT / "scripts" / "demo-modes.sh").read_text(encoding="utf-8")

    def test_the_command_takes_a_task_and_no_other_word(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text(encoding="utf-8")

        assert "There are no other words or modes to know" in text and "With no argument, continue the run that is there" in text

    def test_a_project_that_still_has_the_old_setting_is_not_broken_by_it(self, tmp_path):
        import json as _json

        from session_init import load_session_config

        (tmp_path / "gates.json").write_text(_json.dumps({"mode": "default", "auto": True}))

        config = load_session_config(tmp_path)

        assert config["mode"] == "default" and "auto" not in config

    def test_pilot_assist_keeps_what_was_worth_keeping(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "PAUSED at <step>, slab <N of M>" in text and "What I need: <one question or one decision>" in text
        assert "## A whole app from one line" in text and "functional-researcher" in text
        assert "## Working alone" in text and "a dump of everything" in text
        assert "install a package the plan does not name" in text
        assert 'agent-toolkit-continue "<task>"' in text and "the single skills do not chain on their own" in text
