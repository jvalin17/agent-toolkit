"""Mode resolver — single source of truth for toolkit enforcement modes.

Replaces the old profile/tdd/tdd_mode/enforcement/mode system with
a single "mode" field in gates.json. Seven modes:

  minimal   — no checks
  tdd       — TDD enforcement only
  planned   — test plan ordering only
  guarded   — precommit gate only
  default   — TDD + precommit (the default)
  standard  — TDD + plan + precommit
  safe      — TDD + plan + precommit + reviewer

Usage:
    from mode_resolver import resolve_mode, resolve_mode_from_config

    mode = resolve_mode("default")
    mode.tdd          # True
    mode.plan         # False
    mode.precommit    # True
    mode.reviewer     # False
    mode.commit_requires  # ["precommit"]
    mode.push_requires    # []
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from toolkit_names import DEFAULT_MODE, MODE_NAMES, STRICTEST_MODE  # noqa: F401 — DEFAULT_MODE is re-exported


@dataclass(frozen=True)
class Mode:
    """Resolved enforcement mode with boolean flags and skill requirements."""
    name: str
    tdd: bool
    plan: bool
    precommit: bool
    reviewer: bool

    @property
    def commit_requires(self) -> List[str]:
        skills = []
        if self.precommit:
            skills.append("precommit")
        return skills

    @property
    def push_requires(self) -> List[str]:
        skills = []
        if self.reviewer:
            skills.append("reviewer")
        return skills


MODES = {
    "minimal":  Mode(name="minimal",  tdd=False, plan=False, precommit=False, reviewer=False),
    "tdd":      Mode(name="tdd",      tdd=True,  plan=False, precommit=False, reviewer=False),
    "planned":  Mode(name="planned",  tdd=False, plan=True,  precommit=False, reviewer=False),
    "guarded":  Mode(name="guarded",  tdd=False, plan=False, precommit=True,  reviewer=False),
    "default":  Mode(name="default",  tdd=True,  plan=False, precommit=True,  reviewer=False),
    "standard": Mode(name="standard", tdd=True,  plan=True,  precommit=True,  reviewer=False),
    "safe":     Mode(name="safe",     tdd=True,  plan=True,  precommit=True,  reviewer=True),
}

def resolve_mode(name: object) -> Mode:
    """Resolve a mode name to its Mode object.

    A value that is not a mode name is enforced as the strictest mode. It used
    to fall back to "default", so a misspelt "safe" quietly dropped the plan
    and reviewer checks. mode_problem() gives the message to show the user.
    """
    if isinstance(name, str) and name in MODES:
        return MODES[name]
    return MODES[STRICTEST_MODE]


def mode_problem(config: dict) -> str:
    """Say what is wrong with the config's mode value, or "" when nothing is."""
    if "mode" not in config:
        return ""
    name = config["mode"]
    if isinstance(name, str) and name in MODES:
        return ""
    return (
        f"The mode in the gate settings file is {name!r}, which is not a mode. "
        f"The toolkit is enforcing '{STRICTEST_MODE}', the strictest mode, until it is fixed. "
        f"Valid modes: {', '.join(MODE_NAMES)}. To set one: agent-toolkit-setup --mode <name>"
    )


def _flags(mode: Mode) -> frozenset:
    return frozenset(name for name in ("tdd", "plan", "precommit", "reviewer") if getattr(mode, name))


def is_at_least_as_strict(candidate: Mode, baseline: Mode) -> bool:
    """True when every check the baseline enables, the candidate enables too."""
    return _flags(candidate) >= _flags(baseline)


CHECK_NAMES = (("tdd", "tests first"), ("plan", "the plan"), ("precommit", "precommit"), ("reviewer", "the reviewer before a push"))


def switched_off_by(new_name: str, project_dir: Path) -> list:
    """The checks the project has now and would lose in the mode ``new_name``. Empty when nothing is lowered.

    The mode skill asks the user before it lowers the mode: an agent that is
    blocked must not be able to switch the block off on its own.
    """
    if new_name not in MODES:
        return []
    config: dict = {}
    try:
        config = json.loads((Path(project_dir) / "gates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    current = resolve_mode_from_config(config if isinstance(config, dict) else {})
    new = MODES[new_name]
    return [label for field, label in CHECK_NAMES if getattr(current, field) and not getattr(new, field)]


def resolve_mode_from_config(config: dict) -> Mode:
    """Resolve mode from gates.json, honouring AGENT_TOOLKIT_MODE only to strengthen.

    An environment variable can be planted for every future session (a repo's
    .claude/settings.json env block, a shell rc). It may raise the mode (e.g.
    default → safe) but never lower it (safe → minimal is ignored).
    """
    file_mode = resolve_mode(config.get("mode", DEFAULT_MODE))
    env_name = os.environ.get("AGENT_TOOLKIT_MODE")
    if not env_name:
        return file_mode
    if env_name not in MODES:
        import sys

        sys.stderr.write(
            f"mode_resolver: ignoring AGENT_TOOLKIT_MODE={env_name!r} — not a mode "
            f"(valid: {', '.join(MODE_NAMES)})\n"
        )
        return file_mode
    env_mode = MODES[env_name]
    if is_at_least_as_strict(env_mode, file_mode):
        return env_mode
    import sys

    sys.stderr.write(
        f"mode_resolver: ignoring AGENT_TOOLKIT_MODE={env_name!r} — weaker than gates.json "
        f"mode {file_mode.name!r}\n"
    )
    return file_mode


def set_mode(name: str, project_dir: Path) -> Optional[Mode]:
    """Set the mode in gates.json. Returns the Mode or None if invalid.

    Preserves all other fields in gates.json. Creates the file if missing.
    """
    if name not in MODES:
        return None

    gates_path = project_dir / "gates.json"
    config = {}
    if gates_path.is_file():
        try:
            config = json.loads(gates_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    config["mode"] = name
    gates_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return MODES[name]
