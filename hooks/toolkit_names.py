"""The toolkit's skill names and mode names, listed once.

Hooks, the gate and the setup command all need to know which skills are gated,
which ones change code and which modes exist. Each used to keep its own copy,
and the copies drifted. They import from here now. This module imports nothing
from the toolkit, so anything may import it.
"""

from __future__ import annotations

import re

# Skills whose pass is recorded and checked by the commit and push gates.
GATED_SKILLS = ("precommit", "evaluate", "reviewer", "assess")

# Skills (and routed intents: "build", "fix", "refactor") that allow code to be edited.
CODE_CHANGE_SKILLS = frozenset({"implementation", "build", "debug_tool", "fix", "refactor", "setup", "explore"})

# Skills that come before any code is written.
PRE_CODE_SKILLS = frozenset({"requirements", "architecture"})

# Code-change skills whose stamp makes an older precommit pass stale.
# explore only reads, so running it does not put a precommit pass out of date.
CODE_CHANGE_STAMPS = CODE_CHANGE_SKILLS - {"explore"}

# Enforcement modes, weakest first. mode_resolver.MODES says what each one turns on.
MODE_NAMES = ("minimal", "tdd", "planned", "guarded", "default", "standard", "safe")
DEFAULT_MODE = "default"
STRICTEST_MODE = "safe"

# A skill name becomes a file name under .gates/stamps/, so it is held to this.
SKILL_NAME = re.compile(r"[a-z0-9_-]+\Z")


def bare_skill_name(name: object) -> str:
    """A skill's own name, without a plugin prefix ("agent-toolkit:reviewer" -> "reviewer").

    Returns "" for anything that is not a plain lowercase skill name, so a
    caller can use the result as a file name.
    """
    if not isinstance(name, str):
        return ""
    bare = name.rsplit(":", 1)[-1]
    return bare if SKILL_NAME.match(bare) else ""
