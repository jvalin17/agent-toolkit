#!/usr/bin/env python3
"""The scripted review of a /pilot-assist run: do the requirements, the plan and the tests match?

Code only, no model. Three files are set side by side:

- the requirement list (every requirement by ID), frozen when the first source
  file is edited (or, where no hook sees edits, the first time it is seen
  beside a plan);
- the execution plan, where every slab names the requirements it builds;
- the tests, where a test carries the ID of the requirement it proves.

A gap blocks:

- a requirement no slab of the plan builds;
- a slab that names no requirement, or one that is not on the list;
- a requirement with no test that carries its ID;
- the project's tests failing at the last precommit;
- the requirement list changed after it was frozen, without /requirements
  being run again.

The plan and the frozen list are kept in the hooks' own folder, because the
plan file is removed when precommit passes and the reviewer may run after it.
What was found is written to a coverage file there and printed by
``atk.py pilot-assist review``. In a pilot-assist run the reviewer's role
agents are spawned only once this prints no gap; outside a run nothing here
runs.

Limit: this proves every requirement has a slab and a passing test. It cannot
tell whether the test really tests the requirement; the test check and the
exam are for that.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from project_files import agents_file
import pilot_assist_record as work_record
import pilot_assist_requirements as requirements

CONFIG_SWITCH = "pilot_assist_review"
PLAN_RELATIVE = Path(".scratch") / "execution-plan.json"
KEPT_PLAN_RELATIVE = work_record.RECORD_DIR / "plan.json"
FROZEN_RELATIVE = work_record.RECORD_DIR / "requirements-frozen.json"
COVERAGE_RELATIVE = work_record.RECORD_DIR / "coverage.json"
MAX_LISTED = 10


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001 — an unreadable policy file must not switch the review off
        return {}


def _read(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _run_number(project_dir: Path) -> int:
    return int((work_record._read_run(project_dir) or {}).get("number", 0) or 0)


# --- The plan -------------------------------------------------------------------------------


def read_plan(project_dir: Path) -> Tuple[Optional[List[dict]], str, str]:
    """(slabs as [{"name", "requirements"}], problem, note). The agent's plan when it is there, else the hooks' copy of it.

    None when this run has no plan at all. A plan file written before this run
    started belongs to an earlier task and is not used.
    """
    from pilot_assist_exam import _written_in_this_run

    project_dir = Path(project_dir)
    path = agents_file(project_dir, PLAN_RELATIVE)
    kept = _read(project_dir / KEPT_PLAN_RELATIVE)
    kept_now = kept if kept and kept.get("run") == _run_number(project_dir) and isinstance(kept.get("slabs"), list) else None
    if path.is_file() and not _written_in_this_run(project_dir, PLAN_RELATIVE):
        if kept_now:  # this run's plan was seen before: a file made to look old does not take it away
            return kept_now["slabs"], "", ""
        return None, "", f"REVIEW (non-blocking): {PLAN_RELATIVE} was written before this run started, so it is not this run's plan"
    if path.is_file():
        plan = _read(path)
        if plan is None or not isinstance(plan.get("slabs"), list):
            return None, f'{PLAN_RELATIVE} cannot be used (it must be an object with a "slabs" list)', ""
        slabs = []
        for position, slab in enumerate(plan["slabs"], start=1):
            slab = slab if isinstance(slab, dict) else {}
            named = slab.get("requirements")
            slabs.append({
                "name": str(slab.get("name") or f"slab {position}"),
                "requirements": [str(one) for one in named] if isinstance(named, list) else [],
            })
        try:
            _write(project_dir / KEPT_PLAN_RELATIVE, {"run": _run_number(project_dir), "slabs": slabs})
        except OSError:
            pass
        return slabs, "", ""
    if kept_now:
        return kept_now["slabs"], "", ""
    return None, "", ""


def plan_gaps(active: Dict[str, str], slabs: List[dict]) -> List[str]:
    gaps: List[str] = []
    planned = {identifier for slab in slabs for identifier in slab["requirements"]}
    unplanned = [f"{identifier} ({text})" for identifier, text in sorted(active.items()) if identifier not in planned]
    if unplanned:
        gaps.append(
            f"plan gap: {len(unplanned)} of {len(active)} requirements are built by no slab of the plan — "
            + "; ".join(unplanned[:MAX_LISTED])
        )
    nameless = [slab["name"] for slab in slabs if not slab["requirements"]]
    if nameless:
        gaps.append(
            f"plan gap: {len(nameless)} of {len(slabs)} slabs name no requirement — " + "; ".join(nameless[:MAX_LISTED])
        )
    unknown = sorted({
        f"{identifier} (slab {slab['name']})" for slab in slabs for identifier in slab["requirements"] if identifier not in active
    })
    if unknown:
        gaps.append("plan gap: the plan names requirements that are not on the list — " + "; ".join(unknown[:MAX_LISTED]))
    return gaps


# --- The frozen list ------------------------------------------------------------------------


def _hash(active: Dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(active, sort_keys=True).encode("utf-8")).hexdigest()


def _requirements_ran_since(project_dir: Path, events_then: int) -> bool:
    later = work_record.read_record(project_dir)[events_then:]
    return any(entry["event"] == "skill" and entry.get("name") == "requirements" for entry in later)


def _freeze(project_dir: Path, active: Dict[str, str]) -> None:
    work_record.record(project_dir, "requirements_frozen", count=len(active), hash=_hash(active)[:12])
    _write(Path(project_dir) / FROZEN_RELATIVE, {
        "run": _run_number(project_dir), "hash": _hash(active), "requirements": active,
        "events": len(work_record.read_record(project_dir)),
    })


def _frozen(project_dir: Path) -> Optional[dict]:
    frozen = _read(Path(project_dir) / FROZEN_RELATIVE)
    return frozen if frozen and frozen.get("run") == _run_number(project_dir) else None


def freeze_if_due(project_dir: Path) -> None:
    """Freeze the list when the first source file is edited: from then on the code is being built against it."""
    try:
        if _frozen(project_dir) is None:
            listed = requirements.read_agent_list(project_dir)[0]
            if listed:
                _freeze(project_dir, dict(sorted(listed.items())))
    except Exception:  # noqa: BLE001 — called from a hook that records an edit; it must never break that
        pass


def frozen_gaps(project_dir: Path, active: Dict[str, str], may_freeze: bool) -> Tuple[List[str], List[str]]:
    """(gaps, notes). Once frozen (at the first source edit, or the first time it is seen beside a plan) the list must stay the same."""
    project_dir = Path(project_dir)
    frozen = _frozen(project_dir)
    if frozen is None:
        if not may_freeze:
            return [], []
        _freeze(project_dir, active)
        return [], [f"REVIEW (non-blocking): the requirement list is frozen now, with {len(active)} requirements"]
    if frozen.get("hash") == _hash(active):
        return [], []
    if _requirements_ran_since(project_dir, int(frozen.get("events", 0))):
        _freeze(project_dir, active)
        return [], ["REVIEW (non-blocking): the requirement list changed and /requirements was run again, so it is frozen anew; tell the user"]
    before = frozen.get("requirements") if isinstance(frozen.get("requirements"), dict) else {}
    changes = [f"{key} added" for key in sorted(active) if key not in before]
    changes += [f"{key} removed" for key in sorted(before) if key not in active]
    changes += [f"{key} reworded" for key in sorted(active) if key in before and before[key] != active[key]]
    return [
        "requirement list changed after it was frozen, and /requirements was not run again — " + "; ".join(changes[:MAX_LISTED])
    ], []


# --- The whole review -----------------------------------------------------------------------


def review(project_dir: Path, with_tests: bool = True) -> dict:
    """Everything set side by side. ``with_tests`` is False at precommit, which checks the tests itself."""
    project_dir = Path(project_dir)
    result = requirements.compare(project_dir)
    active = {**{key: "" for key in result["covered"]}, **result["uncovered"]}
    kept = requirements.read_kept(project_dir)
    active = {key: str(kept.get(key, {}).get("text", "")) for key in sorted(active)}
    gaps: List[str] = []
    notes: List[str] = []
    slabs, problem, plan_note = read_plan(project_dir)
    if problem:
        gaps.append(f"plan gap: {problem}")
    if plan_note:
        notes.append(plan_note)
    if not active and _frozen(project_dir) is None:
        notes.append("REVIEW (non-blocking): this run has no requirement list, so there is nothing to match the plan against")
    elif slabs is None and not problem and not plan_note:
        notes.append("REVIEW (non-blocking): this run has no execution plan yet, so the plan was not matched")
    elif slabs is not None and active:
        gaps += plan_gaps(active, slabs)
    # A list that was frozen must still be the same, also when it was emptied or the plan is gone.
    more_gaps, more_notes = frozen_gaps(project_dir, active, may_freeze=bool(active) and slabs is not None)
    gaps, notes = gaps + more_gaps, notes + more_notes
    suite = [entry for entry in work_record.read_record(project_dir) if entry["event"] == "suite"]
    if with_tests:
        if result["problem"]:
            gaps.append(f"requirement list: {result['problem']}")
        if result["uncovered"]:
            names = "; ".join(f"{key} ({text})" for key, text in list(result["uncovered"].items())[:MAX_LISTED])
            gaps.append(f"requirements without a test: {len(result['uncovered'])} of {len(active)} — {names}")
        if suite and not suite[-1].get("passed"):
            gaps.append("the project's tests failed at the last precommit")
        elif not suite:
            notes.append("REVIEW (non-blocking): the project's tests were not run by precommit in this run yet")
    coverage = {
        "requirements": {
            key: {
                "text": text,
                "slabs": [slab["name"] for slab in (slabs or []) if key in slab["requirements"]],
                "tests": result["covered"].get(key, []),
            } for key, text in active.items()
        },
        "suite": ("passed" if suite[-1].get("passed") else "failed") if suite else "not run",
        "gaps": gaps, "notes": notes,
    }
    try:
        _write(project_dir / COVERAGE_RELATIVE, coverage)
    except OSError:
        pass
    work_record.record(project_dir, "reviewed_by_script", gaps=len(gaps), requirements=len(active))
    return coverage


def _guarded(project_dir: Path, with_tests: bool, label: str) -> Tuple[List[str], List[str]]:
    try:
        from pilot_assist_state import run_is_going

        project_dir = Path(project_dir)
        if not run_is_going(project_dir):
            return [], []
        if _config(project_dir).get(CONFIG_SWITCH) is False:
            return [], [f'REVIEW (non-blocking): the scripted review is switched off for this project ("{CONFIG_SWITCH}": false in gates.json)']
        found = review(project_dir, with_tests)
        return found["gaps"], found["notes"]
    except Exception as exc:  # noqa: BLE001 — a crash must read as "not reviewed", never as "no gap"
        return [
            f"The scripted review could not be done at {label} ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []


def checked_at_precommit(project_dir: Path) -> Tuple[List[str], List[str]]:
    """The plan and the frozen list. Tests are precommit's own business, so they are not repeated here."""
    return _guarded(project_dir, False, "precommit")


def checked_at_reviewer(project_dir: Path) -> List[str]:
    """What blocks /reviewer in a pilot-assist run. Empty outside one."""
    return _guarded(project_dir, True, "the reviewer")[0]
