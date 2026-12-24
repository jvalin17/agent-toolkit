# Other LLMs (Cursor, GPT, Gemini, Grok, & more)

Agent Toolkit aims for **Claude-level foolproofness** on every host:

- **Hooks** on Cursor, Codex, Grok, Windsurf (Devin Desktop) and Gemini, after `install.sh --host`: one script, `hooks/host_hook.py`, puts the toolkit's checks behind each tool's own hook events
- **`atk` CLI** for any other tool, and as a backup on all of them

Orchestrator detects the host → `hosts/<id>.json` → short bootstrap. Skills are stubs; depth is pulled.

## What works where

| Capability | Claude Code | Cursor / Codex / Grok / Windsurf / Gemini | Any other tool |
|------------|-------------|------------------------|--------|
| Short rules | Yes | Yes | Yes |
| Pull skill/module | MCP + Skill | MCP / CLI | MCP / CLI |
| Block bad commit | Hooks | Hooks after install | **`atk commit` required** |
| TDD / path protect | Hooks | Hooks after install | Prompt + `atk` |
| Skill stamps | Skill hook (`hook_skill_passed`) | `stamp_skill` MCP / CLI (`cli_stamp`) | `stamp_skill` CLI (`cli_stamp`) |
| Corrupt `gates.json` | Blocks commit/push | Blocks commit/push | `atk` refuses |

### Skill stamps per host

`.gates/stamps/<skill>` proves a skill ran. The host config (`hosts/<id>.json` → `stamp_mode`) decides who may write it:

- **`hook_skill_passed`** (Claude Code): the Skill PostToolUse hook writes the stamp. The `stamp_skill` MCP tool is **blocked** there, and finalize rejects any stamp marked `"source": "cli"` — otherwise an agent could forge `/reviewer` or `/precommit`.
- **`cli_stamp`** (Cursor, Codex, Grok, Windsurf, Gemini, default): there is no Skill hook, so the agent stamps through the tool after running the skill:

```bash
python3 /path/to/agent-toolkit/scripts/toolkit_pull.py stamp_skill reviewer --project .
```

The name must be a real skill (`skills/<name>/SKILL.md`); path separators and `..` are rejected. Stamps are JSON (`skill`, `timestamp`, `source`) on every host, so the stale-precommit check works the same everywhere.

## What pilot-assist enforces on each tool

Tried on 2026-12-24 in the real **Codex** 0.180.0, **Gemini** CLI 0.74.1 and **Grok** Build 1.0.116, one prompt at a time, with a scripted model in place of a real one: a commit without its gates, a forged pass flag, `rm gate*.json` and source before its test were refused; ordinary commands went through; edits were recorded and `/pilot-assist` opened a run. The same was tried in the real **Cursor** CLI 2026.12.23 with its own model, with the same result. **Windsurf** (Devin) was not tried: there the hook file follows the documentation. After installing, ask the agent to commit without `/precommit`: it must be refused.

**Trust the hooks first.** Until you do, Codex and Grok skip them without a word and the commit goes through. The installer prints the step for your tool (`do_this_first`).

**Starting a run.** `/pilot-assist <task>` works where the skill is installed. In Codex type `$pilot-assist <task>`. Where the tool says it does not know the command, type `pilot-assist: <task>`. In Cursor's one-shot mode (`cursor-agent -p`) no hook is shown the prompt: the run is opened when its plan is written, and a typed `learning=off` is not seen, so set `"pilot_assist_learning": false` there.

| | Claude Code | Cursor | Codex | Grok | Windsurf (Devin Desktop) | Gemini |
|---|---|---|---|---|---|---|
| Hook file in the project | `~/.claude/settings.json` | `.cursor/hooks.json` | `.codex/hooks.json` | `.grok/hooks/agent-toolkit.json` | `.devin/hooks.v1.json` | `.gemini/settings.json` |
| You must first | – | trust the workspace | trust the hooks (`/hooks`) | trust the hooks (`/hooks-trust`) | leave Restricted Mode | accept the warning about new hooks |
| Commit and push refused without their gates | yes | yes | yes | yes | yes | yes |
| Protected files, test first | yes | yes | yes | yes | yes | yes |
| `/pilot-assist` opens the record; edits, test runs and commits are recorded; `HANDOFF.md` is written | yes | yes | yes | yes | yes | yes |
| Everything precommit checks (requirements, code, app, tests, exam) | yes | yes | yes | yes | yes | yes |
| A continued run is told where it stood | by the hook | at the start of a session only | by the hook | **no**: Grok drops what a hook says to a prompt | by the hook | by the hook |
| Skills recorded without the agent's help | yes | **no**: the agent stamps them | **no** | **no** | **no** | **no** |
| Model of a spawned agent checked | yes | **no** | **no** | **no** | **no** | **no** |
| A hook that crashes or hangs | refuses | refuses | the script refuses; if the script itself cannot start, the call goes through | refuses | as Codex | as Codex |

Where the table says no, the skill's text asks the agent to do it and nothing checks that it did. Before the hooks are installed or trusted, nothing in the first rows is enforced, except on commits made through `atk`.

Grok also runs the hooks in `~/.claude/settings.json`. With the toolkit installed for Claude Code as well, its hooks run twice there: refusals are the same, counts are doubled.

Where the forms come from: [Cursor](https://cursor.com/docs/hooks), [Codex](https://developers.openai.com/codex/hooks), [Grok](https://docs.x.ai/build/features/hooks), [Windsurf](https://docs.windsurf.com/windsurf/cascade/hooks), [Gemini](https://geminicli.com/docs/hooks/reference/).

## Foolproof setup

### Cursor / Codex / Grok / Windsurf / Gemini

```bash
# From your project root — writes hooks + short AGENTS.md
/path/to/agent-toolkit/install.sh --host cursor --project .
# or: python3 /path/to/agent-toolkit/scripts/install_host_hooks.py --host cursor --project .
```

Hosts: `cursor`, `codex-cli`, `grok-build`, `windsurf`, `gemini`.

The toolkit's hooks are added to the hook file that is there; your own hooks and settings stay. A file an earlier version wrote and the tool does not read is named under `no_longer_used`, for you to delete.

### Any other tool (CLI-only)

Nothing stops a plain `git commit` there; the gate applies only to commits made through `atk`.

```bash
/path/to/agent-toolkit/install.sh --host default --project .
# Creates AGENTS.md + .agent-toolkit/CLI_ONLY.md

# Always commit through atk:
python3 /path/to/agent-toolkit/scripts/atk.py --project . status
python3 /path/to/agent-toolkit/scripts/atk.py --project . commit -m "message"
```

Optional alias:

```bash
alias atk-git='python3 /path/to/agent-toolkit/scripts/atk.py --project . git --'
atk-git commit -m "message"
```

### Rules only (no hooks)

```bash
/path/to/agent-toolkit/generate-project-rules.sh --cursor
```

## Pull skills

```bash
python3 /path/to/agent-toolkit/scripts/toolkit_pull.py get_skill implementation
python3 /path/to/agent-toolkit/scripts/toolkit_pull.py get_module implementation tdd
python3 /path/to/agent-toolkit/scripts/toolkit_pull.py run_function gate_status --project .
python3 /path/to/agent-toolkit/scripts/toolkit_pull.py stamp_skill precommit --project .
```

## Extending a new LLM

1. `hosts/<id>.json` + `rules/hosts/<id>.md`
2. If it has hooks: its events in `hooks/host_hook.py`, its file in `scripts/config_generator.py` (`HOST_DEST`, `HOST_EVENTS`)
3. Its events in `tests/test_host_hook.py`
4. Document structural vs `atk` in this file

## Keeping rules up to date

```bash
cd /path/to/agent-toolkit && git pull
cd /path/to/your-project
/path/to/agent-toolkit/install.sh --host cursor --project .
```
