# Host: Cursor

- Rules: `AGENTS.md` + `.cursor/rules/toolkit.mdc`
- Skills stubs: `~/.cursor/skills` (optional symlinks)
- Pull: MCP tools or Read on toolkit paths
- Hooks: `.cursor/hooks.json`, once installed (`install.sh --host cursor --project .`), refuse a commit without its gates, edits of protected files and source before its test. Without them commit through `atk.py commit`
- Stamp mode: `cli_stamp` via `stamp_skill`
