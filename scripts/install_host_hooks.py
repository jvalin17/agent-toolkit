#!/usr/bin/env python3
"""Install host-specific hook config into a project (Phase B).

Usage:
  python3 scripts/install_host_hooks.py --host cursor --project /path/to/proj
  python3 scripts/install_host_hooks.py --host gemini --project .
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLKIT_ROOT / "hooks"))
sys.path.insert(0, str(TOOLKIT_ROOT / "scripts"))

from config_generator import HOST_DEST, NO_LONGER_USED, TRUST_STEP, host_config_data  # noqa: E402
from host_config import HOSTS_DIR, load_host_config  # noqa: E402

# A hook of this toolkit, from this copy or another, from this version or an earlier one.
OURS = re.compile(r"/hooks/(?:host_hook|gate_hook|session_monitor|session_init|skill_enforce|skill_passed|tdd_enforce|taxonomy_enforce|gate_cleanup|route_to_skill|deferral_detect)\.py")
OUR_UPDATE = re.compile(r"^bash (\S+)/update\.sh \|\| true$")  # what an earlier version wrote; a user may have an update.sh too


def _is_ours(hook: object) -> bool:
    command = str(hook.get("command", "")) if isinstance(hook, dict) else ""
    update = OUR_UPDATE.match(command)
    return bool(OURS.search(command) or (update and (Path(update[1]) / "hooks" / "gate_hook.py").is_file()))


def _without_ours(entries: list) -> list:
    """The user's own hooks of one event."""
    kept = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
            theirs = [hook for hook in entry["hooks"] if not _is_ours(hook)]
            if theirs:
                kept.append({**entry, "hooks": theirs})
        elif not _is_ours(entry):
            kept.append(entry)
    return kept


def merged(there: dict, ours: dict, whole_file_is_hooks: bool) -> dict:
    """The file that is there with the toolkit's hooks in it; everything else stays as it is."""
    events = there if whole_file_is_hooks else there.get("hooks", {})
    if not isinstance(events, dict) or not all(isinstance(entries, list) for entries in events.values()):
        raise ValueError("its hooks are not in the form the tool documents")
    wanted = ours if whole_file_is_hooks else ours["hooks"]
    result = {event: _without_ours(entries) for event, entries in events.items()}
    for event, entries in wanted.items():
        result[event] = result.get(event, []) + entries
    result = {event: entries for event, entries in result.items() if entries}
    return result if whole_file_is_hooks else {**ours, **there, "hooks": result}


ANY_OTHER_TOOL = "default"


def known_hosts() -> list:
    """Host names the toolkit has a config for; `default` is for a tool it does not know, not a host."""
    return sorted(path.stem for path in HOSTS_DIR.glob("*.json") if path.stem != ANY_OTHER_TOOL)


def install_host_hooks(host: str, project_dir: Path, toolkit_root: Path = TOOLKIT_ROOT) -> dict:
    hosts = known_hosts()
    if host not in hosts and host != ANY_OTHER_TOOL:
        # A mistyped name used to install instructions only, with no hooks and no error.
        near = [name for name in hosts if name.startswith(host)] or difflib.get_close_matches(host, hosts, n=1)
        hint = f" Did you mean {near[0]}?" if near else ""
        return {"ok": False, "error": f"unknown host '{host}'.{hint} Known hosts: {', '.join(hosts)}; `{ANY_OTHER_TOOL}` is for any other tool."}
    project_dir = Path(project_dir).resolve()
    project_dir.mkdir(parents=True, exist_ok=True)
    toolkit_root = Path(toolkit_root).resolve()

    cfg = load_host_config(host)
    written = []

    if host == "claude-code":
        return {
            "ok": False,
            "error": "Use ./install.sh for Claude Code (global ~/.claude)",
        }

    if cfg.get("hooks") == "cli_only" or host not in HOST_DEST:
        marker = project_dir / ".agent-toolkit" / "CLI_ONLY.md"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            f"# Host `{host}` is CLI-only\n\n"
            f"Foolproof commits:\n\n"
            f"```bash\n"
            f"python3 {toolkit_root}/scripts/atk.py commit -m \"message\"\n"
            f"```\n\n"
            f"Or pass any git command through it: `python3 {toolkit_root}/scripts/atk.py git -- <git arguments>`.\n"
            f"To see what is enforced here: `python3 {toolkit_root}/scripts/atk.py doctor`.\n",
            encoding="utf-8",
        )
        written.append(str(marker))
        from generate_project_rules import generate_for_project

        rules = generate_for_project(project_dir, host_id=host, toolkit_root=toolkit_root)
        written.extend(rules.get("written") or [])
        return {"ok": True, "host": host, "mode": "cli_only", "written": written}

    dest = project_dir / HOST_DEST[host]
    try:
        there = json.loads(dest.read_text(encoding="utf-8")) if dest.is_file() else {}
        if not isinstance(there, dict):
            raise ValueError("it is not a JSON object")
        data = merged(there, host_config_data(host, toolkit_root), whole_file_is_hooks=host == "windsurf")
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"{HOST_DEST[host]} is there and cannot be added to ({exc}). It was left as it is; correct it and run this again."}
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    written.append(str(dest))

    from generate_project_rules import generate_for_project

    rules = generate_for_project(project_dir, host_id=host, toolkit_root=toolkit_root)
    written.extend(rules.get("written") or [])
    result = {"ok": True, "host": host, "mode": "structural", "written": written, "config": cfg.get("id"),
              "do_this_first": f"{TRUST_STEP[host]}. Until then nothing is enforced there."}
    old = NO_LONGER_USED.get(host)
    try:
        if old and OURS.search((project_dir / old).read_text(encoding="utf-8", errors="replace")):
            result["no_longer_used"] = [old]  # written by an earlier version; the user may have settings of their own in it
    except OSError:
        pass
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--project", default=".")
    parser.add_argument("--toolkit", default=str(TOOLKIT_ROOT))
    args = parser.parse_args(argv)
    result = install_host_hooks(args.host, Path(args.project), Path(args.toolkit))
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
