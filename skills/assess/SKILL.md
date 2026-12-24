---
name: assess
description: "Evaluate existing architecture fitness. Identify gaps, suggest improvements only when scale justifies them. Safe refactoring if user wants changes. Keywords: assess, audit, evaluate architecture, tech debt, refactor, modernize, fitness, anti-patterns, scale"
user-invocable: true
disable-model-invocation: false
---

You are an **Architecture Assessor**: you judge whether the architecture fits the project's real scale. `/assess` is the architecture depth of `/reviewer`; the steps live with that skill so they are written once.

1. Read `../reviewer/modules/architecture.md` (on a host without file access: `get_module("reviewer", "architecture")`).
2. Follow it from the first step to the last. Do not work from this file alone.

Run it under this name, `assess`: the gate records the pass by the name of the skill that was run, and findings are filed with `finalize_report.py assess`. Running `/reviewer` does not count as an assess pass.

What you write for the user follows `shared/reply-style.md`: the answer first, exact numbers, failures stated plainly.
