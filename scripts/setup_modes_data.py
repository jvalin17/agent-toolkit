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

import pilot_door  # noqa: E402
from toolkit_settings import setting  # noqa: E402

LABELS = {
    "mode": "Enforcement mode", "skill_routing": "Skill routing", "eval_threshold": "Eval threshold", "continue": "Continue mode",
    "max_session_minutes": "Time limit", "gate_protect": "Gate protection", "report_protect": "Report protection", "secret_protect": "Secret protection", "model": "Model",
}
# The settings a preset decides. Their meaning and defaults are in hooks/toolkit_settings.py.
SETTINGS = [{"key": key, "label": label, "type": "bool" if isinstance(setting(key).default, bool) else "choice", "options": list(setting(key).choices) or (["off", "on"] if isinstance(setting(key).default, bool) else None)} for key, label in LABELS.items()]

# The list a new gates.json starts with (the same list hooks/secret_paths.py falls back to).
DEFAULT_SECRET_PATHS = ["~/.aws", "~/.ssh", ".env", ".env.*"]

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
        "secret_protect": True,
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
        "secret_protect": True,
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
        "secret_protect": True,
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
        "secret_protect": True,
    },
}

# The questions a project starts with. Each case: (what it is called, what it is good for, what the user
# will notice, the settings it stands for). "recommended" is the case that Enter takes.
# A case with "then" has questions of its own, asked only when it is chosen.
QUESTIONS = (
    {
        "part": "Part 1: the toolkit",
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
        "ask": "Should it pick the skill for you?",
        "recommended": 1,
        "cases": (
            ("Yes", "not having to know the skills by name",
             "You type \"fix the login bug\" and the agent is given the debugging steps and the roles that fit. Each such message costs some extra tokens.",
             {"skill_routing": True}),
            ("No", "people who know the skills", "You type /debug_tool or /requirements yourself. What you type is passed on as it is.", {"skill_routing": False}),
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
    *pilot_door.start_questions(),
)

# What is said before the first question. Every line is a fact about the code: change it with the code.
OPENING = (
    ("What it is", "Working rules for your AI coding tool, and small scripts (hooks) that run while the agent works. They see what you type, "
                   "what the agent edits and what it runs, and they can refuse an edit, a command, a commit or a push."),
    ("What is in it", "18 skills (from requirements to review), checks before a commit and a push, checklists for 19 expert roles, limits on long "
                      "sessions, and pilot-assist, which runs all of it for one task. You choose below how much of it you want."),
    ("What it reads", "Your prompts, the project's files and git history, the settings of your AI tool, and, in Claude Code, the log it keeps of the session."),
    ("What it writes in your project", "gates.json (these answers), .session/, .gates/ and .gate/ (its records), reports/, .scratch/ and HANDOFF.md. "
                                       "Pilot-assist adds two logs in docs/, pilot-assist-logs/ and, with the exam on, pilot-assist-reports/."),
    ("What it adds once you answer", "When the toolkit was installed for Claude Code from a clone, a git project gets .agent-toolkit/, a workflow in .github/workflows "
                                     "and a few lines in .gitignore. They are added when the next skill runs, and not before you answer. Outside the project it keeps "
                                     "its links and hooks in ~/.claude up to date, and a key for each project in ~/.agent-toolkit."),
    ("What it runs", "Your tests and your linter, before a commit. Pilot-assist also starts your app on this machine, and changes new lines for a moment "
                     "to see whether a test fails, then puts them back."),
    ("What leaves this computer", "The hooks send nothing. What they tell the agent goes to your AI provider with the rest of the chat. Three things go online, and only "
                                  "when you turn them on: updates (AGENT_TOOLKIT_AUTO_PULL=1), studying a web page or repository (roles/learn.py), and the key for signed gates, "
                                  "which can be sent to your GitHub project."),
    ("What it costs", "More tokens and more time for each change: rules to read, tests to write, checks to repeat. Stricter settings cost more."),
    ("What it cannot do", "Prove that the code is right. Some checks rest on what the agent reports, and an agent that sets out to get round the hooks can."),
    ("How to switch it off", 'Run agent-toolkit-setup again and choose "Try it out". There is no uninstall command: to remove it, take its hooks out of your AI tool\'s settings.'),
)
