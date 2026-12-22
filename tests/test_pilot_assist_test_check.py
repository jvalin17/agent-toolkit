"""The pilot-assist test check: the project's own tests must notice when the new code is broken.

A script, no agent, any language. It breaks added lines on purpose, one at a time, runs the
project's tests again and expects them to fail. Tests that still pass are not testing that line.
"""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import finalize_checks as fc  # noqa: E402
import pilot_assist_test_check as test_check  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, read_record, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
SHIPPING = '''def shipping_cost(total, express):
    if total >= 50 and not express:
        return 0.0
    cost = 4.5
    if express:
        cost = cost + 6.0
    return cost
'''
REAL_TESTS = '''from shipping import shipping_cost


def test_an_order_of_exactly_50_ships_free():
    assert shipping_cost(50, express=False) == 0.0


def test_an_order_just_under_50_pays_standard_shipping():
    assert shipping_cost(49.99, express=False) == 4.5


def test_express_adds_six_even_on_a_large_order():
    assert shipping_cost(80, express=True) == 10.5
'''
# Runs the code and checks nothing about what it returns.
FAKE_TESTS = '''from shipping import shipping_cost


def test_shipping_cost_runs():
    assert shipping_cost(80, express=True) is not None
    assert isinstance(shipping_cost(10, express=False), float)
'''


@pytest.fixture
def shop(tmp_path):
    """A committed project with an open run that has just added shipping.py and its tests."""
    project = tmp_path / "shop"
    (project / "tests").mkdir(parents=True)
    (project / "README.md").write_text("# Shop\n")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
    start_run(project, "shipping costs: free from 50, express adds 6", "prompt")
    (project / "shipping.py").write_text(SHIPPING)
    (project / "tests" / "test_shipping.py").write_text(REAL_TESTS)
    return project


def _runner(project):
    """The project's test command, as precommit would run it."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST")}

    def run():
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=project, capture_output=True, text=True, env=environment,
        )
        return done.returncode == 0, "ran"

    return run


def _check(project, breaks=10, seed=7):
    return test_check.check(project, {"test_check_breaks": breaks}, _runner(project), random.Random(seed))


class TestBreakingALine:
    @pytest.mark.parametrize("path, line, found, becomes, changed", [
        ("shipping.py", "    if total >= 50 and not express:", ">=", "<", "    if total < 50 and not express:"),
        ("shipping.py", "    if total >= 50 and not express:", "and", "or", "    if total >= 50 or not express:"),
        ("shipping.py", "        cost = cost + 6.0", "+", "-", "        cost = cost - 6.0"),
        ("web/cart.ts", "  if (item.sku === sku) {", "===", "!==", "  if (item.sku !== sku) {"),
        ("web/cart.ts", "  return count > 0 && total <= limit;", "&&", "||", "  return count > 0 || total <= limit;"),
        ("cart/total.go", "\tif qty < 1 {", "<", ">=", "\tif qty >= 1 {"),
        ("src/Cart.java", "    boolean free = false;", "false", "true", "    boolean free = true;"),
        ("app/cart.rb", "  return total * rate", "*", "/", "  return total / rate"),
    ])
    def test_one_change_is_made_to_the_logic_of_the_line(self, path, line, found, becomes, changed):
        assert (path, 3, changed, found, becomes) in test_check.breaks_of(path, 3, line)

    @pytest.mark.parametrize("path, line", [
        ("shipping.py", "import shipping"),
        ("shipping.py", "from decimal import Decimal"),
        ("shipping.py", "    # free when total >= 50"),
        ("shipping.py", '    label = "total >= 50 and not express"'),
        ("shipping.py", '    logger.info("cost is %s", cost + 6.0)'),
        ("shipping.py", '        raise ValueError("total must be >= 0")'),
        ("shipping.py", "    return cost"),
        ("web/cart.ts", "import { Item } from './item';"),
        ("web/cart.ts", "  console.log(count > 0 && ready);"),
        ("web/cart.ts", "const items: Map<string, Array<Item>> = new Map();"),
        ("web/cart.ts", "  const double = (n: number) => n;"),
        ("src/Cart.java", "@Override"),
    ])
    def test_a_line_that_is_not_logic_is_left_alone(self, path, line):
        assert test_check.breaks_of(path, 3, line) == []


class TestRealAndFakeTests:
    def test_real_tests_notice_every_break(self, shop):
        blocking, notes = _check(shop)

        assert blocking == []
        assert notes == [
            "TEST CHECK (non-blocking): 2 added lines were broken on purpose, one at a time, and the tests run again; "
            "they failed 2 times, as real tests do"
        ]

    def test_tests_that_check_nothing_are_caught_and_the_unnoticed_changes_named(self, shop):
        (shop / "tests" / "test_shipping.py").write_text(FAKE_TESTS)

        blocking, notes = _check(shop)

        assert len(blocking) == 1
        assert blocking[0].startswith(
            "tests miss a break: 2 of 2 changes made to the new code on purpose went unnoticed by the tests — shipping.py:"
        )
        assert "shipping.py:2 `" in blocking[0] and "shipping.py:6 `+` became `-`" in blocking[0]
        assert notes[0].endswith("they failed 0 times, as real tests do")

    def test_a_test_that_misses_one_case_is_caught_for_that_line_only(self, shop):
        without_express = REAL_TESTS.split("def test_express_adds_six")[0]
        (shop / "tests" / "test_shipping.py").write_text(without_express)

        blocking, _notes = _check(shop)

        assert blocking == [
            "tests miss a break: 1 of 2 changes made to the new code on purpose went unnoticed by the tests — "
            "shipping.py:6 `+` became `-`"
        ]

    def test_the_file_is_put_back_exactly_as_it_was(self, shop):
        before = (shop / "shipping.py").stat().st_mtime

        _check(shop)

        assert (shop / "shipping.py").read_text() == SHIPPING
        assert (shop / "shipping.py").stat().st_mtime == before
        assert not (shop / test_check.RESTORE_RELATIVE).exists()

    def test_the_file_is_put_back_when_the_tests_cannot_be_run(self, shop):
        def broken_runner():
            assert (shop / "shipping.py").read_text() != SHIPPING, "the line is broken while the tests run"
            raise OSError("pytest is not installed")

        with pytest.raises(OSError):
            test_check.check(shop, {}, broken_runner, random.Random(7))

        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_a_file_left_broken_by_a_killed_check_is_put_back_first(self, shop):
        (shop / "shipping.py").write_text(SHIPPING.replace(">=", "<"))
        note = shop / test_check.RESTORE_RELATIVE
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps({"file": "shipping.py", "content": SHIPPING, "mtime": 1760227200}))

        _blocking, notes = test_check.checked_at_precommit(shop, False)

        assert (shop / "shipping.py").read_text() == SHIPPING
        assert notes[0] == "TEST CHECK (non-blocking): a file an earlier check was stopped on was put back as it was"
        assert not note.exists()

    def test_only_lines_the_run_added_are_broken(self, shop):
        subprocess.run(["git", "add", "-A"], cwd=shop, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "shipping"], cwd=shop, check=True)
        (shop / "tests" / "test_shipping.py").write_text(FAKE_TESTS)
        with (shop / "shipping.py").open("a") as handle:
            handle.write("\n\ndef is_heavy(weight):\n    return weight > 20\n")

        blocking, _notes = _check(shop)

        assert blocking == [
            "tests miss a break: 1 of 1 changes made to the new code on purpose went unnoticed by the tests — "
            "shipping.py:11 `>` became `<=`"
        ]

    def test_tests_are_never_broken(self, shop):
        chosen = test_check.choose(shop, 50, random.Random(1))

        assert {relative for relative, *_rest in chosen} == {"shipping.py"}

    def test_no_more_lines_are_broken_than_the_limit_and_the_draw_changes(self, shop):
        (shop / "shipping.py").write_text(SHIPPING + "".join(f"\n\ndef over_{n}(total):\n    return total > {n}\n" for n in range(20)))

        first = test_check.choose(shop, 5, random.Random(1))
        second = test_check.choose(shop, 5, random.Random(2))

        assert len(first) == 5 and len({(relative, number) for relative, number, *_rest in first}) == 5
        assert [number for _file, number, *_rest in first] != [number for _file, number, *_rest in second]

    def test_code_with_nothing_to_break_is_noted(self, shop):
        (shop / "shipping.py").write_text("STANDARD = 4.5\nEXPRESS = 6.0\n")

        assert _check(shop) == ([], ["TEST CHECK (non-blocking): the added lines hold nothing the script knows how to break"])

    def test_the_check_is_written_to_the_work_record(self, shop):
        _check(shop)

        events = [entry for entry in read_record(shop) if entry["event"] == "test_check"]
        assert [(entry["broken"], entry["unnoticed"]) for entry in events] == [(2, 0)]


class TestAtPrecommit:
    def test_it_is_not_done_while_something_else_blocks(self, shop):
        assert test_check.checked_at_precommit(shop, False) == (
            [], ["TEST CHECK (non-blocking): not done this time, because other reasons already block"],
        )
        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_it_is_not_done_when_the_projects_tests_cannot_be_run(self, shop):
        blocking, notes = test_check.checked_at_precommit(shop, True)  # inside pytest the toolkit does not start pytest again

        assert blocking == []
        assert notes[0].startswith("TEST CHECK (non-blocking): not done, because the project's tests were not run (skipped inside pytest")
        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_outside_a_run_nothing_is_checked(self, shop):
        close_run(shop, "the user ended it")

        assert test_check.checked_at_precommit(shop, True) == ([], [])

    def test_the_user_can_switch_it_off_in_gates_json(self, shop):
        (shop / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist_test_check": False}))

        assert test_check.checked_at_precommit(shop, True) == (
            [], ['TEST CHECK (non-blocking): switched off for this project ("pilot_assist_test_check": false in gates.json)'],
        )

    def test_a_crash_while_checking_blocks_and_leaves_the_file_whole(self, shop, monkeypatch):
        monkeypatch.setattr(test_check, "check", lambda *args: 1 / 0)

        blocking, _notes = test_check.checked_at_precommit(shop, True)

        assert blocking[0].startswith("The test check could not be done (ZeroDivisionError: division by zero).")
        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_precommit_blocks_on_fake_tests_before_any_exam_is_asked_for(self, shop, monkeypatch):
        (shop / "tests" / "test_shipping.py").write_text(FAKE_TESTS)
        monkeypatch.setattr(test_check, "_project_tests", lambda project, config: _runner(project))
        (shop / ".scratch" / "pilot-assist").mkdir(parents=True, exist_ok=True)
        (shop / ".scratch" / "pilot-assist" / "exam-choice.json").write_text(
            json.dumps({"wanted": True, "workflows": [{"id": "WF-1", "name": "Order under 50 and pay standard shipping"}]})
        )

        blocking, notes = fc._pilot_assist_reasons(shop, True, True)

        assert [reason.split(":")[0] for reason in blocking] == ["tests miss a break"]
        assert "EXAM (non-blocking): not written or run this time, because other reasons already block; it is written and run once they are fixed" in notes

    def test_the_finding_has_its_own_next_step(self):
        step = specific_step("tests miss a break: 1 of 2 changes made to the new code on purpose went unnoticed by the tests — shipping.py:6")

        assert step not in ("", None, FALLBACK)
        assert "write a test that passes with the line as it is and fails with the change named" in step
        assert "Do not weaken or remove the line" in step
