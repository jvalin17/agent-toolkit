"""The toolkit's own rules for anything it writes to the user (shared/reply-style.md).

Wording guidance only: these tests check the file is there, short, plain text, credited,
reachable from every skill, and that no hook tries to enforce it.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "shared" / "reply-style.md"
TEXT = RULES.read_text(encoding="utf-8")


class TestTheRulesFile:
    def test_it_is_short_enough_to_read_every_time(self):
        assert len([line for line in TEXT.splitlines() if line.strip()]) <= 50
        assert len(TEXT) <= 2600

    def test_it_is_plain_text_that_reads_the_same_on_every_tool(self):
        assert TEXT.isascii()
        assert "|" not in TEXT and "**" not in TEXT and "<" not in TEXT

    def test_it_holds_the_two_ideas_it_was_asked_for(self):
        assert "1. Lead with the answer." in TEXT
        assert "a busy person understands it in one read" in TEXT

    def test_the_rules_are_numbered_one_to_ten_with_none_missing(self):
        assert re.findall(r"^(\d+)\. ", TEXT, flags=re.MULTILINE) == [str(number) for number in range(1, 11)]

    def test_failures_must_be_stated_as_plainly_as_successes(self):
        assert "what failed, what was skipped and what was not verified as plainly as" in " ".join(TEXT.split())

    def test_the_summary_shape_has_its_four_lines_in_order(self):
        labels = re.findall(r"^    (\w[\w ]+):", TEXT, flags=re.MULTILINE)
        assert labels == ["Result", "Changed", "Not done", "Needed from you"]

    def test_it_credits_where_the_ideas_came_from(self):
        assert "DietrichGebert/ponytail (MIT licence)" in TEXT
        assert "The\ntext is the toolkit's own." in TEXT

    def test_it_says_a_project_rule_comes_first(self):
        assert "A project's own writing rules come first (G14)." in TEXT

    def test_a_fixed_template_keeps_its_fields(self):
        flat = " ".join(TEXT.split())
        assert "keep every field of the template" in flat
        orchestrator = (ROOT / "shared" / "orchestrator.md").read_text(encoding="utf-8")
        assert "use this template with every field. `shared/reply-style.md` decides the wording inside it" in orchestrator


class TestEverySkillReachesIt:
    def test_the_quick_guardrails_every_skill_reads_point_at_it(self):
        quick = (ROOT / "shared" / "guardrails-quick.md").read_text(encoding="utf-8")
        line = next(line for line in quick.splitlines() if "G-REPLY-1" in line)
        assert "`shared/reply-style.md`" in line
        assert "no hook checks it" in line

    def test_every_skill_stub_reaches_the_rules(self):
        """Directly, or through the quick guardrails that point at them."""
        stubs = sorted((ROOT / "skills").glob("*/SKILL.md"))
        assert len(stubs) == 16
        unreached = [
            stub.parent.name for stub in stubs
            if "shared/reply-style.md" not in stub.read_text(encoding="utf-8")
            and "guardrails-quick.md" not in stub.read_text(encoding="utf-8")
        ]
        assert unreached == []


class TestNoHookEnforcesIt:
    def test_no_hook_or_script_reads_the_rules_file(self):
        named = [
            str(path.relative_to(ROOT))
            for folder in ("hooks", "scripts", "gate")
            for path in sorted((ROOT / folder).rglob("*.py"))
            if "reply-style" in path.read_text(encoding="utf-8", errors="replace")
            or "reply_style" in path.read_text(encoding="utf-8", errors="replace")
        ]
        assert named == []
