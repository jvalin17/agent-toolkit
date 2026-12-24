"""Learning mode: notes written with each method, an explanation read by a script, and notes that went stale."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))

import atk  # noqa: E402
import pilot_door  # noqa: E402
import pilot_assist_learning as learning  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
TOTAL = '''from decimal import Decimal


def round_total(lines, places=2):
    return sum(Decimal(str(line)) for line in lines).quantize(Decimal(10) ** -places)
'''
TESTS = '''from cart.total import round_total


def test_three_prices_of_ten_cents_add_up_to_thirty_cents():
    assert str(round_total([0.1, 0.1, 0.1])) == "0.30"
'''
WHY = "Money is rounded once, here, so every screen shows the same amount."
CONCEPT = "Decimal instead of float: a float cannot hold 0.1 exactly, so sums of prices drift by a cent."


def _git(project, *args):
    return subprocess.run([*GIT, *args], cwd=str(project), check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project(tmp_path):
    """A committed shop; a run with learning on has just added cart/total.py and its test."""
    project = tmp_path / "shop"
    (project / "cart").mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "README.md").write_text("# Shop\n")
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "start")
    (project / ".scratch" / "pilot-assist").mkdir(parents=True)
    start_run(project, "round totals learning=on", "prompt")
    (project / ".scratch" / "pilot-assist" / "state.json").write_text(json.dumps({
        "task": "round totals", "kind": "build", "status": "running", "learning": "on",
        "steps": [{"name": "implementation", "status": "pending"}],
    }))
    (project / ".scratch" / "execution-plan.json").write_text(json.dumps({"feature": "totals", "slabs": [
        {"name": "round totals", "reason": "Totals differed by a cent between the cart and the invoice."},
    ]}))
    (project / "cart" / "total.py").write_text(TOTAL)
    (project / "tests" / "test_total.py").write_text(TESTS)
    return project


def _note(project, **change):
    values = {"relative": "cart/total.py", "method": "round_total", "item": "round totals", "why": WHY, "concept": CONCEPT}
    values.update(change)
    return learning.add_note(project, **values)


class TestTheSetting:
    def test_switched_off_for_the_project_precommit_asks_for_no_notes(self, project):
        assert learning.precommit_reasons(project)[0] != []

        (project / "gates.json").write_text(json.dumps({"pilot_assist_learning": False}))

        assert learning.precommit_reasons(project) == ([], [])

    @pytest.mark.parametrize("written", ['"off"', '"enabled"', "false"])
    def test_the_agents_own_file_cannot_switch_it_off_against_the_projects_setting(self, project, written):
        (project / "gates.json").write_text(json.dumps({"pilot_assist_learning": True}))
        state = project / ".scratch" / "pilot-assist" / "state.json"
        state.write_text(state.read_text().replace('"learning": "on"', f'"learning": {written}'))

        assert learning.is_on(project) is True
        assert learning.precommit_reasons(project)[0] != []


class TestANote:
    def test_it_is_kept_beside_the_feature_log_with_the_commit_it_was_written_on(self, project):
        assert _note(project) == (True, "noted: cart/total.py:4 round_total")

        entry = json.loads((project / "docs" / "feature-notes.jsonl").read_text())
        assert (entry["file"], entry["method"], entry["item"], entry["why"], entry["concept"]) == (
            "cart/total.py", "round_total", "round totals", WHY, CONCEPT)
        assert entry["commit"] == _git(project, "rev-parse", "HEAD").strip() and entry["run"] == 1

    def test_a_note_for_a_method_that_is_not_in_the_file_is_refused(self, project):
        assert _note(project, method="round_tax") == (
            False, "no note written: round_tax is not in cart/total.py; write the note when the method is there")
        assert not (project / "docs" / "feature-notes.jsonl").exists()

    @pytest.mark.parametrize("method", ["return", "sum", "for", "import"])
    def test_a_word_of_the_language_is_not_a_method(self, project, method):
        assert _note(project, method=method) == (
            False, f"no note written: {method} is a word of the language, not a method; name the method the note is about")

    @pytest.mark.parametrize("why", ["x", "does stuff", "."])
    def test_a_reason_that_is_not_a_sentence_is_refused(self, project, why):
        assert _note(project, why=why) == (False, "no note written: say why in a sentence (--why), at least four words")

    @pytest.mark.parametrize("relative", ["/etc/hosts", "../shop/cart/total.py"])
    def test_a_file_outside_the_project_is_refused(self, project, relative):
        assert _note(project, relative=relative, method="localhost") == (
            False, f"no note written: {relative} is not a file inside the project")

    @pytest.mark.parametrize("change, missing", [({"why": ""}, "--why"), ({"item": " "}, "--item"), ({"method": ""}, "--method")])
    def test_a_note_without_its_reason_its_item_or_its_method_is_refused(self, project, change, missing):
        assert _note(project, **change) == (False, f"no note written: give {missing}")

    @pytest.mark.parametrize("name, source, method, line", [
        ("web/total.ts", "export const roundTotal = (lines: number[], places = 2) => {\n  return 0;\n};\n", "roundTotal", 1),
        ("cart/total.go", "package cart\n\nfunc RoundTotal(lines []float64) float64 {\n\treturn 0\n}\n", "RoundTotal", 3),
        ("src/Total.java", "class Total {\n    static BigDecimal roundTotal(List<BigDecimal> lines) {\n        return null;\n    }\n}\n", "roundTotal", 2),
    ])
    def test_the_method_is_found_by_text_in_any_language(self, project, name, source, method, line):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(source)

        assert learning.find_method(project, name, method)[0] == line


class TestTheExplanation:
    def test_it_gives_place_purpose_inputs_the_new_idea_the_plans_reason_and_the_covering_tests(self, project):
        _note(project)

        text = learning.explain(project, "round totals")

        assert "## round totals\n" in text
        assert "Why this is in the plan: Totals differed by a cent between the cart and the invoice." in text
        assert "### `round_total` — cart/total.py:4" in text
        assert f"- **What it is for:** {WHY}" in text
        assert "- **What goes in:** lines, places=2" in text
        assert f"- **New idea here:** {CONCEPT}" in text
        assert "- **Tests that cover it:** `tests/test_total.py::test_three_prices_of_ten_cents_add_up_to_thirty_cents`" in text
        assert text.rstrip().endswith("Ask about anything above, or say go on.")

    def test_a_method_no_test_mentions_says_so_instead_of_naming_none(self, project):
        (project / "tests" / "test_total.py").write_text("def test_nothing_about_totals():\n    assert 1 + 1 == 2\n")
        _note(project)

        assert "- **Tests that cover it:** none mention it by name" in learning.explain(project)

    def test_a_later_note_for_the_same_method_replaces_the_earlier_one(self, project):
        _note(project)
        _note(project, why="Totals are rounded here and nowhere else.")

        text = learning.explain(project)

        assert text.count("### `round_total`") == 1 and "Totals are rounded here and nowhere else." in text and WHY not in text

    def test_with_no_note_it_says_so(self, project):
        assert learning.explain(project, "round totals") == 'Nothing to explain: no note was written for "round totals".\n'

    def test_the_commands_write_a_note_and_print_the_explanation(self, project, capsys):
        assert atk.main([
            "--project", str(project), "pilot-assist", "learn", "note", "--file", "cart/total.py", "--method", "round_total",
            "--item", "round totals", "--why", WHY,
        ]) == 0
        assert capsys.readouterr().out.strip() == "pilot-assist: noted: cart/total.py:4 round_total"
        assert atk.main(["--project", str(project), "pilot-assist", "learn", "explain", "--item", "round totals"]) == 0
        assert "### `round_total` — cart/total.py:4" in capsys.readouterr().out


class TestAtPrecommit:
    def test_with_learning_on_a_changed_source_file_with_no_note_blocks(self, project):
        blocking, _notes = learning.precommit_reasons(project)

        assert blocking == ["learning notes missing: learning is on and 1 of 1 new methods or files have no note — cart/total.py: round_total"]

    def test_every_new_method_needs_its_own_note_not_one_note_for_the_file(self, project):
        (project / "cart" / "total.py").write_text(
            TOTAL + "\n\ndef add_tax(amount, rate):\n    return amount * (1 + rate)\n\n\nasync def refund(order):\n    return order\n"
        )
        _note(project)

        assert learning.precommit_reasons(project)[0] == [
            "learning notes missing: learning is on and 2 of 3 new methods or files have no note — cart/total.py: add_tax, refund"
        ]

    @pytest.mark.parametrize("name, source, methods", [
        ("web/total.ts", "export const roundTotal = (lines: number[]) => {\n  return 0;\n};\nexport async function addTax(a: number) {\n  return a;\n}\n", "roundTotal, addTax"),
        ("cart/total.go", "package cart\n\nfunc (c *Cart) RoundTotal(lines []float64) float64 {\n\treturn 0\n}\n", "RoundTotal"),
        ("src/Total.java", "class Total {\n    public static BigDecimal roundTotal(List<BigDecimal> lines) {\n        return null;\n    }\n}\n", "roundTotal"),
        ("src/total.rs", "pub fn round_total(lines: &[f64]) -> f64 {\n    0.0\n}\n", "round_total"),
        ("src/Total.kt", "private suspend fun roundTotal(lines: List<Double>): Double {\n    return 0.0\n}\n", "roundTotal"),
    ])
    def test_new_methods_are_found_in_other_languages(self, project, name, source, methods):
        _note(project)
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(source)

        assert learning.precommit_reasons(project)[0] == [
            f"learning notes missing: learning is on and {len(methods.split(', '))} of {len(methods.split(', ')) + 1} "
            f"new methods or files have no note — {name}: {methods}"
        ]

    def test_a_plan_item_with_no_reason_blocks(self, project):
        _note(project)
        (project / ".scratch" / "execution-plan.json").write_text(json.dumps({"feature": "totals", "slabs": [{"name": "round totals"}]}))

        assert learning.precommit_reasons(project)[0] == ["learning notes missing: these plan items give no reason — round totals"]

    def test_notes_and_reasons_in_place_pass(self, project):
        _note(project)

        assert learning.precommit_reasons(project) == ([], ["LEARNING (non-blocking): on; 1 files have notes in this run"])

    def test_it_reaches_precommit_and_has_a_next_step(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")

        blocking, _notes = pilot_door.precommit_reasons(project, True, True)

        found = [reason for reason in blocking if reason.startswith("learning notes missing")]
        assert len(found) == 1 and specific_step(found[0]) not in ("", None, FALLBACK)
        assert "atk.py pilot-assist learn note" in specific_step(found[0])


class TestStaleNotes:
    def _committed_with_note(self, project):
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "round totals")
        _note(project)

    def test_a_note_whose_method_was_changed_later_is_reported(self, project, capsys):
        self._committed_with_note(project)
        assert learning.stale(project) == []
        (project / "cart" / "total.py").write_text(TOTAL.replace("places=2", "places=3"))
        _git(project, "commit", "-q", "-am", "three places")

        found = learning.stale(project)

        assert len(found) == 1 and found[0].startswith("cart/total.py:4 round_total was changed in ")
        assert atk.main(["--project", str(project), "pilot-assist", "learn", "stale"]) == 0
        assert "round_total was changed in" in capsys.readouterr().out

    def test_a_note_written_before_its_method_was_committed_is_not_stale_once_it_is(self, project):
        _note(project)  # as the skill says: when the method is written, before any commit
        assert learning.stale(project) == []
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "round totals")

        assert learning.stale(project) == []

        (project / "cart" / "total.py").write_text(TOTAL.replace("places=2", "places=3"))
        _git(project, "commit", "-q", "-am", "three places")
        found = learning.stale(project)
        assert len(found) == 1 and found[0].startswith("cart/total.py:4 round_total was changed in ")

    def test_a_commit_field_that_is_not_a_commit_is_never_handed_to_git(self, project, tmp_path):
        self._committed_with_note(project)
        notes = project / "docs" / "feature-notes.jsonl"
        entry = json.loads(notes.read_text())
        entry["commit"] = f"--output={tmp_path}/owned"
        notes.write_text(json.dumps(entry) + "\n")

        assert learning.stale(project) == []
        assert not list(tmp_path.glob("owned*"))

    def test_a_note_whose_method_is_gone_is_reported(self, project):
        self._committed_with_note(project)
        (project / "cart" / "total.py").write_text("def total(lines):\n    return sum(lines)\n")

        assert learning.stale(project) == [f"cart/total.py: round_total is no longer there (note of {json.loads((project / 'docs' / 'feature-notes.jsonl').read_text())['date']})"]

    def test_a_project_with_no_notes_reports_nothing(self, project, capsys):
        assert learning.stale(project) == []
        assert atk.main(["--project", str(project), "pilot-assist", "learn", "stale"]) == 0
        assert capsys.readouterr().out.strip() == "pilot-assist: every note still matches the code."


class TestTheSkill:
    def test_it_is_listed_and_says_how_to_write_and_when_to_pause(self):
        text = (ROOT / "skills" / "learning" / "SKILL.md").read_text()

        assert "atk.py pilot-assist learn note" in text and "atk.py pilot-assist learn explain" in text
        assert "This pause stays although a `/pilot-assist` run otherwise works alone" in text and "DietrichGebert/ponytail" in text and "humanizer" not in text.lower()
        for listing, row in (("README.md", "| `/learning` |"), ("docs/skills.md", "| `/learning` |"), ("rules/skills-index.md", "| learning |")):
            assert row in (ROOT / listing).read_text()
        assert "learn stale" in (ROOT / "skills" / "pilot-assist" / "modules" / "other-skills.md").read_text()
        assert "## Learning mode" in (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()


class TestInfrastructureAndSchemaAreTaughtToo:
    FILES = {
        "infra/db.tf": 'resource "aws_db_instance" "shop" {\n  engine = "postgres"\n  storage_encrypted = true\n}\n',
        "Dockerfile": "FROM python:3.12-slim AS build\nRUN pip install -r requirements.txt\nUSER app\n",
        "docker-compose.yml": "services:\n  api:\n    image: shopcorp/api:2.4.1\n",
        "db/migrations/002_refunds.sql": "CREATE TABLE refunds (id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL);\n",
    }

    def _write(self, project):
        (project / "cart" / "total.py").unlink()
        for name, source in self.FILES.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(source)

    @pytest.mark.parametrize("name, thing, line", [
        ("infra/db.tf", "shop", 1), ("Dockerfile", "build", 1), ("docker-compose.yml", "api", 2), ("db/migrations/002_refunds.sql", "refunds", 1),
    ])
    def test_a_resource_a_stage_a_service_and_a_table_are_found_by_name(self, project, name, thing, line):
        self._write(project)

        assert learning.add_note(project, name, thing, "round totals", "The one database of the shop.") == (True, f"noted: {name}:{line} {thing}")

    def test_a_name_that_is_only_in_a_remark_is_not_the_thing(self, project):
        (project / "infra").mkdir()
        (project / "infra" / "db.tf").write_text('# the old name was legacy\nresource "aws_db_instance" "shop" {}\n')

        assert learning.add_note(project, "infra/db.tf", "legacy", "round totals", "x")[0] is False

    def test_with_learning_on_each_of_them_needs_a_note(self, project):
        self._write(project)

        blocking, _notes = learning.precommit_reasons(project)

        assert blocking == [
            "learning notes missing: learning is on and 4 of 4 new methods or files have no note — "
            "Dockerfile; db/migrations/002_refunds.sql; docker-compose.yml; infra/db.tf"
        ]

    def test_a_settings_file_that_holds_no_structure_needs_none(self, project):
        (project / "cart" / "total.py").unlink()
        (project / "config").mkdir()
        (project / "config" / "app.json").write_text('{"region": "eu-west-1"}\n')
        (project / "notes.txt").write_text("remember the milk\n")

        assert learning.precommit_reasons(project)[0] == []

    def test_the_explanation_names_the_place_the_reason_and_the_idea(self, project):
        self._write(project)
        learning.add_note(
            project, "infra/db.tf", "shop", "round totals", "The one database of the shop; only the app's network can reach it.",
            "A security group is a list of who may connect.",
        )

        text = learning.explain(project)

        assert "### `shop` — infra/db.tf:1" in text
        assert "- **What it is for:** The one database of the shop; only the app's network can reach it." in text
        assert "- **New idea here:** A security group is a list of who may connect." in text
        assert "What goes in" not in text

    def test_the_skill_says_so(self):
        text = (ROOT / "skills" / "learning" / "SKILL.md").read_text()

        assert "Infrastructure, settings and schema count too" in text and "--file infra/db.tf --method shop" in text


class TestWhatCountsAsANewMethod:
    @pytest.mark.parametrize("line", [
        "async with timeout(5):", "    async for row in stream(rows):", "export default defineConfig({", "    static async with(lock):",
    ])
    def test_a_call_after_a_word_of_the_language_is_not_a_method(self, line):
        assert "timeout" not in learning.methods_defined({1: line}) and "defineConfig" not in learning.methods_defined({1: line})
        assert "stream" not in learning.methods_defined({1: line})

    def test_methods_of_a_moved_file_need_no_new_notes_but_what_was_added_there_does(self, project):
        (project / "cart" / "labels.py").write_text("def label(item):\n    return item.title()\n\n\ndef short(item):\n    return item[:8]\n")
        _git(project, "add", "cart/labels.py")
        _git(project, "commit", "-q", "-m", "labels", "cart/labels.py")
        _git(project, "mv", "cart/labels.py", "cart/names.py")
        with (project / "cart" / "names.py").open("a") as handle:
            handle.write("\n\ndef upper(item):\n    return item.upper()\n")
        assert _note(project)[0]

        blocking, _notes = learning.precommit_reasons(project)

        assert blocking == ["learning notes missing: learning is on and 1 of 2 new methods or files have no note — cart/names.py: upper"]

    @pytest.mark.parametrize("written", ["./cart/total.py", "cart//total.py", "cart/../cart/total.py"])
    def test_a_path_written_another_way_is_the_same_file(self, project, written):
        done, said = _note(project, relative=written)
        if ".." in written:
            assert not done  # refused as before: a path is given from the project's folder
            return
        assert done, said
        assert learning.precommit_reasons(project)[0] == []

    def test_a_change_to_a_noted_method_is_seen_also_when_another_method_was_uncommitted_then(self, project):
        two = "def first(a):\n    return a\n\n\ndef second(b):\n    return b\n"
        (project / "cart" / "pair.py").write_text(two)
        _git(project, "add", "cart/pair.py")
        _git(project, "commit", "-q", "-m", "pair", "cart/pair.py")
        (project / "cart" / "pair.py").write_text(two.replace("return b", "return b + 1"))
        assert _note(project, relative="cart/pair.py", method="first")[0]
        _git(project, "commit", "-q", "-am", "second")
        assert learning.stale(project) == []
        (project / "cart" / "pair.py").write_text(two.replace("return b", "return b + 1").replace("return a", "return a + 1"))
        _git(project, "commit", "-q", "-am", "first")

        assert len(learning.stale(project)) == 1 and learning.stale(project)[0].startswith("cart/pair.py:1 first was changed in ")


POSTGRES = "Postgres is the database: it keeps the refunds in tables, so they are still there after a restart."


def _learn(project, *args):
    return atk.main(["--project", str(project), "pilot-assist", "learn", *args])


class TestAThingIsExplainedOnce:
    """The user, 2026-12-24: what Postgres is, is not told again after every slab; what was written is used again."""

    def test_it_is_kept_and_read_back_without_a_model(self, project, capsys):
        assert _learn(project, "idea", "--name", "Postgres", "--text", POSTGRES) == 0
        capsys.readouterr()

        assert _learn(project, "idea", "--name", "postgres") == 0
        assert capsys.readouterr().out.strip() == f"Postgres: {POSTGRES}"

    def test_a_second_explanation_is_not_written(self, project, capsys):
        _learn(project, "idea", "--name", "Postgres", "--text", POSTGRES)
        capsys.readouterr()

        assert _learn(project, "idea", "--name", " POSTGRES ", "--text", "Postgres is a server for tables and more words.") == 0

        out = capsys.readouterr().out
        assert "already explained" in out and POSTGRES in out
        assert learning.read_ideas(project) == {"Postgres": POSTGRES}

    def test_a_wrong_or_old_one_can_be_replaced(self, project):
        _learn(project, "idea", "--name", "Postgres", "--text", POSTGRES)

        assert _learn(project, "idea", "--name", "postgres", "--text", "Postgres now runs as a managed service.", "--replace") == 0

        assert learning.read_ideas(project) == {"postgres": "Postgres now runs as a managed service."}

    def test_it_is_still_known_in_a_later_run(self, project):
        _learn(project, "idea", "--name", "Postgres", "--text", POSTGRES)
        start_run(project, "add a refund page", "prompt")

        assert "Postgres" in learning.read_ideas(project)

    @pytest.mark.parametrize("args", [(), ("--text", POSTGRES), ("--name", "Redis"), ("--name", "Redis", "--text", "a cache")])
    def test_what_cannot_be_kept_or_found_says_so(self, project, args, capsys):
        assert _learn(project, "idea", *args) == 1
        assert capsys.readouterr().out.startswith("pilot-assist: ")

    def test_it_is_no_note_about_a_method(self, project):
        _learn(project, "idea", "--name", "Postgres", "--text", POSTGRES)

        assert learning.read_notes(project) == [] and learning.stale(project) == []


class TestThePromptAfterASlab:
    def test_it_comes_with_the_facts_and_names_what_is_known(self, project, capsys):
        _note(project)
        _learn(project, "idea", "--name", "Postgres", "--text", POSTGRES)
        capsys.readouterr()

        assert _learn(project, "explain", "--item", "round totals") == 0

        out = capsys.readouterr().out
        assert "### `round_total` — cart/total.py:4" in out and learning.PROMPT_FILE.read_text().strip() in out
        assert "Already explained, do not explain again: Postgres" in out
        assert POSTGRES not in out  # its text would cost tokens after every slab

    def test_with_nothing_explained_yet_it_says_none(self, project, capsys):
        _note(project)
        _learn(project, "explain", "--item", "round totals")

        assert "Already explained, do not explain again: nothing yet" in capsys.readouterr().out

    def test_with_learning_off_there_is_no_prompt(self, project, capsys):
        _note(project)
        start_run(project, "refunds", "prompt")
        (project / "gates.json").write_text(json.dumps({"pilot_assist_learning": False}))

        _learn(project, "explain")

        assert learning.PROMPT_FILE.read_text().strip() not in capsys.readouterr().out

    @pytest.mark.parametrize("setting, told", [(True, True), (False, False)])
    def test_the_line_for_a_finished_slab_calls_it(self, project, capsys, monkeypatch, setting, told):
        import pilot_assist_feature_log as feature_log

        monkeypatch.setattr(feature_log, "add_entry", lambda *_args: (True, "logged"))
        monkeypatch.setattr(learning, "is_on", lambda _project: setting)

        assert atk.main(["--project", str(project), "pilot-assist", "summary", "--requirement", "REQ-1", "--change", "Totals are rounded once."]) == 0

        seen = capsys.readouterr()
        assert seen.out.strip() == "logged"  # the line the user is shown stays one line
        assert ("learn explain --item" in seen.err) is told

    def test_a_step_that_is_no_slab_does_not_call_it(self, project, capsys, monkeypatch):
        import pilot_assist_feature_log as feature_log

        monkeypatch.setattr(feature_log, "add_entry", lambda *_args: (True, "logged"))

        atk.main(["--project", str(project), "pilot-assist", "summary", "--stage", "verify", "--change", "The app was run."])

        assert "learn explain" not in capsys.readouterr().err

    def test_the_prompt_is_short_and_asks_for_what_the_user_wanted(self):
        text = learning.PROMPT_FILE.read_text()

        assert len(text.split()) <= 300  # it is read after every slab
        for wanted in ("connect", "setting", "syntax", "Check it yourself", "learn idea", "never its value", "exam"):
            assert wanted in text, wanted


class TestPatternsAndBooks:
    """The user, 2026-12-24: name code and design patterns, and the toolkit's book knowledge when it was applied."""

    PATTERN = "Adapter: the shop calls our own refund function, so the payment library can be swapped."

    def _explained(self, project, capsys, pattern):
        assert _learn(project, "note", "--file", "cart/total.py", "--method", "round_total", "--item", "round totals", "--why", WHY, "--pattern", pattern) == 0
        capsys.readouterr()
        _learn(project, "explain", "--item", "round totals")
        return capsys.readouterr().out

    def test_a_pattern_is_shown_with_what_the_book_notes_say_of_it(self, project, capsys):
        out = self._explained(project, capsys, self.PATTERN)

        assert f"- **Pattern used:** {self.PATTERN}" in out
        line = next(one for one in out.split("\n") if one.startswith("- **From the toolkit's book notes"))
        assert "Adapter" in line and "|" not in line and "**" not in line.split(":**", 1)[1]
        assert "GoF" in line  # the notes name their sources; the reader is told which

    @pytest.mark.parametrize("pattern", ["Guard clause: a wrong refund is sent back first.", "a: too short to look up", "for: a word that stands in every line"])
    def test_no_book_is_named_for_a_pattern_the_notes_do_not_have(self, project, capsys, pattern):
        out = self._explained(project, capsys, pattern)

        assert "**Pattern used:**" in out and "- **From the toolkit's book notes" not in out

    @pytest.mark.parametrize("name", ["Adapter pattern", "adapter", "The Adapter Pattern"])
    def test_the_name_is_found_however_it_is_written(self, name):
        assert "Adapter" in learning.from_the_books(name)

    @pytest.mark.parametrize("name", ["Clean", "Data", "Strategy for refunds"])
    def test_the_first_word_of_an_entry_is_not_its_name(self, name):
        assert learning.from_the_books(name) == ""

    def test_an_entry_that_lists_several_is_found_by_each_first_name(self):
        assert "Circuit breakers" in learning.from_the_books("Circuit breaker")
        assert "Single Responsibility" in learning.from_the_books("Single Responsibility Principle")

    def test_notes_on_one_platform_are_kept_to_its_files(self):
        """The Android notes on Repository speak of ViewModel and Room: no use to the reader of a Python shop."""
        assert "ViewModel" in learning.from_the_books("Repository", "app/RefundRepository.kt")
        assert learning.from_the_books("Repository", "shop/refunds.py") == ""

    def test_a_pattern_explained_before_is_only_named(self, project, capsys):
        _learn(project, "idea", "--name", "Adapter", "--text", "An adapter puts our own function in front of a library.")

        out = self._explained(project, capsys, self.PATTERN)

        assert "**Pattern used:**" in out and "- **From the toolkit's book notes" not in out

    def test_a_note_with_no_pattern_says_nothing_of_one(self, project):
        _note(project)
        assert "Pattern used" not in learning.explain(project, "round totals")

    def test_without_the_book_notes_the_explanation_still_comes(self, project, monkeypatch, tmp_path):
        monkeypatch.setattr(learning, "BOOK_NOTES", tmp_path / "none.json")
        assert learning.from_the_books("Adapter") == ""

    def test_the_prompt_and_the_skill_ask_for_it(self):
        prompt, skill = learning.PROMPT_FILE.read_text(), (ROOT / "skills" / "learning" / "SKILL.md").read_text()
        assert "Pattern used" in prompt and "book" in prompt and "--pattern" in skill


@pytest.mark.parametrize("plan", ['{"slabs": null}', '{"slabs": 3}', "[]"])
def test_a_plan_whose_slabs_are_no_list_gives_no_reasons_and_no_crash(tmp_path, plan):
    (tmp_path / ".scratch").mkdir()
    (tmp_path / ".scratch" / "execution-plan.json").write_text(plan)

    assert learning._plan_reasons(tmp_path) == {}
