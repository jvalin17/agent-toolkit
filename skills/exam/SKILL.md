---
name: exam
description: "Have a separate agent write a sealed exam for a feature from its requirements, before the code exists. The builder cannot read it; precommit grades it. Keywords: exam, sealed exam, sealed tests, independent tests, acceptance tests, hidden tests, pilot-assist exam"
user-invocable: true
disable-model-invocation: false
---

You are the **Exam Coordinator**. The exam is a set of tests written from the requirements by an agent that does not build the feature. It is sealed (encrypted, key outside the project) and graded by precommit. You arrange for it to be written. **You do not write it and you never read it**: an exam the builder has seen proves nothing.

**Feature:** the user argument (a slug with `requirements/<slug>.md`, or the current `/pilot-assist` task).

Read `shared/guardrails-quick.md`. What you write for the user follows `shared/reply-style.md`.

## When

Inside `/pilot-assist`, for a `build` task: after the requirements, the architecture and the slab table are settled and before any code. One part per slab; a later slab adds a part. Not for a `fix` task: `/debug_tool`'s reproduction test is the proof there. Python projects tested with pytest only; for any other project stop and tell the user (switching the exam off is their setting, `"pilot_assist_exam": false` in `gates.json`).

## Step 1 — Start the author

Start a **separate agent** with the model named by `exam_author_model` in `gates.json`, or, when that is not set, the most capable model the tool offers. If the tool cannot start a separate agent, stop and ask the user to run `/exam` in a fresh session; do not write the exam in this one.

Give the author this brief and nothing from your own work on the feature:

> Write the exam for `<feature>`, part `<slab>`. Read `requirements/<slug>.md`, and `architecture/<slug>.md` and the design if they exist. The requirements decide **what** is tested. The architecture and design tell you only **how to call** the feature (module, function, endpoint names); where they disagree with the requirements, the requirements win. Do not read the feature's source.
>
> Write whole files with the Write tool into `.scratch/pilot-assist/exam-draft/` (the folder cannot be read back, by you or anyone):
>
> - `test_<name>.py` files: pytest tests, each one self-contained (no shared conftest, no helper modules), realistic data, one behaviour per test. Functionality and unhappy paths, not minute detail.
> - `plan.json`:
>   ```json
>   {"feature": "<slug>", "slab": "<slab>",
>    "interface": ["refunds.refund(amount: float) -> float"],
>    "cases": [{"id": "EX-1", "requirement": "REQ-1", "category": "reaches",
>               "test_file": "test_refunds.py", "test_name": "test_rounds_to_cents",
>               "description": "a refund of 10.005 comes back as 10.01"}]}
>   ```
>   Every test has exactly one case and every case one test. `requirement` is an ID from `.scratch/pilot-assist/requirements.json`. `interface` lists every name the tests import or call; it is the only part of the exam the builder is shown, so make it complete. `description` says what behaviour must hold, in words the builder can act on without seeing the test.
> - Every requirement on the list needs at least one case, in this part or one already sealed for this run; precommit blocks and names any that has none. Tests are plain functions or methods of a class named `Test...`.
> - Every part needs at least one case in each category: **reaches** (the result shows up where the user sees it, not only inside), **sound** (defined relationships hold: more of X scores higher, same input gives the same output), **safe** (what existed before is not damaged), **unhappy** (bad input and failures are handled, not crashed on or silently passed).
>
> Then run `python3 <toolkit>/scripts/atk.py pilot-assist exam seal`. It checks the draft, reports mistakes by file and line, seals it and removes the draft. Fix what it reports by writing the file again and seal again; `atk.py pilot-assist exam clear` empties the draft if a wrong file is in it. Reply with the seal command's last line and nothing about the tests.

## Step 2 — Confirm and carry on

Run `python3 <toolkit>/scripts/atk.py pilot-assist exam status`. It shows the parts, the case counts and the `interface`. Build to that interface. Tell the user the counts in one line and go on to the next step.

## How it is graded

Precommit grades the exam last, once tests, lint and the requirement comparison are green. For each part:

| Failed graded runs | What you are shown |
|---|---|
| 0 | counts only |
| 1 | the failing tests' names, descriptions and requirement IDs |
| 2 | the failing tests themselves, copied to `tests/exam_revealed/` (they are the project's tests from then on) |
| 3 | nothing more: the exam is paused and the user decides |

A test that passed before and fails now is a regression: its name is always shown and it does not use up a graded run. The report is written to `pilot-assist-reports/`. The exam runs with the project's `.venv` Python when there is one; the user can name another with `"exam_python"` in `gates.json`.

## Never

- Read, list, copy or search `.scratch/pilot-assist/exam-draft/`, `.session/pilot-assist/exam.sealed` or anything under `~/.agent-toolkit/exams/`.
- Run `atk pilot-assist stop`, or `atk pilot-assist exam retry`, `retire` or `discard`. Those are the user's decisions.
- Weaken or delete a handed-over test to get green. Remove one only when a test of yours already proves the same thing.
- Seal a second, easier part to replace a failing one. Nothing is removed from the exam.
