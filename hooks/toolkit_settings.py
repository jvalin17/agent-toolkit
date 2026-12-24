"""Every setting of gates.json, listed once: its default, what it takes and what it does.

The guide (docs/configuration.md, made by scripts/settings_guide.py), `agent-toolkit-setup --status`
and the start questions all read this list. A test compares it with the code: a setting the code reads
that is not here, or a default that differs, fails. This module imports nothing from the toolkit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

GROUPS = {
    "Strictness": "What has to be true before code, a commit or a push goes through.",
    "Commands": "What the gate runs in your project.",
    "Protection": "Stops the agent from passing itself. Leave these on where the agent can commit.",
    "Teams and CI": "Signed passes, for a shared main branch.",
    "Roles and routing": "Which expert checklists are used, and how a request finds its skill.",
    "Sessions": "How long a session runs and what happens at its end.",
    "Pilot-assist": "How a `/pilot-assist` run teaches, logs and cleans up.",
    "Pilot-assist checks": "Checks made at precommit and review of a `/pilot-assist` run. `false` switches one off.",
}


@dataclass(frozen=True)
class Setting:
    key: str
    group: str
    default: object  # None: nothing is set, and `unset` says what happens then
    what: str
    unset: str = ""
    choices: Tuple[str, ...] = ()
    kept: bool = False  # a preset leaves it as the project has it: it does not weaken a gate
    asked: bool = True  # offered when the user goes through every setting
    chat: str = ""  # /toolkit_settings may change it: "any" way, only to be "stricter", or not at all


SETTINGS: Tuple[Setting, ...] = (
    Setting("mode", "Strictness", "default", "Which gates apply; the README has the table of modes.",
            choices=("minimal", "tdd", "planned", "guarded", "default", "standard", "safe"), asked=False, chat="stricter"),
    Setting("eval_threshold", "Strictness", 95, "The lowest `/evaluate` score, from 0 to 100, that counts as a pass.", chat="stricter"),
    Setting("skill_enforce", "Strictness", None, "What happens when code is edited with no skill active.", "decided by the mode", ("off", "remind", "block"), chat="stricter"),
    Setting("test_command", "Commands", None, "The command that runs your tests. Known test runners only; never passed to a shell.", "found automatically", kept=True),
    Setting("lint_command", "Commands", None, "The command that runs your linter. Known linters only; never passed to a shell.", "found automatically", kept=True),
    Setting("migration_check_command", "Commands", None, "A command that tries your database migrations; it must succeed before a commit of a `/pilot-assist` run.", "no command is run", kept=True, asked=False),
    Setting("migration_check_env", "Commands", None, "What the migration command is given, such as the address of the scratch database: `{\"DATABASE_URL\": \"...\"}`. It never gets your own.", "nothing", kept=True, asked=False),
    Setting("gate_protect", "Protection", True, "The agent cannot write `.gates/` or change `gates.json` (G-GATE-1, G-CONFIG-1).", chat="stricter"),
    Setting("report_protect", "Protection", True, "The agent cannot write `reports/` by hand (G-REPORT-1).", chat="stricter"),
    Setting("secret_protect", "Protection", True, "The agent cannot open key and password files it did not create (G-SECRET-1).", chat="stricter"),
    Setting("secret_paths", "Protection", ["~/.aws", "~/.ssh", ".env", ".env.*"], "The files `secret_protect` covers. See Secret files below.", kept=True, asked=False),
    Setting("gate_mode", "Teams and CI", "legacy", "`legacy`: pass flags on this machine. `signed`: signed tokens that CI can check.", choices=("legacy", "signed"), kept=True, asked=False),
    Setting("profile", "Teams and CI", None, "With signed gates: which skills a commit and a push need (`minimal`, `standard`, `strict`, `paranoid`).", "decided by the mode", kept=True, asked=False),
    Setting("profiles", "Teams and CI", None, "With signed gates: your own profiles, by name.", "the four built-in ones", kept=True, asked=False),
    Setting("commit_requires", "Teams and CI", None, "With signed gates and neither profile nor mode: the skills a commit needs.", "`precommit`", asked=False),
    Setting("push_requires", "Teams and CI", None, "With signed gates and neither profile nor mode: the skills a push needs.", "`evaluate`", asked=False),
    Setting("skill_routing", "Roles and routing", True, "Finds the skill that fits what you typed.", chat="any"),
    Setting("roles", "Roles and routing", None, "Use exactly these roles, whatever the project looks like.", "found from the project", kept=True, asked=False),
    Setting("roles_add", "Roles and routing", None, "Roles to use as well as those that were found.", "none", kept=True, asked=False),
    Setting("roles_exclude", "Roles and routing", None, "Roles that are never used here.", "none", kept=True, asked=False),
    Setting("roles_max", "Roles and routing", 4, "The most roles that are active at once.", kept=True, chat="any"),
    Setting("role_context", "Roles and routing", "pointer", "`pointer`: a prompt carries the roles' names and where their checklists are (a few hundred characters). "
            "`full`: the whole text (about 15,000), for a tool that cannot read files.", choices=("pointer", "full"), kept=True, chat="any"),
    Setting("transparent", "Roles and routing", False, "At a session's start, names for each role what was loaded: its checklist, notes on repositories, notes on books.", chat="any"),
    Setting("max_session_minutes", "Sessions", 200, "The session stops after this many minutes. `0`: no limit.", asked=False, chat="any"),
    Setting("compact_at_minutes", "Sessions", 70, "After this many minutes a handoff is written and work goes on. `0`: never.", kept=True, chat="any"),
    Setting("continue", "Sessions", False, "A new session takes over when the context runs out, if you started with `agent-toolkit-continue`.", chat="any"),
    Setting("model", "Sessions", "auto", "The model a continued session is started with. `auto`: your tool's own choice.", chat="any"),
    Setting("setup_answered", "Sessions", None, "The day the start questions were answered, so that they are not offered again.", "they are offered when a session starts", kept=True, asked=False),
    Setting("canary", "Sessions", "Hey", "A word every reply must begin with, which shows that the rules are still followed. Empty: off.", kept=True, chat="any"),
    Setting("pilot_assist", "Pilot-assist", True, "`/pilot-assist <task>` builds a whole feature, from requirements to commit. `false`: no run is started here and none is suggested.", kept=True, asked=False, chat="any"),
    Setting("pilot_assist_learning", "Pilot-assist", True, "After each slab, explains what was built and waits for you. `learning=off` with a task switches it off for that run.", kept=True, asked=False, chat="any"),
    Setting("pilot_assist_notes", "Pilot-assist", "docs/feature-notes.jsonl", "Where the learning notes and explanations are kept.", kept=True, asked=False),
    Setting("pilot_assist_feature_log", "Pilot-assist", "docs/feature-log.jsonl", "Where one line for each finished step is kept. `false`: no log.", kept=True, asked=False),
    Setting("pilot_assist_logs", "Pilot-assist", "pilot-assist-logs", "The folder for the log of decisions the agent took alone. `false`: no log.", kept=True, asked=False),
    Setting("cleanup_keep", "Pilot-assist", None, "The whole list of `.md` files the clean-up after a run leaves alone. It replaces the usual list, so name README.md and the others in it too.", "README, licence and the like", kept=True, asked=False),
    Setting("role_agent_cap", "Pilot-assist", 4, "The most role agents a review starts.", chat="any"),
    Setting("dedicated_roles", "Pilot-assist", None, "Roles that always get an agent of their own.", "`security`", asked=False),
    Setting("pilot_assist_review", "Pilot-assist checks", True, "Every requirement has a slab and a test.", chat="stricter"),
    Setting("pilot_assist_code_check", "Pilot-assist checks", True, "No secrets, unsafe SQL or shell commands in the lines that were added.", chat="stricter"),
    Setting("pilot_assist_test_check", "Pilot-assist checks", True, "Breaks the new code on purpose and sees whether a test fails.", chat="stricter"),
    Setting("test_check_breaks", "Pilot-assist checks", 5, "How many breaks the test check makes.", asked=False),
    Setting("test_check_seconds", "Pilot-assist checks", 300, "How long the test check may take, in seconds.", asked=False),
    Setting("pilot_assist_app_check", "Pilot-assist checks", True, "Starts the app and asks its new endpoints for an answer.", chat="stricter"),
    Setting("pilot_assist_ui_gate", "Pilot-assist checks", True, "For every new button, link or form control it is written down what it does and what it must not do.", chat="stricter"),
    Setting("pilot_assist_exam", "Pilot-assist checks", True, "The optional exam: tests the building agent does not see. You are asked in each run; `false`: never.", chat="any"),
    Setting("exam_author_model", "Pilot-assist checks", None, "The model that writes the exam.", "the strongest one your tool has", kept=True, asked=False),
    Setting("exam_timeout_seconds", "Pilot-assist checks", 300, "How long the exam may take, in seconds.", asked=False),
    Setting("exam_python", "Pilot-assist checks", None, "The Python that runs the exam.", "the project's `.venv`", kept=True, asked=False),
    Setting("pilot_assist_destructive_migrations", "Pilot-assist checks", False, "Allows a migration that deletes data. Off means it is refused.", asked=False),
)


def setting(key: str) -> Optional[Setting]:
    return next((one for one in SETTINGS if one.key == key), None)
