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

    @pytest.mark.parametrize("name", [
        "src/LoginController.java", "src/AuthService.ts", "src/SecurityConfig.java", "src/PasswordReset.java",
        "src/UserModel.kt", "app/authMiddleware.js", "src/jwtUtils.ts", "src/OAuth2Client.java",
        "db/V7__add_refunds.kts", "alembic/versions/a1b2_refunds.py", "db/changelog/007-refunds.xml",
    ])
    def test_a_sensitive_word_inside_a_joined_name_or_a_migration_layout_is_sensitive(self, project, name):
        assert slabs.why_not_cheap(project, _slab("refunds", [name])) == [
            f"it touches security, login, the data model or migrations ({name})"
        ]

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

    def test_a_slab_that_depends_on_a_later_slab_or_one_that_is_not_in_the_plan_schedules_nothing(self, project):
        _plan(project, _slab("tax labels", ["cart/tax_labels.py"], depends_on=["round totals"]), TOTALS)
        later = slabs.schedule(project)
        _plan(project, TOTALS, _slab("tax labels", ["cart/tax_labels.py"], depends_on=["round total"]))
        unknown = slabs.schedule(project)

        assert later["steps"] == [] and later["problem"] == (
            ".scratch/execution-plan.json: tax labels depends on round totals, which comes after it in the plan; put it first"
        )
        assert unknown["steps"] == [] and unknown["problem"] == (
            ".scratch/execution-plan.json: tax labels depends on round total, which is not a slab of the plan"
        )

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

        assert found == {"merged": ["round totals", "upper-case labels"], "stopped": "", "waiting": []}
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

    def test_a_rename_onto_a_listed_file_is_refused_and_the_renamed_file_stays(self, project):
        _plan(project, TOTALS)
        place = self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return 0\n"})
        (place / "tests").mkdir()
        _git(place, "mv", "cart/labels.py", "tests/test_total.py")
        _git(place, "commit", "-q", "-m", "rename")

        found = slabs.merge(project)

        assert found["merged"] == [] and "changed files that are not on the slab's list (cart/labels.py)" in found["stopped"]
        assert (project / "cart" / "labels.py").is_file()

    def test_a_merge_git_refuses_for_another_reason_is_not_called_a_conflict_and_keeps_the_slab(self, project):
        _plan(project, TOTALS)
        self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return round(sum(lines), 2)\n"})
        (project / "cart" / "total.py").write_text("def total(lines):\n    return sum(lines)  # being edited\n")

        found = slabs.merge(project)

        assert found["merged"] == [] and "conflicts" not in found["stopped"] and "slabs return" not in found["stopped"]
        assert found["stopped"].startswith("round totals: git would not merge its branch (")
        assert "the slab's work is kept on its branch" in found["stopped"]
        assert "being edited" in (project / "cart" / "total.py").read_text()
        assert "pilot-assist-slab/round-totals" in _git(project, "branch", "--list")

    def test_a_slab_with_no_commit_yet_waits_and_does_not_hold_up_the_finished_ones(self, project):
        _plan(project, TOTALS, LABELS)
        assert slabs.start(project, "round totals")[0]
        self._build(project, "upper-case labels", {"cart/labels.py": "def label(item):\n    return item.upper()\n"})

        found = slabs.merge(project)

        assert found == {"merged": ["upper-case labels"], "stopped": "", "waiting": ["round totals"]}
        assert "item.upper()" in (project / "cart" / "labels.py").read_text()

    def test_a_worktree_folder_deleted_by_hand_leaves_no_branch_behind(self, project):
        import shutil

        _plan(project, TOTALS)
        place = self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return round(sum(lines), 2)\n"})
        shutil.rmtree(place)

        assert slabs.merge(project)["merged"] == ["round totals"]
        assert "pilot-assist-slab" not in _git(project, "branch", "--list")
        assert slabs.merge(project) == {"merged": [], "stopped": "", "waiting": []}

    def test_a_project_in_a_subfolder_of_its_repository_can_merge_a_slab(self, tmp_path):
        repo = tmp_path / "company"
        project = repo / "shop"
        (project / "cart").mkdir(parents=True)
        (project / "cart" / "total.py").write_text("def total(lines):\n    return sum(lines)\n")
        (repo / ".gitignore").write_text(".scratch/\n.session/\n")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "start")
        (project / ".scratch").mkdir()
        start_run(project, "shop work", "prompt")
        _plan(project, TOTALS)
        done, place = slabs.start(project, "round totals")
        assert done, place
        (project / place / "shop" / "cart" / "total.py").write_text("def total(lines):\n    return round(sum(lines), 2)\n")
        _git(project / place, "commit", "-q", "-am", "round")

        assert slabs.merge(project)["merged"] == ["round totals"]
        assert "round(sum(lines), 2)" in (project / "cart" / "total.py").read_text()

    def test_lines_a_merged_slab_added_are_still_checked_at_precommit(self, project):
        import pilot_assist_code_check as code_check

        _plan(project, TOTALS)
        self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return eval(lines)\n"})
        assert slabs.merge(project)["merged"] == ["round totals"]

        assert code_check.added_lines(project) == {"cart/total.py": {2: "    return eval(lines)"}}
        findings, _notes = code_check.check_project(project)
        assert [finding[:2] for finding in findings] == [("cart/total.py", 2)]

    def test_a_slab_still_being_built_waits_and_its_half_done_work_is_not_merged(self, project):
        _plan(project, TOTALS)
        place = self._build(project, "round totals", {"cart/total.py": "def total(lines):\n    return round(sum(lines), 2)\n"})
        (place / "cart" / "total.py").write_text("half done\n")

        assert slabs.merge(project) == {"merged": [], "stopped": "", "waiting": ["round totals"]}
        assert (project / "cart" / "total.py").read_text() == "def total(lines):\n    return sum(lines)\n"

    def test_finish_commits_the_slabs_work_so_the_agent_never_runs_git_commit(self, project, capsys):
        _plan(project, TOTALS)
        done, place = slabs.start(project, "round totals")
        assert done, place
        (project / place / "cart" / "total.py").write_text("def total(lines):\n    return round(sum(lines), 2)\n")
        (project / place / "tests").mkdir()
        (project / place / "tests" / "test_total.py").write_text("def test_total():\n    assert True\n")

        assert atk.main(["--project", str(project), "pilot-assist", "slabs", "finish", "--slab", "round totals"]) == 0
        assert "round totals is committed in its worktree (2 files)" in capsys.readouterr().out
        assert _git(project / place, "status", "--porcelain") == ""
        assert slabs.merge(project)["merged"] == ["round totals"]
        assert (project / "tests" / "test_total.py").is_file()

    def test_finish_with_nothing_changed_says_so(self, project):
        _plan(project, TOTALS)
        assert slabs.start(project, "round totals")[0]

        assert slabs.finish(project, "round totals") == (False, "round totals: nothing was changed in its worktree")
        assert slabs.finish(project, "upper-case labels") == (False, "the plan has no slab called upper-case labels")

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


class TestTheSecondWord:
    @pytest.mark.parametrize("words, allowed", [
        (["learn", "check"], "note, explain, stale"),
        (["exam", "merge"], "check, status, clear"),
        (["slabs", "note"], "plan, start, finish, merge, return"),
        (["review", "merge"], "no second word"),
    ])
    def test_a_second_word_that_belongs_to_another_action_is_refused(self, project, capsys, words, allowed):
        assert atk.main(["--project", str(project), "pilot-assist", *words]) == 1
        assert f"`{words[0]}` takes {allowed}" in capsys.readouterr().out


class TestTheSkillsSayIt:
    def test_pilot_assist_limits_it_to_implementation_the_cheapest_model_and_five(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()

        assert "## Parallel cheap slabs" in text and "never in architecture, review, evaluation or planning" in text
        assert "cheapest model" in text and "at most 5" in text and "one slab at a time" in text

    def test_the_plan_schema_shows_the_fields_the_script_reads(self):
        text = (ROOT / "skills" / "implementation" / "modules" / "workflow.md").read_text()

        assert '"new_public_interface": false' in text and '"depends_on": []' in text
