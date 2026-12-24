#!/usr/bin/env python3
"""Continuation wrapper — runs /pilot-assist across as many Claude Code sessions as the goal needs.

Outer loop that launches Claude Code sessions in headless mode (claude -p),
detects when context is exhausted (via HANDOFF.md), and relaunches fresh
sessions until the goal is achieved or marked COMPLETE.

Usage:
    python3 scripts/auto_continue.py "Build auth system"
    python3 scripts/auto_continue.py --max-budget-usd 5.00 "Build auth system"
    python3 scripts/auto_continue.py --dry-run "Build auth system"  # verify CLI without running

Goal resolution: CLI arg > HANDOFF.md ## Goal > interactive prompt.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Add hooks/ to path for gate imports
sys.path.insert(0, str(Path(__file__).parent.parent / "hooks"))
from gate_hook import get_config_value, load_gate_config  # noqa: E402


NO_GOAL = "(continued from HANDOFF.md)"
# What in .session/ belongs to the run and not to one session: the hooks' record of the run, the gate check's
# starting point and what it saw, and the plans a precommit accepted. Without them the next session's gates know nothing.
OF_THE_RUN = ("pilot-assist", "gate-*", "plans-accepted.json", ".gitignore")
STATE_RELATIVE = Path(".scratch") / "pilot-assist" / "state.json"


class AutoContinue:
    """Manages Claude Code session lifecycle for multi-session tasks."""

    def __init__(
        self,
        goal: Optional[str],
        max_budget: Optional[float],
        project_dir: Path,
        dry_run: bool = False,
        model: Optional[str] = None,
        headless: bool = False,
    ):
        self.goal = goal
        self.max_budget = max_budget
        self.project_dir = project_dir
        self.dry_run = dry_run
        self.headless = headless
        self.handoff_file = project_dir / "HANDOFF.md"
        self.history_log = project_dir / "handoff-history.log"
        self.session_count = 0
        self.started_at = time.time()
        # Model: CLI arg > gates.json > "auto"
        config = load_gate_config(project_dir)
        self.model = model or get_config_value(config, "model", "auto")

    def run(self) -> int:
        """Main loop. Returns 0 on success, 1 on failure."""
        self.goal = self._resolve_goal()
        if not self.goal:
            print("No goal provided. Exiting.")
            return 1

        if self.dry_run:  # show the command and touch nothing in the project
            self.session_count = 1
            self._launch_session(self._build_prompt())
            return 0

        self._seed_handoff()

        failed_in_a_row = 0
        max_sessions = int(os.environ.get("AGENT_TOOLKIT_MAX_SESSIONS", "20"))
        while True:
            self.session_count += 1
            if self.session_count > max_sessions:
                print(
                    f"\n⚠ Reached max sessions ({max_sessions}). "
                    f"Set AGENT_TOOLKIT_MAX_SESSIONS to increase. Stopping."
                )
                self._log_history("MAX_SESSIONS")
                return 1

            self._clean_session_dir()

            prompt = self._build_prompt()
            print(f"\n--- Session {self.session_count}/{max_sessions} starting ---")
            exit_code = self._launch_session(prompt)

            if self._is_complete():
                self._log_history("COMPLETE")
                print(
                    f"\nGoal reached in {self.session_count} session(s)."
                )
                return 0

            # A session that ends with an error did no work; two in a row will not get better on their own.
            failed_in_a_row = failed_in_a_row + 1 if exit_code != 0 else 0
            if failed_in_a_row >= 2:
                print(
                    f"\n2 sessions in a row ended with an error (exit code {exit_code}). Stopping: "
                    "run the command by hand to see what it says."
                )
                self._log_history("FAILED")
                return 1

            # Not complete — log handoff and continue
            self._log_history("HANDOFF")
            reason = self._detect_exit_reason()
            print(
                f"Session {self.session_count} ended ({reason}). "
                f"Continuing..."
            )

    def _resolve_goal(self) -> str:
        """Goal from: arg > HANDOFF.md > interactive prompt > empty string.

        When HANDOFF.md exists (auto-restart), a missing goal is acceptable —
        the agent reads HANDOFF.md itself. When no HANDOFF.md and no arg,
        try interactive prompt but handle headless (EOFError) gracefully.
        """
        if self.goal:
            return self.goal

        # Try HANDOFF.md
        if self.handoff_file.is_file():
            content = self.handoff_file.read_text(encoding="utf-8")
            goal_match = re.search(
                r"## Goal\s*\n\s*\n(.+?)(?:\n\s*\n|\n##|\Z)",
                content,
                re.DOTALL,
            )
            if goal_match:
                extracted = goal_match.group(1).strip()
                # Ignore hook placeholder — treat as "no goal" but continue
                if not extracted.startswith("(no goal"):
                    return extracted
            # HANDOFF.md exists but no real goal — continue anyway
            return NO_GOAL

        # Interactive prompt — handle headless mode
        try:
            return input("What's the goal? ")
        except (EOFError, KeyboardInterrupt):
            return ""

    def _build_prompt(self) -> str:
        """Build the prompt for the Claude session."""
        if self.session_count == 1 and self.goal != NO_GOAL:
            return f"/pilot-assist {self.goal}"
        # The run's own record says what is done; /pilot-assist resumes from it.
        return (
            "/pilot-assist resume: read HANDOFF.md if it is there, run "
            'run_function("pilot_assist_status"), and carry on '
            "from where the previous session left off."
        )

    def _launch_session(self, prompt: str) -> int:
        """Launch a Claude Code session. Returns process exit code.

        Headless mode: `claude -p <prompt>` (non-interactive, JSON output).
        Interactive mode: `claude [options] <prompt>`, in the same terminal
        with full user interaction. The prompt is the last word: claude has
        no option that takes it.
        """
        options: list = []
        if self.model and self.model != "auto":
            options.extend(["--model", self.model])
        if self.max_budget:
            options.extend(["--max-budget-usd", str(self.max_budget)])
        if self.headless:
            cmd = ["claude", "-p", prompt, "--output-format", "json"]
            # Only skip permissions if explicitly opted in via env var
            if os.environ.get("AGENT_TOOLKIT_SKIP_PERMISSIONS") == "1":
                cmd.append("--dangerously-skip-permissions")
            cmd.extend(options)
        else:
            cmd = ["claude", *options, prompt]

        # Tell hooks we're running under the wrapper so messages are accurate
        env = {**os.environ, "AGENT_TOOLKIT_CONTINUE": "true"}

        if self.headless:
            env["AGENT_TOOLKIT_UNATTENDED"] = "1"  # the hooks tell the session that nobody can answer

        if self.dry_run:
            print(f"[dry-run] Would execute: {' '.join(cmd)}")
            return 0

        result = subprocess.run(cmd, cwd=self.project_dir, env=env)
        return result.returncode

    def _is_complete(self) -> bool:
        """Check if the goal is complete.

        Complete if: the run's plan was marked complete since this wrapper started,
        or HANDOFF.md doesn't exist (agent cleaned up)
        or contains ## COMPLETE as a standalone section header (not inside goal text).
        """
        plan = self.project_dir / STATE_RELATIVE
        try:
            if plan.stat().st_mtime >= self.started_at - 1 and json.loads(plan.read_text(encoding="utf-8")).get("status") == "complete":
                return True
        except (OSError, ValueError, AttributeError):
            pass
        if not self.handoff_file.is_file():
            return True
        content = self.handoff_file.read_text(encoding="utf-8")
        # Match ## COMPLETE only at start of a line (section header)
        return bool(re.search(r"^## COMPLETE\s*$", content, re.MULTILINE))

    def _seed_handoff(self) -> None:
        """Write initial HANDOFF.md with goal so first session has context.

        Does not overwrite an existing HANDOFF.md (resume scenario).
        """
        if self.handoff_file.is_file():
            return

        self.handoff_file.write_text(
            f"# HANDOFF\n\n"
            f"## Goal\n\n{self._one_line(self.goal)}\n\n"
            f"## Status\n\nSession 1 — starting.\n",
            encoding="utf-8",
        )

    @staticmethod
    def _one_line(text: Optional[str]) -> str:
        """A goal as one line: a heading inside it must not read as a section of HANDOFF.md."""
        return " ".join(str(text or "").split())

    def _clean_session_dir(self) -> None:
        """Clear what .session/ holds of the last session, for a fresh context window. What belongs to the run stays."""
        session_dir = self.project_dir / ".session"
        if not session_dir.is_dir():
            return
        for entry in session_dir.iterdir():
            if any(entry.match(name) for name in OF_THE_RUN):
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        if not any(session_dir.iterdir()):
            session_dir.rmdir()

    def _detect_exit_reason(self) -> str:
        """Determine why session ended."""
        state_file = self.project_dir / ".session" / "state.json"
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
                if state.get("stopped", 0) >= 1:
                    return "context_exhaustion"
            except (json.JSONDecodeError, OSError):
                pass  # Corrupt/unreadable state — fall through to HANDOFF.md check

        if self.handoff_file.is_file():
            return "context_exhaustion"

        return "unexpected_exit"

    def _log_history(self, event: str) -> None:
        """Append one line to handoff-history.log."""
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = (
            f"[{timestamp}] Session {self.session_count} | {event} | "
            f"Goal: {self._one_line(self.goal)}\n"
        )
        with open(self.history_log, "a", encoding="utf-8") as log_file:
            log_file.write(line)


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Auto-continuation wrapper for Claude Code sessions.",
    )
    parser.add_argument(
        "goal",
        nargs="?",
        default=None,
        help="Goal description for the task.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print the claude command that would run without executing it.",
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=None,
        help="Maximum budget in USD.",
    )
    parser.add_argument(
        "--project-dir",
        type=str,
        default=".",
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Model to use (overrides gates.json). 'auto' = no override.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="Run in headless mode (claude -p). Default is interactive.",
    )
    return parser.parse_args(argv)


def main() -> int:
    """Entry point."""
    args = parse_args()
    runner = AutoContinue(
        goal=args.goal,
        max_budget=args.max_budget_usd,
        project_dir=Path(args.project_dir).resolve(),
        dry_run=args.dry_run,
        model=args.model,
        headless=args.headless,
    )
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())
