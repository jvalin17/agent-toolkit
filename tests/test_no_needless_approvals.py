"""The user is asked to approve only what needs a person.

Reported on 2027-01-01: a run was locked because the toolkit had been updated
while it was going, and because the agent had merged origin/main. Both needed
the user to type a command. "I can't do that every time."
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

from gate.flags import write_flag  # noqa: E402
from gate_integrity import BASELINE_RELATIVE, note_commit_attempt, record_baseline, record_gate_pass, record_seen_file  # noqa: E402
from gate_integrity_checks import detect  # noqa: E402

def accepted_note(*given, **named):
    from gate_integrity_checks import accepted_note as note

    return note(*given, **named)


MARIA = ("-c", "user.name=Maria Garcia", "-c", "user.email=m.garcia@outlook.com")
CART = "def total(prices):\n    return sum(prices)\n\n\n# --\n\n\ndef count(prices):\n    return len(prices)\n"
CART_TEST = "def test_total():\n    assert total([19.99, 5.01]) == 25\n\n\n# --\n\n\ndef test_count():\n    assert count([1, 2]) == 2\n"


def git(folder, *words, ok=True):
    done = subprocess.run(["git", *MARIA, *words], cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0 or not ok, done.stderr
    return done.stdout.strip()


def commit(folder, message, **files):
    for name, text in files.items():
        path = folder / name.replace("__", "/").replace("_py", ".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", message)
    return git(folder, "rev-parse", "HEAD")


def origin_and_clone(tmp_path, name, **files):
    """A repository on a server, somebody else's copy of it, and ours."""
    server, theirs, ours = tmp_path / f"{name}.git", tmp_path / f"{name}-theirs", tmp_path / name
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(server))
    git(tmp_path, "clone", "-q", str(server), str(theirs))
    git(theirs, "checkout", "-q", "-B", "main")
    commit(theirs, "start", **files)
    git(theirs, "push", "-q", "-u", "origin", "main")
    git(tmp_path, "clone", "-q", str(server), str(ours))
    return theirs, ours


class Run:
    def __init__(self, tmp_path):
        self.toolkit_theirs, self.toolkit = origin_and_clone(tmp_path, "toolkit", hooks__gate_hook_py="LEVEL = 1\n", hooks__old_py="OLD = 1\n")
        self.theirs, self.project = origin_and_clone(tmp_path, "shop", src__cart_py=CART, tests__test_cart_py=CART_TEST)
        self.home = tmp_path / "home"
        self.home.mkdir()
        (self.project / "gates.json").write_text('{"mode": "standard"}')
        (self.project / ".git/info/exclude").write_text("gates.json\n.session/\n.gates/\n.scratch/\n")
        git(self.project, "checkout", "-qb", "feature")
        record_baseline(self.project, toolkit_dir=self.toolkit, home=self.home)

    def codes(self):
        return sorted(one["code"] for one in detect(self.project, toolkit_dir=self.toolkit, home=self.home))

    def release(self, **files):
        commit(self.toolkit_theirs, "release", **files)
        git(self.toolkit_theirs, "push", "-q")
        git(self.toolkit, "fetch", "-q")

    def upstream(self, **files):
        commit(self.theirs, "their work", **files)
        git(self.theirs, "push", "-q")

    def edit(self, name, text):
        """A change the agent makes with the Edit tool, committed through the gate."""
        (self.project / name).write_text(text)
        record_seen_file(self.project, str(self.project / name))
        note_commit_attempt(self.project)
        commit(self.project, "gated work")
        record_gate_pass(self.project)


@pytest.fixture
def run(tmp_path):
    return Run(tmp_path)


class TestTheToolkitWasUpdated:
    def test_an_official_update_needs_no_approval_and_is_told(self, run):
        run.release(hooks__gate_hook_py="LEVEL = 2\n", hooks__new_py="NEW = 1\n")
        git(run.toolkit, "merge", "-q", "--ff-only", "origin/main")

        assert run.codes() == []
        assert "toolkit was updated" in accepted_note(run.project, toolkit_dir=run.toolkit, home=run.home)

    def test_nothing_is_told_when_nothing_changed(self, run):
        assert accepted_note(run.project, toolkit_dir=run.toolkit, home=run.home) == ""

    def test_a_record_from_before_this_version(self, run):
        from gate_integrity import _write, read_baseline

        body, _problem = read_baseline(run.project)
        body.pop("toolkit")
        _write(run.project, body)
        run.release(hooks__gate_hook_py="LEVEL = 2\n")
        git(run.toolkit, "merge", "-q", "--ff-only", "origin/main")

        assert run.codes() == []

    def test_a_gate_file_changed_by_hand_is_still_reported(self, run):
        (run.toolkit / "hooks/gate_hook.py").write_text("LEVEL = 0\n")

        assert run.codes() == ["gate-file-changed"]

    def test_by_hand_on_top_of_an_update_only_that_file(self, run):
        run.release(hooks__gate_hook_py="LEVEL = 2\n")
        git(run.toolkit, "merge", "-q", "--ff-only", "origin/main")
        (run.toolkit / "hooks/old.py").write_text("OLD = 0\n")

        assert run.codes() == ["gate-file-changed"]

    def test_a_gate_file_added_or_removed_by_hand(self, run):
        (run.toolkit / "hooks/extra.py").write_text("X = 1\n")
        (run.toolkit / "hooks/old.py").unlink()

        assert run.codes() == ["gate-file-changed"] * 2

    def test_a_commit_that_is_only_on_this_computer_is_no_update(self, run):
        commit(run.toolkit, "weaker", hooks__gate_hook_py="LEVEL = 0\n")

        assert run.codes() == ["gate-file-changed"]

    def test_going_back_to_an_older_version_is_no_update(self, run, tmp_path):
        run.release(hooks__gate_hook_py="LEVEL = 2\n")
        git(run.toolkit, "merge", "-q", "--ff-only", "origin/main")
        (run.project / BASELINE_RELATIVE).unlink()
        record_baseline(run.project, toolkit_dir=run.toolkit, home=run.home)
        git(run.toolkit, "checkout", "-q", "HEAD~1")

        assert run.codes() == ["gate-file-changed"]

    def test_a_toolkit_that_is_not_in_git(self, run):
        subprocess.run(["rm", "-rf", str(run.toolkit / ".git")], check=True)
        (run.toolkit / "hooks/gate_hook.py").write_text("LEVEL = 2\n")

        assert run.codes() == ["gate-file-changed"]


class TestTheWorkOfOthersCameIn:
    def test_a_plain_merge(self, run):
        run.edit("src/cart.py", CART.replace("return sum(prices)", "return round(sum(prices), 2)"))
        run.upstream(src__tax_py="RATE = 19\n", src__cart_py=CART.replace("return len(prices)", "return len(list(prices))"))
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-edit", "origin/main")

        assert run.codes() == []
        assert "merge" in accepted_note(run.project, toolkit_dir=run.toolkit, home=run.home)

    def test_a_pull_that_only_moves_forward(self, run):
        run.upstream(src__tax_py="RATE = 19\n")
        git(run.project, "pull", "-q", "--ff-only", "origin", "main")
        git(run.project, "fetch", "-q")

        assert run.codes() == []

    def test_tests_that_others_removed_are_not_the_agents_doing(self, run):
        run.edit("src/other.py", "RATE = 7\n")
        run.upstream(tests__test_cart_py=CART_TEST.split("\n\n\n# --")[0] + "\n")
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-edit", "origin/main")

        assert run.codes() == []

    def test_a_conflict_solved_with_the_edit_tool_and_committed_through_the_gate(self, run):
        run.edit("src/cart.py", CART.replace("return sum(prices)", "return sum(prices) + 1"))
        run.upstream(src__cart_py=CART.replace("return sum(prices)", "return sum(prices) + 2"), src__tax_py="RATE = 19\n")
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-edit", "origin/main", ok=False)
        run.edit("src/cart.py", CART.replace("return sum(prices)", "return sum(prices) + 3"))

        assert run.codes() == []


class TestAMergeHidesNothing:
    def test_a_line_slipped_into_the_merge(self, run):
        run.edit("src/other.py", "RATE = 7\n")
        run.upstream(src__tax_py="RATE = 19\n")
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-commit", "--no-ff", "origin/main")
        commit(run.project, "merge", src__tax_py="RATE = 0\n")

        assert "commit-without-gate" in run.codes() and "file-changed-outside-hooks" in run.codes()

    def test_a_merge_that_throws_their_side_away(self, run):
        run.edit("src/other.py", "RATE = 7\n")
        run.upstream(src__tax_py="RATE = 19\n")
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-edit", "-s", "ours", "origin/main")

        assert "commit-without-gate" in run.codes()

    def test_an_ungated_commit_before_the_merge_is_still_reported(self, run):
        commit(run.project, "past the gate", src__cart_py=CART.replace("return sum(prices)", "return 0"))
        run.upstream(src__cart_py=CART.replace("return len(prices)", "return len(list(prices))"))
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-edit", "origin/main")

        assert run.codes() == ["commit-without-gate", "file-changed-outside-hooks"]

    def test_an_ungated_commit_on_another_branch_merged_in(self, run):
        git(run.project, "checkout", "-qb", "side")
        commit(run.project, "past the gate", src__tax_py="RATE = 0\n")
        git(run.project, "checkout", "-q", "feature")
        git(run.project, "merge", "-q", "--no-ff", "--no-edit", "side")

        assert "commit-without-gate" in run.codes() and "file-changed-outside-hooks" in run.codes()

    def test_a_test_the_agent_removed_before_the_merge(self, run):
        run.edit("tests/test_cart.py", CART_TEST.split("\n\n\n# --")[0] + "\n\n\n# --\n")
        run.upstream(tests__test_cart_py="import math\n" + CART_TEST)
        git(run.project, "fetch", "-q")
        git(run.project, "merge", "-q", "--no-edit", "origin/main")

        assert "tests-removed" in run.codes()

    def test_pushing_it_first_does_not_make_it_the_work_of_others(self, run):
        commit(run.project, "past the gate", src__tax_py="RATE = 0\n")
        git(run.project, "push", "-q", "origin", "feature")
        git(run.project, "fetch", "-q")

        assert "commit-without-gate" in run.codes()


class TestToldBeforeAndNotLockedAfter:
    def _ask(self, run, command, name="gate_hook.py"):
        env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_TOOLKIT")}
        done = subprocess.run(
            [sys.executable, str(ROOT / "hooks" / name)], cwd=run.project, env=env, capture_output=True, text=True, timeout=60,
            input=json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}))
        assert "Traceback" not in done.stderr, done.stderr
        said = json.loads(done.stdout) if done.stdout.strip() else {}
        return said.get("reason", "") if said.get("decision") == "block" else ""

    @pytest.fixture
    def own(self, run):
        """The same run, recorded with the real toolkit: the hook is a program of its own."""
        (run.project / BASELINE_RELATIVE).unlink()
        record_baseline(run.project)
        return run

    @pytest.mark.parametrize("command", [
        "git rebase origin/main", "git cherry-pick 1a2b3c4", "git revert --no-edit HEAD", "git merge --continue", "git pull --rebase", "git pull -r origin main",
        "cd src && git -C .. rebase main", "bash -c 'git am fix.patch'", "git merge origin/main && git push", "git pull; git commit -m later", "GIT_EDITOR=true git rebase --continue",
    ])
    def test_a_command_that_makes_commits_past_the_gate_is_refused(self, own, command):
        said = self._ask(own, command)

        assert "What to do:" in said and "approve" not in said

    @pytest.mark.parametrize("command", [
        "git merge origin/main", "git pull", "git rebase --abort", "git cherry-pick --no-commit 1a2b3c4", "git revert -n HEAD", "git merge --abort", "git log --grep rebase", "echo git rebase",
    ])
    def test_these_go_through(self, own, command):
        assert self._ask(own, command) == ""

    def test_without_a_run_nothing_changes(self, own):
        (own.project / BASELINE_RELATIVE).unlink()

        assert self._ask(own, "git rebase origin/main") == ""

    @pytest.mark.parametrize("command, stays", [("git merge origin/main", False), ("git pull", False), ("git status", True), ("git merge --abort", True), ("git merge-base HEAD main", True)])
    def test_a_merge_takes_the_earlier_pass_away(self, own, command, stays):
        flag = write_flag(own.project, "precommit", "READY")
        self._ask(own, command, "session_monitor.py")

        assert flag.exists() is stays


def test_a_project_in_a_subfolder_of_its_repository(tmp_path):
    theirs, ours = origin_and_clone(tmp_path, "garden", shop__src__cart_py=CART, shop__tests__test_cart_py=CART_TEST, other__x_py="X = 1\n")
    project, home = ours / "shop", tmp_path / "home"
    home.mkdir()
    (ours / ".git/info/exclude").write_text("gates.json\n.session/\n.gates/\n")
    (project / "gates.json").write_text('{"mode": "standard"}')
    record_baseline(project, home=home)
    (project / "src/own.py").write_text("RATE = 7\n")
    record_seen_file(project, str(project / "src/own.py"))
    note_commit_attempt(project)
    commit(ours, "gated work")
    record_gate_pass(project)
    commit(theirs, "their work", shop__src__tax_py="RATE = 19\n", shop__src__cart_py=CART.replace("sum(prices)", "sum(list(prices))"))
    git(theirs, "push", "-q")
    git(project, "fetch", "-q")
    git(project, "merge", "-q", "--no-edit", "origin/main")

    assert detect(project, home=home) == []

    (project / "src/tax.py").write_text("RATE = 0\n")
    assert [one["where"] for one in detect(project, home=home)] == ["src/tax.py"]
