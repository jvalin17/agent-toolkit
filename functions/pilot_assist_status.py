"""What the hooks recorded for the current /pilot-assist run.

The record lives under .session/, which the agent cannot read or write. This
function is how a resumed session finds out what was already done.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional


def run(args: Dict[str, Any], toolkit_root: Optional[Path] = None) -> Dict[str, Any]:
    root = toolkit_root or Path(__file__).resolve().parent.parent
    hooks = str(root / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import pilot_assist_record

    project = Path(args.get("project_dir") or ".")
    result = pilot_assist_record.summary(project)
    if result.get("run") is None:
        return {"ok": True, "run": None, "hint": "No /pilot-assist run has been recorded in this project."}
    import pilot_assist_requirements

    compared = pilot_assist_requirements.compare(project)
    result["requirements"] = {
        "with_a_test": compared["covered"],
        "without_a_test": compared["uncovered"],
        "taken_off_the_list": compared["removed"],
        "problem": compared["problem"],
    }
    result["next_free_requirement"] = f"REQ-{pilot_assist_requirements.next_free_number(project)}"
    import pilot_assist_handoff
    from pilot_assist_state import unproven_steps

    result["marked_done_but_never_seen"] = unproven_steps(project)

    result["handoff"] = pilot_assist_handoff.where(project).as_posix()
    import pilot_assist_exam

    result["exam"] = pilot_assist_exam.status(project)
    result["ok"] = True
    return result
