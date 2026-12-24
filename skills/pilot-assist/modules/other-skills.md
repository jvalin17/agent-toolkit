# What changes in the other skills during a run

The other skills are written for a user who is there and calls them one at a time. They know nothing of a run. During a `/pilot-assist` run follow them as written, with the changes below; where the two differ, this page wins. `<toolkit>` is the agent-toolkit checkout (or the project's `.agent-toolkit/`).

| Skill | During a run |
|-------|--------------|
| every skill | Where it says to wait for the user or have them confirm: the approval at the start is the answer. Show the result and go on. |
| `requirements` | Number the requirements from `next_free_requirement` in `run_function("pilot_assist_status")`, and also write them to `.scratch/pilot-assist/requirements.json`. Then ask whether they want an exam. |
| `explore` | If the project has `docs/feature-notes.jsonl`, run `python3 <toolkit>/scripts/atk.py pilot-assist learn stale` and report what it lists: notes whose method is gone or has changed. |
| `implementation` | See below. |
| `debug_tool` | Show the diff before the commit; do not wait for an answer. |
| `verify` | Do not wait at Step 5. Judge the output with the four questions under "Working alone"; pause when one fails and you cannot fix it. |
| `precommit` | The approved plan is the go-ahead for the commit, never for a push. The README check runs in fix mode for facts that are out of date (G-RM-1/2/3). |
| `reviewer` | Before any role agent: `python3 <toolkit>/scripts/atk.py pilot-assist review`. Spawn none until it reports no gap; the finalize step blocks on a gap either way. Then run `atk.py pilot-assist roles` and spawn exactly the agents it prints (roles grouped under `role_agent_cap`, `dedicated_roles` alone). Each agent writes its roles' verdict into `.scratch/pilot-assist/role-checks.json`. |
| `evaluate` | The threshold is 95% unless `gates.json` says otherwise. Under 70% is a hard stop: pause and tell the user. |
| `agent-toolkit-mode` | Never lower the mode on your own initiative. |

## Implementation

- **The execution plan.** Write `"skills": ["precommit"]`: `reviewer` and `evaluate` belong to the push stage and have not run at the first precommit. Fill `requirements` for each slab: every requirement on the list needs a slab, every slab names at least one, and only IDs on the list count. A gap blocks precommit and `/reviewer`. Fill `files`, `new_public_interface` and `depends_on` too: a script (`atk.py pilot-assist slabs plan`) uses them to decide which slabs a cheap agent may build side by side; a slab without them you build yourself.
- **Step 0d is the last question.** After the plan is approved, steps 0, 7, 9 and 10 of each slab do not stop: show the mock and the output, judge them yourself, and go on. Ask for sample data with the questions at the start; without any, use made-up data and say so.
- **The next slab starts when this one's tests pass.** A run makes one commit, after the last slab.
- **Each test carries the ID of the requirement it proves.** Precommit blocks on a requirement with no such test.
- **What you put off** is a decision: log it with `atk.py pilot-assist decide`.
