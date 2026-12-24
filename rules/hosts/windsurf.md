# Host: Windsurf

- Rules: `AGENTS.md`
- Hooks: `.devin/hooks.v1.json`, once installed (`install.sh --host windsurf --project .`), refuse a commit without its gates, edits of protected files and source before its test. Without them commit through `atk.py commit`
- Pull: MCP / CLI / read_file
- Stamp mode: `cli_stamp`
