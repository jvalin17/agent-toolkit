# Host: Codex / GPT

- Rules: `AGENTS.md` at project root
- No slash skills — say intent in chat; pull with MCP/CLI
- Hooks: `.codex/hooks.json`, once installed (`install.sh --host codex-cli --project .`), refuse a commit without its gates, edits of protected files and source before its test; the user trusts them once with `/hooks`. Without them commit through `atk.py commit`
- Stamp mode: `cli_stamp`
