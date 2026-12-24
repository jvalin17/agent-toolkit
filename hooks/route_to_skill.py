#!/usr/bin/env python3
"""route_to_skill.py — Detects user intent and injects skill routing context.

Runs as UserPromptSubmit hook. Reads the user's prompt, detects what
they're trying to do, and injects context telling Claude WHICH skill
to use and HOW to follow it.

Replaces route-to-skill.sh.
"""

if __name__ == "__main__":  # developer mode: first, before any other import (dev_mode.py)
    import os

    if os.environ.get("AGENT_TOOLKIT_DEV") == "1":
        try:
            from dev_mode import exit_if_on

            exit_if_on(__file__)
        except Exception as exc:  # noqa: BLE001 — a fault in the check means "not on": enforce as normal
            import sys

            sys.stderr.write(f"developer mode check failed, so hooks stay on: {exc!r}\n")

import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# Ensure sibling modules are importable regardless of CWD
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_hook import get_config_value, load_gate_config

# Intent patterns — order matters (first match wins).
# Each entry: (compiled_regex, skill_context_builder)

INTENT_PATTERNS = [
    # Quick fix — trivial 1-2 line fixes (typo, import, syntax, small code error)
    # NOT for: DB, security, CSS, missing tests, architecture, design issues
    (
        re.compile(
            r"quick\s*fix"
            r"|fix\s+(this\s+)?(typo|import|syntax|indent|spacing|naming|return|variable|param|arg)"
            r"|just\s+fix\s+(this|that|it)\b"
            r"|one.line\s+fix"
            r"|small\s+fix"
            r"|trivial\s+fix",
            re.IGNORECASE,
        ),
        "quick_fix",
    ),
    # Full debug — vague symptoms, unknown cause
    (
        re.compile(
            r"fix.*(bug|error|crash|issue|problem|fail|broken)"
            r"|bug.*(fix|in|with|on)"
            r"|broken|crash"
            r"|not working|doesn.t work"
            r"|blank page|0 results|silent fail"
            r"|throwing.*error|getting.*error",
            re.IGNORECASE,
        ),
        "debug_tool",
    ),
    # Deploy / setup — before build so "set up env" matches setup not build
    (
        re.compile(
            r"deploy"
            r"|setup.*(project|app|env)"
            r"|set up.*(project|app|env)"
            r"|install.*(script|dep)"
            r"|docker|dockerfile|makefile"
            r"|ci.*(cd|pipeline)",
            re.IGNORECASE,
        ),
        "setup",
    ),
    # Build / implement / add feature
    (
        re.compile(
            r"build|implement|create"
            r"|add.*(feature|endpoint|page|component|module)"
            r"|new.*(feature|app|project)"
            r"|set up|scaffold"
            r"|make.*(a|an|the).*(app|service|api|tool)",
            re.IGNORECASE,
        ),
        "build",
    ),
    # Refactor
    (
        re.compile(
            r"refactor|clean up|restructure|reorganize"
            r"|simplify.*(code|logic|module)",
            re.IGNORECASE,
        ),
        "refactor",
    ),
    # Understand / explore codebase
    (
        re.compile(
            r"understand"
            r"|explore.*(code|repo|project)"
            r"|what does.*(this|the).*(do|code)"
            r"|how does.*(this|the).*(work|code)"
            r"|onboard|walk me through",
            re.IGNORECASE,
        ),
        "explore",
    ),
    # Review / check quality
    (
        re.compile(
            r"review.*(code|pr|change|pull)"
            r"|check.*(quality|code)"
            r"|audit|how good|grade|score|evaluate",
            re.IGNORECASE,
        ),
        "review",
    ),
    # Requirements / planning
    (
        re.compile(
            r"gather.*(require|spec)"
            r"|plan.*(feature|project|app)"
            r"|scope"
            r"|what should.*(we|i) build"
            r"|feature list|user stor",
            re.IGNORECASE,
        ),
        "requirements",
    ),
    # Architecture / design
    (
        re.compile(
            r"architect"
            r"|design.*(system|api|database|schema)"
            r"|tech stack"
            r"|which.*(database|framework|pattern)"
            r"|choose.*(between|stack)",
            re.IGNORECASE,
        ),
        "architecture",
    ),
]

SKILL_CONTEXTS = {
    "quick_fix": (
        "SKILL ROUTING: Quick fix mode. Follow /debug_tool Quick Fix (QF-1 to QF-4).\n"
        "1. Read skills/debug_tool/SKILL.md — use Quick Fix Mode (not Full Debug)\n"
        "2. QF-1: Write a FAILING test that reproduces the bug\n"
        "3. QF-2: Fix with minimal change (1-5 lines ideal)\n"
        "4. QF-3: Verify — failing test now passes, full suite green\n"
        "5. QF-4: Show the user: bug, test, fix (git diff)\n"
        "6. Run /precommit before committing\n"
        "Do NOT hypothesize or investigate layers. The cause is known — just test, fix, show."
    ),
    "debug_tool": (
        "SKILL ROUTING: This looks like a bug fix. Follow the /debug_tool workflow.\n"
        "1. Read skills/debug_tool/SKILL.md with the Read tool — follow it strictly\n"
        "2. Do NOT call the Skill tool (use Read instead; Skill tool may error on /debug_tool)\n"
        "3. Hypothesis-driven: form hypotheses, test them, eliminate\n"
        "4. Write a FAILING test that reproduces the bug BEFORE fixing\n"
        "5. Fix the code to make the test pass\n"
        "6. Run /precommit before committing\n"
        "Do NOT just edit the file and say 'fixed'. Follow the skill file step by step."
    ),
    "build": (
        "SKILL ROUTING: This is a build/implement task. You MUST follow the /implementation workflow:\n"
        "1. Read skills/implementation/SKILL.md — follow it strictly\n"
        "2. If no requirements exist: run /requirements first (interview in rounds with recommendations; draft when the frontier is empty)\n"
        "3. If no architecture exists: run /architecture first (design with evidence)\n"
        "4. Create a code change plan BEFORE writing any code\n"
        "5. Build slab-by-slab with TDD — test first, then implementation\n"
        "6. Run /precommit before committing\n"
        "Do NOT just start writing code. Read the skill file and follow the flow."
    ),
    "refactor": (
        "SKILL ROUTING: This is a refactor task. You MUST follow /implementation in refactor mode:\n"
        "1. Read skills/implementation/SKILL.md — follow refactor mode\n"
        "2. Ensure all tests pass BEFORE refactoring\n"
        "3. Refactor in small steps — tests must pass after each step\n"
        "4. Run /precommit before committing\n"
        "Do NOT refactor without confirming tests pass first."
    ),
    "explore": (
        "SKILL ROUTING: This is a codebase exploration. Use /explore:\n"
        "1. Read skills/explore/SKILL.md — follow the 4-phase analysis\n"
        "2. Recon → Architecture → Conventions → Issues\n"
        "3. Write findings to project-state.md"
    ),
    "review": (
        "SKILL ROUTING: This is a quality check. One skill, /reviewer, at the depth asked for:\n"
        "- Code review → /reviewer (quick for a small change, full otherwise)\n"
        "- Quality score → /evaluate (the scored depth; recorded as evaluate)\n"
        "- Architecture fitness → /assess (the architecture depth; recorded as assess)\n"
        "Read the skill file and follow it strictly."
    ),
    "setup": (
        "SKILL ROUTING: This is a setup/deploy task. Use /setup:\n"
        "1. Read skills/setup/SKILL.md — follow it strictly\n"
        "2. Generate install scripts, Docker config, README from code analysis"
    ),
    "requirements": (
        "SKILL ROUTING: This is requirements gathering. Use /requirements:\n"
        "1. Read skills/requirements/SKILL.md — follow it strictly\n"
        "2. Interview in rounds over the frontier: numbered questions, each with a recommended answer\n"
        "3. Facts are yours to look up (agents); decisions are the user's — wait for them\n"
        "4. Draft only when the frontier is empty and the user confirms shared understanding"
    ),
    "architecture": (
        "SKILL ROUTING: This is architecture/design. Use /architecture:\n"
        "1. Read skills/architecture/SKILL.md — follow it strictly\n"
        "2. Present 2-3 options with trade-offs, user decides\n"
        "3. Log decisions with evidence in project-state.md"
    ),
}


# Code-changing intents get a one-line pointer to /pilot-assist, which runs every
# required toolkit skill in order so nothing is skipped and nothing is redone.
PILOT_ASSIST_INTENTS = frozenset({"build", "debug_tool", "quick_fix", "refactor"})
PILOT_ASSIST_HINT = (
    "PILOT-ASSIST: `/pilot-assist <task>` runs the whole toolkit pipeline for this "
    "(plan → TDD → verify → precommit → commit, push behind a fresh precommit) "
    "and keeps you in it. Prefer it over driving the skills by hand."
)

PILOT_ASSIST_OFF = (
    "PILOT-ASSIST IS OFF: it is switched off for this project, by the user (`\"pilot_assist\": false` in gates.json), so no run "
    "was started. Do not follow the pilot-assist skill. What to do: say so in one line, offer to do the task step by step "
    "with the other skills, and say that `agent-toolkit-setup` switches it on again."
)

# All known role names (must match directory names under roles/)
KNOWN_ROLES = [
    "frontend", "backend", "dba", "security", "qa", "architect",
    "infrastructure", "ios", "android", "embedded", "game-dev",
    "ai-ml", "data-engineer", "data-scientist", "production",
    "code-health", "legal", "research", "requirements-eng",
]

# Patterns for direct role invocation: "use the X role", "as X check", "ask X to"
_ROLE_NAMES_PATTERN = "|".join(re.escape(r) for r in KNOWN_ROLES)
ROLE_INVOCATION_PATTERNS = [
    re.compile(
        rf"use\s+(?:the\s+)?({_ROLE_NAMES_PATTERN})\s+role",
        re.IGNORECASE,
    ),
    re.compile(
        rf"as\s+({_ROLE_NAMES_PATTERN})[,\s]",
        re.IGNORECASE,
    ),
    re.compile(
        rf"ask\s+(?:the\s+)?({_ROLE_NAMES_PATTERN})\s+to",
        re.IGNORECASE,
    ),
]


def detect_role_invocation(prompt: str) -> Optional[str]:
    """Detect if user is directly invoking a role. Returns role name or None."""
    for pattern in ROLE_INVOCATION_PATTERNS:
        match = pattern.search(prompt)
        if match:
            return match.group(1).lower()
    return None


def detect_intent(prompt: str) -> Optional[str]:
    """Match prompt against intent patterns. Returns skill key or None."""
    for pattern, skill_key in INTENT_PATTERNS:
        if pattern.search(prompt):
            return skill_key
    return None


def make_hook_response(message: str) -> str:
    """Build Claude Code UserPromptSubmit hook JSON response."""
    from hook_io import context_json

    return context_json(message, event="UserPromptSubmit")


# Map skill routing intents to orchestration task types
_INTENT_TO_TASK_TYPE = {
    "build": "new_feature",
    "debug_tool": "bug_fix",
    "quick_fix": "bug_fix",
    "refactor": "refactor",
}


def _track_skill_routed(project_dir: Path, skill_key: str) -> None:
    """Track which skill was routed — used by skill_enforce.py to verify.

    Writes to .scratch/ (not .session/) to avoid G-SESSION-1 protection.
    """
    try:
        scratch_dir = project_dir / ".scratch"
        scratch_dir.mkdir(exist_ok=True)
        state_file = scratch_dir / "skill_state.json"
        state_file.write_text(json.dumps({"last_skill_routed": skill_key}))
    except OSError:
        pass


def _detect_ui_changes(project_dir: Path) -> str:
    """Check git diff for UI file changes and inject review guidance."""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "diff", "--name-only", "HEAD"],
            capture_output=True, text=True, cwd=project_dir, timeout=5,
        )
        if result.returncode != 0 or not result.stdout.strip():
            # Try staged
            result = subprocess.run(
                ["git", "diff", "--cached", "--name-only"],
                capture_output=True, text=True, cwd=project_dir, timeout=5,
            )
        if result.returncode != 0 or not result.stdout.strip():
            return ""

        roles_path = Path(__file__).resolve().parent.parent / "roles"
        if str(roles_path) not in sys.path:
            sys.path.insert(0, str(roles_path))
        from compliance import UI_FILE_EXTENSIONS, DIFF_TEST_FILE_PATTERN

        ui_files = []
        for f in result.stdout.strip().split("\n"):
            if UI_FILE_EXTENSIONS.search(f) and not DIFF_TEST_FILE_PATTERN.search(f):
                ui_files.append(f)

        if not ui_files:
            return ""

        files_list = ", ".join(Path(f).name for f in ui_files[:5])
        return (
            f"UI CHANGES DETECTED: {len(ui_files)} UI file(s) changed ({files_list}).\n"
            "After implementation, you MUST:\n"
            "1. Run /reviewer with UI checks (read skills/reviewer/ui.md + accessibility.md)\n"
            "2. Check: overflow handling, empty states, loading failures, false success, a11y\n"
            "3. Ask the user: 'UI components changed. Want me to generate E2E regression tests '\n"
            "   'for these components? I can create Playwright/Cypress tests and add them to the codebase.'\n"
            "4. If yes: generate detailed E2E tests covering interactions, states, and edge cases.\n"
            "   Write test files to tests/e2e/ or the project's existing E2E test directory."
        )
    except Exception:
        return ""


def _full_role_context(config: dict) -> bool:
    """Whether the project asked for whole role files on every routed prompt.

    The default names the active roles and where their checklists are (about
    half a kilobyte). "role_context": "full" in gates.json puts the role files
    and the plan's checklists on every routed prompt, as earlier versions did:
    for a host that cannot read files on demand.
    """
    return get_config_value(config, "role_context", "pointer") == "full"


def _get_orchestration_plan(project_dir: Path, config: dict, intent: str) -> str:
    """Build an orchestration plan for the current task. Fails silently."""
    task_type = _INTENT_TO_TASK_TYPE.get(intent)
    if not task_type:
        return ""

    try:
        roles_path = Path(__file__).resolve().parent.parent / "roles"
        if str(roles_path) not in sys.path:
            sys.path.insert(0, str(roles_path))

        from detect_role import detect_roles
        from orchestrator import build_orchestration_plan, plan_to_context

        config_roles = get_config_value(config, "roles", None)
        config_add = get_config_value(config, "roles_add", None)
        config_exclude = get_config_value(config, "roles_exclude", None)
        max_roles = get_config_value(config, "roles_max", 4)

        detected = detect_roles(
            project_dir,
            config_roles=config_roles,
            config_add=config_add,
            config_exclude=config_exclude,
            max_roles=max_roles,
        )
        if not detected:
            return ""

        role_names = [r["name"] for r in detected]
        primary = role_names[0]  # highest confidence role is primary

        plan = build_orchestration_plan(
            primary_role=primary,
            task_type=task_type,
            active_roles=role_names,
            roles_dir=roles_path,
        )

        if not plan.get("steps"):
            return ""

        return plan_to_context(plan, roles_dir=roles_path, compact=not _full_role_context(config))
    except Exception:
        return ""


def _load_single_role(role_name: str) -> str:
    """Load a single role's context for direct invocation. Fails silently."""
    try:
        roles_path = Path(__file__).resolve().parent.parent / "roles"
        if str(roles_path) not in sys.path:
            sys.path.insert(0, str(roles_path))

        from detect_role import load_role_context
        return load_role_context([role_name], roles_dir=roles_path, max_roles=1)
    except Exception:
        return ""


def _get_role_advisory(project_dir: Path, config: dict) -> str:
    """Load role advisory context for the current project. Fails silently."""
    try:
        # Add roles/ to path for import
        roles_path = Path(__file__).resolve().parent.parent / "roles"
        if str(roles_path) not in sys.path:
            sys.path.insert(0, str(roles_path))

        from detect_role import detect_roles, load_role_context

        config_roles = get_config_value(config, "roles", None)
        config_add = get_config_value(config, "roles_add", None)
        config_exclude = get_config_value(config, "roles_exclude", None)
        max_roles = get_config_value(config, "roles_max", 4)

        detected = detect_roles(
            project_dir,
            config_roles=config_roles,
            config_add=config_add,
            config_exclude=config_exclude,
            max_roles=max_roles,
        )
        if not detected:
            return ""

        role_names = [r["name"] for r in detected]
        depth = "compact" if _full_role_context(config) else "pointer"
        return load_role_context(role_names, roles_dir=roles_path,
                                 max_roles=max_roles, depth=depth)
    except Exception:
        return ""


def _start_pilot_assist_run(prompt: str, project_dir: Path) -> None:
    """Open the work record when the user's prompt invokes /pilot-assist. Bookkeeping: never blocks."""
    try:
        from pilot_assist_record import handle_prompt, invoked_task

        handle_prompt(project_dir, prompt)
        if invoked_task(prompt) is not None:
            import pilot_assist_handoff

            pilot_assist_handoff.update(project_dir)
    except Exception as exc:  # noqa: BLE001 — a recording failure must not stop the prompt
        sys.stderr.write(f"route_to_skill: could not start the pilot-assist record: {exc}\n")


def _about_the_run(prompt: str, project_dir: Path) -> str:
    """For `/pilot-assist`: where the run stands when the command came alone, and that nobody is there when so."""
    try:
        from pilot_assist_record import STOP_WORDS, invoked_task, is_switched_off, run_is_open
        from pilot_assist_state import (
            ACTIVE_STATUSES, NOBODY_THERE, checked_state, nobody_is_there, resume_context, sends_agent_back, where_it_was,
        )

        task = invoked_task(prompt)
        if task is None:
            return ""
        if is_switched_off(project_dir) and not run_is_open(project_dir):
            return "" if task.lower() in STOP_WORDS else PILOT_ASSIST_OFF
        told = [NOBODY_THERE] if nobody_is_there() else []
        state = checked_state(project_dir) if not task else None
        if state and state.get("status") in ACTIVE_STATUSES:
            told.insert(0, resume_context(state, strict=sends_agent_back(project_dir)) + "\n" + where_it_was(state))
        return "\n\n".join(told)
    except Exception as exc:  # noqa: BLE001 — a hint must not stop the prompt
        sys.stderr.write(f"route_to_skill: could not read the pilot-assist plan: {exc}\n")
        return ""


def run_route_to_skill(
    stdin_input: str,
    project_dir: Path,
) -> Tuple[int, str]:
    """Detect intent and inject skill routing. Returns (exit_code, output)."""
    from hook_io import read_hook_event

    prompt = read_hook_event(stdin_input).get("prompt", "")

    if not prompt:
        return 0, ""

    if "toolkit" in prompt[:40].lower():
        from setup_in_chat import handle

        about_setup = handle(project_dir, prompt)
        if about_setup:
            return 0, make_hook_response(about_setup)

    # Before the routing switch: the record starts whether or not routing is on.
    _start_pilot_assist_run(prompt, project_dir)

    told = _about_the_run(prompt, project_dir)
    if told:
        return 0, make_hook_response(told)

    config = load_gate_config(project_dir)
    if not get_config_value(config, "skill_routing", True):
        return 0, ""

    # If user is already invoking a skill, don't interfere
    if prompt.lstrip().startswith("/"):
        return 0, ""

    # A running /pilot-assist pipeline outranks intent routing: put the agent
    # back on its current step before anything else.
    from pilot_assist_state import ACTIVE_STATUSES, checked_state, resume_context, sends_agent_back

    run_state = checked_state(project_dir)
    resume = (
        resume_context(run_state, strict=sends_agent_back(project_dir))
        if run_state and run_state.get("status") in ACTIVE_STATUSES else ""
    )

    # Check for direct role invocation first: "use security role", "as DBA check"
    invoked_role = detect_role_invocation(prompt)
    if invoked_role:
        role_context = _load_single_role(invoked_role)
        if role_context:
            confirm_instruction = (
                f"DIRECT ROLE INVOCATION: The user invoked the {invoked_role} role.\n\n"
                f"Before doing any work, you MUST confirm your understanding:\n"
                f"1. State: \"As {invoked_role}, I understand you want [specific goal]. "
                f"I will check [specific things from the {invoked_role} quality checklist]. Is that right?\"\n"
                f"2. Wait for user confirmation before proceeding.\n"
                f"3. If the user corrects you, update and re-confirm.\n\n"
                + role_context
            )
            return 0, make_hook_response(confirm_instruction)
        # Role dir doesn't exist — fall through to normal routing

    # A mode that is not a mode is enforced as the strictest one. Say so on every
    # prompt until it is fixed: not every host runs the session-start hook.
    from mode_resolver import mode_problem

    in_pilot_assist = bool(resume)
    problem = mode_problem(config)
    if problem:
        resume = problem + " Tell the user." + ("\n\n" + resume if resume else "")

    intent = detect_intent(prompt)
    if intent is None:
        return (0, make_hook_response(resume)) if resume else (0, "")

    # Track which skill was routed — used by skill_enforce.py
    _track_skill_routed(project_dir, intent)

    context = SKILL_CONTEXTS[intent]
    if intent in PILOT_ASSIST_INTENTS and not in_pilot_assist and config.get("pilot_assist") is not False:
        context = PILOT_ASSIST_HINT + "\n\n" + context
    if resume:
        context = resume + "\n\n" + context

    # Detect UI file changes — inject UI review guidance for build/refactor tasks
    if intent in ("build", "refactor"):
        ui_context = _detect_ui_changes(project_dir)
        if ui_context:
            context = context + "\n\n" + ui_context

    # Append role context if roles are detected
    role_advisory = _get_role_advisory(project_dir, config)
    if role_advisory:
        context = context + "\n\n" + role_advisory

    # Append orchestration plan if roles have invocations configured
    orch_context = _get_orchestration_plan(project_dir, config, intent)
    if orch_context:
        context = context + "\n\n" + orch_context

    return 0, make_hook_response(context)


def main() -> int:
    """Entry point — reads hook input from stdin."""
    stdin_input = sys.stdin.read()
    project_dir = Path.cwd()
    exit_code, output = run_route_to_skill(stdin_input, project_dir)
    if output:
        print(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
