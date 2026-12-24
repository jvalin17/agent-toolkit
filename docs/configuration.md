# Configuration

All settings live in **`gates.json`** at the project root.

```bash
agent-toolkit-setup                # a few questions, each case explained, then what to expect
agent-toolkit-setup --status       # show current config
agent-toolkit-setup --balanced     # daily dev
agent-toolkit-setup --guarded      # production → mode: standard
agent-toolkit-setup --lockdown     # → mode: safe
```

## Presets

| Preset | Sets `mode` | Typical use |
|--------|-------------|-------------|
| **balanced** | `default` | Daily development (TDD + precommit) |
| **guarded** | `standard` | Production — plan, review depth, spot checks |
| **lockdown** | `safe` | Everything on, reviewer required for push |
| **quick** | `minimal` | Local experiments only — no structural protection; not for shared branches |

Demo: `scripts/demo-modes.sh`

## Every setting

A setting that is not in `gates.json` has the default shown here. The names in `mode` are explained in the [README](../README.md#configuration).

<!-- settings: made by scripts/settings_guide.py from hooks/toolkit_settings.py -->

### Strictness

What has to be true before code, a commit or a push goes through.

| Setting | Default | What it does |
|---------|---------|--------------|
| `mode` | `"default"` | Which gates apply; the README has the table of modes. One of: `minimal`, `tdd`, `planned`, `guarded`, `default`, `standard`, `safe`. |
| `eval_threshold` | `95` | The lowest `/evaluate` score, from 0 to 100, that counts as a pass. |
| `skill_enforce` | not set: decided by the mode | What happens when code is edited with no skill active. One of: `off`, `remind`, `block`. |

### Commands

What the gate runs in your project.

| Setting | Default | What it does |
|---------|---------|--------------|
| `test_command` | not set: found automatically | The command that runs your tests. Known test runners only; never passed to a shell. |
| `lint_command` | not set: found automatically | The command that runs your linter. Known linters only; never passed to a shell. |
| `migration_check_command` | not set: no command is run | A command that tries your database migrations; it must succeed before a commit of a `/pilot-assist` run. |

### Protection

Stops the agent from passing itself. Leave these on where the agent can commit.

| Setting | Default | What it does |
|---------|---------|--------------|
| `gate_protect` | `true` | The agent cannot write `.gates/` or change `gates.json` (G-GATE-1, G-CONFIG-1). |
| `report_protect` | `true` | The agent cannot write `reports/` by hand (G-REPORT-1). |

### Teams and CI

Signed passes, for a shared main branch.

| Setting | Default | What it does |
|---------|---------|--------------|
| `gate_mode` | `"legacy"` | `legacy`: pass flags on this machine. `signed`: signed tokens that CI can check. One of: `legacy`, `signed`. |
| `profile` | not set: decided by the mode | With signed gates: which skills a commit and a push need (`minimal`, `standard`, `strict`, `paranoid`). |
| `profiles` | not set: the four built-in ones | With signed gates: your own profiles, by name. |
| `commit_requires` | not set: `precommit` | With signed gates and neither profile nor mode: the skills a commit needs. |
| `push_requires` | not set: `evaluate` | With signed gates and neither profile nor mode: the skills a push needs. |

### Roles and routing

Which expert checklists are used, and how a request finds its skill.

| Setting | Default | What it does |
|---------|---------|--------------|
| `skill_routing` | `true` | Finds the skill that fits what you typed. |
| `roles` | not set: found from the project | Use exactly these roles, whatever the project looks like. |
| `roles_add` | not set: none | Roles to use as well as those that were found. |
| `roles_exclude` | not set: none | Roles that are never used here. |
| `roles_max` | `4` | The most roles that are active at once. |
| `role_context` | `"pointer"` | `pointer`: a prompt carries the roles' names and where their checklists are (a few hundred characters). `full`: the whole text (about 15,000), for a tool that cannot read files. One of: `pointer`, `full`. |
| `transparent` | `false` | At a session's start, names for each role what was loaded: its checklist, notes on repositories, notes on books. |

### Sessions

How long a session runs and what happens at its end.

| Setting | Default | What it does |
|---------|---------|--------------|
| `max_session_minutes` | `200` | The session stops after this many minutes. `0`: no limit. |
| `compact_at_minutes` | `70` | After this many minutes a handoff is written and work goes on. `0`: never. |
| `continue` | `false` | A new session takes over when the context runs out, if you started with `agent-toolkit-continue`. |
| `model` | `"auto"` | The model a continued session is started with. `auto`: your tool's own choice. |
| `setup_answered` | not set: they are offered when a session starts | The day the start questions were answered, so that they are not offered again. |
| `canary` | `"Hey"` | A word every reply must begin with, which shows that the rules are still followed. Empty: off. |

### Pilot-assist

How a `/pilot-assist` run teaches, logs and cleans up.

| Setting | Default | What it does |
|---------|---------|--------------|
| `pilot_assist` | `true` | `/pilot-assist <task>` builds a whole feature, from requirements to commit. `false`: no run is started here and none is suggested. |
| `pilot_assist_learning` | `true` | After each slab, explains what was built and waits for you. `learning=off` with a task switches it off for that run. |
| `pilot_assist_notes` | `"docs/feature-notes.jsonl"` | Where the learning notes and explanations are kept. |
| `pilot_assist_feature_log` | `"docs/feature-log.jsonl"` | Where one line for each finished step is kept. `false`: no log. |
| `pilot_assist_logs` | `"pilot-assist-logs"` | The folder for the log of decisions the agent took alone. `false`: no log. |
| `cleanup_keep` | not set: README, licence and the like | More `.md` files the clean-up after a run must leave alone. |
| `role_agent_cap` | `4` | The most role agents a review starts. |
| `dedicated_roles` | not set: `security` | Roles that always get an agent of their own. |

### Pilot-assist checks

Checks made at precommit and review of a `/pilot-assist` run. `false` switches one off.

| Setting | Default | What it does |
|---------|---------|--------------|
| `pilot_assist_review` | `true` | Every requirement has a slab and a test. |
| `pilot_assist_code_check` | `true` | No secrets, unsafe SQL or shell commands in the lines that were added. |
| `pilot_assist_test_check` | `true` | Breaks the new code on purpose and sees whether a test fails. |
| `test_check_breaks` | `5` | How many breaks the test check makes. |
| `test_check_seconds` | `300` | How long the test check may take, in seconds. |
| `pilot_assist_app_check` | `true` | Starts the app and asks its new endpoints for an answer. |
| `pilot_assist_ui_gate` | `true` | For every new button, link or form control it is written down what it does and what it must not do. |
| `pilot_assist_exam` | `true` | The optional exam: tests the building agent does not see. You are asked in each run; `false`: never. |
| `exam_author_model` | not set: the strongest one your tool has | The model that writes the exam. |
| `exam_timeout_seconds` | `300` | How long the exam may take, in seconds. |
| `exam_python` | not set: the project's `.venv` | The Python that runs the exam. |
| `pilot_assist_destructive_migrations` | `false` | Allows a migration that deletes data. Off means it is refused. |

<!-- /settings -->

Set the gate commands with `agent-toolkit-setup --lint-command "ruff check ."` (or `--test-command`). Only commands the gate accepts are written; anything else is refused and `gates.json` is left as it was. `agent-toolkit-setup --status` and every session start warn when `gates.json` already holds a command the gate refuses, such as an `echo` placeholder from before the allowlist. The setup command is for you to run: an agent that tries is blocked (G-CONFIG-1), except for `--status` and `--help`, which change nothing. A preset (`--guarded` and the others) keeps the gate commands, the gate mode, the profile and the role settings, and replaces every other setting. `--gate-mode` is given on its own, not together with a preset or another setting.

A `mode` value that is not one of the seven names is not ignored: the toolkit enforces `safe`, the strictest mode, and says so at every session start until the name is fixed. Earlier versions fell back to `default`, so a misspelt `safe` quietly dropped the plan and reviewer checks.

A command that names `gates.json`, `.gates/`, `.session/`, `reports/` or `.agent-toolkit/` is allowed only when it plainly reads. The check denies by default: a program, a `git` subcommand or an option that is not known to only read counts as a write (`git -c core.pager=…`, `rg --pre`, `less -o`, `awk -i inplace`, `PATH=… cat`, a program run from outside the system folders). `cd` and plain variable assignments are fine. The older `scripts/set-gate-mode.sh` and `scripts/setup-signed-gates.sh` are covered by the same rule as `agent-toolkit-setup`.

Enforcement is always block. A `gates.json` that exists but cannot be parsed blocks commit and push until it is fixed. Keep **`gate_protect`** and **`report_protect`** at defaults for any project where the agent can commit or push.

## Rare but important

| Option | When |
|--------|------|
| `gate_mode: signed` | Team `main`, branch protection, JWT attestation |
| `profile: strict` / `paranoid` | Signed gate mode only — extra commit and push gates. No effect in legacy gate mode |
| `AGENT_TOOLKIT_MODE=safe` | One-session mode override |
| `AGENT_TOOLKIT_DEV=1` | Developer mode, for working on the toolkit itself: launched with this inside the toolkit's own repository (its main checkout or a git worktree of it), no hook is applied, including the hooks of an installed plugin copy once it is up to date. It does nothing in any other project. Run `/precommit` by hand |
| Env overrides | Maintainer/CI — any key as `AGENT_TOOLKIT_<KEY>`; full list in [`.env.example`](../.env.example) |

Full reference: [gate-unlock.md](../shared/gate-unlock.md)

## Signed gates (teams / CI)

```bash
agent-toolkit-setup --gate-mode signed
agent-toolkit-setup --status
```

Details: [gate-unlock.md](../shared/gate-unlock.md)
