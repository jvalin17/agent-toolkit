"""A glob or a list in braces that fits a protected file is refused like its full name.

Covers: commands that act. Not covered: names decided when the command runs (variables, a script in a file).
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

from path_protection import check_protected_paths  # noqa: E402
from session_state import SessionState  # noqa: E402


def _refused(command, **state):
    return check_protected_paths(SessionState(session_start=0, **state), "Bash", "", command)[0]


@pytest.mark.parametrize("command", [
    "echo x | tee gate*.json", "rm ga?es.json", "rm gates.jso[n]", "cp a.json ./gate*.json", "rm gat{es,x}.json", "rm {gates,other}.json",
    "echo x > .sess*/pilot-assist/run.json", "rm -rf .s*", "touch .gat*/precommit-passed", "touch app/.gates*/precommit-passed",
    "echo ok > rep*/reviewer/review.md", "rm .claude/set*.json", "rm .clau*/settings.json", "echo {} > .cursor/h*.json",
    "rm .codex/*.json", "rm .gemini/s*", "find . -name 'gate*.json' -delete", "find . -name '.sess*' -exec rm -rf {} +",
])
def test_a_command_that_could_change_one_is_refused(command):
    assert _refused(command)


@pytest.mark.parametrize("command", [
    "rm *.json", "git add *", "git add src/*.py", "rm -rf build/*", "npx prettier --write '**/*.json'", "cp {a,b}.json out/",
    "rm -rf .pytest_c*", "rm .eslint*", "mkdir -p {src,tests}/api", "rm g*.txt", "sed -i '' 's/ga.*s/x/' notes.md", "git add re*.md",
    "find . -name '*.pyc' -delete", "find . -name '*.json' -exec grep -l x {} +", "rm test-r*/junit.xml", "rm .cursor/rules/*.md",
    "cat gate*.json", "ls .sess*",
])
def test_ordinary_globs_and_plain_reading_go_through(command):
    assert not _refused(command)


def test_a_path_made_long_does_not_hide_it():
    assert _refused("rm " + "./" * 2000 + "gate*.json")


def test_a_rule_that_is_switched_off_stays_off():
    assert not _refused("touch rep*/summary.md", report_protect=False)
    assert not _refused("rm gate*.json", gate_protect=False)


def test_a_long_pattern_is_read_in_no_time():
    import time
    started = time.monotonic()

    _refused("rm " + "*a" * 3000 + " " + "{a,b}" * 500 + " ?" * 2000)

    assert time.monotonic() - started < 1
