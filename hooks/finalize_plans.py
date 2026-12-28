"""The plan files a precommit reads, when they are removed, and what is remembered of them.

A green precommit removes ``.scratch/execution-plan.json`` (and the test plans, in ``finalize_precommit``). It
does so last, once nothing blocks: checks that come later read the plan too, and a blocked precommit needs it
again. Until the commit is made, a second precommit on the same work must not ask for plans that the first one
accepted and removed, so the commit they were accepted at is kept in the hooks' own folder, with the source files
that had changed by then. A source file that joins them later is new work, and needs a plan of its own.

Standard library only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from project_files import agents_file, work_folders
import finalize_checks as checks
from compliance import check_execution_plan_compliance, validate_execution_plan

PLAN_RELATIVE = Path(".scratch") / "execution-plan.json"
ACCEPTED_RELATIVE = Path(".session") / "plans-accepted.json"


def _head(project_dir: Path) -> str:
    return checks._git_output(project_dir, ["rev-parse", "HEAD"]).strip()


def _open_source_files(project_dir: Path) -> set:
    """Source files, tests left out, that differ from the last commit or are new."""
    from finalize_precommit import _changed_source_files

    names = checks._git_output(project_dir, ["-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", "HEAD"]).splitlines()
    names += checks._git_output(project_dir, ["-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard", "--full-name"]).splitlines()
    return set(_changed_source_files("\n".join(f"diff --git a/{name} b/{name}" for name in names if name)))


def plans_were_accepted(project_dir: Path) -> bool:
    """True when a precommit accepted and removed this work's plans, nothing was committed since, and no other source file was changed."""
    try:
        kept = json.loads((Path(project_dir) / ACCEPTED_RELATIVE).read_text(encoding="utf-8"))
        return bool(kept["head"]) and kept["head"] == _head(project_dir) and _open_source_files(Path(project_dir)) <= set(kept["files"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _skills_of_the_run(project_dir: Path) -> list[str]:
    """Skills the hooks recorded in the pilot-assist run that is going: also those of its earlier sessions."""
    try:
        import pilot_door

        return pilot_door.skills_of_the_run(project_dir)
    except Exception as exc:  # noqa: BLE001 — without the record only this session's skills count, the stricter reading
        sys.stderr.write(f"finalize_report: the run's record could not be read: {exc}\n")
        return []


def execution_plan_reasons(project_dir: Path) -> list[str]:
    """What blocks because of the execution plan: it cannot be used, or a planned skill did not run. Removes nothing."""
    plan_file = agents_file(project_dir, PLAN_RELATIVE)
    if not plan_file.is_file():
        return []
    try:
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return ["execution plan: cannot read .scratch/execution-plan.json"]
    plan_errors = validate_execution_plan(plan)
    if plan_errors:
        return [f"execution plan invalid: {'; '.join(plan_errors)}"]
    audit = checks._check_session_audit()
    invoked = list(audit.get("skills_invoked", [])) if audit.get("available") else []
    compliance = check_execution_plan_compliance(plan, invoked + _skills_of_the_run(Path(project_dir)))
    return list(compliance["reasons"]) if compliance["blocked"] else []


def accept_plans(project_dir: Path) -> None:
    """Called once a precommit is green: remember that the plans were accepted, then remove the execution plan."""
    try:
        accepted = Path(project_dir) / ACCEPTED_RELATIVE
        accepted.parent.mkdir(parents=True, exist_ok=True)
        accepted.write_text(json.dumps({"head": _head(Path(project_dir)), "files": sorted(_open_source_files(Path(project_dir)))}) + "\n", encoding="utf-8")
        for folder in work_folders(project_dir):  # an older one in another folder must not come back in its place
            (folder / PLAN_RELATIVE).unlink(missing_ok=True)
    except OSError as exc:
        sys.stderr.write(f"finalize_report: could not remove the execution plan: {exc}\n")
