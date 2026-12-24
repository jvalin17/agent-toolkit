#!/usr/bin/env python3
"""Cross-role orchestration — deterministic role invocation and model routing.

Reads `invokes:` and `cost_guidance:` from role.md files to build
orchestration plans. The LLM follows the plan — it doesn't decide the plan.

Usage:
  from orchestrator import build_orchestration_plan, plan_to_context

  plan = build_orchestration_plan(
      primary_role="backend",
      task_type="new_feature",
      active_roles=["backend", "dba", "security", "qa"],
      roles_dir=roles_dir,
  )
  context = plan_to_context(plan)
  # → inject context into skill workflow
"""

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


ROLES_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(ROLES_DIR))
import model_tiers  # noqa: E402

STEP_TIERS = {"review": "expensive"}  # a review that judges quality never runs on a cheap model


def _model_for(step: Dict[str, Any]) -> str:
    tier = step.get("model_tier", "mid")
    tier = STEP_TIERS.get(tier, tier)
    return model_tiers.name(tier) if tier in model_tiers.TIERS else tier


# Evaluation types: mechanical checks vs quality reviews
# Mechanical: lint, format, test-run, snapshot — cheap model fine
# Quality: cross-role review, precommit gate, architecture fitness — needs expensive
MECHANICAL_EVAL_ROLES = {"production"}  # roles that just run/verify things
QUALITY_EVAL_TYPES = {"for_evaluation"}  # phases that need deep review


def _parse_frontmatter(role_path: Path) -> Dict[str, Any]:
    """Parse YAML-like frontmatter from role.md. Simple key: value parser."""
    if not role_path.is_file():
        return {}

    content = role_path.read_text()
    if not content.startswith("---"):
        return {}

    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}

    frontmatter = parts[1].strip()
    result: Dict[str, Any] = {}
    current_key = None
    current_dict: Optional[Dict[str, Any]] = None

    for line in frontmatter.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Top-level key: value
        if not line.startswith(" ") and not line.startswith("\t") and ":" in stripped:
            key, _, value = stripped.partition(":")
            key = key.strip()
            value = value.strip()

            if value:
                # Try to parse as JSON (for lists like ["a", "b"])
                try:
                    result[key] = json.loads(value)
                except (json.JSONDecodeError, ValueError):
                    result[key] = value
                current_key = None
                current_dict = None
            else:
                # Start of a nested dict
                current_key = key
                current_dict = {}
                result[key] = current_dict

        elif current_dict is not None and (":" in stripped):
            # Nested key: value
            key, _, value = stripped.partition(":")
            key = key.strip()
            value = value.strip()
            if key.startswith("- "):
                # It's a list item, not a dict entry
                if current_key and current_key in result and not isinstance(result[current_key], dict):
                    pass
            else:
                try:
                    current_dict[key] = json.loads(value)
                except (json.JSONDecodeError, ValueError):
                    current_dict[key] = value

    return result


def get_invocations(
    role_name: str,
    phase: str,
    roles_dir: Optional[Path] = None,
) -> List[str]:
    """Get which roles to invoke at a given phase for a primary role.

    Args:
        role_name: Primary role (e.g., "backend")
        phase: Invocation phase (e.g., "after_skeleton", "for_evaluation")
        roles_dir: Path to roles/ directory

    Returns:
        List of role names to invoke, or empty list.
    """
    if roles_dir is None:
        roles_dir = ROLES_DIR

    role_md = roles_dir / role_name / "role.md"
    config = _parse_frontmatter(role_md)
    invokes = config.get("invokes", {})

    if not isinstance(invokes, dict):
        return []

    result = invokes.get(phase, [])
    if isinstance(result, str):
        return [result]
    if isinstance(result, list):
        return result
    return []


def get_model_tier(
    role_name: str,
    task_type: str,
    roles_dir: Optional[Path] = None,
) -> str:
    """Get recommended model tier for a task type within a role.

    Returns: "cheap", "mid", or "expensive"
    """
    if roles_dir is None:
        roles_dir = ROLES_DIR

    role_md = roles_dir / role_name / "role.md"
    config = _parse_frontmatter(role_md)
    cost = config.get("cost_guidance", {})

    if not isinstance(cost, dict):
        return "mid"

    for tier in ["cheap", "mid", "expensive"]:
        tasks = cost.get(tier, [])
        if isinstance(tasks, list) and task_type in tasks:
            return tier

    return "mid"  # default


def recommend_reviewers(
    build_role: str,
    slab_name: str,
    active_roles: List[str],
) -> List[str]:
    """Recommend reviewer roles for a slab.

    Simple rule: every active role that isn't the build role reviews.
    The build role builds, everyone else reviews from their perspective.
    """
    return [role for role in active_roles if role != build_role]


def _extract_role_checklist(
    role_name: str,
    roles_dir: Optional[Path] = None,
) -> Dict[str, List[str]]:
    """Extract anti-patterns and quality checks from a role's markdown.

    Returns:
        {"anti_patterns": ["...", ...], "quality_checks": ["...", ...]}
    """
    if roles_dir is None:
        roles_dir = ROLES_DIR

    role_md = roles_dir / role_name / "role.md"
    if not role_md.is_file():
        return {"anti_patterns": [], "quality_checks": []}

    content = role_md.read_text()
    # Strip frontmatter
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            content = parts[2]

    anti_patterns: List[str] = []
    quality_checks: List[str] = []

    current_section = None
    for line in content.split("\n"):
        stripped = line.strip()

        # Detect section headers
        if re.match(r"^##\s+Anti-Patterns", stripped, re.IGNORECASE):
            current_section = "anti_patterns"
            continue
        elif re.match(r"^##\s+Quality Checks", stripped, re.IGNORECASE):
            current_section = "quality_checks"
            continue
        elif re.match(r"^##\s+", stripped):
            current_section = None
            continue

        # Collect list items
        if current_section and stripped.startswith("- "):
            item = stripped[2:].strip()
            # Strip checkbox prefix
            if item.startswith("[ ] "):
                item = item[4:]
            elif item.startswith("[x] "):
                item = item[4:]
            if item:
                if current_section == "anti_patterns":
                    anti_patterns.append(item)
                else:
                    quality_checks.append(item)

    return {"anti_patterns": anti_patterns, "quality_checks": quality_checks}


def _attach_host_context(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Detect host, merge config, attach pull_policy + bootstrap preview."""
    hooks_dir = Path(__file__).resolve().parents[1] / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from host_config import resolve_host, render_bootstrap  # local import

    cfg = resolve_host()
    pull_policy = cfg.get("pull_policy") or {
        "skills": "stub_first",
        "roles": "compact",
        "modules": "on_signal",
        "functions": ["check_tdd_order", "gate_status"],
    }
    bootstrap = render_bootstrap(cfg)
    max_preview = 500
    plan["host"] = {
        "id": cfg.get("id"),
        "hooks": cfg.get("hooks"),
        "stamp_mode": cfg.get("stamp_mode"),
        "pull": cfg.get("pull"),
        "rules_targets": cfg.get("rules_targets"),
    }
    plan["pull_policy"] = pull_policy
    plan["bootstrap_preview"] = bootstrap[:max_preview]
    return plan


def build_orchestration_plan(
    primary_role: str,
    task_type: str,
    active_roles: List[str],
    roles_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a deterministic orchestration plan for a task.

    The plan defines what happens in what order. The LLM follows it.

    Args:
        primary_role: Role doing the main work (e.g., "backend")
        task_type: "new_feature", "bug_fix", "refactor", "migration"
        active_roles: All currently active roles
        roles_dir: Path to roles/ directory

    Returns:
        Plan dict with ordered steps.
    """
    if roles_dir is None:
        roles_dir = ROLES_DIR

    active_set = set(active_roles)
    steps = []

    # --- Front-of-pipeline: requirements → architecture → explore ---
    # These run for new_feature and migration; skipped if docs already exist
    if task_type in ("new_feature", "migration"):
        steps.append({
            "type": "skill",
            "skill": "requirements",
            "description": "Gather requirements (skip if requirements/ doc exists)",
            "model_tier": "expensive",
            "conditional": "requirements_missing",
        })
        steps.append({
            "type": "skill",
            "skill": "architecture",
            "description": "Design architecture (skip if architecture doc exists)",
            "model_tier": "expensive",
            "conditional": "architecture_missing",
        })

    # Explore always runs — builds codebase context for implementation
    steps.append({
        "type": "skill",
        "skill": "explore",
        "description": "Build codebase context (tech stack, conventions, existing patterns)",
        "model_tier": "mid",
    })

    if task_type == "new_feature":
        # Build
        steps.append({
            "type": "build",
            "role": primary_role,
            "description": f"{primary_role} builds skeleton using learned knowledge",
            "model_tier": get_model_tier(primary_role, "code-generation", roles_dir),
        })

        # Step 2: Post-skeleton evaluation
        after_skeleton = get_invocations(primary_role, "after_skeleton", roles_dir)
        active_evaluators = [r for r in after_skeleton if r in active_set]
        if active_evaluators:
            # Split: mechanical roles (production) → cheap, review roles → expensive
            mechanical = [r for r in active_evaluators if r in MECHANICAL_EVAL_ROLES]
            reviewers = [r for r in active_evaluators if r not in MECHANICAL_EVAL_ROLES]
            if mechanical:
                steps.append({
                    "type": "evaluate",
                    "roles": mechanical,
                    "description": f"Mechanical checks by {', '.join(mechanical)}",
                    "model_tier": "cheap",
                    "parallel": True,
                })
            if reviewers:
                steps.append({
                    "type": "evaluate",
                    "roles": reviewers,
                    "description": f"Quality review by {', '.join(reviewers)}",
                    "model_tier": "review",
                    "parallel": True,
                })

            # Step 3: Primary applies feedback
            steps.append({
                "type": "apply_feedback",
                "role": primary_role,
                "description": f"{primary_role} applies evaluation feedback",
                "model_tier": get_model_tier(primary_role, "code-generation", roles_dir),
            })

        # Step 4: Final evaluation — quality gate, always use expensive model
        for_eval = get_invocations(primary_role, "for_evaluation", roles_dir)
        active_final = [r for r in for_eval if r in active_set]
        if active_final:
            steps.append({
                "type": "evaluate",
                "roles": active_final,
                "description": f"Final quality gate by {', '.join(active_final)}",
                "model_tier": "review",
                "parallel": True,
            })

    elif task_type == "bug_fix":
        # Use /debug_tool — the sole owner of bug diagnosis and fix
        steps.append({
            "type": "skill",
            "skill": "debug_tool",
            "description": "Diagnose and fix bug (hypothesis-driven, layered elimination)",
            "model_tier": "expensive",
        })

    elif task_type == "refactor":
        # Step 1: Snapshot current behavior
        steps.append({
            "type": "snapshot",
            "role": primary_role,
            "description": "Snapshot current behavior (run all tests, capture outputs)",
            "model_tier": "cheap",
        })

        # Step 2: Refactor
        steps.append({
            "type": "refactor",
            "role": primary_role,
            "description": f"{primary_role} refactors in small steps",
            "model_tier": get_model_tier(primary_role, "code-generation", roles_dir),
        })

        # Step 3: Verify behavior unchanged
        steps.append({
            "type": "verify",
            "role": primary_role,
            "description": "Verify behavior unchanged (same tests pass, same outputs)",
            "model_tier": "cheap",
        })

        # Step 4: Code health review
        if "code-health" in active_set:
            steps.append({
                "type": "evaluate",
                "roles": ["code-health"],
                "description": "Code Health Engineer reviews refactor quality",
                "model_tier": "cheap",
                "parallel": False,
            })

    elif task_type == "migration":
        # Step 1: Primary proposes approach
        steps.append({
            "type": "plan",
            "role": primary_role,
            "description": f"{primary_role} proposes migration approach",
            "model_tier": "expensive",
        })

        # Step 2: ALL active roles evaluate the approach
        other_roles = [r for r in active_roles if r != primary_role]
        if other_roles:
            steps.append({
                "type": "evaluate",
                "roles": other_roles,
                "description": f"All roles evaluate migration approach: {', '.join(other_roles)}",
                "model_tier": "mid",
                "parallel": True,
            })

        # Step 3: Implement
        steps.append({
            "type": "build",
            "role": primary_role,
            "description": f"{primary_role} implements migration",
            "model_tier": get_model_tier(primary_role, "code-generation", roles_dir),
        })

        # Step 4: Full evaluation — post-migration quality gate
        for_eval = get_invocations(primary_role, "for_evaluation", roles_dir)
        active_final = [r for r in for_eval if r in active_set]
        if active_final:
            steps.append({
                "type": "evaluate",
                "roles": active_final,
                "description": f"Post-migration quality gate by {', '.join(active_final)}",
                "model_tier": "review",
                "parallel": True,
            })

    else:
        # Generic: just build + evaluate
        steps.append({
            "type": "build",
            "role": primary_role,
            "description": f"{primary_role} implements task",
            "model_tier": "mid",
        })

        for_eval = get_invocations(primary_role, "for_evaluation", roles_dir)
        active_eval = [r for r in for_eval if r in active_set]
        if active_eval:
            steps.append({
                "type": "evaluate",
                "roles": active_eval,
                "description": f"Quality review by {', '.join(active_eval)}",
                "model_tier": "review",
                "parallel": True,
            })

    # --- Back-of-pipeline: reviewer → evaluate → precommit ---
    # Applies to ALL task types
    steps.append({
        "type": "skill",
        "skill": "reviewer",
        "description": "Review changed code (quality, tests, runtime)",
        "model_tier": "review",
    })
    steps.append({
        "type": "skill",
        "skill": "evaluate",
        "description": "Score quality (% gate — must pass threshold)",
        "model_tier": "expensive",
    })
    steps.append({
        "type": "skill",
        "skill": "precommit",
        "description": "Final commit gate (instruction compliance, standards, git state)",
        "model_tier": "mid",
    })

    plan = {
        "primary": primary_role,
        "task_type": task_type,
        "active_roles": active_roles,
        "steps": steps,
    }
    return _attach_host_context(plan)


def _compact_step(number: int, step: Dict[str, Any], primary: str) -> str:
    model = _model_for(step)
    if step.get("type") == "skill":
        line = f"{number}. /{step['skill']} — {step['description']}"
    else:
        line = f"{number}. {step['type']} — {step['description']}"
    notes = []
    if "roles" in step:
        notes.append("roles: " + ", ".join(step["roles"]))
        if step.get("parallel") and len(step["roles"]) > 1:
            notes.append("one subagent per role, in parallel")
    elif step.get("type") != "skill":
        notes.append(f"role: {step.get('role', primary)}")
    notes.append(model)
    if step.get("conditional"):
        notes.append(f"skip if {step['conditional'].replace('_', ' ')}")
    return f"{line} [{'; '.join(notes)}]"


def _compact_plan(plan: Dict[str, Any], roles_dir: Optional[Path]) -> str:
    """The plan as one line a step. The role checklists are named, not copied in."""
    if roles_dir is None:
        roles_dir = Path(__file__).resolve().parent
    lines = [f"PLAN ({plan['task_type']}, primary role: {plan['primary']}) — follow the steps in order:"]
    lines += [_compact_step(number, step, plan["primary"]) for number, step in enumerate(plan["steps"], 1)]
    lines.append(
        f"Before a build or refactor step, read that role's checklist: {roles_dir}/<role>/role.md. "
        f"A review that judges quality uses {model_tiers.name('expensive')}, never {model_tiers.name('cheap')}."
    )
    return "\n".join(lines)


def plan_to_context(
    plan: Dict[str, Any],
    roles_dir: Optional[Path] = None,
    compact: bool = False,
) -> str:
    """Convert an orchestration plan to injectable context text.

    This text gets injected into the skill workflow so the LLM
    follows the plan deterministically. Build steps include the
    role's anti-patterns and quality checks as a mandatory pre-flight.

    compact=True gives one line a step and leaves the checklists in the role
    files: that is the form put on every routed prompt.
    """
    if compact:
        return _compact_plan(plan, roles_dir)
    host = plan.get("host") or {}
    pull = plan.get("pull_policy") or {}
    lines = [
        f"ORCHESTRATION PLAN ({plan['task_type']})",
        f"Primary role: {plan['primary']}",
        f"Active roles: {', '.join(plan['active_roles'])}",
        f"HOST: {host.get('id', 'unknown')} (hooks={host.get('hooks')}, stamp={host.get('stamp_mode')})",
        f"PULL POLICY: skills={pull.get('skills')}, roles={pull.get('roles')}, "
        f"modules={pull.get('modules')}, functions={pull.get('functions')}",
        "Use get_skill stubs first; get_module on signal; run_function for gates.",
        "",
    ]

    # Pre-load checklists for roles that have build steps
    checklists: Dict[str, Dict[str, List[str]]] = {}
    build_step_types = {"build", "refactor"}

    for step in plan["steps"]:
        if step.get("type") in build_step_types:
            role = step.get("role", plan["primary"])
            if role not in checklists:
                checklists[role] = _extract_role_checklist(role, roles_dir)

    for i, step in enumerate(plan["steps"], 1):
        model = _model_for(step)
        is_parallel = step.get("parallel", False)

        if step.get("type") == "skill":
            skill = step["skill"]
            lines.append(f"Step {i}: [SKILL] /{skill} — {step['description']}")
            lines.append(f"  Model: {model}")
            if step.get("conditional"):
                lines.append(f"  Conditional: skip if {step['conditional'].replace('_', ' ')}")
            lines.append("")
            continue

        if "roles" in step:
            roles_str = ", ".join(step["roles"])
            lines.append(f"Step {i}: [{step['type'].upper()}] {step['description']}")
            lines.append(f"  Roles: {roles_str}")
            lines.append(f"  Model: {model}")

            if is_parallel and len(step["roles"]) > 1:
                lines.append(f"  Execution: PARALLEL — spawn {len(step['roles'])} Agent subagents simultaneously:")
                for role in step["roles"]:
                    lines.append(f"    → Agent(model={model}): \"Review as {role} role. Check {role} quality checks against the code. Return structured findings.\"")
                lines.append(f"  Wait for ALL agents to complete before proceeding to Step {i + 1}.")
            else:
                lines.append("  Execution: sequential")
        else:
            step_role = step.get("role", plan["primary"])
            lines.append(f"Step {i}: [{step['type'].upper()}] {step['description']}")
            lines.append(f"  Role: {step_role}")
            lines.append(f"  Model: {model}")

            # Inject role checklist for build/fix/refactor steps
            if step.get("type") in build_step_types and step_role in checklists:
                cl = checklists[step_role]
                if cl["anti_patterns"] or cl["quality_checks"]:
                    lines.append(f"  PRE-FLIGHT CHECKLIST ({step_role}):")
                    if cl["anti_patterns"]:
                        lines.append("    MUST NOT (anti-patterns — if your code matches any, redesign):")
                        for ap in cl["anti_patterns"]:
                            lines.append(f"      ✗ {ap}")
                    if cl["quality_checks"]:
                        lines.append("    MUST (quality checks — verify each before moving on):")
                        for qc in cl["quality_checks"]:
                            lines.append(f"      ✓ {qc}")

        lines.append("")

    lines.append("Follow these steps in order. Do not skip steps or change the sequence.")
    lines.append("For PARALLEL steps: use the Agent tool to spawn multiple subagents in a single message.")
    lines.append("")
    lines.append("Model guide:")
    lines.append(f"  {model_tiers.name('cheap')} = mechanical (file search, lint, format, compare, diff)")
    lines.append(f"  {model_tiers.name('mid')} = implementation (code generation, bug fix, test writing)")
    lines.append(f"  {model_tiers.name('expensive')} = quality review + deep reasoning (architecture, security, cross-role evaluation, final quality gate)")
    lines.append(
        "Use the cheapest model that handles the task. Reviews that judge quality MUST use "
        f"{model_tiers.name('expensive')} — never {model_tiers.name('cheap')}."
    )

    return "\n".join(lines)
