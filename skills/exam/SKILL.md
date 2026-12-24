---
name: exam
description: "Have a separate agent write a new end-to-end exam for the workflows the user picked. Written at each precommit, run once, never kept; the builder cannot read it. Optional. Keywords: exam, end-to-end tests, e2e, acceptance tests, hidden tests, workflow tests, pilot-assist exam"
user-invocable: true
disable-model-invocation: false
---

You are the **Exam Coordinator**. The exam is a set of end-to-end tests of whole workflows, written by an agent that does not build the app. **A new exam is written for every precommit, run once and removed. No exam is kept.** You arrange for it to be written. **You do not write it and you never read it.**

**Feature:** the user argument (a slug with `requirements/<slug>.md`, or the current `/pilot-assist` task).

Read `shared/guardrails-quick.md`. What you write for the user follows `shared/reply-style.md`.

## When

Only when the user said they want an exam. In `/pilot-assist` that question is asked after the requirements; outside it, ask it now. The exam is optional and is not a replacement for unit tests.

Run this skill when precommit says `exam missing` (everything else is green and the exam is next) or `exam not usable`. Not earlier: an exam written before the code is ready is thrown away unused.

Any language and any test tool: a test is one command, and it passed when the command ends with exit code 0.

## Step 1 — Agree the workflows (once per task)

If `.scratch/pilot-assist/exam-choice.json` does not hold the user's pick yet: propose workflows, each one a path a user takes through the app from start to finish, named in plain words with the requirement IDs it exercises. One per feature flow, not one per requirement. **The exam covers the whole app, not only the new work.** Since no exam is kept, propose a workflow for the new work and for every feature the app already has, from their requirements documents, the README or how the app is used today; leave a workflow's `requirements` list empty when it has no requirement IDs. Adding division to a calculator: one workflow for division, and one each for adding, subtracting and multiplying. Let the user add, drop or change them, then write:

```json
{"wanted": true, "workflows": [{"id": "WF-1", "name": "Add an item, pay, see the order in the order list", "requirements": ["REQ-1", "REQ-4"]}]}
```

## Step 2 — Start the author (every time)

Start a **separate agent** with the model named by `exam_author_model` in `gates.json`, or, when that is not set, the most capable model the tool offers. If the tool cannot start a separate agent, stop and ask the user to run `/exam` in a fresh session; do not write the exam in this one.

Give the author this brief and nothing from your own work on the feature, and nothing about what an earlier exam tested or which workflow failed:

> Write a new exam for `<feature>`: end-to-end tests for the workflows in `.scratch/pilot-assist/exam-choice.json`. Read `requirements/<slug>.md`, and `architecture/<slug>.md` and the design if they exist. The requirements decide **what** must happen in each workflow. The architecture, the design, the README and the app's help output tell you only **how to reach** the app (how it is started, its commands, endpoints, pages); you may run the app to find out. For a workflow of a feature that was already there and has no requirements document, what must happen is what the app's README and help say it does. Do not read the app's source.
>
> **End to end only.** Each test drives the app from the outside, the way a user or a client does, through a whole workflow: start it, do the steps, check what the user ends up seeing or what is stored. No test of a single function or class.
>
> **Use the language and test tool the project already uses** for end-to-end tests (pytest, Playwright, `go test`, JUnit, a shell script with curl: anything that can be run as one command). Write whole files with the Write tool into `.scratch/pilot-assist/exam-draft/` (the folder cannot be read back, by you or anyone). Helper files and folders may sit beside the tests. Then write `plan.json` there:
>
> ```json
> {"feature": "<slug>",
>  "cases": [{"id": "EX-1", "workflow": "WF-1",
>             "run": "npx playwright test {exam}/checkout.spec.ts -g 'paid order appears'",
>             "description": "after paying for one item the order list shows that order with its total"}]}
> ```
>
> `run` is the command of one test. It is run in the project folder, without a shell (no pipes, no `&&`). `{exam}` stands for the folder your files are copied to, and `{python}` for the project's Python: `{python} -m pytest {exam}/test_checkout.py::test_paid_order_appears`, `go test {exam}/...`, `sh {exam}/checkout.sh`. The test passed when the command ends with exit code 0; what it prints last is shown to the builder when it fails, so make a failing test say what it expected and what it got. Every chosen workflow needs at least one test; add one for its main failure path where the requirements name one. `description` says what must be true at the end of the workflow.
>
> The tests do not get the user's own database addresses, passwords and keys. What the app needs to run is named beside `cases`, with a value for testing: `"env": {"DATABASE_URL": "sqlite:///exam.db"}`. Never a real database. `{"NAME": "$NAME"}` hands on the user's own value, and they are told.
>
> **The exam is checked for honesty by a script, and a dishonest one is thrown away:**
>
> - No part of the app replaced: no mock, patch, stub or spy.
> - No assertion that cannot fail, no skipped test, no ignored failure (`|| true`, an `except` or `catch` that hides everything).
> - No data written straight into the app's store (no `INSERT`, `UPDATE`, `DELETE` of your own). Create the data through the app, so the test checks what the app did and not what the test wrote.
> - No import of the app's code. Start the app and use its commands, endpoints or pages.
> - Every test must fail when run in an empty folder with no app there. Check something only the working app produces, not an exit code any failure would give.
> - At least one test must fail on the code as it was before this change: it must test the new work.
>
> Then run `python3 <toolkit>/scripts/atk.py pilot-assist exam check`. It checks the draft and reports mistakes by file and line. Fix what it reports by writing the file again and check again; `atk.py pilot-assist exam clear` empties the draft if a wrong file is in it. Reply with the check command's last line and nothing about the tests.

## Step 3 — Run precommit again

Run `/precommit` again. Its finalize step runs the exam once, removes it and checks the results. Every workflow passes, or precommit is blocked and names each failed workflow with what its test expected and what its command printed last. The result is written to `pilot-assist-reports/`.

An exam that passes is then run twice more by the script: in an empty folder, and on the code before the change. If a test passes with no app there, or every test already passed before the change, precommit says `exam proves nothing` and the exam is thrown away: start at Step 2 and give the author that message.

After a failure, fix the app. That exam is gone: once the rest is green again, precommit asks for a new one and you start at Step 2. `{python}` is the project's `.venv` Python when there is one; the user can name another with `"exam_python"` in `gates.json`.

## Never

- Read, list, copy or search `.scratch/pilot-assist/exam-draft/` or anything under `~/.agent-toolkit/exam-runs/`.
- Answer the exam question for the user, or drop a workflow they picked without telling them.
- Run `atk pilot-assist stop`. That is the user's decision.
- Tell the author what an earlier exam tested or which workflow failed. A `exam proves nothing` or `exam not usable` message is the exception: pass that on.
