# Configuration

All settings live in **`gates.json`** at the project root.

```bash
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

## Common settings

| Setting | Default | What it does |
|---------|---------|--------------|
| `mode` | `default` | Which gates apply: `minimal` · `tdd` · `planned` · `guarded` · `default` · `standard` · `safe` (table in the [README](../README.md#configuration)) |
| `gate_mode` | `legacy` | `legacy` = finalize + flags; `signed` = JWT |
| `gate_protect` | **`true`** | Block agent writes to `.gates/` (G-GATE-1) |
| `report_protect` | **`true`** | Block agent writes to `reports/` (G-REPORT-1) |
| `skill_routing` | `true` | Auto-detect intent → skill |
| `role_context` | `pointer` | What a routed prompt carries about the active roles. `pointer`: their names and where each checklist file is (a few hundred characters). `full`: the role files and the plan's checklists on every routed prompt (about 15,000 characters), for a host that cannot read files on demand |
| `eval_threshold` | `95` | Minimum evaluate score to pass gate |
| `canary` | `""` | Greeting word checked on every reply (`"Hey"` to enable) |
| `test_command` / `lint_command` | auto-detect | Commands finalize re-runs; split on whitespace, never passed to a shell |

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
