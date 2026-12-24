#!/usr/bin/env python3
"""doctor — one report of what is installed, what is enforced here, and what to fix.

Run it as `python3 scripts/atk.py doctor [--project DIR]`. It reads and
changes nothing. Exit code 1 when it finds a problem, 0 otherwise.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
for folder in (TOOLKIT_ROOT / "hooks", TOOLKIT_ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import dev_mode
import install_check
from gate_hook import load_gate_config
from host_config import load_host_config
from install_host_hooks import HOST_DEST
from languages import suggested_commands
from mode_resolver import MODES, STRICTEST_MODE, resolve_mode_from_config
from setup_modes_io import refused_commands

OK, NOTE, PROBLEM = "ok", "note", "problem"
LABELS = {OK: "ok", NOTE: "note", PROBLEM: "PROBLEM"}
# A folder in the project that says a host is used there.
PROJECT_FOLDERS = {
    ".cursor": "cursor", ".codex": "codex-cli", ".grok": "grok-build", ".windsurf": "windsurf", ".devin": "windsurf", ".gemini": "gemini",
}
ANOTHER_COPY = re.compile(r"(\S*/agent-toolkit[^/\s]*)/(?:hooks/|update\.sh)")


@dataclass
class Finding:
    level: str
    text: str
    fix: str = ""  # for a problem, the command that fixes it; for a note, the command to use


# --- Toolkit -----------------------------------------------------------------


def toolkit_version(toolkit: Path) -> str:
    """The package's release, or the tag or commit a checkout is at; "unknown" when it is neither."""
    def git(*args: str) -> str:
        try:
            result = subprocess.run(["git", "-C", str(toolkit), *args], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    packaged = toolkit.parent / "_version.py"
    if is_packaged(toolkit):
        found = re.search(r'__version__ = "([^"]+)"', packaged.read_text(encoding="utf-8"))
        return found.group(1) if found else "unknown"
    top_level = git("rev-parse", "--show-toplevel")
    if not top_level or os.path.realpath(top_level) != os.path.realpath(toolkit):
        return "unknown"
    return git("describe", "--tags", "--always", "--dirty") or "unknown"


def check_toolkit(toolkit: Path) -> list:
    return [Finding(OK, f"Version: {toolkit_version(toolkit)}"), Finding(OK, f"Location: {toolkit}")]


# --- Claude Code -------------------------------------------------------------


def _registered_hooks(claude_home: Path) -> list:
    """(event, matcher, command) for every hook command in Claude Code's settings."""
    try:
        hooks = json.loads((claude_home / "settings.json").read_text(encoding="utf-8")).get("hooks")
    except (OSError, ValueError, AttributeError):
        return []
    found = []
    for event, groups in (hooks.items() if isinstance(hooks, dict) else []):
        for group in (groups if isinstance(groups, list) else []):
            if not isinstance(group, dict):
                continue
            for hook in (group.get("hooks") if isinstance(group.get("hooks"), list) else []):
                if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                    found.append((event, str(group.get("matcher", "")), hook["command"]))
    return found


def _hook_findings(registered: list, toolkit: Path) -> tuple:
    """Findings about the registered hooks, and how many come from this copy."""
    mine = [entry for entry in registered if f"{toolkit}/" in entry[2]]
    others = sorted({
        match.group(1) for _, _, command in registered if f"{toolkit}/" not in command
        for match in [ANOTHER_COPY.search(command)] if match
    })
    findings = []
    if mine:
        findings.append(Finding(OK, f"Hooks: {len(mine)} registered from this copy"))
    for (event, _, command), count in sorted(Counter(mine).items()):
        if count > 1:
            name = command.rsplit("/", 1)[-1].split()[0]
            findings.append(Finding(
                PROBLEM, f"Hooks: {name} is registered {'twice' if count == 2 else f'{count} times'} on {event}, "
                f"so it runs {'twice' if count == 2 else f'{count} times'}",
                "remove the repeated entry from ~/.claude/settings.json"))
    if others:
        count = sum(1 for _, _, command in registered if f"{toolkit}/" not in command and ANOTHER_COPY.search(command))
        findings.append(Finding(
            PROBLEM, f"Hooks: {count} registered from another copy: {', '.join(others)}", f"cd {toolkit} && ./install.sh"))
    return findings, len(mine), bool(others)


def _link_findings(claude_home: Path, toolkit: Path) -> list:
    install = f"cd {toolkit} && ./install.sh"
    findings = []
    skills = sorted(path.parent.name for path in (toolkit / "skills").glob("*/SKILL.md"))
    missing = [name for name in skills if not (claude_home / "skills" / name / "SKILL.md").exists()]
    linked = f"Skills: {len(skills) - len(missing)} of {len(skills)} linked"
    findings.append(Finding(PROBLEM, f"{linked}; missing: {', '.join(missing)}", install) if missing else Finding(OK, linked))
    dangling, other_copy = [], []
    for folder in ("skills", "agents"):
        links = install_check.sort_links(claude_home / folder, toolkit)
        dangling += [link.name for link in links.dangling if link.name not in missing]
        other_copy += [link.name for link in links.other_copy]
    if dangling:
        findings.append(Finding(
            PROBLEM, f"Links: {len(dangling)} point at files this copy no longer has: {', '.join(dangling)}", install))
    if other_copy:
        findings.append(Finding(
            NOTE, f"Links: {len(other_copy)} point into another copy of the toolkit: {', '.join(other_copy)}"))
    return findings


def is_packaged(toolkit: Path) -> bool:
    """True for the copy inside the pip package, which reports and never installs hooks."""
    return toolkit.name == "_bundle" and (toolkit.parent / "_version.py").is_file()


def _packaged_hook_findings(registered: list) -> list:
    """The pip package's view: hooks belong to a git checkout, whose own doctor checks its links."""
    checkouts = Counter(
        match.group(1) for _, _, command in registered for match in [ANOTHER_COPY.search(command)] if match)
    if not checkouts:
        return [Finding(
            PROBLEM, "Hooks: none registered, so nothing is enforced in Claude Code",
            "git clone https://github.com/jvalin17/agent-toolkit && cd agent-toolkit && ./install.sh")]
    return [
        Finding(OK, f"Hooks: {count} registered from the checkout at {checkout}; "
                    "the pip package reports, the checkout enforces")
        for checkout, count in sorted(checkouts.items())
    ]


def check_claude_code(claude_home: Path, toolkit: Path) -> list:
    if not claude_home.is_dir():
        return [Finding(NOTE, "Claude Code is not set up on this machine")]
    hook_findings, mine, others = _hook_findings(_registered_hooks(claude_home), toolkit)
    plugin = install_check.plugin_copy(claude_home)
    if plugin == install_check.ENABLED and not mine and not others:
        return [Finding(OK, "Installed as a Claude Code plugin; hooks and skills come from the plugin copy")]
    if is_packaged(toolkit):
        return _packaged_hook_findings(_registered_hooks(claude_home))
    findings = []
    if plugin == install_check.ENABLED:
        key = next(iter(install_check._plugin_keys(claude_home)), "agent-toolkit@agent-toolkit")
        findings.append(Finding(
            PROBLEM, "Installed twice: this copy and an enabled plugin copy. Every hook runs twice",
            f"claude plugin disable {key}"))
    elif plugin == install_check.DISABLED:
        findings.append(Finding(NOTE, "Plugin copy: installed, disabled"))
    findings += hook_findings
    if not mine and not others:
        findings.append(Finding(
            PROBLEM, "Hooks: none registered, so nothing is enforced in Claude Code", f"cd {toolkit} && ./install.sh"))
    return findings + _link_findings(claude_home, toolkit)


# --- Hosts in the project ----------------------------------------------------


def check_hosts(project_dir: Path, toolkit: Path) -> list:
    """What each non-Claude host found in the project enforces."""
    findings = []
    hosts = sorted({host for folder, host in PROJECT_FOLDERS.items() if (project_dir / folder).is_dir()})
    for host in hosts:
        if load_host_config(host).get("hooks") != "structural" or host not in HOST_DEST:
            findings.append(Finding(
                NOTE, f"{host}: no hooks on this host; commits are gated only when made through atk",
                f'python3 {toolkit}/scripts/atk.py --project {project_dir} commit -m "message"'))
            continue
        install = f"{toolkit}/install.sh --host {host} --project {project_dir}"
        try:
            content = (project_dir / HOST_DEST[host]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            findings.append(Finding(PROBLEM, f"{host}: hooks are not installed, so nothing is enforced", install))
            continue
        if str(toolkit) in content and "host_hook.py" not in content:
            findings.append(Finding(PROBLEM, f"{host}: the hooks file is from an earlier version, in a form {host} does not read", install))
        elif str(toolkit) in content:
            findings.append(Finding(OK, f"{host}: hooks installed; commit and push are blocked until the gates pass"))
        else:
            findings.append(Finding(PROBLEM, f"{host}: the hooks file does not point at this copy of the toolkit", install))
    return findings


# --- Project settings and gates ----------------------------------------------


def _command_findings(config: dict, project_dir: Path) -> list:
    """Say which test and lint commands suit the project when gates.json names none."""
    suggestion = suggested_commands(project_dir)
    missing = [key for key in ("test_command", "lint_command") if not config.get(key)]
    if not suggestion or not missing:
        return []
    kind, test_command, lint_command = suggestion
    flags = {"test_command": f'--test-command "{test_command}"', "lint_command": f'--lint-command "{lint_command}"'}
    return [Finding(
        NOTE, f"Commands: this looks like a {kind} project and gates.json names no {' or '.join(missing)}",
        "agent-toolkit-setup " + " ".join(flags[key] for key in missing))]


def check_settings(project_dir: Path) -> list:
    config = load_gate_config(project_dir)
    if config.get("_no_config"):
        return [Finding(NOTE, "No gates.json: this is not a toolkit project and nothing is gated", "agent-toolkit-setup")]
    if config.get("_config_error"):
        return [Finding(PROBLEM, f"gates.json cannot be read, so the strictest mode is enforced: {config['_config_error']}")]
    findings = []
    name = config.get("mode")
    if "mode" in config and not (isinstance(name, str) and name in MODES):
        findings.append(Finding(
            PROBLEM, f"Mode: {name!r} is not a mode; '{STRICTEST_MODE}', the strictest, is enforced until it is fixed",
            "agent-toolkit-setup --mode <name>"))
    else:
        findings.append(Finding(OK, f"Mode: {resolve_mode_from_config(config).name}"))
    findings.append(Finding(OK, f"Gate mode: {config.get('gate_mode', 'legacy')}"))
    if config.get("profile") and config.get("gate_mode", "legacy") == "signed":
        findings.append(Finding(OK, f"Profile: {config['profile']}"))
    elif config.get("profile"):
        findings.append(Finding(
            NOTE, f"Profile: {config['profile']} has no effect here; profiles apply only in signed gate mode, "
            "and the mode decides"))
    for key, reason in refused_commands(config):
        findings.append(Finding(
            PROBLEM, f"{key}: the gate refuses to run it ({reason})", f'agent-toolkit-setup --{key.replace("_", "-")} "<command>"'))
    findings += _command_findings(config, project_dir)
    if dev_mode.is_on(str(TOOLKIT_ROOT / "hooks" / "dev_mode.py"), cwd=project_dir):
        findings.append(Finding(NOTE, "Developer mode is on: no hook checks or blocks anything in this session"))
    return findings


def check_gates(project_dir: Path, gate_ready) -> list:
    findings = []
    for action in ("commit", "push"):
        ready, missing = gate_ready(project_dir, action)
        if ready:
            findings.append(Finding(OK, f"{action}: ready"))
        else:
            findings.append(Finding(NOTE, f"{action}: blocked until these pass: {', '.join(missing)}"))
    return findings


# --- The report --------------------------------------------------------------


def run(project_dir: Path, gate_ready, claude_home: Path | None = None, toolkit: Path = TOOLKIT_ROOT) -> list:
    claude_home = Path.home() / ".claude" if claude_home is None else claude_home
    settings = check_settings(project_dir)
    gated = (project_dir / "gates.json").exists() or any(finding.level != NOTE for finding in settings)
    return [
        ("Toolkit", check_toolkit(toolkit)),
        ("Claude Code", check_claude_code(claude_home, toolkit)),
        ("Hosts in this project", check_hosts(project_dir, toolkit)),
        (f"Project settings ({project_dir})", settings),
        ("Gates", check_gates(project_dir, gate_ready) if gated else []),
    ]


def exit_code(sections: list) -> int:
    return 1 if any(finding.level == PROBLEM for _, findings in sections for finding in findings) else 0


def render(sections: list) -> str:
    lines = []
    for title, findings in sections:
        if not findings:
            continue
        lines.append(title)
        for finding in findings:
            lines.append(f"  {LABELS[finding.level]:<9}{finding.text}")
            if finding.fix:
                lines.append(f"           {'fix' if finding.level == PROBLEM else 'run'}: {finding.fix}")
    problems = sum(1 for _, findings in sections for finding in findings if finding.level == PROBLEM)
    summary = "No problems found." if not problems else f"{problems} problem{'s' if problems > 1 else ''} found."
    return "\n".join(lines + ["", summary])
