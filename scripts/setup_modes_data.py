"""Presets and start questions for setup_modes.

The mode names come from hooks/toolkit_names.py; hooks/mode_resolver.py says
what each mode turns on.
"""

import sys
from pathlib import Path

_HOOKS = str(Path(__file__).resolve().parents[1] / "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

from toolkit_names import MODE_NAMES  # noqa: E402, F401 — setup_modes takes it from here

from toolkit_settings import setting  # noqa: E402

LABELS = {
    "mode": "Enforcement mode", "skill_routing": "Skill routing", "eval_threshold": "Eval threshold", "continue": "Continue mode",
    "max_session_minutes": "Time limit", "gate_protect": "Gate protection", "report_protect": "Report protection", "model": "Model",
}
# The settings a preset decides. Their meaning and defaults are in hooks/toolkit_settings.py.
SETTINGS = [{"key": key, "label": label, "options": list(setting(key).choices) or None} for key, label in LABELS.items()]

PRESETS = {
    "quick": {
        "mode": "minimal",
        "skill_routing": False,
        "eval_threshold": 95,
        "continue": False,
        "max_session_minutes": 0,
        "model": "auto",
        "gate_protect": False,
        "report_protect": True,
    },
    "balanced": {
        "mode": "default",
        "skill_routing": True,
        "eval_threshold": 95,
        "continue": False,
        "max_session_minutes": 0,
        "model": "auto",
        "gate_protect": True,
        "report_protect": True,
    },
    "guarded": {
        "mode": "standard",
        "skill_routing": True,
        "eval_threshold": 95,
        "continue": False,
        "max_session_minutes": 70,
        "model": "auto",
        "gate_protect": True,
        "report_protect": True,
    },
    "lockdown": {
        "mode": "safe",
        "skill_routing": True,
        "eval_threshold": 95,
        "continue": False,
        "max_session_minutes": 70,
        "model": "auto",
        "gate_protect": True,
        "report_protect": True,
    },
}

# The questions a project starts with. Each case: (what it is called, what it is good for, what the user
# will notice, the settings it stands for). "recommended" is the case that Enter takes.
QUESTIONS = (
    {
        "ask": "How strict should the toolkit be?",
        "recommended": 2,
        "cases": (
            ("Try it out", "looking around, throwaway code", "Skills work, but commits and pushes are not checked.", {"preset": "quick"}),
            ("Daily work", "most projects, working alone",
             "Tests come first, and a commit waits until /precommit has passed. Each change takes a little longer.", {"preset": "balanced"}),
            ("Production", "code other people depend on",
             "The same, plus a test plan before the code and spot checks on the result. Expect more steps for each feature.", {"preset": "guarded"}),
            ("Nothing ships unreviewed", "payments, health data, audits",
             "The same, plus a review before every push. The slowest, and it uses the most tokens.", {"preset": "lockdown"}),
        ),
    },
    {
        "ask": "When /pilot-assist builds something, should it teach you what it built?",
        "recommended": 1,
        "cases": (
            ("Yes", "learning the code, checking each step",
             "After each part it explains the stack, how data moves, new syntax and patterns, then waits for you. A build takes longer.",
             {"pilot_assist_learning": True}),
            ("No", "code you know well, or leaving it to work alone",
             "It builds without stopping to explain. You read the result at the end.", {"pilot_assist_learning": False}),
        ),
    },
    {
        "ask": "Should a long session be stopped?",
        "recommended": 1,
        "cases": (
            ("No limit", "being there while it works", "A session goes on until its context is full.", {"max_session_minutes": 0}),
            ("Stop after 200 minutes", "keeping the cost in hand", "The session stops there and leaves a handoff to go on from.", {"max_session_minutes": 200}),
        ),
    },
)
