"""install.sh — widening an earlier Write-only doc-guard registration.

The jq program is taken from install.sh as written and run on small settings
files, so the test follows the installer and not a copy of it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALL = Path(__file__).resolve().parents[1] / "install.sh"
GUARD = {"type": "command", "command": "bash /opt/agent-toolkit/hooks/check_doc_write.sh", "timeout": 5}
OTHER = {"type": "command", "command": "bash /home/ana/.claude/hooks/format.sh"}
PROMPT_HOOK = {"type": "prompt", "prompt": "Is this edit safe?"}
WIDE = "Write|Edit|NotebookEdit"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")


def _programs() -> tuple:
    text = INSTALL.read_text()
    section = text[text.index("# An earlier install registered it for Write only"):]
    needs_widening = re.search(r"if jq -e '(.*?)' \"\$SETTINGS_FILE\"", section, re.DOTALL).group(1)
    widen = re.search(r"&& jq '\n(.*?)' \"\$SETTINGS_FILE\" > \"\$tmp_file\"", section, re.DOTALL).group(1)
    return needs_widening, widen


def _widen(settings: dict) -> dict:
    needs_widening, widen = _programs()
    text = json.dumps(settings)
    if subprocess.run(["jq", "-e", needs_widening], input=text, capture_output=True, text=True).returncode != 0:
        return settings
    done = subprocess.run(["jq", widen], input=text, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _entries(settings: dict) -> list:
    return [(entry["matcher"], [hook.get("command", hook.get("prompt")) for hook in entry["hooks"]])
            for entry in settings["hooks"]["PreToolUse"]]


def test_a_write_only_registration_is_widened():
    result = _widen({"hooks": {"PreToolUse": [{"matcher": "Write", "hooks": [GUARD]}]}})

    assert _entries(result) == [(WIDE, [GUARD["command"]])]


def test_a_hook_that_shared_the_entry_keeps_its_own_matcher():
    result = _widen({"hooks": {"PreToolUse": [{"matcher": "Write", "hooks": [OTHER, GUARD]}]}})

    assert _entries(result) == [("Write", [OTHER["command"]]), (WIDE, [GUARD["command"]])]


def test_a_hook_without_a_command_does_not_break_the_step():
    result = _widen({"hooks": {"PreToolUse": [
        {"matcher": "Edit", "hooks": [PROMPT_HOOK]},
        {"matcher": "Write", "hooks": [GUARD]},
    ]}})

    assert _entries(result) == [("Edit", [PROMPT_HOOK["prompt"]]), (WIDE, [GUARD["command"]])]


def test_running_it_twice_changes_nothing_more():
    once = _widen({"hooks": {"PreToolUse": [{"matcher": "Write", "hooks": [OTHER, GUARD]}]}, "model": "sonnet"})

    assert _widen(once) == once
    assert once["model"] == "sonnet"


def test_the_fresh_install_check_reads_hooks_without_a_command():
    text = INSTALL.read_text()
    program = re.search(r"if ! jq -e '([^']*check_doc_write[^']*)'", text).group(1)
    settings = json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Edit", "hooks": [PROMPT_HOOK]}, {"matcher": WIDE, "hooks": [GUARD]},
    ]}})

    done = subprocess.run(["jq", "-e", program], input=settings, capture_output=True, text=True)

    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("matcher", ["Write|Edit|MultiEdit|NotebookEdit", "*", WIDE])
def test_an_entry_that_already_covers_more_than_write_is_left_alone(matcher):
    settings = {"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": [OTHER, GUARD]}]}}

    assert _widen(settings) == settings


def test_an_entry_with_no_matcher_is_left_alone():
    settings = {"hooks": {"PreToolUse": [{"hooks": [GUARD]}]}}

    assert _widen(settings) == settings


def test_unrelated_entries_are_kept_even_when_they_hold_no_hooks():
    result = _widen({"hooks": {"PreToolUse": [{"matcher": "Read"}, {"matcher": "Write", "hooks": [GUARD]}]}})

    assert result["hooks"]["PreToolUse"] == [{"matcher": "Read"}, {"matcher": WIDE, "hooks": [GUARD]}]
