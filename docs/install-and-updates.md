# Install & updates

## First install (Claude Code)

```bash
git clone https://github.com/jvalin17/agent-toolkit.git
cd agent-toolkit
./install.sh
```

**Requires:** `python3`, `jq`, Claude Code.

| Action | Result |
|--------|--------|
| Symlinks skills | `~/.claude/skills/` |
| Symlinks agents + shared | `~/.claude/agents/`, `~/.claude/shared/` |
| Registers hooks | `~/.claude/settings.json` |
| Bootstraps gates (when you run `./install.sh` inside a git repo) | `gates.json`, `.agent-toolkit/`, a workflow in `.github/workflows/`, lines in `.gitignore` |

Then open your project and run `claude`. You should see **"AGENT TOOLKIT ACTIVE"**.

## What install does NOT do every day

Re-run full `./install.sh` only for:
- First-time setup
- Symlink conflicts (skill exists as real directory)
- Missing `jq` on first attempt
- Stale symlinks pointing at wrong path

Day-to-day updates are automatic (see below).

## One copy only

The toolkit can reach Claude Code two ways: as a plugin, or through `./install.sh`. Use one. With both, every hook runs twice and every skill and prompt context is loaded twice.

`./install.sh` checks for an enabled plugin copy before it links anything and stops (exit 3) with the command that fixes it:

```bash
claude plugin disable agent-toolkit@agent-toolkit   # keep the checkout, then run ./install.sh again
```

`./install.sh --allow-double-install` installs anyway. The quiet sync that runs at session start does not stop, so a session never fails to start over this; the session start context carries the warning instead.

The installer also removes links in `~/.claude/skills`, `~/.claude/agents` and `~/.claude/shared` whose target inside the toolkit no longer exists (a skill or agent that was renamed or removed). A link into a different copy of the toolkit, there or gone, is reported and left alone. Real files and folders are never touched.

## Automatic updates (Claude Code)

| Trigger | What runs |
|---------|-----------|
| Session start / after compact | `session_init.py` → `update.sh` |
| Every skill (`/precommit`, …) | `update.sh` |

`update.sh` runs `install.sh --sync-only` (retries twice, logs failures to stderr, **exits 1** if it fails after retries), which:
- Symlinks new skills/agents/shared
- Merges new hooks into `settings.json`
- Refreshes hook paths if you moved the clone
- Re-syncs `.agent-toolkit/gate/` and merges missing `gates.json` keys, only in a project that was set up (`toolkit setup` in the chat, or `agent-toolkit-setup`). Any other project is left as it is: no commit checks, no "test first", "skill first" or "name a model for each agent". Only the protection of key and password files and of the toolkit's own records works everywhere

**Pulling from GitHub is opt-in.** Hooks run as you on every machine, so a push to the upstream repo must not silently become running code at your next session. Enable the pull deliberately:

```bash
export AGENT_TOOLKIT_AUTO_PULL=1    # update.sh then runs git pull --ff-only and prints what changed
```

## Manual update

```bash
cd /path/to/agent-toolkit && git pull && ./install.sh --sync-only
```

Start a **new Claude session** after updating if hooks behave oddly.

Debug sync: `AGENT_TOOLKIT_SYNC_VERBOSE=1 ./install.sh --sync-only`  
Sync logs from auto-update: check stderr for `update.sh:` lines if hooks seem stale after a network blip.  
Hook callers keep the session running on failure (`|| true` in settings.json) but stderr is no longer suppressed.

## Plugin install updates (Claude Code plugin)

If you installed via `claude plugin install agent-toolkit`, Claude Code refreshes the cached copy only when the plugin's computed version changes. The toolkit's manifests deliberately carry **no `version` field**, so the computed version is the commit SHA and every push to `main` is a new version:

```bash
claude plugin marketplace update agent-toolkit   # refresh the catalog
claude plugin update agent-toolkit               # pull the newest commit; restart to apply
```

Do not add `"version"` to `.claude-plugin/plugin.json` or `marketplace.json`: a pinned string keeps every user on the cached copy until it is bumped, however many commits land (`tests/test_plugin_manifest.py` guards this).

## Check the install and a project

```bash
python3 /path/to/agent-toolkit/scripts/atk.py --project . doctor
```

One report: the toolkit's version, whether Claude Code has its hooks and skills from one copy, what each other host in the project enforces, the project's mode and gate mode, and whether a commit or push would pass now. Each problem comes with the command that fixes it. It changes nothing and exits 1 when it finds a problem.

`agent-toolkit-setup --status` still lists every setting in `gates.json`.

## Releases

`setup.sh` installs the release named in its `AGENT_TOOLKIT_REF` line, and the README quick start fetches `setup.sh` from that same tag (`tests/test_install_docs_true.py` keeps the two in step). To cut a release: change that line and the README URL to the new tag, merge, then create the tag on the merge commit. `AGENT_TOOLKIT_REF=<tag> bash setup.sh` installs another release.

## Why two gate copies?

Hooks run from the toolkit repo (always latest). `.agent-toolkit/gate/` is copied into your project so CI and signed attestation work without the full toolkit checkout.

## Non-Claude projects

No `./install.sh` required. See [other-llms.md](other-llms.md).
