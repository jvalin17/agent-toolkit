"""One table says which model a tier is. No other code names a model."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "roles"))
sys.path.insert(0, str(ROOT / "hooks"))

import agent_taxonomy  # noqa: E402
import learn  # noqa: E402
import model_tiers  # noqa: E402
import orchestrator  # noqa: E402
import taxonomy_enforce  # noqa: E402

PRODUCT = re.compile(r"\b(?:haiku|sonnet|opus|fable)\b|claude-[a-z]+-\d|gemini-\d|gpt-\d", re.IGNORECASE)


@pytest.mark.parametrize("folder", ["roles", "hooks", "gate", "scripts", "functions", "toolkit_mcp"])
def test_no_code_names_a_model(folder):
    named = [
        f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
        for path in sorted((ROOT / folder).rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if PRODUCT.search(line)
    ]

    assert named == []


def test_every_name_in_a_tier_has_an_id_and_one_tier():
    table = json.loads((ROOT / "roles" / "models.json").read_text())
    names = [name for tier in model_tiers.TIERS for name in table["tiers"][tier].values()]

    assert len(names) == len(set(names))
    assert set(names) <= set(table["ids"])


def test_changing_the_table_changes_every_user_of_it(monkeypatch):
    """A new cheapest model is one edit."""
    table = json.loads((ROOT / "roles" / "models.json").read_text())
    table["tiers"]["cheap"]["anthropic"] = "tiny"
    table["ids"]["tiny"] = "vendor-tiny-9"
    monkeypatch.setattr(model_tiers, "_TABLE", table)

    assert agent_taxonomy.select_agent("fetch")["model_id"] == "vendor-tiny-9"
    assert 'model="tiny"' in taxonomy_enforce.check_model_match("", "cheap")["reason"]
    assert taxonomy_enforce.check_model_match("tiny", "expensive")["block"] is True
    assert model_tiers.model_id("tiny") == "vendor-tiny-9"
    step = {"type": "check", "description": "Lint", "model_tier": "cheap"}
    assert "tiny" in orchestrator._compact_step(1, step, "backend")


def test_the_learner_reads_the_table(monkeypatch):
    sent = {}

    class Answer:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"content": [{"type": "text", "text": "ok"}]}

    class Http:
        @staticmethod
        def post(_url, **kwargs):
            sent.update(kwargs["json"])
            return Answer()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(learn, "httpx", Http)

    learn.call_llm("hello")
    assert sent["model"] == model_tiers.model_id(model_tiers.name("mid"))
    learn.call_llm("hello", model="highest")
    assert sent["model"] == model_tiers.model_id(model_tiers.name("highest"))
    learn.call_llm("hello", model="vendor-exact-id")
    assert sent["model"] == "vendor-exact-id"


def test_the_manager_text_names_tiers_and_the_table():
    text = (ROOT / "roles" / "manager.md").read_text()

    assert "roles/models.json" in text
    assert not PRODUCT.search(text)


@pytest.mark.parametrize("tier", model_tiers.TIERS)
def test_an_api_id_has_the_tier_of_its_name(tier):
    """One name can sit inside the id of another, cheaper model."""
    for model in model_tiers.names([tier]):
        assert model_tiers.tier_of(model_tiers.model_id(model)) == tier


def test_the_ids_are_the_current_ones():
    """Checked against platform.claude.com/docs/en/models/overview on 2026-12-24."""
    assert [model_tiers.model_id(tier) for tier in model_tiers.TIERS] == [
        "-".join(("claude", *parts)) for parts in (("haiku", "5", "5"), ("sonnet", "5", "6"), ("opus", "5", "6"), ("fable", "5", "2"))]
