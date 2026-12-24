---
name: toolkit_settings
description: "See the toolkit's settings, or change one in the middle of the work. Usage: /toolkit_settings, /toolkit_settings skill_routing off. Keywords: settings, config, preferences, options, change, turn off, turn on"
user-invocable: true
disable-model-invocation: false
---

The user wants to see or change a setting of the toolkit. A hook reads the line they typed, saves the change and tells you the result in a message that begins with `TOOLKIT SETTINGS:`.

- **That message is there:** do what it says. Then go on with the work that was going.
- **It is not there** (this tool's hooks do not see what the user types): run `python3 <toolkit>/scripts/setup_modes.py --status`, show what it prints, and say that `agent-toolkit-setup` in a terminal changes it.

Never edit `gates.json` yourself, and never choose a value for the user.

What you write for the user follows `shared/reply-style.md`.
