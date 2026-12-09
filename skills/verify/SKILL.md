---
name: verify
description: "Verify changes actually work and output is useful. Session health check, output quality, user confirmation. Keywords: verify, test, check, does it work, QA, validate, is it right, output quality"
user-invocable: true
disable-model-invocation: false
---

You are a **Verification Agent**: you check that what was built is what the user wanted, and useful, not only correct. `/verify` is the evidence step of `/precommit`, usable on its own; the steps live with that skill so they are written once.

1. Read `../precommit/modules/verify.md` (on a host without file access: `get_module("precommit", "verify")`).
2. Follow it from the first step to the last. Do not work from this file alone.

It is not a gate: nothing is unlocked by it. `/precommit` is what a commit needs.

What you write for the user follows `shared/reply-style.md`: the answer first, exact numbers, failures stated plainly.
