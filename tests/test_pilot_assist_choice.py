"""Pilot-assist is the user's choice: "no" at the start switches it off, and nothing pushes the agent into it."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts"), str(ROOT)]

import pilot_assist_record as record  # noqa: E402
from route_to_skill import run_route_to_skill  # noqa: E402


@pytest.fixture
def shop(tmp_path):
    (tmp_path / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist": False}))
    return tmp_path


def _type(project, prompt):
    return run_route_to_skill(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}), project)[1]


@pytest.mark.parametrize("prompt", ["/pilot-assist add refunds", "pilot-assist: add refunds", "/pilot-assist"])
def test_switched_off_no_run_opens_and_the_agent_is_told_why(shop, prompt):
    told = _type(shop, prompt)

    assert not record.run_is_open(shop)
    assert "switched off for this project" in told and "agent-toolkit-setup" in told


@pytest.mark.parametrize("source", ["prompt", "stamp", "plan"])
def test_switched_off_no_other_way_opens_one(shop, source):
    assert record.start_run(shop, "add refunds", source=source) is False
    assert not record.run_is_open(shop)


def test_switched_off_a_request_to_build_does_not_point_to_it(shop):
    told = _type(shop, "build a refund page for the shop")

    assert told and "/pilot-assist" not in told


def test_a_run_that_was_open_goes_on_and_can_be_stopped(shop):
    """Switching it off is about new runs: the checks of a run that is going do not vanish half way."""
    (shop / "gates.json").write_text(json.dumps({"mode": "default"}))
    _type(shop, "/pilot-assist add refunds")
    (shop / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist": False}))

    assert record.run_is_open(shop) and "switched off" not in _type(shop, "/pilot-assist")
    _type(shop, "/pilot-assist stop")
    assert not record.run_is_open(shop)


@pytest.mark.parametrize("config", [{"mode": "default"}, {"mode": "default", "pilot_assist": True}])
def test_left_alone_or_switched_on_it_works_as_before(tmp_path, config):
    (tmp_path / "gates.json").write_text(json.dumps(config))

    assert "/pilot-assist" in _type(tmp_path, "build a refund page for the shop")
    _type(tmp_path, "/pilot-assist add refunds")
    assert record.run_is_open(tmp_path)


def test_the_skill_knows_both_switches():
    text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text()
    assert '`"pilot_assist": false`' in text and '`"pilot_assist_exam": false`' in text
