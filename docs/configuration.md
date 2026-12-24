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
| `secret_protect` | **`true`** | Block the agent from opening key and password files it did not create (G-SECRET-1) |
| `secret_paths` | `["~/.aws", "~/.ssh", ".env", ".env.*"]` | The files `secret_protect` covers |
| `skill_routing` | `true` | Auto-detect intent → skill |
| `role_context` | `pointer` | What a routed prompt carries about the active roles. `pointer`: their names and where each checklist file is (a few hundred characters). `full`: the role files and the plan's checklists on every routed prompt (about 15,000 characters), for a host that cannot read files on demand |
| `eval_threshold` | `95` | Minimum evaluate score to pass gate |
| `canary` | `""` | Greeting word checked on every reply (`"Hey"` to enable) |
| `test_command` / `lint_command` | auto-detect | Commands finalize re-runs; split on whitespace, never passed to a shell |

Set the gate commands with `agent-toolkit-setup --lint-command "ruff check ."` (or `--test-command`). Only commands the gate accepts are written; anything else is refused and `gates.json` is left as it was. `agent-toolkit-setup --status` and every session start warn when `gates.json` already holds a command the gate refuses, such as an `echo` placeholder from before the allowlist. The setup command is for you to run: an agent that tries is blocked (G-CONFIG-1), except for `--status` and `--help`, which change nothing. A preset (`--guarded` and the others) keeps the gate commands, the gate mode, the profile and the role settings, and replaces every other setting. `--gate-mode` is given on its own, not together with a preset or another setting.

A `mode` value that is not one of the seven names is not ignored: the toolkit enforces `safe`, the strictest mode, and says so at every session start until the name is fixed. Earlier versions fell back to `default`, so a misspelt `safe` quietly dropped the plan and reviewer checks.

A command that names `gates.json`, `.gates/`, `.session/`, `reports/` or `.agent-toolkit/` is allowed only when it plainly reads. The check denies by default: a program, a `git` subcommand or an option that is not known to only read counts as a write (`git -c core.pager=…`, `rg --pre`, `less -o`, `awk -i inplace`, `PATH=… cat`, a program run from outside the system folders). `cd` and plain variable assignments are fine. The older `scripts/set-gate-mode.sh` and `scripts/setup-signed-gates.sh` are covered by the same rule as `agent-toolkit-setup`.

Enforcement is always block. A `gates.json` that exists but cannot be parsed blocks commit and push until it is fixed. Keep **`gate_protect`** and **`report_protect`** at defaults for any project where the agent can commit or push.

### Secret files

With `secret_protect` on, the agent cannot open, copy or change a file of keys or passwords unless an agent created it. The rule covers the Read, Edit and Write tools and shell commands that open the file (`cat .env`, `source .env`, `docker run --env-file .env`, `cp -r ~/.ssh /tmp`, `curl -d @.env …`, `git show HEAD:.env`).

**The list** is `secret_paths`. A list in `gates.json` replaces the defaults, so keep the default entries you still want. Letter case is ignored.

| Entry | Covers |
|-------|--------|
| `~/.aws`, `/etc/vault`, `~/.config/*/token` | That folder or file, and everything below it. May hold `*` |
| `secrets/` | A folder of that name anywhere, and everything below it |
| `config/prod.yaml` | That path under any folder |
| `.env.*`, `*.pem` | A file name pattern, in every folder |

Not secret unless the list names the file exactly: public keys (`*.pub`), `known_hosts`, and template files (`*.example`, `*.sample`, `*.template`, `*.dist`, so `.env.example` and `.env.production.example`). An entry that would close every file (`/`, `*`, `~`, `~/..`), names another user's home (`~deploy/.ssh`) or is not text is ignored, with a line on stderr saying so.

**Files the agent creates.** A secret file that did not exist before the agent made it (the Write tool, a redirect, `cp`, `touch`, `tee`, `rsync`, `dd of=`, `ssh-keygen -f`, `-o`) is recorded in `.session/agent_created_secrets.json` and stays open to the agent. Only a new file at that very path is recorded: one that was moved, renamed or linked there is not. If someone later replaces the file, it is closed again; editing it in place keeps it open. To take a file back, delete its entry from the record.

**Naming a secret without opening it is allowed:** commit messages and other quoted text, heredoc data, comments, search patterns (`grep .env .gitignore`), exclusions (`--exclude=.env`), and commands that never show a file's contents (`ls`, `test -f`, `git add`, `git check-ignore`). So is the usual guard `[ -f .env ] || cp .env.example .env`, and `cp -n`, which leave an existing file as it is. A secret file that does not exist yet can be named freely.

**Code given to an interpreter.** Shell code (`sh -c '…'`, `bash <<EOF`, `eval`) is read like any other command. Code in another language (`python3 -c`, `node -e`, a heredoc fed to `python3 -`) is refused when it names an existing secret file at all, even in a comparison such as `name == ".env"`. Put that code in a script file to get past this.

**Turning it off:** `agent-toolkit-setup --secret-protect off`, which writes `"secret_protect": false`. Only `false` turns the rule off. An `AGENT_TOOLKIT_SECRET_PROTECT` environment variable can turn the rule on, never off. Presets keep the rule on and keep your `secret_paths`.

**Hosts.** Claude Code, Cursor, Codex and Grok enforce it by hook. Gemini, Windsurf and others have no hooks: there it is an instruction (rule 7 of the core rules, G-SECRET-1), not a block. A Claude Code install made before this rule did not send the Read tool to the hook; re-run `./install.sh` once to add it.

**Limits.** Shell commands are read as text, not run. Not seen:

- a path built at run time: a variable, `` `echo .env` ``, `find -exec`, a recursive `grep` or `tar` of the folder above
- a file that appears while the same command runs, and two-step commands such as `git add -f .env && git diff --cached`
- code piped into a shell (`echo 'cat .env' | sh`), and programs that run an argument as a command without a `-c` style option (`tmux new '…'`, `git submodule foreach '…'`)
- a script file's own contents, and the search tools (Grep, Glob)
- a file that is in git history but no longer on disk

A command that cannot be read within the limits is refused, with the reason: over a million characters, more than 8 folders, 32 choices in one `{a,b}` word, 100 file patterns, or more than about 2.5 seconds to check. A file the agent creates in a way the rule does not recognise (code that opens it for writing, `mv` from elsewhere) is not recorded and stays closed; create it with the Write tool or a redirect.

The rule stops an agent from picking secrets up along the way; it is not a sandbox.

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
