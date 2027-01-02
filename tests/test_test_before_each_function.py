"""A new function needs its test first, each one: not only a test file somewhere.

Reported on 2027-01-01: in a session of two hours the agent wrote functions before
their tests. One test edit at the start had opened every source file for the rest
of the session, and a file written by a shell command was never looked at.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

GIT = ("git", "-c", "user.name=Maria Garcia", "-c", "user.email=m.garcia@outlook.com")
CART = "def total(prices):\n    return sum(prices)\n"
DISCOUNT = "def apply_discount(price, percent):\n    return price * (100 - percent) / 100\n"


def _hook(name, event, folder):
    env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_TOOLKIT")}
    done = subprocess.run([sys.executable, str(ROOT / "hooks" / name)], input=json.dumps(event), cwd=folder, env=env, capture_output=True, text=True, timeout=60)
    assert "Traceback" not in done.stderr, done.stderr
    return json.loads(done.stdout) if done.stdout.strip() else {}


def _before(shop, tool, **given):
    """Why the edit is refused; "" when it goes through."""
    said = _hook("tdd_enforce.py", {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": given}, shop)
    return said.get("reason", "") if said.get("decision") == "block" else ""


def _after(shop, tool="Bash", **given):
    """What the agent is told once the tool has run."""
    event = {"hook_event_name": "PostToolUse", "tool_name": tool, "tool_result": "ok", "tool_input": given or {"command": "python3 write_it.py"}}
    return _hook("session_monitor.py", event, shop).get("hookSpecificOutput", {}).get("additionalContext", "")


@pytest.fixture
def shop(tmp_path):
    """A project with one tested module, and a test edited earlier in this session."""
    project = tmp_path / "shop"
    (project / "app").mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "gates.json").write_text('{"mode": "standard"}\n')
    (project / ".gitignore").write_text(".session/\n.gates/\n.scratch/\nnode_modules/\n")
    (project / "app" / "cart.py").write_text(CART)
    (project / "tests" / "test_cart.py").write_text("def test_total():\n    assert total([19.99, 5.01]) == 25\n")
    subprocess.run([*GIT, "init", "-q"], cwd=project, check=True)
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "start"], cwd=project, check=True)
    (project / ".session").mkdir()
    (project / ".session" / "state.json").write_text(json.dumps({"last_test_edits": ["tests/test_cart.py"]}))
    return project


class TestBeforeTheEdit:
    def test_a_new_function_without_a_test_is_refused_by_name(self, shop):
        said = _before(shop, "Edit", file_path=str(shop / "app/cart.py"), old_string=CART, new_string=CART + "\n\n" + DISCOUNT)

        assert "apply_discount" in said and "What to do:" in said
        assert "total" not in said

    def test_it_goes_through_once_the_test_is_there(self, shop):
        (shop / "tests" / "test_cart.py").write_text("def test_apply_discount_takes_a_tenth_off():\n    assert apply_discount(50, 10) == 45\n")

        assert _before(shop, "Edit", file_path=str(shop / "app/cart.py"), old_string=CART, new_string=CART + DISCOUNT) == ""

    def test_a_small_helper_counts_too(self, shop):
        assert "_rounded" in _before(shop, "Edit", file_path=str(shop / "app/cart.py"), old_string="    return sum(prices)\n", new_string="    return _rounded(sum(prices))\n\n\ndef _rounded(value):\n    return round(value, 2)\n")

    def test_every_one_is_named_not_only_the_first(self, shop):
        said = _before(shop, "Write", file_path=str(shop / "app/prices.py"), content=DISCOUNT + "\n\ndef add_tax(price):\n    return price * 1.19\n")

        assert "apply_discount" in said and "add_tax" in said

    def test_a_change_inside_a_function_goes_through(self, shop):
        assert _before(shop, "Edit", file_path=str(shop / "app/cart.py"), old_string="sum(prices)", new_string="round(sum(prices), 2)") == ""

    def test_a_changed_signature_is_not_a_new_function(self, shop):
        assert _before(shop, "Edit", file_path=str(shop / "app/cart.py"), old_string="def total(prices):", new_string="def total(prices, rate=1):") == ""

    def test_writing_the_whole_file_again_is_not_new(self, shop):
        assert _before(shop, "Write", file_path=str(shop / "app/cart.py"), content="import math\n\n\n" + CART) == ""

    def test_a_function_moved_to_another_file_has_its_test_already(self, shop):
        assert _before(shop, "Write", file_path=str(shop / "app/sums.py"), content=CART) == ""

    def test_several_edits_in_one_call(self, shop):
        edits = [{"old_string": "prices", "new_string": "amounts", "replace_all": True}, {"old_string": "    return sum(amounts)\n", "new_string": "    return sum(amounts)\n\n\n" + DISCOUNT}]

        assert "apply_discount" in _before(shop, "MultiEdit", file_path=str(shop / "app/cart.py"), edits=edits)

    def test_a_mention_in_a_test_comment_is_no_test(self, shop):
        (shop / "tests" / "test_cart.py").write_text("# apply_discount comes later\ndef test_total():\n    assert total([1]) == 1\n")

        assert "apply_discount" in _before(shop, "Write", file_path=str(shop / "app/prices.py"), content=DISCOUNT)

    def test_a_test_in_an_installed_package_is_not_the_projects(self, shop):
        other = shop / "node_modules" / "shop" / "tests"
        other.mkdir(parents=True)
        (other / "test_x.py").write_text("def test_apply_discount():\n    assert True\n")

        assert "apply_discount" in _before(shop, "Write", file_path=str(shop / "app/prices.py"), content=DISCOUNT)

    def test_rust_with_its_test_in_the_same_edit(self, shop):
        code = "pub fn grid_size(rows: u32) -> u32 {\n    rows * 2\n}\n"
        tests = "\n#[cfg(test)]\nmod tests {\n    use super::*;\n\n    #[test]\n    fn doubles() {\n        assert_eq!(grid_size(4), 8);\n    }\n}\n"

        assert "grid_size" in _before(shop, "Write", file_path=str(shop / "src/grid.rs"), content=code)
        assert _before(shop, "Write", file_path=str(shop / "src/grid.rs"), content=code + tests) == ""

    def test_rust_functions_of_the_file_that_was_searched_are_not_blamed(self, shop):
        (shop / "src").mkdir()
        (shop / "src" / "sheet.rs").write_text("pub fn untouched() {}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() { let grid_size = 1; }\n}\n")
        said = _before(shop, "Write", file_path=str(shop / "src/grid.rs"), content="pub fn add_row() {}\npub fn add_row() {}\npub fn grid_size() {}\npub fn sheet_untouched() {}\n")

        assert said.count("`add_row`") == 1 and "`untouched`" not in said

    def test_javascript_test_written_as_a_sentence(self, shop):
        code = "export function applyDiscount(price) {\n  return price * 0.9;\n}\n"
        assert "applyDiscount" in _before(shop, "Write", file_path=str(shop / "app/price.js"), content=code)

        (shop / "app" / "price.test.js").write_text("test('takes a tenth off', () => {\n  expect(applyDiscount(50)).toBe(45);\n});\n")
        assert _before(shop, "Write", file_path=str(shop / "app/price.js"), content=code) == ""

    @pytest.mark.parametrize("name", ["scripts/load.py", "setup.py", "migrations/0002_price.py", "tests/helpers.py"])
    def test_files_that_need_no_test_need_none_here(self, shop, name):
        assert _before(shop, "Write", file_path=str(shop / name), content=DISCOUNT) == ""

    def test_a_mode_without_test_first_asks_for_nothing(self, shop):
        (shop / "gates.json").write_text('{"mode": "guarded"}\n')

        assert _before(shop, "Write", file_path=str(shop / "app/prices.py"), content=DISCOUNT) == ""
        (shop / "app" / "prices.py").write_text(DISCOUNT)
        assert "apply_discount" not in _after(shop)

    def test_a_folder_that_is_not_in_git(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "gates.json").write_text('{"mode": "standard"}\n')
        (tmp_path / "tests" / "test_prices.py").write_text("def test_apply_discount():\n    assert apply_discount(50, 10) == 45\n")

        assert _before(tmp_path, "Write", file_path=str(tmp_path / "prices.py"), content=DISCOUNT) == ""
        assert "add_tax" in _before(tmp_path, "Write", file_path=str(tmp_path / "prices.py"), content="def add_tax(price):\n    return price * 1.19\n")


class TestAfterTheToolRan:
    """What no one could refuse beforehand: a file written by a shell command or by another tool's editor."""

    def test_a_new_file_from_a_command_is_seen_at_once(self, shop):
        (shop / "app" / "prices.py").write_text(DISCOUNT)
        said = _after(shop)

        assert "apply_discount" in said and "app/prices.py" in said and "What to do:" in said

    def test_a_function_added_to_a_file_in_git(self, shop):
        (shop / "app" / "cart.py").write_text(CART + "\n\n" + DISCOUNT)
        said = _after(shop)

        assert "apply_discount" in said and "'total'" not in said

    def test_it_is_said_once_and_the_next_function_again(self, shop):
        (shop / "app" / "prices.py").write_text(DISCOUNT)
        assert "apply_discount" in _after(shop)
        assert "apply_discount" not in _after(shop)

        (shop / "app" / "prices.py").write_text(DISCOUNT + "\n\ndef add_tax(price):\n    return price * 1.19\n")
        said = _after(shop)
        assert "add_tax" in said and "apply_discount" not in said

    def test_code_written_together_with_its_test_is_fine(self, shop):
        (shop / "app" / "prices.py").write_text(DISCOUNT)
        (shop / "tests" / "test_prices.py").write_text("def test_apply_discount():\n    assert apply_discount(50, 10) == 45\n")

        assert "apply_discount" not in _after(shop)

    def test_an_edit_by_another_tool_which_gives_no_text(self, shop):
        (shop / "app" / "prices.py").write_text(DISCOUNT)

        assert "apply_discount" in _after(shop, "Edit", file_path=str(shop / "app/prices.py"))

    def test_reading_looks_at_nothing(self, shop):
        (shop / "app" / "prices.py").write_text(DISCOUNT)

        assert "apply_discount" not in _after(shop, "Read", file_path=str(shop / "app/prices.py"))

    def test_from_a_subfolder(self, shop):
        (shop / "app" / "prices.py").write_text(DISCOUNT)

        assert "apply_discount" in _after(shop / "app")

    def test_a_repository_without_a_commit(self, tmp_path):
        subprocess.run([*GIT, "init", "-q"], cwd=tmp_path, check=True)
        (tmp_path / "gates.json").write_text('{"mode": "standard"}\n')
        (tmp_path / "prices.py").write_text(DISCOUNT)

        assert "apply_discount" in _after(tmp_path)

    def test_functions_from_before_this_session_are_left_out(self, shop):
        """A project with much uncommitted work would be told of all of it, after every command."""
        (shop / "app" / "prices.py").write_text(DISCOUNT)
        _hook("session_monitor.py", {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "python3 write_it.py"}}, shop)
        (shop / "app" / "prices.py").write_text(DISCOUNT + "\n\ndef add_tax(price):\n    return price * 1.19\n")
        said = _after(shop)

        assert "add_tax" in said and "apply_discount" not in said

    def test_much_uncommitted_work_does_not_slow_every_command(self, shop):
        import time

        for number in range(40):
            code = "".join(f"pub fn step_{number}_{at}(x: u32) -> u32 {{\n    x + {at}\n}}\n" for at in range(40))
            (shop / "app" / f"part{number}.rs").write_text(code + "#[cfg(test)]\nmod tests {\n    #[test]\n    fn adds() { assert_eq!(super::step_%d_1(1), 2); }\n}\n" % number)
        before = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}
        _hook("session_monitor.py", before, shop)
        started = time.monotonic()
        _hook("session_monitor.py", before, shop)
        assert _after(shop) == ""

        assert time.monotonic() - started < 2


TAX = "def add_tax(price):\n    return price * 1.19\n"
DISCOUNT_TEST = "def test_apply_discount():\n    assert apply_discount(50, 10) == 45\n"


@pytest.mark.parametrize("ignored", [False, True])
class TestCodeInARepositoryOfItsOwnInTheProject:
    """The plans in one folder, the code in `code/` with its own git: the outer git lists nothing in there."""

    @pytest.fixture
    def code(self, shop, ignored):
        folder = shop / "code"
        (folder / "app").mkdir(parents=True)
        (folder / "tests").mkdir()
        subprocess.run([*GIT, "init", "-q"], cwd=folder, check=True)
        if ignored:
            (shop / ".gitignore").write_text(".session/\n.gates/\ncode/\n")
        (folder / "tests" / "test_prices.py").write_text(DISCOUNT_TEST)
        return folder

    def test_its_tests_count(self, shop, code):
        assert _before(shop, "Write", file_path=str(code / "app/prices.py"), content=DISCOUNT) == ""
        assert "add_tax" in _before(shop, "Write", file_path=str(code / "app/tax.py"), content=TAX)

    def test_what_a_command_wrote_there_is_seen(self, shop, code):
        (code / "app" / "prices.py").write_text(DISCOUNT + TAX)
        said = _after(shop)

        assert "`add_tax` in code/app/prices.py" in said and "apply_discount" not in said


def test_a_file_name_with_an_accent(shop):
    path = shop / "app" / "café.py"
    path.write_text(CART, encoding="utf-8")
    subprocess.run([*GIT, "add", "."], cwd=shop, check=True)
    subprocess.run([*GIT, "commit", "-qm", "menu"], cwd=shop, check=True)
    path.write_text(CART + DISCOUNT, encoding="utf-8")

    assert "`apply_discount` in app/café.py" in _after(shop)


def test_tests_that_are_kept_out_of_git_count(shop):
    (shop / ".gitignore").write_text(".session/\n.gates/\ntests/\n")
    (shop / "tests" / "test_prices.py").write_text(DISCOUNT_TEST)

    assert _before(shop, "Write", file_path=str(shop / "app/prices.py"), content=DISCOUNT) == ""
    (shop / "app" / "prices.py").write_text(DISCOUNT)
    assert "apply_discount" not in _after(shop)
