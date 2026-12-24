#!/usr/bin/env python3
"""Session audit — see what the agent actually did.

Shows tool calls, skill invocations, agent spawns, and role usage.
Reads Claude Code session JSONL logs.

Usage:
  python3 roles/audit.py                    # current/latest session
  python3 roles/audit.py <session-id>       # specific session
  python3 roles/audit.py --all              # all sessions for current project
  python3 roles/audit.py --roles            # what each role's reviews cost, this project
  python3 roles/audit.py --roles --everywhere   # the same, across every project
  python3 roles/audit.py --usage --everywhere   # tokens per project, and how often each skill ran
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional


def find_session_logs(project_dir: Optional[Path] = None) -> List[Path]:
    """Find Claude Code session JSONL files for a project."""
    claude_dir = Path.home() / ".claude" / "projects"
    if not claude_dir.is_dir():
        return []

    if project_dir is None:
        project_dir = Path.cwd()

    # Convert project path to Claude's directory naming
    project_slug = str(project_dir).replace("/", "-")
    project_log_dir = claude_dir / project_slug

    if not project_log_dir.is_dir():
        # Try to find a match
        for d in claude_dir.iterdir():
            if str(project_dir).replace("/", "-").lstrip("-") in d.name:
                project_log_dir = d
                break

    if not project_log_dir.is_dir():
        return []

    return sorted(project_log_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)


def parse_session(log_path: Path) -> Dict:
    """Parse a session JSONL file into structured audit data."""
    tools: Dict[str, int] = {}
    skills: List[str] = []
    agents: List[str] = []
    role_mentions: Dict[str, int] = {}
    total_entries = 0

    for line in log_path.read_text(errors="ignore").split("\n"):
        if not line.strip():
            continue
        total_entries += 1

        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        msg = entry.get("message", {})
        content = msg.get("content", [])

        if isinstance(content, list):
            for block in content:
                if block.get("type") == "tool_use":
                    name = block.get("name", "unknown")
                    tools[name] = tools.get(name, 0) + 1

                    if name == "Skill":
                        skill = block.get("input", {}).get("skill", "?")
                        skills.append(skill)

                    elif name == "Agent":
                        desc = block.get("input", {}).get("description", "?")
                        agents.append(desc)

        # Check for role mentions in hook context
        if isinstance(content, str) and "ACTIVE ROLES:" in content:
            # Extract role names
            for part in content.split("ACTIVE ROLES:")[1:]:
                roles_line = part.split("\n")[0].strip()
                for role in roles_line.split(","):
                    role = role.strip()
                    if role:
                        role_mentions[role] = role_mentions.get(role, 0) + 1

    return {
        "session_id": log_path.stem,
        "file": str(log_path),
        "total_entries": total_entries,
        "tools": tools,
        "skills": skills,
        "agents": agents,
        "role_mentions": role_mentions,
    }


def find_all_logs() -> List[Path]:
    """Session logs of every project, oldest first."""
    claude_dir = Path.home() / ".claude" / "projects"
    if not claude_dir.is_dir():
        return []
    return sorted(claude_dir.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)


def known_roles(roles_dir: Optional[Path] = None) -> List[str]:
    """Names of the role folders: the ones that hold a role.md."""
    roles_dir = roles_dir or Path(__file__).resolve().parent
    return sorted(d.name for d in roles_dir.iterdir() if (d / "role.md").is_file())


def role_of(description: str, files_read: List[str], roles: List[str]) -> Optional[str]:
    """The role an agent reviewed as: named in its description, or the role whose files it opened."""
    words = re.sub(r"[^a-z0-9]+", " ", description.lower()).strip()
    for role in sorted(roles, key=len, reverse=True):
        name = role.replace("-", " ")
        if re.search(rf"\b{re.escape(name)} role\b|\bas {re.escape(name)}\b", words):
            return role
    opened = [m.group(1) for path in files_read for m in [re.search(r"/roles/([^/]+)/", path)] if m]
    opened = [role for role in opened if role in roles]
    return max(set(opened), key=opened.count) if opened else None


def _read_agent_log(log_path: Path) -> Dict:
    """Tokens, tool calls and files read in one log. A message written twice is counted once."""
    seen = set()
    new_tokens = cached_tokens = tool_calls = 0
    files_read: List[str] = []
    for line in log_path.read_text(errors="ignore").split("\n"):
        try:
            msg = json.loads(line).get("message") or {}
        except (json.JSONDecodeError, AttributeError):
            continue
        if not isinstance(msg, dict) or msg.get("id") in seen:
            continue
        seen.add(msg.get("id"))
        usage = msg.get("usage") or {}
        new_tokens += sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "output_tokens"))
        cached_tokens += usage.get("cache_read_input_tokens") or 0
        content = msg.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                tool_calls += 1
                if block.get("name") == "Read":
                    files_read.append(str((block.get("input") or {}).get("file_path", "")))
    return {"new_tokens": new_tokens, "cached_tokens": cached_tokens, "tool_calls": tool_calls, "files_read": files_read}


def parse_agent_runs(log_path: Path, roles: List[str]) -> List[Dict]:
    """One entry per subagent of a session: what it was for, its role, and what it cost."""
    subagents = log_path.with_suffix("") / "subagents"
    runs = []
    for agent_log in sorted(subagents.glob("agent-*.jsonl")) if subagents.is_dir() else []:
        try:
            meta = json.loads(agent_log.with_suffix(".meta.json").read_text(errors="ignore"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        read = _read_agent_log(agent_log)
        description = str(meta.get("description", "?"))
        runs.append({
            "description": description,
            "model": meta.get("model", "?"),
            "role": role_of(description, read["files_read"], roles),
            "new_tokens": read["new_tokens"],
            "cached_tokens": read["cached_tokens"],
            "tool_calls": read["tool_calls"],
            "role_files_read": sum(1 for path in read["files_read"] if "/roles/" in path),
        })
    return runs


def role_report(log_paths: List[Path], roles: List[str]) -> Dict:
    """Across sessions: reviews and tokens per role, the roles never used, and the other agents."""
    per_role: Dict[str, Dict[str, int]] = {}
    other = {"runs": 0, "new_tokens": 0, "cached_tokens": 0}
    main = {"new_tokens": 0, "cached_tokens": 0}
    for log_path in log_paths:
        session = _read_agent_log(log_path)
        main["new_tokens"] += session["new_tokens"]
        main["cached_tokens"] += session["cached_tokens"]
        for run in parse_agent_runs(log_path, roles):
            if run["role"] is None:
                other["runs"] += 1
                other["new_tokens"] += run["new_tokens"]
                other["cached_tokens"] += run["cached_tokens"]
                continue
            total = per_role.setdefault(
                run["role"], {"reviews": 0, "new_tokens": 0, "cached_tokens": 0, "role_files_read": 0}
            )
            total["reviews"] += 1
            for key in ("new_tokens", "cached_tokens", "role_files_read"):
                total[key] += run[key]
    return {
        "sessions": len(log_paths),
        "main_sessions": main,
        "roles": per_role,
        "never_used": [role for role in roles if role not in per_role],
        "other_agents": other,
    }


def format_role_report(report: Dict) -> str:
    """The role report as a table, most expensive role first."""
    lines = [
        f"Sessions read: {report['sessions']}",
        "",
        f"{'Role':<18}{'Reviews':>8}{'New tokens':>14}{'Cached tokens':>16}{'Role files read':>17}",
    ]
    for role, total in sorted(report["roles"].items(), key=lambda item: -item[1]["new_tokens"]):
        lines.append(
            f"{role:<18}{total['reviews']:>8}{total['new_tokens']:>14,}{total['cached_tokens']:>16,}"
            f"{total['role_files_read']:>17}"
        )
    if not report["roles"]:
        lines.append("(no role reviews found)")
    other = report["other_agents"]
    main = report["main_sessions"]
    lines.append("")
    lines.append(f"Main sessions: {main['new_tokens']:,} new tokens, {main['cached_tokens']:,} cached tokens")
    lines.append(
        f"Other agents: {other['runs']} runs, {other['new_tokens']:,} new tokens, "
        f"{other['cached_tokens']:,} cached tokens"
    )
    lines.append(f"Never used ({len(report['never_used'])}): {', '.join(report['never_used']) or '(none)'}")
    lines.append("")
    lines.append("New tokens: input, cache writes and output. Cached tokens are re-read at a lower price.")
    return "\n".join(lines)


def usage_report(log_paths: List[Path]) -> Dict:
    """Overall use: tokens and agent runs per project, and how often each skill was invoked."""
    projects: Dict[str, Dict[str, int]] = {}
    skills: Dict[str, int] = {}
    for log_path in log_paths:
        total = projects.setdefault(
            log_path.parent.name, {"sessions": 0, "main_new_tokens": 0, "agent_runs": 0, "agent_new_tokens": 0}
        )
        total["sessions"] += 1
        total["main_new_tokens"] += _read_agent_log(log_path)["new_tokens"]
        for run in parse_agent_runs(log_path, []):
            total["agent_runs"] += 1
            total["agent_new_tokens"] += run["new_tokens"]
        for skill in parse_session(log_path)["skills"]:
            skills[skill] = skills.get(skill, 0) + 1
    return {"projects": projects, "skills": skills}


def format_usage_report(report: Dict) -> str:
    """The usage report as two tables: projects by tokens, skills by count."""
    lines = [f"{'Project':<48}{'Sessions':>9}{'Agent runs':>11}{'New tokens':>14}"]
    spent = lambda total: total["main_new_tokens"] + total["agent_new_tokens"]  # noqa: E731
    for name, total in sorted(report["projects"].items(), key=lambda item: -spent(item[1])):
        lines.append(f"{name[-47:]:<48}{total['sessions']:>9}{total['agent_runs']:>11}{spent(total):>14,}")
    lines.append("")
    lines.append("Skills invoked:")
    for skill, count in sorted(report["skills"].items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"  /{skill}: {count}")
    if not report["skills"]:
        lines.append("  (none)")
    return "\n".join(lines)


def format_audit(data: Dict) -> str:
    """Format audit data as readable text."""
    lines = [
        f"Session: {data['session_id']}",
        f"Entries: {data['total_entries']}",
        "",
        "Tool Calls:",
    ]

    for name, count in sorted(data["tools"].items(), key=lambda x: -x[1]):
        lines.append(f"  {name}: {count}")

    lines.append(f"\nSkills Invoked ({len(data['skills'])}):")
    for s in data["skills"]:
        lines.append(f"  /{s}")
    if not data["skills"]:
        lines.append("  (none)")

    lines.append(f"\nAgent Spawns ({len(data['agents'])}):")
    for a in data["agents"]:
        lines.append(f"  {a}")
    if not data["agents"]:
        lines.append("  (none)")

    if data["role_mentions"]:
        lines.append(f"\nRoles Detected:")
        for role, count in sorted(data["role_mentions"].items(), key=lambda x: -x[1]):
            lines.append(f"  {role}: mentioned {count}x")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit agent session — what did it actually do?")
    parser.add_argument("session_id", nargs="?", help="Session ID (default: latest)")
    parser.add_argument("--all", action="store_true", help="Show all sessions")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--roles", action="store_true", help="What each role's reviews cost")
    parser.add_argument("--usage", action="store_true", help="Tokens per project and skill counts")
    parser.add_argument("--everywhere", action="store_true", help="With --roles or --usage: every project")

    args = parser.parse_args()

    logs = find_all_logs() if (args.roles or args.usage) and args.everywhere else find_session_logs()
    if not logs:
        print("No session logs found.", file=sys.stderr)
        return 1

    if args.usage:
        usage = usage_report(logs)
        print(json.dumps(usage, indent=2) if args.json else format_usage_report(usage))
        return 0

    if args.roles:
        report = role_report(logs, known_roles())
        print(json.dumps(report, indent=2) if args.json else format_role_report(report))
        return 0

    if args.all:
        for log in logs:
            data = parse_session(log)
            if args.json:
                print(json.dumps(data, indent=2))
            else:
                print(format_audit(data))
                print("\n" + "=" * 40 + "\n")
    else:
        if args.session_id:
            log = next((l for l in logs if args.session_id in l.stem), None)
            if not log:
                print(f"Session {args.session_id} not found.", file=sys.stderr)
                return 1
        else:
            log = logs[-1]  # latest

        data = parse_session(log)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print(format_audit(data))

    return 0


if __name__ == "__main__":
    sys.exit(main())
