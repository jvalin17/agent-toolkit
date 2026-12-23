"""The optional clean-up of a pilot-assist run: every .md file goes except the project state, and only on the user's yes."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import atk  # noqa: E402
import pilot_assist_cleanup as cleanup  # noqa: E402
from pilot_assist_record import read_record, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
FILES = {
    "README.md": "# Shop\n", "CLAUDE.md": "# Rules for Claude\n", "AGENTS.md": "# Rules for agents\n", "project-state.md": "# Project state\n", "requirements/refunds.md": "# Refunds\n",
    "architecture/refunds.md": "# Design\n", "docs/guide.md": "# Guide\n", "src/app.py": "print('shop')\n",
    "docs/feature-log.jsonl": "{}\n", "notes.txt": "milk\n", "CHANGELOG.MD": "# Changes\n",
}
UNTRACKED = {"HANDOFF.md": "# Handoff\n", "pilot-assist-logs/decisions.md": "# Decisions\n"}
HIDDEN = {".claude/CLAUDE.md": "# Rules\n", ".github/PULL_REQUEST_TEMPLATE.md": "# PR\n", "node_modules/left-pad/README.md": "# left-pad\n"}


@pytest.fixture
def project(tmp_path):
    """A committed shop with documents a run left behind, some in git and some not."""
    project = tmp_path / "shop"
    for name, content in {**FILES, **HIDDEN}.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(content)
    (project / ".gitignore").write_text("node_modules/\n.session/\n.scratch/\n")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
    for name, content in UNTRACKED.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(content)
    start_run(project, "refunds", "prompt")
    return project


KEPT = ["AGENTS.md", "CLAUDE.md", "README.md", "project-state.md"]
DELETED = ["CHANGELOG.MD", "HANDOFF.md", "architecture/refunds.md", "docs/guide.md", "pilot-assist-logs/decisions.md", "requirements/refunds.md"]


class TestWhatItWouldDelete:
    def test_every_md_file_except_the_project_state_the_readme_and_the_tools_rules(self, project):
        found = cleanup.plan(project)

        assert found["delete"] == DELETED and sorted(found["keep"]) == KEPT
        assert found["untracked"] == ["HANDOFF.md", "pilot-assist-logs/decisions.md"]

    def test_listing_changes_nothing_and_says_which_files_are_gone_for_good(self, project, capsys):
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup"]) == 0

        printed = capsys.readouterr().out
        assert "The clean-up would delete 6 .md files:" in printed
        assert "  HANDOFF.md   (not in git: gone for good)" in printed and "  docs/guide.md\n" in printed and "  README.md" not in printed
        assert "Kept: AGENTS.md, CLAUDE.md, README.md, project-state.md" in printed
        assert "4 are in git and can be brought back until the deletion is committed; 2 are not in git and cannot." in printed
        assert "Nothing is deleted yet." in printed
        assert all((project / name).is_file() for name in DELETED)

    def test_the_users_own_list_replaces_the_default_and_the_project_state_is_kept_whatever_it_says(self, project):
        (project / "gates.json").write_text(json.dumps({"cleanup_keep": ["README.md", "docs/guide.md"]}))

        found = cleanup.plan(project)

        assert sorted(found["keep"]) == ["README.md", "docs/guide.md", "project-state.md"]
        assert "CLAUDE.md" in found["delete"] and "AGENTS.md" in found["delete"] and "requirements/refunds.md" in found["delete"]

    def test_a_readme_in_a_subfolder_is_kept_too(self, project):
        (project / "docs" / "README.md").write_text("# Docs\n")

        assert "docs/README.md" in cleanup.plan(project)["keep"]

    def test_hidden_folders_dependencies_and_links_are_left_alone(self, project):
        (project / "docs" / "link.md").symlink_to(project / ".claude" / "CLAUDE.md")

        found = cleanup.plan(project)

        assert not [name for name in found["delete"] if name.startswith((".claude", ".github", "node_modules")) or name == "docs/link.md"]


class TestDeleting:
    def test_with_the_users_yes_the_files_go_and_everything_else_stays(self, project, capsys):
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup", "--yes"]) == 0

        assert capsys.readouterr().out.strip() == "pilot-assist: 6 .md files deleted; kept: AGENTS.md, CLAUDE.md, README.md, project-state.md"
        assert not any((project / name).exists() for name in DELETED)
        for name in (*KEPT, "src/app.py", "docs/feature-log.jsonl", "notes.txt", *HIDDEN):
            assert (project / name).is_file(), name
        assert not (project / "requirements").exists() and not (project / "pilot-assist-logs").exists()  # folders left empty go too
        assert (project / "docs").is_dir()
        assert [entry["deleted"] for entry in read_record(project) if entry["event"] == "cleanup"] == [6]

    def test_a_file_in_git_can_be_brought_back_until_the_deletion_is_committed(self, project):
        cleanup.delete(project)

        subprocess.run(["git", "checkout", "--", "docs/guide.md"], cwd=project, check=True)

        assert (project / "docs" / "guide.md").read_text() == "# Guide\n"

    def test_a_hands_off_run_never_deletes(self, project):
        (project / ".scratch" / "pilot-assist").mkdir(parents=True)
        (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
            "task": "refunds", "kind": "build", "auto": True, "status": "running", "steps": [{"name": "precommit", "status": "pending"}],
        }))

        assert cleanup.delete(project) == (False, "nothing deleted: this run is hands-off, and the clean-up needs the user's yes")
        assert (project / "docs" / "guide.md").is_file()

    def test_it_refuses_in_the_toolkits_own_repository(self):
        found = cleanup.plan(ROOT)

        assert found["delete"] == [] and "the toolkit's own repository" in found["refused"]
        assert cleanup.delete(ROOT)[0] is False
        assert (ROOT / "README.md").is_file() and (ROOT / "skills" / "pilot-assist" / "SKILL.md").is_file()

    def test_a_project_with_nothing_to_delete_says_so(self, tmp_path, capsys):
        (tmp_path / "project-state.md").write_text("# State\n")

        assert atk.main(["--project", str(tmp_path), "pilot-assist", "cleanup"]) == 0
        assert capsys.readouterr().out == "Nothing to delete: the project has no .md file besides what is kept.\n"


class TestTheSkillSaysIt:
    def test_it_is_optional_shown_first_and_never_the_agents_own_call(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()
        section = text[text.index("## Clean-up (optional, the user's choice)"):text.index("## Step 3 — Finish")]

        assert "every `.md` file in the project except `project-state.md`, `README.md`, `CLAUDE.md` and `AGENTS.md`" in section
        assert "atk.py pilot-assist cleanup" in section and "Never pass `--yes` on your own, never in a hands-off run" in section
        assert '"cleanup_keep"' in section
