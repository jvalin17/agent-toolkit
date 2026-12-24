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
from pilot_assist_prompt import on_prompt  # noqa: E402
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


KEPT = ["AGENTS.md", "CHANGELOG.MD", "CLAUDE.md", "README.md", "project-state.md"]
DELETED = ["HANDOFF.md", "architecture/refunds.md", "docs/guide.md", "pilot-assist-logs/decisions.md", "requirements/refunds.md"]


def _yes(project, typed="yes"):
    """The user types something: the prompt hook is what sees it."""
    return on_prompt(typed, project)


class TestWhatItWouldDelete:
    def test_every_md_file_except_the_project_state_the_readme_and_the_tools_rules(self, project):
        found = cleanup.plan(project)

        assert found["delete"] == DELETED and sorted(found["keep"]) == KEPT
        assert found["untracked"] == ["HANDOFF.md", "pilot-assist-logs/decisions.md"]

    def test_listing_changes_nothing_and_says_which_files_are_gone_for_good(self, project, capsys):
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup"]) == 0

        printed = capsys.readouterr().out
        assert "The clean-up would delete 5 .md files:" in printed
        assert "  HANDOFF.md   (not in git: gone for good)" in printed and "  docs/guide.md\n" in printed and "  README.md" not in printed
        assert "Kept: AGENTS.md, CHANGELOG.MD, CLAUDE.md, README.md, project-state.md" in printed
        assert "3 are in git as they stand and can be brought back until the deletion is committed; 2 hold work that is not in git and cannot." in printed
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

    @pytest.mark.parametrize("name", [
        "docs/readme.md", "sub/agents.md", "LICENSE.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "SECURITY.md",
        "tools/skills/review/SKILL.md",
    ])
    def test_the_files_every_project_keeps_are_kept_in_any_letter_case(self, project, name):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("# Kept\n")

        found = cleanup.plan(project)

        assert name in found["keep"] and name not in found["delete"]

    def test_the_users_list_takes_folders_and_patterns_and_says_which_entry_matched_nothing(self, project):
        (project / "gates.json").write_text(json.dumps({"cleanup_keep": ["docs/", "./requirements/*.md", "readme.md", "nosuch/"]}))

        found = cleanup.plan(project)

        assert sorted(found["keep"]) == ["README.md", "docs/guide.md", "project-state.md", "requirements/refunds.md"]
        assert found["unused_keep"] == ["nosuch/"]
        assert 'In "cleanup_keep" this matched no file: nosuch/' in cleanup.describe(found)

    def test_another_repository_or_worktree_inside_the_project_is_left_alone(self, project):
        other = project / "libs" / "other"
        other.mkdir(parents=True)
        (other / "NOTES.md").write_text("# Notes\n")
        subprocess.run(["git", "init", "-q"], cwd=other, check=True)
        subprocess.run(["git", "worktree", "add", "-q", "wt/feat", "-b", "feat"], cwd=project, check=True)

        found = cleanup.plan(project)

        assert not [name for name in found["delete"] if name.startswith(("libs/other/", "wt/feat/"))]

    def test_a_copy_of_the_toolkit_inside_the_project_is_left_alone(self, project):
        copy = project / "tools" / "agent-toolkit"
        (copy / "skills" / "pilot-assist").mkdir(parents=True)
        (copy / "hooks").mkdir()
        (copy / "skills" / "pilot-assist" / "notes.md").write_text("# Notes\n")
        (copy / "skills" / "pilot-assist" / "SKILL.md").write_text("# Skill\n")
        (copy / "hooks" / "finalize_report.py").write_text("")

        assert not [name for name in cleanup.plan(project)["delete"] if name.startswith("tools/agent-toolkit/")]

    def test_edits_that_are_not_committed_are_said_to_be_gone_for_good(self, project):
        (project / "docs" / "guide.md").write_text("# Guide\n\nA week of edits.\n")

        found = cleanup.plan(project)

        assert found["changed"] == ["docs/guide.md"]
        printed = cleanup.describe(found)
        assert "  docs/guide.md   (has changes that are not committed: those are gone for good)" in printed
        assert "2 are in git as they stand and can be brought back until the deletion is committed; 3 hold work that is not in git and cannot." in printed

    def test_hidden_folders_dependencies_and_links_are_left_alone(self, project):
        (project / "docs" / "link.md").symlink_to(project / ".claude" / "CLAUDE.md")

        found = cleanup.plan(project)

        assert not [name for name in found["delete"] if name.startswith((".claude", ".github", "node_modules")) or name == "docs/link.md"]


class TestDeleting:
    def test_with_the_users_yes_the_files_go_and_everything_else_stays(self, project, capsys):
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup"]) == 0
        capsys.readouterr()
        _yes(project)
        assert atk.main(["--project", str(project), "pilot-assist", "cleanup", "--yes"]) == 0

        assert capsys.readouterr().out.strip() == "pilot-assist: 5 .md files deleted; kept: AGENTS.md, CHANGELOG.MD, CLAUDE.md, README.md, project-state.md"
        assert not any((project / name).exists() for name in DELETED)
        for name in (*KEPT, "src/app.py", "docs/feature-log.jsonl", "notes.txt", *HIDDEN):
            assert (project / name).is_file(), name
        assert not (project / "requirements").exists() and not (project / "pilot-assist-logs").exists()  # folders left empty go too
        assert (project / "docs").is_dir()
        assert [entry["deleted"] for entry in read_record(project) if entry["event"] == "cleanup"] == [5]

    def test_a_file_in_git_can_be_brought_back_until_the_deletion_is_committed(self, project):
        cleanup.show(project)
        _yes(project)
        cleanup.delete(project)

        subprocess.run(["git", "checkout", "--", "docs/guide.md"], cwd=project, check=True)

        assert (project / "docs" / "guide.md").read_text() == "# Guide\n"

    def test_a_hands_off_run_never_deletes(self, project):
        (project / ".scratch" / "pilot-assist").mkdir(parents=True)
        (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
            "task": "refunds", "kind": "build", "auto": True, "status": "running", "steps": [{"name": "precommit", "status": "pending"}],
        }))

        cleanup.show(project)
        _yes(project)
        assert cleanup.delete(project) == (False, "nothing deleted: this run is hands-off, and the clean-up needs the user's yes")
        assert (project / "docs" / "guide.md").is_file()

    @pytest.mark.parametrize("state", ['{"auto": "true", "steps": []}', '{"auto": 1}', '{"auto":true, broken'])
    def test_a_state_file_that_may_say_hands_off_is_read_as_hands_off(self, project, state):
        (project / ".scratch" / "pilot-assist").mkdir(parents=True)
        (project / ".scratch" / "pilot-assist" / "state.json").write_text(state)
        cleanup.show(project)
        _yes(project)

        assert cleanup.delete(project)[0] is False and (project / "docs" / "guide.md").is_file()

    def test_only_the_list_the_user_was_shown_is_deleted(self, project):
        assert cleanup.delete(project) == (False, "nothing deleted: show the user the list first (atk.py pilot-assist cleanup)")
        cleanup.show(project)
        (project / "docs" / "written-after-the-list.md").write_text("# New\n")
        _yes(project)

        done, message = cleanup.delete(project)

        assert done and message.startswith("5 .md files deleted")
        assert (project / "docs" / "written-after-the-list.md").is_file()
        assert cleanup.delete(project)[1] == "nothing deleted: show the user the list first (atk.py pilot-assist cleanup)"

    def test_a_folder_that_is_not_a_git_project_is_refused(self, tmp_path):
        (tmp_path / "taxes").mkdir()
        (tmp_path / "taxes" / "2024.md").write_text("# Taxes\n")

        found = cleanup.plan(tmp_path)

        assert found["delete"] == [] and found["refused"] == "this folder is not in a git repository, so nothing deleted could be brought back"
        assert cleanup.delete(tmp_path)[0] is False and (tmp_path / "taxes" / "2024.md").is_file()

    def test_it_refuses_in_the_toolkits_own_repository(self):
        found = cleanup.plan(ROOT)

        assert found["delete"] == [] and "the toolkit's own repository" in found["refused"]
        assert cleanup.delete(ROOT)[0] is False
        assert (ROOT / "README.md").is_file() and (ROOT / "skills" / "pilot-assist" / "SKILL.md").is_file()

    def test_a_project_with_nothing_to_delete_says_so(self, tmp_path, capsys):
        (tmp_path / "project-state.md").write_text("# State\n")
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

        assert atk.main(["--project", str(tmp_path), "pilot-assist", "cleanup"]) == 0
        assert capsys.readouterr().out == "Nothing to delete: the project has no .md file besides what is kept.\n"


class TestWhatABreakageMustNotGetPast:
    def test_a_folder_that_is_a_link_is_not_walked_into(self, project, tmp_path):
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "diary.md").write_text("# Mine\n")
        (project / "linked").symlink_to(outside, target_is_directory=True)

        assert not [name for name in cleanup.plan(project)["delete"] if name.startswith("linked/")]
        cleanup.show(project)
        _yes(project)
        cleanup.delete(project)
        assert (outside / "diary.md").is_file()

    def test_a_file_that_could_not_be_deleted_is_said_and_the_step_is_not_called_done(self, project, monkeypatch):
        cleanup.show(project)
        _yes(project)
        real = Path.unlink

        def unlink(path, *args, **more):
            if path.name == "guide.md":
                raise PermissionError("read-only")
            return real(path, *args, **more)

        monkeypatch.setattr(Path, "unlink", unlink)

        done, message = cleanup.delete(project)

        assert done is False and "could not delete: docs/guide.md (read-only)" in message and message.startswith("4 .md files deleted")


class TestTheUsersYes:
    """Found in review: an agent could list and delete in one breath."""

    def test_without_a_typed_yes_nothing_is_deleted(self, project):
        cleanup.show(project)

        done, message = cleanup.delete(project)

        assert not done and "the user has not said yes to this list" in message
        assert all((project / name).is_file() for name in DELETED)

    @pytest.mark.parametrize("typed", ["yes", "Yes, delete them", "ok", "y", "go ahead"])
    def test_a_yes_counts(self, project, typed):
        cleanup.show(project)
        _yes(project, typed)

        assert cleanup.delete(project)[0]

    @pytest.mark.parametrize("typed", [
        "no", "yes but keep docs/guide.md", "not yet", "what is in docs/guide.md?", "yesterday I wrote one of these", "ok, don't",
    ])
    def test_anything_else_does_not_and_a_later_yes_is_for_another_question(self, project, typed):
        cleanup.show(project)
        _yes(project, typed)
        _yes(project, "yes")

        assert not cleanup.delete(project)[0] and (project / "docs" / "guide.md").is_file()

    def test_a_yes_before_the_list_does_not_count(self, project):
        _yes(project)
        cleanup.show(project)

        assert not cleanup.delete(project)[0]

    def test_a_new_list_needs_a_new_yes(self, project):
        cleanup.show(project)
        _yes(project)
        cleanup.show(project)

        assert not cleanup.delete(project)[0]

    @pytest.mark.parametrize("answer, goes", [("yes", True), ("no", False), ("", False)])
    def test_in_the_users_own_terminal_the_command_asks_there(self, project, monkeypatch, answer, goes):
        """A tool without a prompt hook has no other way to see the yes."""
        import pilot_assist_cli

        monkeypatch.setattr(pilot_assist_cli, "_at_a_terminal", lambda: True)
        monkeypatch.setattr("builtins.input", lambda _question="": answer)
        cleanup.show(project)

        assert (atk.main(["--project", str(project), "pilot-assist", "cleanup", "--yes"]) == 0) is goes
        assert (project / "docs" / "guide.md").is_file() is not goes


class TestWhatIsNeverDeleted:
    def test_a_file_edited_after_the_list_was_shown_stays(self, project):
        cleanup.show(project)
        (project / "docs" / "guide.md").write_text("# Guide\nwritten after the list\n")
        _yes(project)

        done, message = cleanup.delete(project)

        assert not done and "docs/guide.md was changed after the list was shown" in message
        assert (project / "docs" / "guide.md").read_text() == "# Guide\nwritten after the list\n"

    @pytest.mark.parametrize("gates, says", [
        ('{"cleanup_keep": ["docs/"], broken', "gates.json cannot be read"),
        ('{"cleanup_keep": "docs/"}', '"cleanup_keep" in gates.json must be a list'),
    ])
    def test_a_keep_list_that_cannot_be_used_refuses_everything(self, project, gates, says):
        cleanup.show(project)
        _yes(project)
        (project / "gates.json").write_text(gates)

        done, message = cleanup.delete(project)

        assert not done and says in message and says in cleanup.show(project)
        assert all((project / name).is_file() for name in DELETED)

    def test_in_a_project_with_no_commit_yet_every_file_is_said_to_be_gone_for_good(self, tmp_path):
        shop = tmp_path / "shop"
        shop.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=shop, check=True)
        (shop / "staged.md").write_text("one\n")
        subprocess.run(["git", "add", "-A"], cwd=shop, check=True)
        (shop / "staged.md").write_text("one\ntwo\n")

        printed = cleanup.show(shop)

        assert "staged.md   (has changes that are not committed: those are gone for good)" in printed and "0 are in git" in printed


class TestTheSkillSaysIt:
    def test_it_is_optional_shown_first_and_never_the_agents_own_call(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()
        section = text[text.index("## Clean-up (optional, the user's choice)"):]

        assert "every `.md` file in the project except `project-state.md`, `README.md`, `CLAUDE.md`, `AGENTS.md`" in section
        assert "atk.py pilot-assist cleanup" in section and "Never pass `--yes` on your own, never when nobody is there to answer" in section
        assert '"cleanup_keep"' in section
