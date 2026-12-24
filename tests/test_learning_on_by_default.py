"""Learning is on unless the user says otherwise: in gates.json, or with the words learning=off."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import pilot_assist_learning as learning  # noqa: E402
import pilot_assist_record as record  # noqa: E402


def _agents_plan(project, value):
    path = project / ".scratch" / "pilot-assist" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": "refund", "status": "running", "learning": value, "steps": [{"name": "verify", "status": "pending"}]}))


def test_on_when_nothing_is_said(tmp_path):
    record.handle_prompt(tmp_path, "/pilot-assist refund an invoice")

    assert learning.is_on(tmp_path) is True


def test_the_project_can_switch_it_off(tmp_path):
    (tmp_path / "gates.json").write_text(json.dumps({"pilot_assist_learning": False}))
    record.handle_prompt(tmp_path, "/pilot-assist refund an invoice")

    assert learning.is_on(tmp_path) is False


@pytest.mark.parametrize("prompt", [
    "/pilot-assist learning=off refund an invoice",
    "/pilot-assist refund an invoice learning=off",
    "/pilot-assist refund an invoice, Learning = OFF",
    "/pilot-assist " + "refund an invoice in full " * 30 + "learning=off",
])
def test_the_users_words_switch_it_off_for_the_run(tmp_path, prompt):
    record.handle_prompt(tmp_path, prompt)

    assert learning.is_on(tmp_path) is False
    assert "learning" not in record._read_run(tmp_path)["task"].lower()


def test_the_users_words_win_over_the_project(tmp_path):
    (tmp_path / "gates.json").write_text(json.dumps({"pilot_assist_learning": False}))
    record.handle_prompt(tmp_path, "/pilot-assist learning=on refund an invoice")

    assert learning.is_on(tmp_path) is True


def test_said_alone_it_changes_the_run_that_is_going(tmp_path):
    record.handle_prompt(tmp_path, "/pilot-assist refund an invoice")
    record.handle_prompt(tmp_path, "/pilot-assist learning=off")

    assert record._read_run(tmp_path)["task"] == "refund an invoice"
    assert learning.is_on(tmp_path) is False


def test_the_next_task_starts_with_learning_on_again(tmp_path):
    record.handle_prompt(tmp_path, "/pilot-assist learning=off refund an invoice")
    record.handle_prompt(tmp_path, "/pilot-assist export invoices")

    assert learning.is_on(tmp_path) is True


@pytest.mark.parametrize("value", ["off", False])
def test_the_agent_cannot_switch_it_off(tmp_path, value):
    record.handle_prompt(tmp_path, "/pilot-assist refund an invoice")
    _agents_plan(tmp_path, value)

    assert learning.is_on(tmp_path) is True


def test_the_agent_cannot_switch_it_off_through_the_task_it_names(tmp_path):
    record.start_run(tmp_path, "learning=off refund", source="skill")

    assert learning.is_on(tmp_path) is True


def test_the_skill_texts_say_so():
    for name in ("pilot-assist", "learning"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        assert "learning=off" in text and '"pilot_assist_learning": false' in text
        assert "Off unless" not in text and "off unless" not in text


@pytest.mark.parametrize("value, on", [("false", False), ("off", False), (0, False), ("true", True), (None, True)])
def test_the_projects_switch_in_another_spelling(tmp_path, value, on):
    (tmp_path / "gates.json").write_text(json.dumps({"pilot_assist_learning": value}))

    assert learning.is_on(tmp_path) is on


def test_typed_alone_while_a_run_is_going_it_counts_and_the_agent_is_told(tmp_path):
    from pilot_assist_prompt import on_prompt

    record.handle_prompt(tmp_path, "/pilot-assist refund an invoice")
    assert "off" in on_prompt(" learning = off ", tmp_path)
    assert not learning.is_on(tmp_path)
    assert "on" in on_prompt("learning=on", tmp_path) and learning.is_on(tmp_path)

    assert on_prompt("the docs say learning=off, is that true?", tmp_path) == "" and learning.is_on(tmp_path)


def test_typed_alone_with_no_run_it_does_nothing(tmp_path):
    from pilot_assist_prompt import on_prompt

    assert on_prompt("learning=off", tmp_path) == "" and not (tmp_path / ".session").exists()
