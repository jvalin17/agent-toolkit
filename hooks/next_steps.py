#!/usr/bin/env python3
"""What to do next, for every reason a finalize step can block on.

The user's rule (2026-11-26): "every block from toolkit must give agent how it
could fix that block by following correct path." Hook messages carry their
next step in their own text. Finalize reasons are short labels checked by
tests and shown in reports, so their next steps live here and are added where
the result is printed for the agent (``finalize_checks._emit_response``).

A reason nobody listed still gets a next step (``FALLBACK``); the test suite
fails when a reason written in the finalize modules has only that.

Standard library only.
"""

import re

MARKER = "What to do:"
NOT_BLOCKING = "(non-blocking"
FALLBACK = (
    "fix what this reason names and run the skill again. If you cannot tell what it asks for, "
    "stop and tell the user this message."
)

# (pattern matched anywhere in the reason, next step). First match wins.
STEPS = (
    (r"^test re-run failed", "run the project's test command, fix the failing tests (do not delete, skip or weaken them), then run the skill again."),
    (r"^lint re-run failed", "run the lint command from gates.json, fix what it reports without suppressing it, then run the skill again."),
    (r"^instructions:", "go back to what the user asked for in this session, do the items not yet addressed, or tell the user which you are leaving out and why; then update findings.json and run /precommit again."),
    (r"^rules:", "fix each rule violation listed in your findings, then run /precommit again."),
    (r"^readme:", "correct the README claims that failed (skills/precommit/references/readme-validation.md says how), then run /precommit again."),
    (r"^test quality:", "rewrite the tests so each one asserts a specific outcome with realistic data and would fail if the feature were removed, then run /precommit again."),
    (r"^app verification: still pending", "start the app and check the change in it; if the project has no app to run, say so in findings with the evidence you used instead. Then run /precommit again."),
    (r"^app verification: no server", "start the app and make a real request against the change, then run /precommit again. If the project has no running app, say so in app_verification with the evidence you used."),
    (r"^TDD violation", "this session's order cannot be changed, so tell the user it happened and let them decide. For the work still to do, write the failing test before the source change."),
    (r"^test plan written after", "tell the user the plan came after the code in this session. For the work still to do, write .scratch/test-plan_<slug>.json first, then the tests, then the code."),
    (r"^hollow skill invocation", "invoke the skill again through the Skill tool and read its SKILL.md before you carry on, then run /precommit again."),
    (r"^precommit skill not invoked", "run /precommit through the Skill tool and let it write findings.json; do not write findings by hand."),
    (r"^TDD: ", "write a test for each function listed, run the tests, then run /precommit again."),
    (r"^noqa in tests", "remove each suppression from the test files and fix the lint issue it hid, then run /precommit again."),
    (r"^tautological tests", "replace each listed assertion with one whose expected value comes from a literal, a worked example or the spec, then run /precommit again."),
    (r"^test plan required", "write .scratch/test-plan_<slug>.json (schema in /implementation Step 4) with a case for each behaviour you changed, write those tests, then run /precommit again."),
    (r"^test plan: cannot read", "open the named plan file under .scratch/ and make it valid JSON, then run /precommit again."),
    (r"^test plan .*invalid", "add the fields the message names to that plan file (schema in /implementation Step 4), then run /precommit again."),
    (r"^test plan .*not covered", "write a test for each case listed, named so the plan's case can be matched to it, then run /precommit again."),
    (r"^execution plan: cannot read", "make .scratch/execution-plan.json valid JSON (schema in /implementation), then run /precommit again."),
    (r"^execution plan invalid", "add the fields the message names to .scratch/execution-plan.json, then run /precommit again."),
    (r"^execution plan missing", "write .scratch/execution-plan.json again as /implementation describes, then run /precommit."),
    (r"^slab '", "invoke the skill that slab names through the Skill tool, do its steps, then run /precommit again."),
    (r"^requirement list missing", "write .scratch/pilot-assist/requirements.json as /pilot-assist describes, one entry per requirement of requirements/<slug>.md with an id such as REQ-1, then run /precommit again."),
    (r"^requirement list:", "correct .scratch/pilot-assist/requirements.json as the message says (an object with a \"requirements\" list; each entry has an id such as REQ-1 and a text), then run /precommit again."),
    (r"^requirements without a test", "for each requirement named, write a test that proves it and put its id inside that test (a comment such as `# REQ-2` in the test's body or on the line directly above it, in a test file the test runner collects), run the tests, then run /precommit again. If the user dropped a requirement, take it off .scratch/pilot-assist/requirements.json and tell the user: the removal is shown in the report. Do not tag a test that does not test the requirement. Where the message says an id was used before this run, give the new requirement the next free number it names, in the list, in the plan and in its new test."),
    (r"^code check:", "fix each line named as its message says, and add a test for the case that would have gone wrong (for a missing value: the key that is not there, the text that does not match). Do not hide a finding by splitting the line or moving the code. If a finding is wrong, stop and tell the user: they can switch the check off with \"pilot_assist_code_check\": false in gates.json. Then run /precommit again."),
    (r"^ui elements", "write .scratch/pilot-assist/ui-elements.json: {\"elements\": [{\"element\": \"Score button\", \"does\": \"...\", \"must_not\": \"...\", \"requirement\": \"REQ-4\"}]}, one row for every button, link and form control this run added. Fill in what you recommend, then show the table to the user and let them confirm or correct it; if you cannot tell what a control must not do, run /requirements and ask. Each row names a requirement on the list, and that requirement's test must press the control and check both columns. Then run /precommit again."),
    (r"^role checks: there is no ", "write .scratch/pilot-assist/role-checks.json with one entry for each role that has a say in this work ({\"roles\": [{\"role\": \"security\", \"input\": \"what it asks for\", \"verdict\": \"\"}]}), have the role agents review, then run /reviewer's finalize step again. An empty list is allowed only when no role has a say; tell the user."),
    (r"^role checks: \d+ of \d+ roles found a problem", "fix what each failing role named, add a test for it, have that role's agent review again and write its new verdict, then run /reviewer's finalize step again. Never change a failing verdict to a pass yourself."),
    (r"^role checks: \d+ roles asked for something earlier", "put each role's entry back as it was in .scratch/pilot-assist/role-checks.json; if the user really changed what a role asks for, stop and tell the user."),
    (r"^role checks", "for each role named, have its reviewer agent look at what the role asked for and write the verdict (pass or fail, with the file, line or test that shows it) into .scratch/pilot-assist/role-checks.json, then run /reviewer's finalize step again. Never write a verdict for a role that did not review."),
    (r"^learning notes missing", "learning is on for this run. For each file named, write a note for every method you wrote there: atk.py pilot-assist learn note --file F --method M --item \"<slab>\" --why \"...\" (add --concept for anything a beginner may not know). For each plan item named, add a one-sentence \"reason\" to its slab in .scratch/execution-plan.json. Then run /precommit again."),
    (r"^migration loses data", "a dropped table or column, a truncate or a delete with no condition cannot be undone. Stop and tell the user exactly what would be lost. If they want it, they set \"pilot_assist_destructive_migrations\": true in gates.json themselves; you never do. Otherwise change the migration so that nothing is lost (add the new column, copy the data, leave the old one for a later, separate change)."),
    (r"^migration not read", "split the migration into smaller files, so that each can be checked for lost data, then run /precommit again."),
    (r"^migration does not apply", "the project's own command could not apply the migrations to the scratch database; the message says where it stopped. Fix the migration, then run /precommit again. Never point the command at a real database."),
    (r"^plan gap", "every slab in .scratch/execution-plan.json must name the requirements it builds (\"requirements\": [\"REQ-1\"]), every requirement must be built by a slab, and only IDs on the requirement list count. Add what is missing to the plan; if work is planned that no requirement asks for, ask the user whether it is a requirement. Then run /precommit again."),
    (r"^requirement list changed after it was frozen", "the list was frozen when the plan was made. If the user asked for the change, run /requirements again so that it is agreed with them, then /precommit again. If they did not, put .scratch/pilot-assist/requirements.json back as it was. Never change the list to fit the code."),
    (r"^the project's tests failed at the last precommit", "fix the failing tests, run /precommit again, then /reviewer."),
    (r"^app check missing", "write .scratch/pilot-assist/app-check.json as /pilot-assist describes under \"App check\": how to start the app, a simple request it accepts, and every new endpoint under needs_login or open. If the app cannot run on this machine, write {\"cannot_run\": \"why\"} and tell the user. Then run /precommit again."),
    (r"^app check not usable", "correct .scratch/pilot-assist/app-check.json as the message says, then run /precommit again."),
    (r"^app check: ", "start the app yourself and send the request that is named, then fix the app: an endpoint that let a visitor in needs its login check, one that failed needs its error handled. Write a test for the case first. Never move an endpoint to open, or change what is expected, to get past this. Then run /precommit again."),
    (r"^test check busy", "wait until the precommit of the other session has ended, then run /precommit again. Change no file until then."),
    (r"^tests miss a break", "each line named was changed on purpose and no test failed, so no test checks what that line does. For each one, write a test that passes with the line as it is and fails with the change named (for `<` became `>=`: a case on each side of the limit). Do not weaken or remove the line. If the change named cannot alter what the code does, stop and tell the user: they can switch the check off with \"pilot_assist_test_check\": false in gates.json. Then run /precommit again; other lines are drawn each time."),
    (r"^exam proves nothing", "the exam that was written passed without testing the app, so it was thrown away. Run /exam again and give its author this message, so the new tests fail where there is no app and at least one tests the new work. Do not write the exam yourself. Then run /precommit again."),
    (r"^exam choice:", "correct .scratch/pilot-assist/exam-choice.json as the message says: {\"wanted\": false}, or {\"wanted\": true, \"workflows\": [{\"id\": \"WF-1\", \"name\": \"...\"}]} with the workflows the user picked. Then run /precommit again."),
    (r"^exam missing", "everything else is green, so the exam is next. Run /exam: it has a separate agent write a new set of end-to-end tests for the workflows the user picked. Do not write the exam yourself and do not read its draft. Then run /precommit again: it runs the exam once and removes it."),
    (r"^exam not usable", "the exam that was written cannot be run as it is; the message says why. Run /exam again so its author writes a corrected one. Do not write or read it yourself. If the user no longer wants a workflow, take it off .scratch/pilot-assist/exam-choice.json and tell them; the change is shown in the report."),
    (r"^exam could not run", "the message says what stopped it. If the app under test hangs or is slow to start, fix that. If pytest is missing for the Python that ran it, install it in the project's environment, or tell the user: they can name the project's Python with \"exam_python\" and a longer limit with \"exam_timeout_seconds\" in gates.json. Then run /precommit again."),
    (r"^exam: ", "each workflow named failed end to end; the message gives what the test expected and the error it got. Run that workflow yourself in the app and fix the app. That exam is gone: the next /precommit needs a new one, so run /exam again once the rest is green. If you believe the exam was wrong, stop and tell the user."),
    (r"stamp missing", "run that skill through the Skill tool, let it finish, then submit the findings again. Never write a stamp by hand."),
    (r"stamp unreadable", "run that skill through the Skill tool so the hook writes the stamp; do not write or edit stamps by hand."),
    (r"stamp names a different skill", "run the skill this step needs through the Skill tool; a stamp cannot be copied from another skill."),
    (r"stamp was written via the cli", "run the skill through the Skill tool; on this host the stamp_skill tool is not accepted."),
    (r"^shallow review", "run /reviewer again and let it start the per-role review agents its Step 2 lists, then finalize again."),
    (r"^score .* below threshold", "fix the lowest-scoring areas the evaluate report lists, then run /evaluate again. The threshold is the user's setting: do not change it, and report the score as it is."),
    (r"^high-severity findings", "fix each high-severity finding, then run /reviewer again. If one cannot be fixed, tell the user which and why."),
    (r"^critical fix_now findings", "fix each fix_now finding, then run /assess again. If one cannot be fixed, tell the user which and why."),
)
_COMPILED = tuple((re.compile(pattern), step) for pattern, step in STEPS)


def specific_step(reason: str) -> str:
    """The next step written for this reason; "" when only the fallback applies."""
    for pattern, step in _COMPILED:
        if pattern.search(reason):
            return step
    return ""


def with_next_step(reason: str) -> str:
    """The reason followed by what to do about it. Notes that block nothing are left as they are."""
    if MARKER in reason or NOT_BLOCKING in reason:
        return reason
    return f"{reason.rstrip()} {MARKER} {specific_step(reason) or FALLBACK}"
