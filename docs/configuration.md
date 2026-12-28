# Configuration

All settings live in **`gates.json`** at the project root.

```bash
agent-toolkit-setup                # a few questions, each case explained, then what to expect
agent-toolkit-setup --status       # show current config
agent-toolkit-setup --balanced     # daily dev
agent-toolkit-setup --guarded      # production → mode: standard
agent-toolkit-setup --lockdown     # → mode: safe
```

**Working in a subfolder?** The nearest `gates.json` counts, from the folder you are in up to the top of the git repository. Without one of its own, a subfolder belongs to the project around it: that project's settings, passes and reports. To make it a project of its own, open the session there and type `toolkit setup here recommended`, or run `agent-toolkit-setup --project-dir <folder>`. From the chat it cannot get weaker checks than the project around it. A commit from there that takes files outside the folder still needs the surrounding project's pass.

**No tests to run?** The toolkit looks for the project's usual test tool in the project's folder, then in the folder you work in. When it finds none, the report says `NOT RUN`. Code in a deeper folder needs the command: `agent-toolkit-setup --test-command "cargo test --manifest-path code/Cargo.toml"`.

## Presets

| Preset | Sets `mode` | Typical use |
|--------|-------------|-------------|
| **balanced** | `default` | Daily development (TDD + precommit) |
| **guarded** | `standard` | Production — plan, review depth, spot checks |
| **lockdown** | `safe` | Everything on, reviewer required for push |
| **quick** | `minimal` | Local experiments only — no structural protection; not for shared branches |

Demo: `scripts/demo-modes.sh`

## Every setting

To see or change a setting while you work, type `/toolkit_settings` in the chat (`/toolkit_settings pilot_assist off`). It counts at once, also during a `/pilot-assist` run. It never loosens a check: use `/agent-toolkit-mode` or `agent-toolkit-setup` for that. In a tool whose hooks do not see what you type (Cursor in one-shot mode, Grok), use `agent-toolkit-setup`.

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
| `migration_check_env` | not set: nothing | What the migration command is given, such as the address of the scratch database: `{"DATABASE_URL": "..."}`. It never gets your own. |

### Protection

Stops the agent from passing itself. Leave these on where the agent can commit.

| Setting | Default | What it does |
|---------|---------|--------------|
| `gate_protect` | **`true`** | The agent cannot write `.gates/` or change `gates.json` (G-GATE-1, G-CONFIG-1). |
| `report_protect` | **`true`** | The agent cannot write `reports/` by hand (G-REPORT-1). |
| `secret_protect` | **`true`** | The agent cannot open key and password files it did not create (G-SECRET-1). |
| `secret_paths` | `["~/.aws", "~/.ssh", ".env", ".env.*"]` | The files `secret_protect` covers. See Secret files below. |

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
| `cleanup_keep` | not set: README, licence and the like | The whole list of `.md` files the clean-up after a run leaves alone. It replaces the usual list, so name README.md and the others in it too. |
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

**Hosts.** Claude Code, Cursor, Codex, Grok, Gemini and Windsurf enforce it by hook (Windsurf's has not been tried in the real tool yet). In any other tool it is an instruction (rule 7 of the core rules, G-SECRET-1), not a block. A Claude Code install made before this rule did not send the Read tool to the hook; re-run `./install.sh` once to add it.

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
