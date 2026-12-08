"""Review content has one home (/reviewer, by depth) and /precommit keeps the gate.

/evaluate, /assess and /verify stay as short entry points, because gate
profiles, stamps and CI know those names.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
sys.path.insert(0, str(ROOT / "hooks"))

ALIASES = {
    "evaluate": ("reviewer", "scored"),
    "assess": ("reviewer", "architecture"),
    "verify": ("precommit", "verify"),
}


def _lines(path: Path) -> int:
    return sum(1 for line in path.read_text().splitlines() if line.strip())


def _frontmatter(path: Path) -> dict:
    block = path.read_text().split("---", 2)[1]
    return dict(line.split(":", 1) for line in block.strip().splitlines())


@pytest.mark.parametrize("alias, home", ALIASES.items())
class TestAliases:
    def test_the_old_name_is_still_a_skill(self, alias, home):
        front = _frontmatter(SKILLS / alias / "SKILL.md")

        assert front["name"].strip() == alias
        assert front["user-invocable"].strip() == "true"

    def test_it_is_a_short_entry_point(self, alias, home):
        assert _lines(SKILLS / alias / "SKILL.md") <= 30

    def test_it_points_at_the_module_that_holds_the_steps(self, alias, home):
        skill, module = home
        text = (SKILLS / alias / "SKILL.md").read_text()

        assert f"../{skill}/modules/{module}.md" in text
        assert f'get_module("{skill}", "{module}")' in text
        assert (SKILLS / skill / "modules" / f"{module}.md").is_file()

    def test_the_module_can_be_pulled_on_any_host(self, alias, home):
        from skill_pull import get_module

        skill, module = home
        pulled = get_module(skill, module, toolkit_root=ROOT)

        assert pulled.get("content"), pulled
        assert len(pulled["content"]) > 2000


class TestGateNamesAreKept:
    @pytest.mark.parametrize("skill, module", [("evaluate", "scored"), ("assess", "architecture")])
    def test_findings_are_still_filed_under_the_old_skill_name(self, skill, module):
        text = (SKILLS / "reviewer" / "modules" / f"{module}.md").read_text()

        assert f'"skill": "{skill}"' in text
        assert f"finalize_report.py {skill} .scratch/{skill}_<slug>/findings.json" in text

    @pytest.mark.parametrize("skill", ["evaluate", "assess"])
    def test_the_entry_point_says_why_it_must_be_run_under_its_own_name(self, skill):
        text = (SKILLS / skill / "SKILL.md").read_text()

        assert f"`{skill}`" in text and "gate" in text.lower()


class TestReviewerDepths:
    def test_the_reviewer_lists_the_four_depths(self):
        text = (SKILLS / "reviewer" / "SKILL.md").read_text()

        for depth in ("quick", "full", "architecture", "scored"):
            assert re.search(rf"^\| \*\*{depth}\*\* \|", text, re.MULTILINE), depth

    def test_the_two_gated_depths_name_the_skill_that_records_them(self):
        text = (SKILLS / "reviewer" / "SKILL.md").read_text()
        rows = {line.split("|")[1].strip(" *"): line for line in text.splitlines() if line.startswith("| **")}

        assert "`evaluate`" in rows["scored"]
        assert "`assess`" in rows["architecture"]

    def test_precommit_points_at_verify(self):
        assert 'get_module("precommit", "verify")' in (SKILLS / "precommit" / "SKILL.md").read_text()


class TestNothingDangles:
    FILES = sorted(path for skill in ("reviewer", "precommit", "evaluate", "assess", "verify")
                   for path in (SKILLS / skill).rglob("*.md"))

    @pytest.mark.parametrize("path", FILES, ids=lambda path: str(path.relative_to(SKILLS)))
    def test_every_reference_file_it_names_exists(self, path):
        for name in re.findall(r"`((?:\.\./)*(?:references|modules)/[\w./-]+\.md)`", path.read_text()):
            bases = (path.parent, path.parent.parent)
            assert any((base / name).is_file() for base in bases), f"{path.name} names {name}"

    @pytest.mark.parametrize("path", sorted(SKILLS.rglob("*.md")), ids=lambda path: str(path.relative_to(SKILLS)))
    def test_no_skill_file_names_the_toolkit_inside_one_person_s_home_folder(self, path):
        assert re.search(r"/(Users|home)/[^/\s]+/\S*agent-toolkit", path.read_text()) is None

    def test_the_old_assess_references_moved_with_it(self):
        assert not (SKILLS / "assess" / "references").exists()
        assert (SKILLS / "reviewer" / "references" / "architecture-patterns.md").is_file()
        assert (SKILLS / "reviewer" / "references" / "architecture-anti-patterns.md").is_file()


class TestToolkitFolderIsNamedAtSessionStart:
    def test_the_session_start_context_says_where_the_toolkit_is(self):
        from session_init import build_context, toolkit_root

        context = build_context([], 0, [], None)

        assert f"<toolkit> = {toolkit_root()}" in context
