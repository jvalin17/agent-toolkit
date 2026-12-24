# Guardrails — Quick Reference

One-line summaries. Read full `guardrails.md` only when a guardrail triggers or you need the detail.

## Universal (G1-G14)
- **G1:** No secrets in output — use env var placeholders
- **G2:** No destructive ops without user confirmation
- **G3:** State limitations clearly — "verified exists, can't verify works"
- **G4:** Warn if references older than 6 months
- **G5:** File safety check on user-provided external files (not project source code)
- **G6:** No real PII — use synthetic data
- **G7:** Flag gaps in external docs, don't refuse to work
- **G8:** Mid-conversation updates — update docs in place, don't restart
- **G9:** LLM data security — never send secrets to external LLMs, mark data exit points
- **G10:** Update README after feature changes
- **G11:** Check rules before acting — flag contradictions, don't silently override
- **G12:** Branch naming: `feature/<name>`, `fix/<name>`, `refactor/<name>`. PR titles answer "what does this DO for the user?" not "what files changed."
- **G13:** Personal data and user preferences must be encrypted at rest. Never store plaintext passwords, tokens, or personal information in database or files.
- **G14:** Project rules override toolkit defaults. If a project's CLAUDE.md, AGENTS.md, or DECISIONS.md specifies a convention that contradicts a skill's default, the project wins. The toolkit provides sensible defaults — not mandates.

## Writing to the user
- **G-REPLY-1:** Anything written for the user to read follows `shared/reply-style.md`: lead with the answer, exact numbers, failures stated plainly, one read. Wording guidance only; no hook checks it.

## Commit & Push
- **G-PUSH-1:** Never run `git commit` or `git push` without `/precommit` passing first. No exceptions for "small changes" or "just docs." This is non-negotiable.

## Pre-commit (G-PC-1 to G-PC-5)
- **G-PC-1:** No sloppy tests — require specific value assertions
- **G-PC-2:** All user instructions addressed before commit
- **G-PC-3:** Never say "fixed" without verification
- **G-PC-4:** Verify in running app, not just tests
- **G-PC-5:** Ask on ambiguity, log concern in project-state.md

## Session Integrity
- **G-SESSION-1:** Never read, write, edit, or delete files in `.session/` directory. Session state is managed exclusively by hooks. Any attempt is blocked by the harness.
- **G-SECRET-1:** Never open, copy or change a file of keys or passwords you did not create: `~/.aws`, `~/.ssh`, `.env` and `.env.*` files, and whatever `secret_paths` in `gates.json` lists. Ask the user for the value you need. A secret file you create yourself stays open to you. Blocked by the harness where the host has hooks; on every other host it is your rule to keep.

## Skill-specific
- **G-REQ-1/2/3:** round budget (at five rounds offer to split the scope), estimation disclaimers, ML data privacy
- **G-ARCH-1/2/3/4:** 2 backtracks, OWASP refs, OWASP LLM, 20 decisions max
- **G-IMPL-1/2/3/4/5:** No SQL concat, no hardcoded secrets, overwrite protection (exempt TDD), trusted packages, 1 file per cycle
- **G-IMPL-7:** Ground truth — test fixtures must cite data source (query output, user sample, spec, factory). "I read the code" is not valid provenance. Hard blocker in strict mode.
- **G-IMPL-6:** No easy way out — no hardcoded returns, magic numbers, copy-paste x3, shipped stubs, swallowed errors, boolean flag arguments
- **G-IMPL-8:** No ungrounded claims — never state what code "used to do", "originally did", or "the old behavior was" without citing evidence (`git log`, `git blame`, file:line, test output). If you don't know the original behavior, say "I don't know what this did before" — don't fabricate history.
- **G-IMPL-9:** No retry loops — if the same error appears 3 times, stop and try a different approach. Never attempt the same fix more than twice. The hook blocks on the third identical error.
- **G-IMPL-10:** Damage radius limit — warn after editing 5 unique files, block after 15. If a targeted change touches too many files, confirm with the user. Exception: planned refactors across files.
- **G-EVAL-1/2:** Highlight unverifiable, guardrail-aware grading
- **G-UPD-1/2:** No auto-update, offline graceful
