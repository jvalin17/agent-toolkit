"""Promises in the docs that the review of 2026-12-24 found to be wrong, each checked against the code."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts")]

from host_config import load_host_config

SKILLS = sorted(path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md"))


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_the_index_and_the_next_steps_name_only_skills_that_exist():
    listed = re.findall(r"^\| ([a-z_-]+) \|", _read("rules/skills-index.md"), re.MULTILINE)
    told = re.findall(r"run /([a-z_-]+)", _read("hooks/next_steps.py"))

    assert [name for name in listed + told if name not in SKILLS and name != "skill"] == []


def test_the_docs_index_counts_the_skills_right():
    assert set(re.findall(r"(\d+) skills", _read("docs/README.md"))) == {str(len(SKILLS))}


def test_learning_is_described_as_on_unless_switched_off():
    import toolkit_settings

    assert next(one for one in toolkit_settings.SETTINGS if one.key == "pilot_assist_learning").default is True
    assert "off unless asked for" not in _read("rules/skills-index.md")


@pytest.mark.parametrize("host, name", [("gemini", "Gemini"), ("windsurf", "Windsurf")])
def test_a_host_with_hooks_is_not_said_to_have_none(host, name):
    assert load_host_config(host)["hooks"] != "cli_only"
    assert [line for line in _read("docs/configuration.md").splitlines() if re.search(name + r"[^.]*have no hooks", line)] == []


def test_the_keep_list_is_described_as_the_whole_list():
    row = next(line for line in _read("docs/configuration.md").splitlines() if line.startswith("| `cleanup_keep`"))

    assert "whole list" in row and "More `.md` files" not in row


def test_guarded_is_not_said_to_hold_a_push():
    """`--guarded` keeps the default gates, and those check commits only."""
    assert "requires `/evaluate` before push" not in _read("docs/workflow.md")
    assert "Production — eval on push" not in _read("scripts/setup_modes.py")


def test_the_gate_rules_name_the_checks_of_a_run():
    rules = _read("shared/GATE-RULES.md")

    assert "If a requirement is not on this list, it does not exist" not in rules
    assert "What the gate prints counts" in rules


def test_the_start_text_names_every_folder_the_toolkit_writes():
    import pilot_assist_exam

    assert pilot_assist_exam.REPORT_DIR + "/" in _read("scripts/setup_modes_data.py")
