# Daily workflow

How to build, commit, and push with Agent Toolkit gates.

## Default build pipeline

When you ask to build a feature, `/pilot-assist` chains:

1. `/requirements` → specs
2. `/architecture` → design + tradeoffs
3. `/explore` → codebase map
4. Research agents → stack evidence (when needed)
5. `/implementation` → execution plan (confirm) → TDD slabs (sonnet)
6. `/reviewer` → quality (opus)
7. `/evaluate` → % gate (opus)
8. `/precommit` → plan compliance + finalize
9. On failure → `/debug_tool` (hypothesis-driven)

Roles inject foundational (SOLID, DDD, OWASP, …) and practical (85+ repos) knowledge.

## Pick a starting skill

| Situation | Start with |
|-----------|------------|
| Any task, no skill juggling | `/pilot-assist <task>` — asks its questions at the start, then runs the skills below in order up to the commit. `/pilot-assist` alone continues an unfinished run |
| New project | `/requirements` → `/architecture` → `/implementation` |
| Existing repo | `/explore .` → `/implementation` |
| Bug | "fix …" or `/debug_tool` |
| Before release | `/reviewer` → `/evaluate` |
| A long task, over several sessions | `agent-toolkit-continue "<task>"` |

## Commit (default: minimal profile)

Default: **legacy + block + minimal** — `/precommit` required before `git commit`.

```
1. Do your work
2. /precommit
3. Write .scratch/precommit_<slug>/findings.json
4. python3 hooks/finalize_report.py precommit .scratch/.../findings.json
5. git commit -m "..."
```

Step 4 re-runs tests/lint, writes `reports/precommit/…`, and sets `.gates/precommit-passed`. With default **`report_protect`** and **`gate_protect`**, only the hook writes those paths — not the agent.

**The agent must not:**
- Skip tests (`--no-verify`, ignoring failures)
- Write directly to `reports/`, `.gates/`, or `.session/`
- Claim "ready" without running real checks
- Commit without precommit passing

## Push (signed gates, standard profile)

With the default gates a push needs nothing beyond what its commits needed, except in `safe` mode (`agent-toolkit-setup --lockdown`), which needs `/reviewer`. **Signed** gates (`agent-toolkit-setup --gate-mode signed --profile standard`) need `/evaluate` before a push (score ≥ `eval_threshold`, default 95).

```
1. /precommit → finalize → commit
2. /evaluate → finalize   (flag survives commit)
3. git push
```

An edit after a green precommit cancels the pass (`session_monitor.py`; notes such as `.md` files do not), so run `/precommit` again. `gate_cleanup.py` clears **precommit** on commit; evaluate/reviewer/assess flags stay valid until push.

## Push (signed gates, stricter profiles)

| Profile | Push requires |
|---------|---------------|
| **strict** | evaluate + **reviewer** |
| **paranoid** | evaluate + reviewer + **assess** |

Same finalize pattern for each gated skill:

```bash
python3 hooks/finalize_report.py evaluate .scratch/evaluate_<slug>/findings.json
python3 hooks/finalize_report.py reviewer .scratch/reviewer_<slug>/findings.json
python3 hooks/finalize_report.py assess .scratch/assess_<slug>/findings.json
```

## Gate profiles at a glance

| Profile | Commit | Push |
|---------|--------|------|
| **minimal** (default) | precommit | — |
| **standard** | precommit | evaluate |
| **strict** | precommit + evaluate | reviewer |
| **paranoid** | precommit + evaluate | reviewer + assess |

Full reference: [gate-unlock.md](../shared/gate-unlock.md)

## Troubleshooting gates

| Symptom | Fix |
|---------|-----|
| `git commit` blocked after precommit | Re-run `finalize_report.py`; check `.gates/precommit-passed` contains `READY` |
| `git push` blocked after evaluate | Re-run finalize; check score ≥ threshold in `.gates/evaluate-passed` |

More: [troubleshooting.md](../shared/troubleshooting.md)
