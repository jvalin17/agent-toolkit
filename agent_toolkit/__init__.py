"""agent-toolkit as a library.

    import agent_toolkit

    agent_toolkit.role_context("/path/to/project")["roles"]      # [{'name': 'backend', ...}, ...]
    agent_toolkit.get_module("precommit", "verify")              # the text of one skill module
    agent_toolkit.gate_status("/path/to/project").commit_ready   # would a commit pass now?

The names in `__all__` are the whole public surface. They keep their meaning
and signatures for as long as `API_VERSION` stays the same. Everything else
(the hooks, the scripts, the modules they import) is internal and changes
without notice. docs/library.md has the details.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from . import _runtime
from ._version import __version__

API_VERSION = 1
PathLike = Union[str, "os.PathLike[str]"]

__all__ = [
    "API_VERSION", "DoctorReport", "GateStatus", "ToolError", "__version__", "bootstrap_text", "build_plan",
    "call_tool", "doctor", "gate_status", "get_module", "get_role", "get_skill", "list_agents", "list_roles",
    "list_skills", "plan_to_text", "resolve_host", "role_context", "select_model", "tool_names", "toolkit_root",
]


TASK_TYPES = ("new_feature", "bug_fix", "refactor", "migration")
ROLE_DEPTHS = ("compact", "checks", "full")


class ToolError(Exception):
    """A call could not be answered: an unknown tool, skill, module, role, folder, depth or kind of task,
    or an argument the tool needs was not given."""


@dataclass(frozen=True)
class GateStatus:
    """Whether a commit and a push would pass the project's gates now, and what they still need:
    skill names under legacy gates, the verifier's message under signed gates."""
    commit_ready: bool
    commit_missing: tuple
    push_ready: bool
    push_missing: tuple
    enforced: bool = True  # False: no gates.json and no toolkit folder, so the hooks let everything through


@dataclass(frozen=True)
class DoctorReport:
    """What `atk doctor` prints, as data."""
    ok: bool        # no problems found
    problems: int
    text: str       # the report as printed
    sections: tuple  # (title, ((level, text, fix), ...)) for each part of the report


def checked(result: Any) -> Any:
    """Turn the tools' `{"error": ...}` answers into ToolError."""
    if isinstance(result, dict) and result.get("error") and (len(result) == 1 or result.get("ok") is False):
        raise ToolError(str(result["error"]))
    return result


def toolkit_root() -> Path:
    """The folder holding the toolkit's skills, roles, hooks and host files."""
    return _runtime.find_root(Path(__file__).resolve().parent)


def tool_names() -> list:
    """Names accepted by `call_tool`: the same tools the MCP server offers."""
    return sorted(_runtime.tools())


def call_tool(tool: str, /, **arguments: Any) -> Any:
    """Run one MCP tool in this process and return what it returns, unchanged.

    The tool's name is given by position, so a tool argument may itself be called `name`.
    """
    table = _runtime.tools()
    if tool not in table:
        raise ToolError(f"Unknown tool: {tool}")
    try:
        return table[tool]["fn"](arguments)
    except KeyError as missing:
        raise ToolError(f"{tool}: missing argument {missing}") from missing


def known_roles(names: Sequence[str]) -> list:
    """The names as a list, or ToolError for one that is not a role."""
    roles = {role["name"] for role in list_roles()}
    for name in names:
        if name not in roles:
            raise ToolError(f"Unknown role: {name}")
    return list(names)


def list_roles() -> list:
    """Every role: `{"name", "description"}`."""
    return call_tool("list_roles")


def list_skills() -> list:
    """Every skill: `{"name", "description"}`."""
    return call_tool("list_skills")


def list_agents() -> list:
    """Every sub-agent definition: `{"name", "description"}`."""
    return call_tool("list_agents")


def role_context(project_dir: PathLike, roles: Optional[Sequence[str]] = None, max_roles: int = 4) -> dict:
    """Detect the roles a project needs.

    `{"roles": [{"name", "confidence", "signals"}, ...], "context": "text to give the model"}`.
    """
    arguments = {"project_dir": str(project_dir), "max_roles": max_roles}
    if roles is not None:
        arguments["roles"] = known_roles(roles)
    return checked(call_tool("get_role_context", **arguments))


def get_role(name: str, depth: str = "compact") -> str:
    """The text of one role. `depth` is compact or full; checks gives the same text as compact."""
    known_roles([name])
    if depth not in ROLE_DEPTHS:
        raise ToolError(f"Unknown depth: {depth}; use compact, checks or full")
    return checked(call_tool("get_role", name=name, depth=depth))["text"]


def get_skill(name: str) -> dict:
    """A skill's entry text and the modules it can pull: `{"name", "stub", "modules"}`."""
    return checked(call_tool("get_skill", name=name))


def get_module(skill: str, module: str) -> str:
    """The text of one module of a skill."""
    return checked(call_tool("get_module", skill=skill, module=module))["content"]


def build_plan(primary_role: str, task_type: str, active_roles: Sequence[str]) -> dict:
    """The ordered steps for a task. `task_type` is new_feature, bug_fix, refactor or migration."""
    if task_type not in TASK_TYPES:
        raise ToolError(f"Unknown task type: {task_type}; use new_feature, bug_fix, refactor or migration")
    known_roles([primary_role])
    return checked(call_tool("build_plan", primary_role=primary_role, task_type=task_type, active_roles=known_roles(active_roles)))


def plan_to_text(plan: dict) -> str:
    """A plan from `build_plan`, as text to give the model."""
    return call_tool("plan_to_text", plan=plan)


def select_model(task_type: str, available: Optional[Sequence[str]] = None) -> dict:
    """The model tier for a kind of task: `{"model", "model_id", "reason", "max_tokens"}`."""
    arguments = {"task_type": task_type}
    if available is not None:
        arguments["available"] = list(available)
    return checked(call_tool("select_agent", **arguments))


def resolve_host(payload: Optional[dict] = None) -> dict:
    """The settings for the AI coding tool in use, detected from a hook payload or the environment."""
    return call_tool("resolve_host", stdin_payload=payload)


def bootstrap_text(host_id: Optional[str] = None) -> str:
    """The short rules text for a host (detected when not named)."""
    arguments = {"host_id": host_id} if host_id else {}
    return checked(call_tool("get_bootstrap", **arguments))["text"]


def gate_status(project_dir: PathLike) -> GateStatus:
    """Whether a commit and a push in this project would pass its gates now, as the commit hook would decide."""
    gate_ready = _runtime.load_module("scripts", "atk").gate_ready
    hook = _runtime.load_module("hooks", "gate_hook")
    project = Path(project_dir).resolve()
    if hook.load_gate_config(project).get("_no_config"):
        marker = hook._toolkit_project_marker(project)
        if marker is None:
            return GateStatus(True, (), True, (), enforced=False)
        held = (f"gates.json is missing but {marker}: gates fail closed until the user restores it",)
        return GateStatus(False, held, False, held)
    commit_ready, commit_missing = gate_ready(project, "commit")
    push_ready, push_missing = gate_ready(project, "push")
    return GateStatus(commit_ready, tuple(commit_missing), push_ready, tuple(push_missing))


def doctor(project_dir: PathLike) -> DoctorReport:
    """What is installed, what is enforced in this project, and what to fix. Changes nothing."""
    module = _runtime.load_module("scripts", "doctor")
    sections = module.run(Path(project_dir).resolve(), _runtime.load_module("scripts", "atk").gate_ready)
    problems = sum(1 for _, findings in sections for finding in findings if finding.level == module.PROBLEM)
    plain = tuple((title, tuple((f.level, f.text, f.fix) for f in findings)) for title, findings in sections)
    return DoctorReport(problems == 0, problems, module.render(sections), plain)
