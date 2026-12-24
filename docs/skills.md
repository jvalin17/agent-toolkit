# Skills reference

18 skill names. Three of them (`/evaluate`, `/assess`, `/verify`) are short entry points into `/reviewer` and `/precommit`, kept because gate profiles and CI know those names. Invoke with `/skill-name` in Claude Code, or describe the same intent in natural language.

`/pilot-assist <task>` runs every required skill for a task in order and keeps the agent in the pipeline until the gates are green. It asks everything at the start (requirements, exam or not, the plan), then works alone up to the commit; it always asks before a push. After every step it writes `HANDOFF.md`, which stays out of git. `/pilot-assist` with no task continues an unfinished run. It is the one pipeline of the toolkit; the single skills do not chain on their own.

| Skill | Purpose |
|-------|---------|
| `/pilot-assist` | Whole pipeline for one task — plan → TDD → verify → precommit → commit; push always behind a fresh precommit; resumes from `.scratch/pilot-assist/state.json` |
| `/explore` | Understand a codebase — recon, architecture, conventions, issues |
| `/requirements` | Interview in rounds over the frontier (facts looked up, decisions yours), then draft and validate requirements |
| `/architecture` | Design with trade-offs and user journey |
| `/learning` | Learning mode for a `/pilot-assist` build — notes written with each method, after each slab a short explanation (what it is built with, how it connects, one idea, the pattern used and what the toolkit's book notes say of it, a check to run yourself), each thing explained once and reused, a pause for questions; on unless the user types `learning=off` |
| `/exam` | Optional exam for a `/pilot-assist` build — the user picks end-to-end workflows; at each precommit a separate agent writes new tests the builder cannot read, precommit runs them once and removes them |
| `/implementation` | TDD — skeleton → slabs; fix, refactor, demo modes |
| `/debug_tool` | Hypothesis-driven debugging with reproduction tests |
| `/assess` | Architecture fitness audit — the architecture depth of `/reviewer`; recorded as `assess` |
| `/verify` | Output quality check — is it useful, not just correct? The evidence step of `/precommit`, usable on its own |
| `/precommit` | Pre-commit quality gate (required before commit by default) |
| `/reviewer` | Review at four depths: quick, full (code, tests, a11y, deps, UI), architecture, scored |
| `/evaluate` | 5-dimension quality score (not lenient) — the scored depth of `/reviewer`; recorded as `evaluate` |
| `/setup` | Install scripts, Docker, Makefile, README |
| `/status` | Project dashboard — done, next, blockers |
| `/updater` | Toolkit health — links, freshness, standards |
| `/agent-toolkit-mode` | Switch enforcement mode mid-session (`/agent-toolkit-mode safe`) |
| `/toolkit_settings` | See the settings, or change one mid-session (`/toolkit_settings pilot_assist off`). Only you can type it; it never loosens a check |

## Gated skills

These unlock git operations when combined with `finalize_report.py`:

| Skill | Gate flag | Pass condition |
|-------|-----------|----------------|
| `/precommit` | `.gates/precommit-passed` | Mechanical checks + findings |
| `/evaluate` | `.gates/evaluate-passed` | Score ≥ `eval_threshold` (default 95) |
| `/reviewer` | `.gates/reviewer-passed` | `findings.high == 0` |
| `/assess` | `.gates/assess-passed` | `findings.fix_now == 0` |

Skill definitions live in `skills/*/SKILL.md`; longer steps are in `skills/*/modules/`. The gate records a pass by the name of the skill that was run, so `/evaluate` and `/assess` are run under their own names even though their steps live with `/reviewer`.

## Skill tool errors

If `/debug_tool` (or another skill) errors with `disable-model-invocation`:

```
Read skills/debug_tool/SKILL.md and follow it
```

Or use natural language: "debug the failing test in …"
