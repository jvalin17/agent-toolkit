#!/usr/bin/env python3
"""Tests for roles/audit.py — session audit CLI."""

import json
from pathlib import Path

import pytest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles"))


class TestParseSession:
    def test_parses_tool_calls(self, tmp_path):
        from audit import parse_session

        log = tmp_path / "session.jsonl"
        log.write_text("\n".join([
            json.dumps({"message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}
            ]}}),
            json.dumps({"message": {"content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": "foo.py"}}
            ]}}),
            json.dumps({"message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "git status"}}
            ]}}),
        ]))

        data = parse_session(log)
        assert data["tools"]["Bash"] == 2
        assert data["tools"]["Read"] == 1
        assert data["total_entries"] == 3

    def test_tracks_skill_invocations(self, tmp_path):
        from audit import parse_session

        log = tmp_path / "session.jsonl"
        log.write_text(json.dumps({"message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": "precommit"}}
        ]}}))

        data = parse_session(log)
        assert data["skills"] == ["precommit"]

    def test_tracks_agent_spawns(self, tmp_path):
        from audit import parse_session

        log = tmp_path / "session.jsonl"
        log.write_text(json.dumps({"message": {"content": [
            {"type": "tool_use", "name": "Agent", "input": {"description": "Research patterns"}}
        ]}}))

        data = parse_session(log)
        assert data["agents"] == ["Research patterns"]

    def test_handles_empty_log(self, tmp_path):
        from audit import parse_session

        log = tmp_path / "session.jsonl"
        log.write_text("")

        data = parse_session(log)
        assert data["total_entries"] == 0
        assert data["tools"] == {}

    def test_handles_malformed_json(self, tmp_path):
        from audit import parse_session

        log = tmp_path / "session.jsonl"
        log.write_text("not json\n{bad json}\n")

        data = parse_session(log)
        assert data["total_entries"] == 2
        assert data["tools"] == {}


class TestFormatAudit:
    def test_formats_basic_audit(self):
        from audit import format_audit

        data = {
            "session_id": "test-123",
            "total_entries": 5,
            "tools": {"Bash": 3, "Read": 2},
            "skills": ["/precommit"],
            "agents": ["Research"],
            "role_mentions": {},
        }

        text = format_audit(data)
        assert "test-123" in text
        assert "Bash: 3" in text
        assert "/precommit" in text
        assert "Research" in text

    def test_formats_empty_session(self):
        from audit import format_audit

        data = {
            "session_id": "empty",
            "total_entries": 0,
            "tools": {},
            "skills": [],
            "agents": [],
            "role_mentions": {},
        }

        text = format_audit(data)
        assert "empty" in text
        assert "(none)" in text


def _write_session(folder: Path, session: str, agents: list) -> Path:
    """A session log with its subagent logs, in the layout Claude Code writes."""
    log = folder / f"{session}.jsonl"
    log.write_text(json.dumps({"message": {"id": "m0", "usage": {"input_tokens": 1000, "output_tokens": 200}, "content": [
        {"type": "tool_use", "name": "Agent", "input": {"description": agent["description"]}} for agent in agents
    ]}}) + "\n")
    subagents = folder / session / "subagents"
    subagents.mkdir(parents=True)
    for number, agent in enumerate(agents):
        (subagents / f"agent-a{number}.meta.json").write_text(json.dumps(
            {"description": agent["description"], "model": agent.get("model", "haiku")}
        ))
        lines = []
        for turn, path in enumerate(agent.get("reads", [])):
            lines.append(json.dumps({"message": {"id": f"t{turn}", "usage": agent["usage"], "content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": path}}
            ]}}))
        if not lines:
            lines.append(json.dumps({"message": {"id": "t0", "usage": agent["usage"], "content": []}}))
        lines.append(lines[-1])  # the same message written twice, as a streamed reply is
        (subagents / f"agent-a{number}.jsonl").write_text("\n".join(lines) + "\n")
    return log


SECURITY_REVIEW = {
    "description": "Security role review",
    "reads": ["/toolkit/roles/security/role.md", "/toolkit/roles/security/knowledge/owasp.md", "/shop/api/login.py"],
    "usage": {"input_tokens": 100, "cache_creation_input_tokens": 4000, "cache_read_input_tokens": 9000, "output_tokens": 300},
}
PLAIN_REVIEW = {
    "description": "Review secret-path protection",
    "reads": ["/shop/hooks/secret_paths.py"],
    "usage": {"input_tokens": 50, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 2000, "output_tokens": 150},
}
ROLES = ["architect", "data-engineer", "dba", "security"]


class TestRoleCost:
    def test_parse_agent_runs_gives_each_agents_tokens_once_per_message(self, tmp_path):
        from audit import parse_agent_runs

        log = _write_session(tmp_path, "s1", [SECURITY_REVIEW, PLAIN_REVIEW])
        runs = {run["description"]: run for run in parse_agent_runs(log, ROLES)}

        security = runs["Security role review"]
        assert security["role"] == "security"
        assert security["new_tokens"] == 3 * (100 + 4000 + 300)
        assert security["cached_tokens"] == 3 * 9000
        assert security["role_files_read"] == 2
        assert security["model"] == "haiku"
        assert runs["Review secret-path protection"]["role"] is None

    def test_parse_agent_runs_without_a_subagent_folder_is_empty(self, tmp_path):
        from audit import parse_agent_runs

        log = tmp_path / "old.jsonl"
        log.write_text("{}\n")

        assert parse_agent_runs(log, ROLES) == []

    def test_role_of_reads_the_description_or_the_role_files_opened(self):
        from audit import role_of

        assert role_of("Data engineer role review", [], ROLES) == "data-engineer"
        assert role_of("Review as DBA", ["/toolkit/roles/dba/role.md"], ROLES) == "dba"
        assert role_of("Check the queries", ["/toolkit/roles/dba/knowledge/indexes.md"], ROLES) == "dba"
        assert role_of("Review the architecture docs", ["/shop/docs/architecture.md"], ROLES) is None

    def test_role_report_adds_up_per_role_and_lists_roles_never_used(self, tmp_path):
        from audit import role_report

        first = _write_session(tmp_path, "s1", [SECURITY_REVIEW, PLAIN_REVIEW])
        second = _write_session(tmp_path, "s2", [SECURITY_REVIEW])
        report = role_report([first, second], ROLES)

        assert report["sessions"] == 2
        assert report["roles"]["security"] == {
            "reviews": 2, "new_tokens": 2 * 13200, "cached_tokens": 2 * 27000, "role_files_read": 4,
        }
        assert report["never_used"] == ["architect", "data-engineer", "dba"]
        assert report["other_agents"] == {"runs": 1, "new_tokens": 200, "cached_tokens": 2000}

    def test_format_role_report_shows_the_most_expensive_role_first(self, tmp_path):
        from audit import format_role_report, role_report

        dba_review = dict(SECURITY_REVIEW, description="DBA role review", reads=["/toolkit/roles/dba/role.md"])
        log = _write_session(tmp_path, "s1", [dba_review, SECURITY_REVIEW])
        text = format_role_report(role_report([log], ROLES))

        assert text.index("security") < text.index("dba")
        assert "13,200" in text
        assert "Never used (2): architect, data-engineer" in text

    def test_known_roles_are_the_folders_with_a_role_file(self, tmp_path):
        from audit import known_roles

        (tmp_path / "security").mkdir()
        (tmp_path / "security" / "role.md").write_text("# Security\n")
        (tmp_path / "__pycache__").mkdir()

        assert known_roles(tmp_path) == ["security"]
        assert "backend" in known_roles()

    def test_find_all_logs_covers_every_project(self, tmp_path, monkeypatch):
        from audit import find_all_logs

        for project in ("-Users-maria-shop", "-Users-maria-blog"):
            (tmp_path / ".claude" / "projects" / project).mkdir(parents=True)
            (tmp_path / ".claude" / "projects" / project / "s.jsonl").write_text("{}\n")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        assert len(find_all_logs()) == 2


class TestRoleCostShare:
    def test_role_report_gives_the_main_sessions_tokens_for_comparison(self, tmp_path):
        from audit import format_role_report, role_report

        log = _write_session(tmp_path, "s1", [SECURITY_REVIEW])
        report = role_report([log], ROLES)

        assert report["main_sessions"] == {"new_tokens": 1200, "cached_tokens": 0}
        assert "Main sessions: 1,200 new tokens" in format_role_report(report)


class TestOverallUsage:
    def test_usage_report_adds_up_tokens_agents_and_skills_per_project(self, tmp_path):
        from audit import format_usage_report, usage_report

        shop = tmp_path / "-Users-maria-shop"
        shop.mkdir()
        first = _write_session(shop, "s1", [SECURITY_REVIEW, PLAIN_REVIEW])
        with first.open("a") as handle:
            handle.write(json.dumps({"message": {"id": "m1", "content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": "precommit"}},
                {"type": "tool_use", "name": "Skill", "input": {"skill": "precommit"}},
                {"type": "tool_use", "name": "Skill", "input": {"skill": "reviewer"}},
            ]}}) + "\n")
        report = usage_report([first])

        assert report["projects"]["-Users-maria-shop"] == {
            "sessions": 1, "main_new_tokens": 1200, "agent_runs": 2, "agent_new_tokens": 13400,
        }
        assert report["skills"] == {"precommit": 2, "reviewer": 1}
        text = format_usage_report(report)
        assert "-Users-maria-shop" in text and "14,600" in text
        assert text.index("/precommit") < text.index("/reviewer")


class TestReadingOneLog:
    def test_read_agent_log_counts_tokens_tools_and_files_and_skips_broken_lines(self, tmp_path):
        from audit import _read_agent_log

        log = tmp_path / "agent-a1.jsonl"
        usage = {"input_tokens": 10, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 7000, "output_tokens": 40}
        reply = json.dumps({"message": {"id": "r1", "usage": usage, "content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "/shop/api/orders.py"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}},
        ]}})
        log.write_text("\n".join([reply, reply, "not json", json.dumps({"message": "plain text"}), ""]))

        assert _read_agent_log(log) == {
            "new_tokens": 550, "cached_tokens": 7000, "tool_calls": 2, "files_read": ["/shop/api/orders.py"],
        }

    def test_format_usage_report_puts_the_costliest_project_first_and_says_when_no_skill_ran(self):
        from audit import format_usage_report

        text = format_usage_report({"skills": {}, "projects": {
            "-Users-maria-blog": {"sessions": 1, "main_new_tokens": 900, "agent_runs": 0, "agent_new_tokens": 0},
            "-Users-maria-shop": {"sessions": 3, "main_new_tokens": 40000, "agent_runs": 2, "agent_new_tokens": 2500},
        }})

        assert text.index("-Users-maria-shop") < text.index("-Users-maria-blog")
        assert "42,500" in text
        assert "(none)" in text
