# Host: Gemini

- Rules: `AGENTS.md` and/or `GEMINI.md`
- Hooks: `.gemini/settings.json`, once installed (`install.sh --host gemini --project .`), refuse a commit without its gates, edits of protected files and source before its test. Without them commit through `atk.py commit`
- Pull: MCP `get_skill` / `get_module` or Read files under toolkit
- Stamp mode: `cli_stamp`
