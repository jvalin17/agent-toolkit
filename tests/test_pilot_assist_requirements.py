"""The requirement list of a /pilot-assist run, compared with the tests at precommit.

Every requirement on the list needs a test that carries its ID. One with no such test blocks
precommit and is named in the block. An ID the agent takes off its list is not forgotten: the
hooks' own copy marks it removed and the report shows it.
"""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import finalize_checks as fc
import finalize_report as fr
import pilot_assist_requirements as requirements
from finalize_checks import CheckResult
from next_steps import FALLBACK, specific_step, with_next_step
from pilot_assist_record import close_run, read_record, record_skill, start_run
from pilot_assist_requirements import (
    AGENT_LIST_RELATIVE, KEPT_LIST_RELATIVE, checked_at_precommit, compare, find_tests, precommit_reasons,
    read_agent_list, read_kept, sync,
)
from skill_pull import run_function

GIT_IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")
TASK = "add CSV export to the invoices page"
INVOICE_REQUIREMENTS = [
    {"id": "REQ-1", "text": "Export the invoices on screen as a CSV file"},
    {"id": "REQ-2", "text": "Totals in the file use two decimal places"},
    {"id": "REQ-12", "text": "An empty list exports a file with only the header row"},
]
PRECOMMIT_FINDINGS = {
    "skill": "precommit",
    "slug": "invoice-export",
    "instructions": {"addressed": 1, "total": 1, "items": []},
    "rules": {"violations": 0, "items": []},
    "readme": {"passed": True, "details": "12 claims validated"},
    "tests_meaningful": {"result": "verified", "evidence": "asserts outcomes"},
    "app_verification": {"status": "done", "notes": "smoke OK"},
    "summary": "All clear.",
}
INVOICES_SOURCE = '''def export_csv(rows):
    lines = ["id,total"] + [f"{row['id']},{row['total']:.2f}" for row in rows]
    return "\\n".join(lines)
'''
# The exam uses the export from outside: it starts a new Python, calls it and reads what was printed.
EXAM_FOR_THE_EXPORT = '''import json
import subprocess
import sys

CALL = "import json, sys, invoices; print(invoices.export_csv(json.loads(sys.argv[1])))"


def _export(rows):
    return subprocess.run([sys.executable, "-c", CALL, json.dumps(rows)], capture_output=True, text=True)


def test_one_row_per_invoice():
    assert _export([{"id": 7, "total": 12.5}, {"id": 8, "total": 3}]).stdout.splitlines() == ["id,total", "7,12.50", "8,3.00"]


def test_totals_keep_two_decimals():
    assert _export([{"id": 8, "total": 3}]).stdout.strip().endswith("8,3.00")


def test_an_empty_list_gives_the_header_only():
    assert _export([]).stdout.splitlines() == ["id,total"]


def test_an_invoice_without_a_total_is_refused():
    done = _export([{"id": 9}])
    assert done.returncode != 0 and "KeyError" in done.stderr
'''
TESTS_FOR_ONE_AND_TWO = '''import invoices


def test_export_writes_one_row_per_invoice():
    # REQ-1
    assert invoices.export_csv([{"id": 7, "total": 12.5}]).splitlines()[1] == "7,12.50"


# REQ-2: totals keep two decimals
def test_totals_have_two_decimals():
    assert invoices.export_csv([{"id": 7, "total": 3}]).endswith("3.00")
'''


def _git(project: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "gates.json").write_text(json.dumps(
        {"gate_mode": "legacy", "mode": "guarded", "test_command": "true", "lint_command": "true", "pilot_assist_learning": False}))
    (root / ".gitignore").write_text(".session/\n.gates/\n.scratch/\nreports/\n")
    (root / "src" / "invoices.py").write_text("def export_csv(rows):\n    return ''\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, *GIT_IDENTITY, "commit", "-q", "-m", "start")
    monkeypatch.chdir(root)
    return root


def _write_list(project: Path, rows=None, feature: str = "invoice-export") -> Path:
    path = project / AGENT_LIST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"feature": feature, "requirements": INVOICE_REQUIREMENTS if rows is None else rows}))
    return path


def _write_tests(project: Path, body: str = TESTS_FOR_ONE_AND_TWO, name: str = "tests/test_invoices.py", add: bool = True) -> None:
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    if add and (project / ".git").exists():
        subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)


class TestTheAgentsList:
    def test_a_good_list_is_read(self, project):
        _write_list(project)

        listed, feature, problem = read_agent_list(project)

        assert problem == "" and feature == "invoice-export"
        assert listed == {row["id"]: row["text"] for row in INVOICE_REQUIREMENTS}

    def test_no_file_is_no_list_and_no_problem(self, project):
        assert read_agent_list(project) == (None, "", "")

    @pytest.mark.parametrize("content, said", [
        ("{not json", "cannot be read as JSON"),
        ('["REQ-1"]', 'must be an object with a "requirements" list'),
        ('{"requirements": {"REQ-1": "x"}}', 'must be an object with a "requirements" list'),
        ('{"requirements": [{"id": "req-1", "text": "lower case"}]}', "requirement 1 has no usable id"),
        ('{"requirements": [{"id": "REQ-1", "text": "ok"}, {"text": "no id"}]}', "requirement 2 has no usable id"),
        ('{"requirements": [{"id": "REQ-1/../x", "text": "path"}]}', "requirement 1 has no usable id"),
        ('{"requirements": [{"id": "UTF-8", "text": "a word that is already in the tests"}]}', "requirement 1 has no usable id"),
        ('{"requirements": [{"id": "SHA-256", "text": "same"}]}', "requirement 1 has no usable id"),
        ('{"requirements": [{"id": "REQ-1\\n", "text": "trailing newline"}]}', "requirement 1 has no usable id"),
        ('{"requirements": [{"id": "REQ-", "text": "no number"}]}', "requirement 1 has no usable id"),
        ('{"requirements": [{"id": "REQ-1", "text": "  "}]}', "requirement REQ-1 has no text"),
        ('{"requirements": [{"id": "REQ-1", "text": "a"}, {"id": "REQ-1", "text": "b"}]}', "the id REQ-1 is used twice"),
    ])
    def test_a_list_that_cannot_be_used_says_why(self, project, content, said):
        path = project / AGENT_LIST_RELATIVE
        path.parent.mkdir(parents=True)
        path.write_text(content)

        listed, _feature, problem = read_agent_list(project)

        assert listed is None
        assert said in problem and str(AGENT_LIST_RELATIVE) in problem

    def test_more_than_the_limit_is_refused(self, project):
        _write_list(project, [{"id": f"REQ-{number}", "text": "x"} for number in range(1, 302)])

        assert "lists 301 requirements; the limit is 300" in read_agent_list(project)[2]


class TestTheHooksOwnCopy:
    def test_the_first_sync_keeps_every_requirement_and_records_it(self, project):
        start_run(project, TASK)
        _write_list(project)

        kept, problem = sync(project)

        assert problem == ""
        assert sorted(kept) == ["REQ-1", "REQ-12", "REQ-2"]
        assert all(row["removed_at"] is None for row in kept.values())
        assert read_kept(project) == kept
        added = [entry["id"] for entry in read_record(project) if entry["event"] == "requirement_added"]
        assert added == ["REQ-1", "REQ-2", "REQ-12"]

    def test_an_id_taken_off_the_agents_list_is_marked_removed_not_forgotten(self, project):
        start_run(project, TASK)
        _write_list(project)
        sync(project)

        _write_list(project, INVOICE_REQUIREMENTS[:2])
        kept, _problem = sync(project)

        assert kept["REQ-12"]["removed_at"] is not None
        assert kept["REQ-12"]["text"] == "An empty list exports a file with only the header row"
        assert kept["REQ-1"]["removed_at"] is None
        assert [entry["id"] for entry in read_record(project) if entry["event"] == "requirement_removed"] == ["REQ-12"]

    def test_putting_it_back_restores_it(self, project):
        start_run(project, TASK)
        _write_list(project)
        sync(project)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        sync(project)

        _write_list(project)
        kept, _problem = sync(project)

        assert kept["REQ-12"]["removed_at"] is None

    def test_a_reworded_requirement_keeps_its_first_wording(self, project):
        start_run(project, TASK)
        _write_list(project)
        sync(project)

        _write_list(project, [{"id": "REQ-1", "text": "Export something"}] + INVOICE_REQUIREMENTS[1:])
        kept, _problem = sync(project)
        _write_list(project, [{"id": "REQ-1", "text": "Export anything at all"}] + INVOICE_REQUIREMENTS[1:])
        kept, _problem = sync(project)

        assert kept["REQ-1"]["text"] == "Export anything at all"
        assert kept["REQ-1"]["first_text"] == "Export the invoices on screen as a CSV file"

    def test_deleting_the_agents_file_removes_nothing(self, project):
        start_run(project, TASK)
        path = _write_list(project)
        sync(project)

        path.unlink()
        kept, problem = sync(project)

        assert problem == ""
        assert [key for key, row in kept.items() if row["removed_at"]] == []

    def test_a_broken_agents_file_changes_nothing_and_reports_the_problem(self, project):
        start_run(project, TASK)
        path = _write_list(project)
        sync(project)

        path.write_text('{"requirements": []')
        kept, problem = sync(project)

        assert "cannot be read as JSON" in problem
        assert sorted(key for key, row in kept.items() if not row["removed_at"]) == ["REQ-1", "REQ-12", "REQ-2"]

    def test_emptying_the_list_marks_every_requirement_removed(self, project):
        start_run(project, TASK)
        _write_list(project)
        sync(project)

        _write_list(project, [])

        assert sorted(compare(project)["removed"]) == ["REQ-1", "REQ-12", "REQ-2"]

    def test_a_new_invocation_starts_with_an_empty_copy(self, project):
        start_run(project, TASK)
        _write_list(project)
        sync(project)
        close_run(project, "done")

        start_run(project, "a different piece of work", source="prompt")

        assert not (project / KEPT_LIST_RELATIVE).exists()

    @pytest.mark.parametrize("source", ["skill", "stamp", "plan"])
    def test_the_agent_invoking_the_skill_again_with_another_task_does_not_empty_the_copy(self, project, source):
        """Found in review: only the user's own prompt may replace a run, or re-invoking would wipe the list."""
        start_run(project, TASK)
        _write_list(project)
        sync(project)

        start_run(project, "something else entirely", source=source)
        _write_list(project, [{"id": "REQ-1", "text": "Export the invoices on screen as a CSV file"}])

        assert sorted(compare(project)["removed"]) == ["REQ-12", "REQ-2"]

    def test_the_users_prompt_with_a_new_task_starts_a_new_list(self, project):
        start_run(project, TASK)
        _write_list(project)
        sync(project)

        start_run(project, "add an Excel export", source="prompt")
        _write_list(project, [{"id": "REQ-1", "text": "Export the invoices as an Excel file"}])
        result = compare(project)

        assert result["removed"] == {} and result["changed"] == {}
        assert result["uncovered"] == {"REQ-1": "Export the invoices as an Excel file"}


class TestWhichTestsCarryAnId:
    def test_a_tag_in_the_body_or_just_above_a_test_names_that_test(self, project):
        _write_tests(project)

        found = find_tests(project, ["REQ-1", "REQ-2", "REQ-12"])

        assert found == {
            "REQ-1": ["tests/test_invoices.py::test_export_writes_one_row_per_invoice"],
            "REQ-2": ["tests/test_invoices.py::test_totals_have_two_decimals"],
            "REQ-12": [],
        }

    def test_a_longer_id_does_not_count_for_a_shorter_one(self, project):
        _write_tests(project, "def test_empty_list_has_only_the_header():\n    # REQ-12\n    assert True is not False\n")

        found = find_tests(project, ["REQ-1", "REQ-12"])

        assert found["REQ-1"] == []
        assert found["REQ-12"] == ["tests/test_invoices.py::test_empty_list_has_only_the_header"]

    @pytest.mark.parametrize("body", [
        '"""Covers REQ-1, REQ-2 and REQ-12."""\n\n\ndef test_something():\n    assert 1 + 1 == 2\n',
        "# REQ-1 REQ-2 REQ-12\nimport os\n\n\ndef test_something():\n    assert os.sep\n",
        "def helper():\n    return 'REQ-1'\n\n\ndef test_something():\n    assert helper()\n",
        "COVERED = ['REQ-1']\n\n\n\n\n\n\ndef test_something():\n    assert COVERED\n",
        "class Notes:\n    covered = 'REQ-1'\n\n    def test_something(self):\n        assert self.covered\n",
    ])
    def test_a_tag_outside_any_test_covers_nothing(self, project, body):
        _write_tests(project, body)

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": []}

    def test_a_tag_in_a_test_method_of_a_class_and_under_a_decorator_counts(self, project):
        _write_tests(project, (
            "import pytest\n\n\nclass TestExport:\n"
            "    def test_header_row(self):\n        '''REQ-1: header first.'''\n        assert 'id,total'.split(',')[0] == 'id'\n\n"
            "    # REQ-2\n    @pytest.mark.parametrize('total', [3, 4])\n    def test_decimals(self, total):\n"
            "        assert f'{total:.2f}'.endswith('.00')\n"
        ))

        found = find_tests(project, ["REQ-1", "REQ-2"])

        assert found == {
            "REQ-1": ["tests/test_invoices.py::test_header_row"],
            "REQ-2": ["tests/test_invoices.py::test_decimals"],
        }

    @pytest.mark.parametrize("body, where", [
        ("# REQ-1\nclass TestExport:\n    def test_header(self):\n        assert 'id'.isalpha()\n", "TestExport"),
        ("import pytest\n\n\n# REQ-1\n@pytest.mark.parametrize(\n    'total',\n    [3, 4],\n)\ndef test_decimals(total):\n    assert total > 2\n", "test_decimals"),
        ("def test_export():\n    def rows():\n        return ['REQ-1']\n    assert rows()\n", "test_export"),
        ("class TestExport:\n    'REQ-1.'\n\n    def test_header(self):\n        assert 'id'.isalpha()\n", "TestExport"),
    ])
    def test_honest_places_for_a_tag_are_accepted(self, project, body, where):
        """Found in review: above a test class, above a decorator over several lines, in a helper inside the test."""
        _write_tests(project, body)

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": [f"tests/test_invoices.py::{where}"]}

    @pytest.mark.parametrize("name, body", [
        ("tests/notes.md", "REQ-1 REQ-2 REQ-12\n"),
        ("test_ids.txt", "REQ-1\n"),
        ("tests/data/requirements.json", '{"covers": "REQ-1"}\n'),
        ("tests/helpers.py", "def test_x():\n    pass  # REQ-1\n"),
        ("tests/conftest.py", "def test_fixture_like():\n    # REQ-1\n    return 1\n"),
    ])
    def test_a_file_the_test_runner_does_not_run_covers_nothing(self, project, name, body):
        """Found in review: a note or data file beside the tests used to cover every requirement."""
        _write_tests(project, body, name=name)

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": []}

    def test_a_header_comment_in_another_language_covers_nothing(self, project):
        _write_tests(project, "// Covers REQ-1 and REQ-2\nimport { exportCsv } from './export'\n\nit('exports', () => {\n  expect(1).toBe(1)\n})\n",
                     name="web/export.test.ts")

        assert find_tests(project, ["REQ-1", "REQ-2"]) == {"REQ-1": [], "REQ-2": []}

    @pytest.mark.parametrize("name, body, line", [
        ("web/export.test.ts", "// REQ-1\nit('exports one row per invoice', () => {\n  expect(1).toBe(1)\n})\n", 1),
        ("web/export.test.ts", "test.each([1, 2])('rounds %s', (n) => {\n  // REQ-1\n  expect(n).toBeGreaterThan(0)\n})\n", 2),
        ("pkg/export_test.go", "package export\n\n// REQ-1\nfunc TestExport(t *testing.T) {\n}\n", 3),
        ("src/test/ExportTest.java", "class ExportTest {\n  // REQ-1\n  @Test\n  void exports() {}\n}\n", 2),
        ("spec/export_test.rb", "describe 'export' do\n  it 'writes a header' do # REQ-1\n  end\nend\n", 2),
    ])
    def test_a_tag_at_a_test_in_another_language_counts(self, project, name, body, line):
        _write_tests(project, body, name=name)

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": [f"{name}:{line}"]}

    def test_tests_under_a_folder_named_build_are_searched(self, project):
        _write_tests(project, "def test_a():\n    # REQ-1\n    assert 1\n", name="build/tests/test_pipeline.py")

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": ["build/tests/test_pipeline.py::test_a"]}

    def test_three_hundred_ids_are_each_matched_to_their_own_test(self, project):
        identifiers = [f"REQ-{number}" for number in range(1, 301)]
        _write_tests(project, "".join(f"def test_{n}():\n    # REQ-{n}\n    assert {n}\n\n\n" for n in range(1, 301)))

        found = find_tests(project, identifiers)

        assert all(found[f"REQ-{n}"] == [f"tests/test_invoices.py::test_{n}"] for n in range(1, 301))

    def test_a_tag_in_a_source_file_is_not_a_test(self, project):
        (project / "src" / "invoices.py").write_text("def test_like_name():\n    # REQ-1\n    return 1\n")

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": []}

    def test_another_language_is_matched_by_file_and_line(self, project):
        _write_tests(project, "// setup\nit('exports one row per invoice', () => { // REQ-1\n  expect(1).toBe(1)\n})\n",
                     name="web/export.test.ts")

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": ["web/export.test.ts:2"]}

    def test_files_git_ignores_and_vendored_folders_are_not_searched(self, project):
        (project / ".gitignore").write_text(".session/\n.gates/\n.scratch/\nreports/\ngenerated/\n")
        _write_tests(project, "def test_a():\n    # REQ-1\n    assert 1\n", name="node_modules/pkg/tests/test_a.py")
        _write_tests(project, "def test_b():\n    # REQ-1\n    assert 1\n", name="reports/tests/test_b.py")
        _write_tests(project, "def test_c():\n    # REQ-1\n    assert 1\n", name="generated/tests/test_c.py")

        assert find_tests(project, ["REQ-1"]) == {"REQ-1": []}

    def test_the_search_works_without_git(self, tmp_path):
        folder = tmp_path / "plain"
        _write_tests(folder, "def test_a():\n    # REQ-1\n    assert 1\n")

        assert find_tests(folder, ["REQ-1"]) == {"REQ-1": ["tests/test_invoices.py::test_a"]}


class TestTheComparisonAtPrecommit:
    def test_outside_a_run_nothing_is_compared(self, project):
        _write_list(project)

        assert precommit_reasons(project) == ([], [])

    def test_a_requirement_with_no_test_blocks_and_is_named_with_its_text(self, project):
        start_run(project, TASK)
        _write_list(project)
        _write_tests(project)

        blocking, notes = precommit_reasons(project)

        assert blocking == [
            "requirements without a test: 1 of 3 — REQ-12 (An empty list exports a file with only the header row)"
        ]
        assert notes == [
            "REQUIREMENTS (non-blocking): 2 of 3 have a test — "
            "REQ-1 → tests/test_invoices.py::test_export_writes_one_row_per_invoice; "
            "REQ-2 → tests/test_invoices.py::test_totals_have_two_decimals"
        ]

    def test_every_requirement_with_a_test_passes(self, project):
        start_run(project, TASK)
        _write_list(project)
        _write_tests(project, TESTS_FOR_ONE_AND_TWO + "\n\ndef test_empty_list():\n    # REQ-12\n    assert invoices.export_csv([]) == 'id,total'\n")

        blocking, notes = precommit_reasons(project)

        assert blocking == []
        assert notes[0].startswith("REQUIREMENTS (non-blocking): 3 of 3 have a test")
        compared = [entry for entry in read_record(project) if entry["event"] == "requirements_compared"]
        assert (compared[-1]["covered"], compared[-1]["uncovered"], compared[-1]["removed"]) == (3, 0, 0)

    def test_a_tagged_test_file_that_is_not_in_git_is_pointed_out(self, project):
        """Found in review: a tagged test never added to git satisfied the comparison and missed the commit."""
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project, add=False)

        blocking, notes = precommit_reasons(project)

        assert blocking == []
        assert notes[1] == (
            "REQUIREMENTS (non-blocking): these test files are not in git yet, add them to the commit — "
            "tests/test_invoices.py"
        )

    def test_taking_the_untested_requirement_off_the_list_passes_but_is_shown(self, project):
        start_run(project, TASK)
        _write_list(project)
        _write_tests(project)
        assert precommit_reasons(project)[0] != []

        _write_list(project, INVOICE_REQUIREMENTS[:2])
        blocking, notes = precommit_reasons(project)

        assert blocking == []
        assert notes[-1] == (
            "REQUIREMENTS (non-blocking): taken off the list during the run, tell the user — "
            "REQ-12 (An empty list exports a file with only the header row)"
        )

    def test_a_reworded_requirement_is_shown_with_its_first_wording(self, project):
        start_run(project, TASK)
        _write_list(project)
        _write_tests(project)
        sync(project)

        _write_list(project, INVOICE_REQUIREMENTS[:2] + [{"id": "REQ-12", "text": "Empty lists are fine"}])
        _blocking, notes = precommit_reasons(project)

        assert notes[-1] == (
            "REQUIREMENTS (non-blocking): reworded during the run, tell the user — "
            "REQ-12 (first written as: An empty list exports a file with only the header row)"
        )

    def test_a_list_that_cannot_be_used_blocks(self, project):
        start_run(project, TASK)
        path = project / AGENT_LIST_RELATIVE
        path.parent.mkdir(parents=True)
        path.write_text("{not json")

        blocking, _notes = precommit_reasons(project)

        assert len(blocking) == 1
        assert blocking[0].startswith(f"requirement list: {AGENT_LIST_RELATIVE} cannot be read as JSON")

    def test_no_list_after_the_requirements_skill_ran_blocks(self, project):
        start_run(project, TASK)
        record_skill(project, "requirements")

        blocking, notes = precommit_reasons(project)

        assert notes == []
        assert blocking[0].startswith("requirement list missing: /requirements ran in this pilot-assist run")

    def test_no_list_in_a_run_without_the_requirements_skill_is_only_noted(self, project):
        start_run(project, "fix the crash on login")
        record_skill(project, "debug_tool")

        blocking, notes = precommit_reasons(project)

        assert blocking == []
        assert notes == [
            "REQUIREMENTS (non-blocking): this pilot-assist run has no requirement list, so nothing was "
            "compared with what was asked for"
        ]

    def test_a_crash_in_the_comparison_blocks_and_says_whose_fault_it_is(self, project):
        start_run(project, TASK)

        with patch.object(requirements, "precommit_reasons", side_effect=RuntimeError("disk gone")):
            blocking, notes = checked_at_precommit(project, True)

        assert notes == []
        assert "could not run (RuntimeError: disk gone)" in blocking[0]
        assert "What to do: stop and tell the user this message." in blocking[0]

    def test_the_suite_result_of_precommits_own_run_goes_into_the_work_record(self, project):
        start_run(project, TASK)

        checked_at_precommit(project, False)

        suites = [entry for entry in read_record(project) if entry["event"] == "suite"]
        assert [entry["passed"] for entry in suites] == [False]


class TestEveryBlockSaysWhatToDo:
    @pytest.mark.parametrize("reason, step_holds", [
        ("requirements without a test: 1 of 3 — REQ-12 (x)", "put its id inside that test"),
        ("requirement list: .scratch/pilot-assist/requirements.json cannot be read as JSON (x)", "correct .scratch/pilot-assist/requirements.json"),
        ("requirement list missing: /requirements ran in this pilot-assist run", "write .scratch/pilot-assist/requirements.json"),
    ])
    def test_each_blocking_reason_has_a_next_step_of_its_own(self, reason, step_holds):
        assert step_holds in specific_step(reason)
        assert FALLBACK not in with_next_step(reason)

    def test_the_step_for_an_untested_requirement_forbids_a_false_tag(self):
        assert "Do not tag a test that does not test the requirement." in specific_step("requirements without a test: 1 of 1 — REQ-1 (x)")

    def test_notes_are_left_as_notes(self):
        note = "REQUIREMENTS (non-blocking): 3 of 3 have a test — REQ-1 → tests/test_invoices.py::test_a"

        assert with_next_step(note) == note


class TestThroughPrecommitFinalize:
    def _finalize(self, project: Path) -> tuple:
        scratch = project / ".scratch" / "precommit_invoice-export"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "findings.json").write_text(json.dumps(PRECOMMIT_FINDINGS))
        with patch.object(fc, "detect_and_run_tests", return_value=CheckResult("tests", True, "all pass")), \
                patch.object(fc, "detect_and_run_lint", return_value=CheckResult("lint", True, "clean")):
            exit_code = fr.finalize_precommit(project, scratch / "findings.json")
        reports = sorted((project / "reports" / "precommit").glob("pc_*.md"), key=lambda p: p.stat().st_mtime_ns)
        return exit_code, reports[-1].read_text()

    def test_an_untested_requirement_blocks_precommit_and_no_pass_flag_is_written(self, project, capsys):
        baseline = self._finalize(project)[0]
        (project / ".gates" / "precommit-passed").unlink(missing_ok=True)
        capsys.readouterr()
        start_run(project, TASK)
        _write_list(project)
        _write_tests(project)

        exit_code, _report = self._finalize(project)

        answer = json.loads(capsys.readouterr().out)
        assert (baseline, exit_code) == (0, 1)
        assert answer["ready_to_commit"] is False and answer["gate_flag"] is None
        assert not (project / ".gates" / "precommit-passed").exists()
        blocking = [reason for reason in answer["blocking_reasons"] if reason.startswith("requirements without a test")]
        assert len(blocking) == 1
        assert "1 of 3 — REQ-12 (An empty list exports a file with only the header row)" in blocking[0]
        assert "What to do: for each requirement named, write a test that proves it and put its id inside that test" in blocking[0]

    def _write_an_exam(self, project: Path) -> None:
        """What /exam leaves behind: the user's pick and a new exam waiting for precommit."""
        import pilot_assist_exam as exam

        draft = project / exam.DRAFT_RELATIVE
        draft.mkdir(parents=True)
        (draft / "test_export.py").write_text(EXAM_FOR_THE_EXPORT)
        (project / exam.CHOICE_RELATIVE).write_text(json.dumps({"wanted": True, "workflows": [
            {"id": "WF-1", "name": "Export the invoices and open the file"},
            {"id": "WF-2", "name": "Export an invoice that has no total"},
        ]}))
        cases = [
            ("EX-1", "WF-1", "test_one_row_per_invoice", "each invoice is one row under the header"),
            ("EX-2", "WF-1", "test_totals_keep_two_decimals", "a total of 3 is written as 3.00"),
            ("EX-3", "WF-1", "test_an_empty_list_gives_the_header_only", "no invoices gives the header row alone"),
            ("EX-4", "WF-2", "test_an_invoice_without_a_total_is_refused", "a missing total raises KeyError"),
        ]
        (draft / "plan.json").write_text(json.dumps({
            "feature": "invoice-export",
            "cases": [
                {"id": i, "workflow": w, "run": f"{{python}} -m pytest {{exam}}/test_export.py::{n} -q -p no:cacheprovider", "description": d}
                for i, w, n, d in cases
            ],
        }))
        ready, message = exam.check_draft(project)
        assert ready, message

    def test_when_every_requirement_has_a_test_and_the_exam_passes_precommit_passes(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project)
        (project / "invoices.py").write_text(INVOICES_SOURCE)
        self._write_an_exam(project)

        exit_code, report = self._finalize(project)

        assert exit_code == 0
        assert (project / ".gates" / "precommit-passed").exists()
        assert "## Notes (not blocking)" in report
        assert "2 of 2 have a test — REQ-1 → tests/test_invoices.py::test_export_writes_one_row_per_invoice" in report
        assert "EXAM (non-blocking): 2 of 2 workflows passed; report: pilot-assist-reports/" in report

    def test_a_failing_exam_blocks_precommit_and_names_what_failed(self, project, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project)
        (project / "invoices.py").write_text(INVOICES_SOURCE.replace(":.2f", ""))
        self._write_an_exam(project)
        capsys.readouterr()

        exit_code, _report = self._finalize(project)

        answer = json.loads(capsys.readouterr().out)
        blocking = [reason for reason in answer["blocking_reasons"] if reason.startswith("exam: ")]
        assert exit_code == 1 and not (project / ".gates" / "precommit-passed").exists()
        assert len(blocking) == 1
        assert "1 of 2 workflows failed — WF-1 Export the invoices and open the file (" in blocking[0]
        assert "test_" not in blocking[0].split("What to do:")[0]
        assert "What to do: each workflow named failed end to end" in blocking[0]

    def test_the_exam_is_not_run_while_something_else_blocks_precommit(self, project, tmp_path, monkeypatch, capsys):
        import pilot_assist_exam as exam

        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        monkeypatch.setitem(PRECOMMIT_FINDINGS, "rules", {"violations": 1, "items": ["a function over 60 lines"]})
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project)
        (project / "invoices.py").write_text(INVOICES_SOURCE.replace(":.2f", ""))
        self._write_an_exam(project)
        capsys.readouterr()

        exit_code, _report = self._finalize(project)

        reasons = json.loads(capsys.readouterr().out)["blocking_reasons"]
        assert exit_code == 1
        assert not [reason for reason in reasons if reason.startswith("exam")]
        assert [reason for reason in reasons if reason.startswith("EXAM (non-blocking): not written or run this time")]
        assert (project / exam.DRAFT_RELATIVE / "plan.json").is_file() and not (project / "pilot-assist-reports").exists()

    def test_every_precommit_needs_a_new_exam_and_removes_it_after_the_run(self, project, tmp_path, monkeypatch, capsys):
        import pilot_assist_exam as exam

        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project)
        (project / "invoices.py").write_text(INVOICES_SOURCE)
        self._write_an_exam(project)
        assert self._finalize(project)[0] == 0
        assert not (project / exam.DRAFT_RELATIVE).exists()
        capsys.readouterr()

        exit_code, _report = self._finalize(project)

        reasons = json.loads(capsys.readouterr().out)["blocking_reasons"]
        assert exit_code == 1
        assert [reason for reason in reasons if "non-blocking" not in reason] == [
            reason for reason in reasons if reason.startswith("exam missing: the user asked for an exam and no new one is written")
        ]
        assert "What to do: everything else is green, so the exam is next. Run /exam" in reasons[0]

    def test_precommit_is_not_blocked_when_the_user_never_opted_in_to_an_exam(self, project, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project)
        capsys.readouterr()

        exit_code, _report = self._finalize(project)

        answer = json.loads(capsys.readouterr().out)
        assert [reason for reason in answer["blocking_reasons"] if reason.startswith("exam")] == []
        assert "the user has not said they want an exam on this work, so there is none" in json.dumps(answer)

    def test_a_user_who_wants_no_exam_passes_precommit_without_one(self, project, tmp_path, monkeypatch):
        import pilot_assist_exam as exam

        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        start_run(project, TASK)
        _write_list(project, INVOICE_REQUIREMENTS[:2])
        _write_tests(project)
        (project / exam.CHOICE_RELATIVE).write_text(json.dumps({"wanted": False}))

        exit_code, report = self._finalize(project)

        assert exit_code == 0
        assert "EXAM (non-blocking): the user chose to have no exam on this work" in report


class TestTheStatusFunctionShowsTheComparison:
    def test_the_agent_can_see_what_is_still_untested_before_precommit(self, project):
        start_run(project, TASK)
        _write_list(project)
        _write_tests(project)

        result = run_function("pilot_assist_status", {"project_dir": str(project)}, toolkit_root=ROOT)

        assert result["requirements"]["without_a_test"] == {
            "REQ-12": "An empty list exports a file with only the header row"
        }
        assert sorted(result["requirements"]["with_a_test"]) == ["REQ-1", "REQ-2"]
        assert result["requirements"]["taken_off_the_list"] == {} and result["requirements"]["problem"] == ""


def _carried(project, name, body, *identifiers):
    (project / name).parent.mkdir(parents=True, exist_ok=True)
    (project / name).write_text(body)
    return find_tests(project, list(identifiers) or ["REQ-1"])


class TestATagOutsideATestOrAtASkippedOneCoversNothing:
    """Found in review: outside Python any comment after the first test counted, and so did a skipped test."""

    @pytest.mark.parametrize("name, body", [
        ("web/cart.test.js", "it('adds', () => {\n  expect(1).toBe(1);\n});\n\n// TODO REQ-1 still to be tested\n"),
        ("web/cart.test.js", "describe('cart', () => {\n  it('adds', () => {\n    expect(1).toBe(1);\n  });\n\n  // REQ-1 not yet\n});\n"),
        ("web/cart.test.js", "it('adds', () => expect('(').toBe('('));\n// REQ-1 not yet\nconst x = 1;\n"),
        ("pkg/cart_test.go", "package cart\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1) != 2 {\n\t\tt.Fatal(\"}\")\n\t}\n}\n\n// REQ-1 not yet\n"),
        ("src/test/java/CartTest.java", "class CartTest {\n    @Test\n    void adds() {\n        assertEquals(2, add(1));\n    }\n\n    // REQ-1 not yet\n}\n"),
        ("tests/cart_test.rs", "#[test]\nfn adds() {\n    assert_eq!(add(1), 2);\n}\n\n// REQ-1 not yet\n"),
        ("spec/cart_spec.rb", "describe 'cart' do\n  it 'adds' do\n    expect(add(1)).to eq 2\n  end\n\n  # REQ-1 not yet\nend\n"),
        ("web/cart.test.js", "test.beforeEach(() => {\n  // REQ-1\n  open();\n});\n"),
    ])
    def test_a_comment_after_the_test_has_ended(self, project, name, body):
        assert _carried(project, name, body) == {"REQ-1": []}

    @pytest.mark.parametrize("name, body", [
        ("web/cart.test.js", "it.skip('REQ-1 adds', () => {\n  expect(1).toBe(1);\n});\n"),
        ("web/cart.test.js", "// REQ-1\ntest.skip('adds', () => {\n  expect(1).toBe(1);\n});\n"),
        ("web/cart.test.js", "it('one', () => {});\nxit('REQ-1 adds', () => {\n  expect(1).toBe(1);\n});\n"),
        ("web/cart.test.js", "it.todo('REQ-1 adds');\n"),
        ("web/cart.test.js", "describe.skip('cart', () => {\n  it('REQ-1 adds', () => {\n    expect(1).toBe(1);\n  });\n});\n"),
        ("pkg/cart_test.go", "package cart\n\n// REQ-1\nfunc TestAdd(t *testing.T) {\n\tt.Skip(\"later\")\n}\n"),
        ("src/test/java/CartTest.java", "class CartTest {\n    @Disabled(\"later\")\n    @Test\n    void adds() {\n        // REQ-1\n    }\n}\n"),
        ("src/test/java/CartTest.java", "class CartTest {\n    // REQ-1\n    @Test\n    @Disabled\n    void adds() {\n    }\n}\n"),
        ("tests/cart_test.rs", "#[test]\n#[ignore]\nfn adds() {\n    // REQ-1\n    assert_eq!(add(1), 2);\n}\n"),
        ("CartTests.cs", "class CartTests {\n    [Fact(Skip = \"later\")]\n    public void Adds()\n    {\n        // REQ-1\n    }\n}\n"),
        ("tests/test_cart.py", "import pytest\n\n\n@pytest.mark.skip(reason='later')\ndef test_adds():\n    # REQ-1\n    assert 1\n"),
        ("tests/test_cart.py", "import pytest\n\n\n# REQ-1\n@pytest.mark.skip\ndef test_adds():\n    assert 1\n"),
        ("tests/test_cart.py", "import unittest\n\n\n@unittest.skip('later')\nclass TestCart(unittest.TestCase):\n    def test_adds(self):\n        # REQ-1\n        assert 1\n"),
        ("tests/test_cart.py", "import pytest\n\n\ndef test_adds():\n    # REQ-1\n    pytest.skip('later')\n"),
        ("tests/test_cart.py", "import pytest\n\npytestmark = pytest.mark.skip(reason='later')\n\n\ndef test_adds():\n    # REQ-1\n    assert 1\n"),
    ])
    def test_a_skipped_test(self, project, name, body):
        assert _carried(project, name, body) == {"REQ-1": []}

    @pytest.mark.parametrize("name, body", [
        ("web/cart.test.js", "it('adds', () => {\n  const text = `\nREADY {\n`;\n  // REQ-1\n  expect(text.replace(/[({]/g, '')).toBeTruthy();\n});\n"),
        ("web/cart.test.js", "test('adds', async () => {\nawait test.step('open', async () => {\nopen();\n});\n// REQ-1\nexpect(1).toBe(1);\n});\n"),
        ("web/cart.test.js", "it.each`\n  a | b\n  ${1} | ${2}\n`('adds $a', ({ a, b }) => {\n  // REQ-1\n  expect(a).toBeLessThan(b);\n});\n"),
        ("web/cart.test.tsx", "it('greets', () => {\n  render(<p>Don't go ({name})</p>);\n  // REQ-1\n  expect(1).toBe(1);\n});\n"),
        ("CartTests.cs", "class CartTests {\n    [Fact]\n    public void Adds()\n    {\n        var open = '{';\n        // REQ-1\n    }\n}\n"),
        ("src/test/kotlin/CartTest.kt", "class CartTest {\n    @Test\n    fun adds() = runTest {\n        // REQ-1\n        check(true)\n    }\n}\n"),
        ("tests/cart_test.rs", "#[tokio::test]\nasync fn adds<'a>() {\n    let open = '{';\n    // REQ-1\n    assert!(true);\n}\n"),
        ("spec/cart_spec.rb", "describe 'cart' do\n  it 'adds' do\n    [1].each do |n|\n      add(n)\n    end\n    # REQ-1\n    expect(1).to eq 1\n  end\nend\n"),
        ("tests/CartTest.php", "<?php\nclass CartTest extends TestCase {\n    public function testAdds(): void\n    {\n        // it's REQ-1\n        $this->assertTrue(true);\n    }\n}\n"),
        ("tests/test_cart.py", "import pytest\n\n\n@pytest.mark.skipif(False, reason='never')\ndef test_adds():\n    # REQ-1\n    assert 1\n"),
    ])
    def test_a_tag_inside_a_test_that_runs_still_counts(self, project, name, body):
        assert _carried(project, name, body)["REQ-1"]
