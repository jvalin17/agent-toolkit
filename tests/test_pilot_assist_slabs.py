"""Parallel cheap slabs: a script decides which slabs may be built side by side, and merges them back."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import atk  # noqa: E402
import pilot_assist_slabs as slabs  # noqa: E402
from pilot_assist_record import start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")


def _git(folder, *args):
    return subprocess.run([*GIT, *args], cwd=str(folder), check=True, capture_output=True, text=True).stdout


def _slab(name, files, **more):
    slab = {"name": name, "build_role": "backend", "review_roles": ["qa"], "skills": ["precommit"], "requirements": ["REQ-1"],
            "files": files, "new_public_interface": False}
    slab.update(more)
    return slab


def _plan(project, *entries):
    (project / ".scratch" / "execution-plan.json").write_text(json.dumps({"feature": "shop", "slabs": list(entries)}))


@pytest.fixture
def project(tmp_path):
    """A committed shop with an open run."""
    project = tmp_path / "shop"
    (project / "cart").mkdir(parents=True)
    (project / "cart" / "total.py").write_text("def total(lines):\n    return sum(lines)\n")
    (project / "cart" / "labels.py").write_text("def label(item):\n    return item.title()\n")
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "start")
    (project / ".scratch").mkdir()
    start_run(project, "shop work", "prompt")
    return project


TOTALS = _slab("round totals", ["cart/total.py", "tests/test_total.py"])
LABELS = _slab("upper-case labels", ["cart/labels.py", "tests/test_labels.py"])


class TestWhichSlabsAreCheap:
    def test_a_slab_with_exact_files_no_new_interface_and_nothing_sensitive_is_cheap(self, project):
        assert slabs.why_not_cheap(project, TOTALS) == []

    @pytest.mark.parametrize("change, reason", [
        ({"files": None}, "it does not list its exact files"),
        ({"files": []}, "it does not list its exact files"),
        ({"files": ["cart/"]}, "it names a folder or a pattern, not exact files (cart/)"),
        ({"files": ["cart/*.py"]}, "it names a folder or a pattern, not exact files (cart/*.py)"),
        ({"files": ["cart"]}, "it names a folder or a pattern, not exact files (cart)"),
        ({"files": ["../other/total.py"]}, "it names a file outside the project"),
        ({"new_public_interface": True}, 'it does not say "new_public_interface": false'),
        ({"new_public_interface": None}, 'it does not say "new_public_interface": false'),
        ({"files": ["cart/auth.py"]}, "it touches security, login, the data model or migrations (cart/auth.py)"),
        ({"files": ["db/migrations/0007_refunds.py"]}, "it touches security, login, the data model or migrations (db/migrations/0007_refunds.py)"),
        ({"files": ["cart/models.py"]}, "it touches security, login, the data model or migrations (cart/models.py)"),
        ({"files": ["db/schema.sql"]}, "it touches security, login, the data model or migrations (db/schema.sql)"),
    ])
    def test_anything_else_is_for_the_main_implementer_and_says_why(self, project, change, reason):
        assert slabs.why_not_cheap(project, dict(TOTALS, **change)) == [reason]

    def test_a_file_that_only_sounds_like_a_sensitive_word_is_not_sensitive(self, project):
        assert slabs.why_not_cheap(project, _slab("authors page", ["web/authors.py", "web/remodel.py", "web/rolex.py"])) == []


class TestTheSchedule:
    def test_slabs_that_share_no_file_run_together_on_the_cheapest_model(self, project):
        _plan(project, TOTALS, LABELS)

        found = slabs.schedule(project)

        assert [(step["kind"], step["model"], step["slabs"]) for step in found["steps"]] == [
            ("parallel", "cheapest", ["round totals", "upper-case labels"])
        ]

    def test_slabs_that_share_a_file_or_depend_on_each_other_do_not_run_together(self, project):
        _plan(
            project, TOTALS, _slab("tax on totals", ["cart/total.py"]),
            _slab("tax labels", ["cart/tax_labels.py"], depends_on=["tax on totals"]),
        )

        assert [step["slabs"] for step in slabs.schedule(project)["steps"]] == [["round totals"], ["tax on totals"], ["tax labels"]]

    def test_no_more_than_five_at_a_time(self, project):
        _plan(project, *[_slab(f"page {number}", [f"web/page{number}.py"]) for number in range(1, 8)])

        assert [len(step["slabs"]) for step in slabs.schedule(project)["steps"]] == [5, 2]

    def test_a_slab_for_the_main_implementer_keeps_its_place_in_the_plan_and_says_why(self, project):
        _plan(project, TOTALS, _slab("login check", ["cart/auth.py"]), LABELS)

        steps = slabs.schedule(project)["steps"]

        assert [(step["kind"], step["slabs"]) for step in steps] == [
            ("parallel", ["round totals"]), ("main", ["login check"]), ("parallel", ["upper-case labels"]),
        ]
        assert steps[1]["why"] == ["it touches security, login, the data model or migrations (cart/auth.py)"]

    def test_every_step_and_the_whole_plan_carry_a_token_estimate_from_file_sizes(self, project):
        (project / "cart" / "total.py").write_text("x = 1\n" * 2000)  # 12000 bytes
        _plan(project, TOTALS, LABELS)

        found = slabs.schedule(project)

        labels = 3 * (project / "cart" / "labels.py").stat().st_size // 4
        # each slab: 4000 to start + 3 * bytes / 4 for a file that is there + 1500 for a file that is new
        assert found["steps"][0]["estimated_tokens"] == (4000 + 9000 + 1500) + (4000 + labels + 1500)
        assert 0 < labels < 100
        assert found["estimated_tokens"] == found["steps"][0]["estimated_tokens"]

    def test_a_plan_that_cannot_be_used_is_said_and_schedules_nothing(self, project, capsys):
        (project / ".scratch" / "execution-plan.json").write_text("{not json")

        assert atk.main(["--project", str(project), "pilot-assist", "slabs", "plan"]) == 1
        assert ".scratch/execution-plan.json cannot be read as JSON" in capsys.readouterr().out


class TestWorktreesAndMerging:
    def _build(self, project, name, files):
        """What a cheap agent does: change the files in the slab's worktree and commit there."""
        done, place = slabs.start(project, name)
        assert done, place
        for relative, content in files.items():
            target = project / place / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        _git(project / place, "add", "-A")
        _git(project / place, "commit", "-q", "-m", name)
        return project / place

    def test_each_cheap_slab_gets_its_own_worktree_and_branch(self, project):
        _plan(project, TOTALS, LABELS)

        assert slabs.start(project, "round totals") == (True, ".scratch/pilot-assist/slabs/round-totals")
        assert slabs.start(project, "upper-case labels") == (True, ".scratch/pilot-assist/slabs/upper-case-labels")
        assert "pilot-assist-slab/round-totals" in _git(project, "branch", "--list")
        assert (project / ".scratch" / "pilot-assist" / "slabs" / "round-totals" / "cart" / "total.py").is_file()

    def test_a_slab_for_the_main_implementer_gets_no_worktree(self, project):
        _plan(project, _slab("login check", ["cart/auth.py"]))

        done, message = slabs.start(project, "login check")

        assert not done and message.startswith("login check is for the main implementer: it touches security")

    def test_finished_slabs_are_merged_in_plan_order_and_their_worktrees_removed(self, project):
        _plan(project, TOTALS, LABELS)
        self._build(project, "upper-case labels", {"cart/labels.py": "def label(item):\n    return item.upper()\n"})
        self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return round(sum(lines), 2)\n"})

        found = slabs.merge(project)

        assert found == {"merged": ["round totals", "upper-case labels"], "stopped": ""}
        assert "round(sum(lines), 2)" in (project / "cart" / "total.py").read_text()
        assert "item.upper()" in (project / "cart" / "labels.py").read_text()
        assert not (project / ".scratch" / "pilot-assist" / "slabs" / "round-totals").exists()
        assert "pilot-assist-slab" not in _git(project, "branch", "--list")

    def test_a_branch_that_changed_a_file_off_its_list_is_refused_and_nothing_is_merged(self, project):
        _plan(project, TOTALS)
        self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return 0\n", "cart/labels.py": "BROKEN = True\n"})

        found = slabs.merge(project)

        assert found["merged"] == [] and "changed files that are not on the slab's list (cart/labels.py)" in found["stopped"]
        assert (project / "cart" / "labels.py").read_text() == "def label(item):\n    return item.title()\n"

    def test_a_conflict_stops_the_merging_and_leaves_the_project_as_it_was(self, project):
        _plan(project, TOTALS)
        self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return round(sum(lines), 2)\n"})
        (project / "cart" / "total.py").write_text("def total(lines):\n    return float(sum(lines))\n")
        _git(project, "commit", "-q", "-am", "main implementer changed the same line")

        found = slabs.merge(project)

        assert found["merged"] == [] and "conflicts with what is already merged; nothing was changed" in found["stopped"]
        assert (project / "cart" / "total.py").read_text() == "def total(lines):\n    return float(sum(lines))\n"
        assert _git(project, "status", "--porcelain") == ""

    def test_work_left_uncommitted_in_a_worktree_stops_the_merge(self, project):
        _plan(project, TOTALS)
        place = self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return round(sum(lines), 2)\n"})
        (place / "cart" / "total.py").write_text("half done\n")

        assert "has work that is not committed" in slabs.merge(project)["stopped"]

    def test_a_slab_whose_tests_failed_goes_back_for_good(self, project, capsys):
        _plan(project, TOTALS, LABELS)
        self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return 'wrong'\n"})

        assert atk.main(["--project", str(project), "pilot-assist", "slabs", "return", "--slab", "round totals"]) == 0
        capsys.readouterr()

        assert not (project / ".scratch" / "pilot-assist" / "slabs" / "round-totals").exists()
        steps = slabs.schedule(project)["steps"]
        assert (steps[0]["kind"], steps[0]["slabs"], steps[0]["why"]) == ("main", ["round totals"], ["a cheap agent already failed its tests on it"])
        done, message = slabs.start(project, "round totals")
        assert not done and "a cheap agent already failed its tests on it" in message
        assert (project / "cart" / "total.py").read_text() == "def total(lines):\n    return sum(lines)\n"


class TestTheSkillsSayIt:
    def test_pilot_assist_limits_it_to_implementation_the_cheapest_model_and_five(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "## Parallel cheap slabs" in text and "never in architecture, review, evaluation or planning" in text
        assert "cheapest model" in text and "at most 5" in text and "one slab at a time" in text

    def test_the_plan_schema_shows_the_fields_the_script_reads(self):
        text = (ROOT / "skills" / "implementation" / "modules" / "workflow.md").read_text()

        assert '"new_public_interface": false' in text and '"depends_on": []' in text
