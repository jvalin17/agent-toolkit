# Agent Toolkit

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

Plain-English requests → requirements, architecture, TDD implementation, review, and commit gates. **19 roles**, **18 skills**, and hooks that re-run the tests and lint themselves before a commit is allowed. The gates read code in Python, JavaScript and TypeScript, Go, Rust, Java, Kotlin, Scala, Swift, Dart, SQL and Databricks notebooks.

Hosts: **Claude Code, Cursor, Gemini, Codex, Grok, Windsurf**, or any MCP/CLI client (Aider and others use `hosts/default.json`). Detection loads `hosts/<id>.json`; skills are short stubs with modules pulled on demand.

```
"Build a price comparison app for my inventory"
"Use /implementation to build a user auth system"
"use the security role to review auth"
```

### What is enforced, and where

**Nothing is enforced in a project until you set it up:** type `toolkit setup` in the chat, or run `agent-toolkit-setup`. Before that there is no commit check and no "test first". Only the protection of key and password files and of the toolkit's own records works everywhere.

| | Claude Code | Cursor, Codex, Grok, Windsurf, Gemini | Others |
|---|---|---|---|
| Commit and push blocked, in a project that is set up, until the gates pass | Hook | Hook, after `./install.sh --host cursor`, `codex-cli`, `grok-build`, `windsurf` or `gemini` | Only through `scripts/atk.py commit` / `push` |
| Test-first order, protected paths | Hook | Hook, after the same install | Instructions only |
| Key and password files (`~/.aws`, `~/.ssh`, `.env`) closed to the agent unless it created them | Hook | Hook, after the same install | Instructions only |
| Record that a skill ran | Hook, on the Skill tool | The agent calls `stamp_skill` | The agent calls `stamp_skill` |
| Tests and lint at commit time | Re-run by the toolkit | Re-run by the toolkit | Re-run by the toolkit |
| Language checks: tests found and scored, a test before new code, skipped or deleted tests caught | Hook and commit gate | Hook and commit gate | Only at `scripts/atk.py commit` |

The hooks were tried in the real Codex, Gemini, Grok and Cursor; for Windsurf they follow the documentation and were not tried ([what each one enforces](docs/other-llms.md#what-pilot-assist-enforces-on-each-tool)).

Two limits. Five of the precommit checks are the agent's own report (instructions addressed, rule violations, README valid, tests meaningful, app verified): the toolkit checks that the report is complete and consistent, not that it is true. And the hooks read command text, so an agent that sets out to get round them can; they stop drift and shortcuts. The backstop against that is signed gates with the key held in CI ([gate-unlock.md](shared/gate-unlock.md)).

The language checks are the same on every host: one table of languages ([docs/languages.md](docs/languages.md)) is read by the hooks and by the commit gate. The host only decides whether a hook forces them or the agent has to commit through `atk`.

Pipeline: [docs/workflow.md](docs/workflow.md) · Multi-host: [docs/other-llms.md](docs/other-llms.md)

---

## Quick start

**1. Install.** For Claude Code, with all hooks (needs `python3` and `jq`):

```bash
git clone https://github.com/jvalin17/agent-toolkit.git
cd agent-toolkit && ./install.sh
```

Or as a Claude Code plugin. Use one of the two, not both:

```bash
claude plugin marketplace add jvalin17/agent-toolkit
claude plugin install agent-toolkit
```

**2. Set up your project.** Open it (`cd /path/to/your-project && claude`) and type one of these in the chat:

```
toolkit setup                  shows the questions and what each answer means
toolkit setup recommended      takes the recommended answers
toolkit setup later            changes nothing for now
toolkit setup here recommended makes a subfolder you are in a project of its own
```

The answers go into `gates.json`. Only you can give them; the agent is refused. `agent-toolkit-setup` asks the same in a terminal.

**3. Work.** Ask in plain words, or type a skill such as `/pilot-assist <task>`. `/toolkit_settings` shows the settings and changes one at any time.

### Other tools

```bash
# Cursor / Codex / Grok / Windsurf / Gemini (hooks added to the project): --host cursor, codex-cli, grok-build, windsurf or gemini.
# A name the installer does not know is refused, with the known names listed.
./install.sh --host cursor --project /path/to/your-app
# It prints what you must do in the tool before the hooks run: until they are trusted there, nothing is enforced.

# Any other tool (no hooks: commits are gated only through atk)
./install.sh --host default --project /path/to/your-app
python3 scripts/atk.py --project /path/to/your-app commit -m "message"

# MCP (Python 3.9+)
claude mcp add agent-toolkit -e PYTHONPATH=/path/to/agent-toolkit -- python3 -m toolkit_mcp
echo '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' | python3 -m toolkit_mcp

# What is installed, what is enforced in a project, what to fix
python3 scripts/atk.py --project /path/to/your-app doctor
```

### A fixed release

These two install v0.3.1, not whatever is on the main branch today. Neither adds hooks to Claude Code; for those use step 1.

```bash
# Any project: the expert roles, written into your tool's rules file (installs release v0.3.1)
curl -fsSL https://raw.githubusercontent.com/jvalin17/agent-toolkit/v0.3.1/setup.sh | bash

# As a Python package: the atk, agent-toolkit-setup and agent-toolkit-mcp commands, and `import agent_toolkit`
pip install "git+https://github.com/jvalin17/agent-toolkit@v0.3.1"
```

### Upgrading

```bash
cd /path/to/agent-toolkit && git pull && ./install.sh --sync-only
```

- **A project without a `gates.json` was checked before and is not checked now.** Type `toolkit setup` there to turn the checks on. A project that has one needs nothing.
- The command that runs the whole pipeline is now `/pilot-assist`; its earlier name no longer works.
- Start a new session afterwards. More: [Install & updates](docs/install-and-updates.md).

---

## A whole feature in one go: `/pilot-assist`

Type `/pilot-assist <task>`. It asks its questions at the start, then runs the other skills in order, from requirements to commit, and asks before a push. It also stops after each part to explain what was built, unless you type `learning=off` with the task.

At the commit, a run is checked for more than usual:

- every requirement has a test that carries its ID
- the added lines have no secrets, unsafe SQL or shell commands
- the tests fail when the new code is broken on purpose
- the app starts and its new endpoints answer
- if you asked for an exam, a separate agent's end-to-end tests pass

It is optional, and the other skills work without it. `/toolkit_settings pilot_assist off` switches it off for a project; each check has [its own switch](docs/configuration.md#pilot-assist-checks). It is new: its parts are covered by tests, but it has not been used on a real project from start to finish yet.

Stopped halfway? `HANDOFF.md` says where it stands, and `/pilot-assist` continues. `/pilot-assist stop` ends the run. For a long task, over as many sessions as it needs:

```bash
agent-toolkit-continue "Build a price comparison feature"
# runs /pilot-assist: requirements → … → precommit → commit; resumes in a new session when context runs out (cap 20 sessions)
```

---

## How it works

1. Open a project → roles auto-detect from files (e.g. React + Express + Prisma with an `.env` file → frontend, backend, dba, security).
2. Ask for a change → matching roles inject checks; research/implement skills run as needed.
3. Commit → detected roles review in parallel; the toolkit re-runs tests and lint itself and checks the session record. An edit after a passed `/precommit` cancels the pass. When there are no tests to run, the report says `NOT RUN`, not "passed". The rest of the precommit report is the agent's own and is checked for completeness ([GATE-RULES.md](shared/GATE-RULES.md)).

---

## What's included

### Roles (19)

| Category | Roles |
|----------|-------|
| Core | Backend, Frontend |
| Mobile | iOS, Android |
| Data | DBA, Data Engineer, Data Scientist |
| AI/ML | AI/ML Engineer |
| Infra | Infrastructure Engineer |
| Cross-cutting | Security, Production, QA, Architect, Code Health, Requirements, Research |
| Specialized | Game Dev, Embedded/IoT, Legal & Compliance |

Knowledge: foundational (SOLID, DDD, Clean Architecture, DDIA, GoF, OWASP, 12-Factor) + practical (85+ repos). Coding standards: C, C++, C#, Go, Java, Kotlin, MATLAB, Python, Rust, Swift, TypeScript.

Gates and hooks read Python, JavaScript and TypeScript (with Vue, Svelte, Astro), Go, Rust, Java, Kotlin, Scala, Swift, Dart, SQL and dbt, and Databricks notebooks: [language support](docs/languages.md). In each they find the tests, score them, require a test before new code, and catch skipped or deleted tests. With no `test_command` in `gates.json`, the gate runs the project's own tool (`cargo test`, `go test ./...`, `mvn -q test`, `gradle test`, and so on). The checks match patterns in text; they do not parse the code. C, C++, C#, Ruby, PHP, Elixir, R and the query languages Cypher, CQL, KQL, SPARQL, GraphQL and Prisma count as source files, with no rules that read inside them. Where tests go and how to run them in each language: [shared/languages.md](shared/languages.md).

### Skills (18)

| Skill | Role |
|-------|------|
| `/pilot-assist` | Whole pipeline for one task, stays in it until gates are green |
| `/requirements` | Specs (front if missing): an interview in rounds, each question with a recommended answer |
| `/architecture` | Design + tradeoffs |
| `/explore` | Codebase map |
| `/learning` | Learning mode of a pilot-assist build: explains each method that was built, where, why and which tests cover it; a script does the reading; on unless you type `learning=off` |
| `/exam` | Optional end-to-end exam for a pilot-assist build, in any language: written new by a separate agent at each precommit, checked for rigging, run once, never kept |
| `/implementation` | TDD build |
| `/debug_tool` | Hypothesis debug on failure |
| `/reviewer` | Review at four depths: quick, full, architecture, scored |
| `/evaluate` | Quality % gate (the scored depth of `/reviewer`) |
| `/precommit` | Commit gate |
| `/assess` | Architecture fitness (the architecture depth of `/reviewer`) |
| `/agent-toolkit-mode` | Switch enforcement mode mid-session |
| `/toolkit_settings` | See the settings, or change one mid-session: `/toolkit_settings pilot_assist off` |
| `/setup` | Install/deploy scaffolding |
| `/status` | Dashboard |
| `/verify` | Output quality check, user judges usefulness (the evidence step of `/precommit`) |
| `/updater` | Toolkit health |

### MCP tools (15)

| Tool | Purpose |
|------|---------|
| `select_agent` | Model for a task type; `roles/models.json` says which model each tier is |
| `build_plan` | Orchestration plan (+ host, pull_policy) |
| `plan_to_text` | Plan as injectable context |
| `get_role_context` | Detect roles + context |
| `list_roles` / `list_skills` / `list_agents` | Catalogs (19 / 18 / 9) |
| `build_research_plan` | Cheap fetch + expensive synthesize |
| `resolve_host` | Host detect + `hosts/*.json` |
| `get_bootstrap` | Short host bootstrap text |
| `get_skill` / `get_module` | Stub + on-demand module |
| `get_role` | Role context (compact/checks/full) |
| `run_function` | Allowlisted gates (`check_tdd_order`, `gate_status`) |
| `stamp_skill` | Skill stamp for non-Claude hosts |

Non-MCP: `scripts/toolkit_pull.py`, `generate-project-rules.sh` — [docs/other-llms.md](docs/other-llms.md).

### Model routing (hook-enforced for subagents)

`taxonomy_enforce.py` checks the `model` on every `Agent` spawn and blocks a spawn with no `model`, an expensive model on a cheap task, or a cheap model on deep-reasoning work. It does not change the main session's model.

| Tier | Tasks | Relative cost |
|------|-------|---------|
| haiku | search, grep, lint, diff | lowest |
| sonnet | codegen, fixes, tests | mid |
| opus/fable | review, architecture, security | highest |

---

## Enforcement

Hooks block bypass. Agent text in `findings.json` is not trusted alone.

| Area | Checks |
|------|--------|
| **Code** | Precommit before `git commit`; TDD order + diff scan; lint re-run on finalize; skill required for edits (default/standard/safe) |
| **Anti-gaming** | HMAC-signed gate flags (key outside the repo); git gate sees through `bash -c`, env prefixes, absolute paths; default-deny on `.gates/`, `gates.json`, host settings, key files; env overrides can only strengthen; corrupt or deleted `gates.json` fails closed; repo-supplied test commands allowlisted; tamper-resistant skill stamps; execution-plan presence; review-depth; 20% spot checks; JSONL mechanical proof — trust boundary in [gate-unlock.md](shared/gate-unlock.md#trust-boundary--what-the-gates-do-and-do-not-stop) |
| **Process** | Plan → precommit compliance; reviewer gate; parallel role review; evidence required; model routing; UI regression hooks |
| **Session** | Canary greeting (optional `gates.json` `canary`); retry block after 3 identical errors; damage-radius warning at 5 files, no new file after 30 (files already edited stay editable); auto-continue ≤20 sessions |

> [Roles](roles/ROLES-FINAL.md) · [Role architecture](architecture/role-context-layer.md) · [Skills](docs/skills.md)

---

## Configuration

`gates.json` `"mode"`:

| Mode | TDD | Plan | Precommit | Reviewer | Depth | Spot |
|------|-----|------|-----------|----------|-------|------|
| `minimal` | — | — | — | — | — | — |
| `tdd` | yes | — | — | — | — | — |
| `planned` | — | yes | — | — | — | — |
| `guarded` | — | — | yes | — | — | — |
| **`default`** | yes | — | yes | — | — | — |
| `standard` | yes | yes | yes | — | yes | yes |
| `safe` | yes | yes | yes | yes | yes | yes |

```bash
/agent-toolkit-mode safe                          # mid-session
# gates.json: { "mode": "safe" }                  # permanent
AGENT_TOOLKIT_MODE=safe claude "Build auth"       # one session
agent-toolkit-setup                               # a few questions, then what to expect
agent-toolkit-setup --status                      # what is set now
agent-toolkit-setup --balanced                    # → default
agent-toolkit-setup --guarded                     # → standard
agent-toolkit-setup --lockdown                    # → safe
```

Secret files: `"secret_protect": true` and `"secret_paths": ["~/.aws", "~/.ssh", ".env", ".env.*"]` are the defaults; the agent opens such a file only if it created it ([details](docs/configuration.md#secret-files)).

`/toolkit_settings` changes a setting from the chat, also in the middle of the work. It never loosens a check; `/agent-toolkit-mode` and `agent-toolkit-setup` do that.

Other keys: `"canary": "Hey"` (or `""` off); `"roles"` / `"roles_add"` / `"roles_exclude"`. Full guide: [docs/configuration.md](docs/configuration.md).

---

## Advanced

| Feature | Command / doc |
|---------|----------------|
| Learn from repo/URL | `python3 roles/learn.py --role backend --repo <url>` with your own `ANTHROPIC_API_KEY`; it uses the newest model of each family (public http(s) addresses only; local and private addresses are refused, on every redirect too) |
| Bootstrap knowledge | `bash roles/bootstrap.sh` · `bash roles/bootstrap-books.sh` |
| Filter / audit | `python3 roles/learn.py --filter --role all` · `python3 roles/audit.py` (`--roles`: tokens per role review; `--usage --everywhere`: tokens per project and skill counts, from Claude Code session logs) |
| Auto-continue | `agent-toolkit-continue "…"` · [architecture/auto-continuation.md](architecture/auto-continuation.md) |
| Signed gates | [shared/gate-unlock.md](shared/gate-unlock.md) |
| Strict mode | [shared/strict-mode.md](shared/strict-mode.md) |

---

## Documentation

| Doc | For |
|-----|-----|
| [System overview](docs/system-overview.md) | How pieces connect |
| [Daily workflow](docs/workflow.md) | Pipeline, commit, push |
| [Install & updates](docs/install-and-updates.md) | Setup / sync |
| [Other LLMs](docs/other-llms.md) | Cursor, Gemini, Codex, … |
| [Library](docs/library.md) | `pip install`, `import agent_toolkit`, what is stable |
| [Language support](docs/languages.md) | Which languages the gates read, what each check does, limits |
| [Skills](docs/skills.md) | What each skill does |
| [Configuration](docs/configuration.md) | `gates.json` |
| [Roles](roles/ROLES-FINAL.md) | 19 roles |
| [Role architecture](architecture/role-context-layer.md) | Detect / learn / evaluate |
| [Guardrails](shared/guardrails.md) | G-* rules |
| [Troubleshooting](shared/troubleshooting.md) | Common issues |

---

## Contributing

Run the tests before a pull request: `python3 -m pytest tests/ -q` (ends with a line such as `6582 passed, 2 skipped`) and `bash tests/test-hooks.sh` (ends with `All hook tests passed.`). One file: `python3 -m pytest tests/test_audit.py -q`.

PRs welcome. Open an issue with battle-tested patterns or bugs you caught.

### Developer mode (working on the toolkit itself)

The toolkit's hooks run live from this repository, so while you change them they would police their own edits. Developer mode switches every toolkit hook off for one session.

```bash
cd /path/to/agent-toolkit        # the clone itself, or a git worktree of it
AGENT_TOOLKIT_DEV=1 claude
```

- The session start prints `AGENT TOOLKIT: developer mode is on`. If it does not, hooks are enforcing as normal.
- The variable is read once, when the host is launched. It cannot be turned on inside a running session or from a project file. To turn it off, quit and launch without it.
- It only works inside this repository. In any other project the variable does nothing.
- An installed plugin copy steps aside as well, once it is up to date.
- Nothing enforces the gates while it is on, so run them by hand before you commit: `python3 -m pytest tests/ -q`, `bash tests/test-hooks.sh`, then `/reviewer` and `/precommit`. Both end with "reviewer stamp missing" in developer mode, because the hook that stamps a skill run is off; read their test and lint results instead. CI runs the gate on every pull request, and builds the wheel, installs it and runs its commands (`pip install build && bash scripts/check-wheel.sh` does the same locally).

Rules and limits: [requirements/developer-mode.md](requirements/developer-mode.md).

## License

Apache 2.0 — see [LICENSE](LICENSE).
