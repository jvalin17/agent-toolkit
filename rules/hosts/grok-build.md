# Host: Grok Build

- Rules: `AGENTS.md`
- Hooks: `.grok/hooks/agent-toolkit.json`, once installed (`install.sh --host grok-build --project .`), refuse a commit without its gates, edits of protected files and source before its test; the user trusts them once with `/hooks-trust`. Without them commit through `atk.py commit`
- Pull: MCP or CLI
- Stamp mode: `cli_stamp`
