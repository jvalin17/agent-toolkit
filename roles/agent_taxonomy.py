#!/usr/bin/env python3
"""Agent taxonomy — which model/agent is best for which task.

Defines a capability matrix: task type → preferred model tier → fallback.
Used by orchestrator, research, and any code that spawns subagents.

No LLM needed. Pure lookup table + selection logic.

Tiers, not products, are named here; roles/models.json says which model a tier is.

Usage:
  from agent_taxonomy import select_agent

  select_agent("fetch")                        # the cheapest model
  select_agent("synthesize", available=[...])  # the best of these for the task
"""

from typing import Any, Dict, List, Optional

import model_tiers


# Task taxonomy: what each task needs and which models handle it
# Tiers (model_tiers.TIERS) in order of priority: the first one with an available model is selected
TASK_TAXONOMY = {
    # --- FETCH tasks (mechanical, read-only, bounded) ---
    "fetch": {
        "description": "Clone repo, HTTP GET, download file",
        "needs": "network I/O only, no reasoning",
        "preferred": ["cheap"],
        "fallback": ["mid"],
        "max_tokens": 1000,
    },
    "file_search": {
        "description": "Glob, grep, find files by pattern",
        "needs": "pattern matching, no reasoning",
        "preferred": ["cheap"],
        "fallback": ["mid"],
        "max_tokens": 500,
    },
    "lint_check": {
        "description": "Run linter, format checker",
        "needs": "execute command, read output",
        "preferred": ["cheap"],
        "fallback": ["mid"],
        "max_tokens": 1000,
    },
    "boilerplate": {
        "description": "Generate scaffolding, config files",
        "needs": "template filling, minimal reasoning",
        "preferred": ["cheap", "mid"],
        "fallback": ["mid"],
        "max_tokens": 2000,
    },

    # --- UNDERSTAND tasks (analysis, extraction, moderate reasoning) ---
    "study_repo": {
        "description": "Analyze codebase patterns, extract conventions",
        "needs": "read code + identify patterns",
        "preferred": ["mid"],
        "fallback": ["expensive", "cheap"],
        "max_tokens": 4000,
    },
    "code_review": {
        "description": "Review code for quality, bugs, anti-patterns",
        "needs": "understand code + apply rules",
        "preferred": ["mid"],
        "fallback": ["expensive"],
        "max_tokens": 4000,
    },
    "quality_review": {
        "description": "Final quality gate — cross-role review, precommit, evaluate",
        "needs": "deep judgment, multi-perspective evaluation, catch subtle issues",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "comparison": {
        "description": "Compare outputs, diff files, check before/after",
        "needs": "structured comparison, no deep reasoning",
        "preferred": ["cheap"],
        "fallback": ["mid"],
        "max_tokens": 2000,
    },
    "code_generation": {
        "description": "Write new code, implement features",
        "needs": "understand spec + write correct code",
        "preferred": ["mid"],
        "fallback": ["expensive"],
        "max_tokens": 4000,
    },
    "bug_fix": {
        "description": "Diagnose and fix bugs",
        "needs": "understand code + reason about cause",
        "preferred": ["mid"],
        "fallback": ["expensive"],
        "max_tokens": 4000,
    },
    "test_writing": {
        "description": "Write unit/integration/E2E tests",
        "needs": "understand behavior + write assertions",
        "preferred": ["mid"],
        "fallback": ["expensive", "cheap"],
        "max_tokens": 4000,
    },
    "research_web": {
        "description": "Search web, read articles, extract info",
        "needs": "search + read + summarize",
        "preferred": ["mid"],
        "fallback": ["cheap"],
        "max_tokens": 4000,
    },

    # --- REASON tasks (deep thinking, judgment, architecture) ---
    "architecture_decision": {
        "description": "Design system, choose patterns, evaluate tradeoffs",
        "needs": "deep reasoning, multi-factor analysis",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "synthesize": {
        "description": "Merge multiple sources, resolve conflicts, rank",
        "needs": "judgment, deduplication, prioritization",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "security_audit": {
        "description": "Review for vulnerabilities, threat modeling",
        "needs": "deep security knowledge + reasoning",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "complex_debug": {
        "description": "Multi-file, cross-module debugging",
        "needs": "trace execution across boundaries",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "migration_planning": {
        "description": "Plan system migration, evaluate approaches",
        "needs": "deep reasoning about tradeoffs and risks",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "cross_role_evaluation": {
        "description": "Review output from multiple roles, resolve conflicts",
        "needs": "multi-perspective judgment",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
    "task_decomposition": {
        "description": "Break complex task into subtasks, identify dependencies",
        "needs": "planning, dependency analysis",
        "preferred": ["highest", "expensive"],
        "fallback": ["mid"],
        "max_tokens": 4000,
    },
}

# Provider detection — check which APIs are available
PROVIDER_ENV_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "ollama": "OLLAMA_HOST",  # or probe localhost:11434
}


def detect_available_providers() -> List[str]:
    """Detect which AI providers are available based on environment variables."""
    import os
    available = []
    for provider, env_key in PROVIDER_ENV_KEYS.items():
        if os.environ.get(env_key):
            available.append(provider)
    # Check Ollama by probing localhost
    if "ollama" not in available:
        try:
            import urllib.request
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=1)
            available.append("ollama")
        except Exception:
            pass
    return available if available else ["anthropic"]  # default assumption


def get_available_models(providers: Optional[List[str]] = None) -> List[str]:
    """Get all available model names based on detected providers."""
    if providers is None:
        providers = detect_available_providers()
    return sorted({model_tiers.name(tier, provider) for tier in model_tiers.TIERS for provider in providers})


def select_agent(
    task_type: str,
    available: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Select the best agent/model for a task type.

    Args:
        task_type: Key from TASK_TAXONOMY (e.g., "fetch", "synthesize")
        available: List of available model names. Defaults to all.

    Returns:
        {"model": name, "model_id": what the API is sent, "reason": "...", "max_tokens": N}
    """
    if available is None:
        available = model_tiers.known_names()

    available_set = set(available)

    task = TASK_TAXONOMY.get(task_type)
    if not task:
        # Unknown task: the middle tier
        middle = model_tiers.name("mid")
        model = available[0] if available and middle not in available_set else middle
        return {
            "model": model,
            "model_id": model_tiers.model_id(model),
            "reason": f"unknown task type '{task_type}' — defaulting to {model}",
            "max_tokens": 4000,
        }

    # Try preferred models first
    for model in model_tiers.names(task["preferred"]):
        if model in available_set:
            return {
                "model": model,
                "model_id": model_tiers.model_id(model),
                "reason": f"{task['description']} — {model} is preferred",
                "max_tokens": task.get("max_tokens", 4000),
            }

    # Try fallbacks
    for model in model_tiers.names(task.get("fallback", [])):
        if model in available_set:
            return {
                "model": model,
                "model_id": model_tiers.model_id(model),
                "reason": f"fallback — preferred models unavailable, using {model}",
                "max_tokens": task.get("max_tokens", 4000),
            }

    # Last resort — use whatever is available
    model = available[0] if available else model_tiers.name("mid")
    return {
        "model": model,
        "model_id": model_tiers.model_id(model),
        "reason": f"last resort — only {model} available",
        "max_tokens": task.get("max_tokens", 4000),
    }


def build_research_plan(
    query: str,
    search_count: int = 5,
    available: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Build a parallel research plan: fan-out fetchers + synthesizer.

    Args:
        query: What to research
        search_count: How many parallel searches to run
        available: Available models

    Returns:
        Plan dict with fetch steps (parallel, cheap) + synthesize step (expensive)
    """
    fetcher = select_agent("research_web", available)
    synthesizer = select_agent("synthesize", available)

    return {
        "type": "parallel_research",
        "query": query,
        "steps": [
            {
                "phase": "fetch",
                "description": f"Spawn {search_count} parallel search agents",
                "agent_count": search_count,
                "model": fetcher["model"],
                "model_id": fetcher["model_id"],
                "parallel": True,
                "max_tokens": fetcher["max_tokens"],
            },
            {
                "phase": "synthesize",
                "description": "Merge all search results into structured findings",
                "agent_count": 1,
                "model": synthesizer["model"],
                "model_id": synthesizer["model_id"],
                "parallel": False,
                "max_tokens": synthesizer["max_tokens"],
            },
        ],
    }
