"""The pilot-assist test check: the project's own tests must notice when the new code is broken.

A script, no agent, any language. It breaks added lines on purpose, one at a time, runs the
project's tests again and expects them to fail. Tests that still pass are not testing that line.
"""

import json
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import pilot_door  # noqa: E402
import pilot_assist_test_check as test_check  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
import pilot_assist_record as work_record  # noqa: E402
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
        _check(shop)

        assert (shop / "shipping.py").read_text() == SHIPPING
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
        test_check._write_note(note, "shipping.py", SHIPPING.encode(), SHIPPING.replace(">=", "<").encode())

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
        work_record.handle_prompt(shop, "/pilot-assist learning=off")
        monkeypatch.setattr(test_check, "_project_tests", lambda project, config: _runner(project))
        (shop / ".scratch" / "pilot-assist").mkdir(parents=True, exist_ok=True)
        (shop / ".scratch" / "pilot-assist" / "exam-choice.json").write_text(
            json.dumps({"wanted": True, "workflows": [{"id": "WF-1", "name": "Order under 50 and pay standard shipping"}]})
        )

        blocking, notes = pilot_door.precommit_reasons(shop, True, True)

        assert [reason.split(":")[0] for reason in blocking] == ["tests miss a break"]
        assert "EXAM (non-blocking): not written or run this time, because other reasons already block; it is written and run once they are fixed" in notes

    def test_the_finding_has_its_own_next_step(self):
        step = specific_step("tests miss a break: 1 of 2 changes made to the new code on purpose went unnoticed by the tests — shipping.py:6")

        assert step not in ("", None, FALLBACK)
        assert "write a test that passes with the line as it is and fails with the change named" in step
        assert "Do not weaken or remove the line" in step


class TestTheFileIsNeverDamaged:
    """Found in review: the check rewrote line endings, lost later edits and broke on files that are not UTF-8."""

    def _noticed(self):
        return lambda: (False, "ran")

    def test_windows_line_endings_survive_the_break_and_the_restore(self, shop):
        original = b"def is_free(total, express):\r\n    return total >= 50 and not express\r\n"
        (shop / "shipping.py").write_bytes(original)
        seen = []

        def run():
            seen.append((shop / "shipping.py").read_bytes())
            return False, "ran"

        test_check.check(shop, {"test_check_breaks": 1}, run, random.Random(3))

        assert (shop / "shipping.py").read_bytes() == original
        assert len(seen) == 1 and seen[0] != original and seen[0].count(b"\r\n") == 2 and b"\n" not in seen[0].replace(b"\r\n", b"")

    def test_a_file_that_is_not_utf8_is_broken_and_put_back_byte_for_byte(self, shop):
        original = "# café\nLIMIT = 50\ndef is_free(total):\n    return total >= LIMIT\n".encode("latin-1")
        (shop / "shipping.py").write_bytes(original)

        blocking, notes = test_check.check(shop, {"test_check_breaks": 5}, self._noticed(), random.Random(3))

        assert blocking == [] and "1 added lines were broken" in notes[0]
        assert (shop / "shipping.py").read_bytes() == original

    def test_a_form_feed_in_the_file_does_not_shift_which_line_is_broken(self, shop):
        (shop / "shipping.py").write_text("LIMIT = 50\x0c\n\n\ndef is_free(total):\n    return total >= LIMIT\n")
        seen = []

        def run():
            seen.append((shop / "shipping.py").read_text())
            return False, "ran"

        test_check.check(shop, {"test_check_breaks": 5}, run, random.Random(3))

        assert seen == ["LIMIT = 50\x0c\n\n\ndef is_free(total):\n    return total < LIMIT\n"]

    def test_a_line_that_is_no_longer_what_was_chosen_is_left_alone(self, shop):
        chosen = ("shipping.py", 2, "    if total < 50 and not express:", ">=", "<")
        (shop / "shipping.py").write_text(SHIPPING.replace("if total >= 50 and not express", "if total > 49 and not express"))

        assert test_check._tests_with(shop, chosen, lambda: (True, "ran")) is None
        assert "if total > 49 and not express" in (shop / "shipping.py").read_text()

    def test_after_a_kill_the_file_is_put_back_only_while_it_is_still_the_broken_copy(self, shop):
        note = shop / test_check.RESTORE_RELATIVE
        broken = SHIPPING.replace(">= 50", "< 50")
        (shop / "shipping.py").write_text(broken)
        note.parent.mkdir(parents=True, exist_ok=True)
        test_check._write_note(note, "shipping.py", SHIPPING.encode(), broken.encode())

        assert test_check.restore_leftover(shop) is True
        assert (shop / "shipping.py").read_text() == SHIPPING and not note.exists()

    def test_after_a_kill_work_done_on_the_file_since_is_kept_and_only_the_broken_line_is_put_back(self, shop):
        note = shop / test_check.RESTORE_RELATIVE
        broken = SHIPPING.replace(">= 50", "< 50")
        later = broken + "\n\ndef express_surcharge():\n    return 6.0\n"
        (shop / "shipping.py").write_text(later)
        note.parent.mkdir(parents=True, exist_ok=True)
        test_check._write_note(note, "shipping.py", SHIPPING.encode(), broken.encode())

        assert test_check.restore_leftover(shop) is True
        text = (shop / "shipping.py").read_text()
        assert "def express_surcharge():" in text and "if total >= 50 and not express" in text and "< 50" not in text
        assert not note.exists()

    def test_a_crash_in_the_middle_of_a_break_blocks_and_the_file_is_whole(self, shop):
        def crash():
            assert (shop / "shipping.py").read_text() != SHIPPING  # really broken at this point
            raise RuntimeError("the test runner fell over")

        import pilot_assist_code_check as code_check
        original = test_check.check
        try:
            test_check.check = lambda project, config: original(project, config, crash, random.Random(3))
            blocking, _notes = test_check.checked_at_precommit(shop, True)
        finally:
            test_check.check = original

        assert len(blocking) == 1 and "RuntimeError: the test runner fell over" in blocking[0]
        assert (shop / "shipping.py").read_text() == SHIPPING
        assert code_check.added_lines(shop)["shipping.py"][2] == "    if total >= 50 and not express:"


class TestOnlyCodeIsBroken:
    """Found in review: text inside a docstring or a string over several lines was broken, which no test can notice."""

    @pytest.mark.parametrize("source, line", [
        ('def is_free(total, express):\n    """Return True when the total is free and not express.\n\n    True or False, never None.\n    """\n    return True\n', 2),
        ('def is_free(total, express):\n    """Return True when the total is free and not express.\n\n    True or False, never None.\n    """\n    return True\n', 4),
        ('QUERY = """\n    SELECT id FROM orders\n    WHERE total >= 50 and express = false\n"""\n', 3),
        ("const QUERY = `\n  SELECT id FROM orders\n  WHERE total >= 50 and express = false\n`;\n", 3),
    ])
    def test_a_line_inside_a_string_over_several_lines_is_not_broken(self, shop, source, line):
        name = "queries.js" if source.startswith("const") else "shipping.py"  # each language has its own long strings
        (shop / name).write_text(source)

        chosen = test_check.choose(shop, 50, random.Random(1))

        assert line not in [number for relative, number, *_rest in chosen if relative == name]

    def test_code_after_the_string_ends_is_still_broken(self, shop):
        (shop / "shipping.py").write_text('def is_free(total, express):\n    """Free from 50 and not express."""\n    return total >= 50 and not express\n')

        chosen = test_check.choose(shop, 50, random.Random(1))

        assert [number for relative, number, *_rest in chosen if relative == "shipping.py"] == [3]

    @pytest.mark.parametrize("line", [
        "    path.mkdir(parents=True, exist_ok=True)",
        "    subprocess.run(command, check=True, capture_output=True)",
        "    json.dump(data, handle, sort_keys=True)",
        "  fs.mkdirSync(folder, { recursive: true });",
    ])
    def test_a_flag_handed_to_a_call_is_not_broken(self, line):
        assert test_check.breaks_of("shipping.py", 1, line) == []

    def test_a_true_or_false_the_code_itself_decides_is_still_broken(self):
        assert [found for *_rest, found, _becomes in test_check.breaks_of("shipping.py", 1, "    is_free = True")] == ["True"]
        assert [found for *_rest, found, _becomes in test_check.breaks_of("shipping.py", 1, "        return False")] == ["False"]


class TestSecondReviewOfTheFixes:
    def test_after_a_kill_the_right_line_is_put_back_when_the_same_text_is_elsewhere_in_the_file(self, shop):
        original = "def is_free(total):\n    if total >= 50:\n        return True\n    return False\n"
        broken = original.replace("return True", "return False")
        later = "import math\n" + broken + "\n\ndef surcharge():\n    return False\n"
        (shop / "shipping.py").write_text(later)
        note = shop / test_check.RESTORE_RELATIVE
        note.parent.mkdir(parents=True, exist_ok=True)
        test_check._write_note(note, "shipping.py", original.encode(), broken.encode())

        assert test_check.restore_leftover(shop) is True
        assert (shop / "shipping.py").read_text() == "import math\n" + original + "\n\ndef surcharge():\n    return False\n"

    def test_a_quote_mark_in_a_comment_does_not_stop_the_rest_of_the_file_from_being_broken(self, shop):
        (shop / "shipping.py").write_text("# wrap names in `backticks\n" + SHIPPING)

        assert test_check.choose(shop, 50, random.Random(1)) != []


FEE_CHECK = "import shipping\nassert shipping.fee(2) and not shipping.fee(3)\n"


class TestABrokenLineIsReallyRun:
    """Found in review: tools that compare file times (Python's own cache, cargo, make) ran an old build of the file."""

    def _plain_run(self, project):
        """The tests as a plain command, with Python's cache on, as any project has it."""
        environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST") and key != "PYTHONDONTWRITEBYTECODE"}
        environment["PYTHONPYCACHEPREFIX"] = str(project.parent / "cache")

        def run():
            done = subprocess.run([sys.executable, "check_it.py"], cwd=project, capture_output=True, env=environment)
            return done.returncode == 0, "ran"

        return run

    def test_two_breaks_of_the_same_size_in_one_file_are_each_run(self, shop):
        (shop / "shipping.py").write_text("def other(x):\n    return x == 1\n\n\ndef fee(x):\n    return x == 2\n")
        (shop / "check_it.py").write_text(FEE_CHECK)
        run = self._plain_run(shop)
        first, second = sorted((one for one in test_check.choose(shop, 9, random.Random(0)) if one[0] == "shipping.py"), key=lambda one: one[1])

        assert run()[0] is True
        assert test_check._tests_with(shop, first, run)[0] is True  # nothing tests other()
        assert test_check._tests_with(shop, second, run)[0] is False
        assert run()[0] is True

    def test_the_file_is_newer_at_every_step_so_that_everything_built_from_it_is_built_again(self, shop):
        target = shop / "shipping.py"
        times = [target.stat().st_mtime]

        def run():
            times.append(target.stat().st_mtime)
            return False, "ran"

        test_check.check(shop, {"test_check_breaks": 2}, run, random.Random(3))
        times.append(target.stat().st_mtime)

        assert len(times) == 4
        assert all(int(later) > int(earlier) for earlier, later in zip(times, times[1:]))

    def test_a_break_is_newer_than_what_was_built_after_the_file_was_last_saved(self, shop):
        long_ago = time.time() - 3600
        os.utime(shop / "shipping.py", (long_ago, long_ago))
        started = time.time()
        seen = []

        test_check.check(shop, {"test_check_breaks": 1}, lambda: (seen.append((shop / "shipping.py").stat().st_mtime), (False, "ran"))[1], random.Random(3))

        assert seen[0] >= started - 1 and (shop / "shipping.py").stat().st_mtime > seen[0]


class TestARemarkIsNotCode:
    """Found in review: words in a remark after the code were broken, which no test can notice."""

    @pytest.mark.parametrize("path, line", [
        ("shipping.py", "    return total  # True when paid and shipped"),
        ("shipping.py", "    return total  #True when paid"),
        ("web/cart.ts", "  const n = items.length; // true if x == y"),
        ("web/cart.ts", "  const n = items.length; /* true if x == y */"),
        ("src/Cart.java", "    int n = a.size(); // a - b"),
        ("src/cart.rs", "    fn name<'a>(&self, it: &'a str) -> &'a str; // a - b"),
        ("app/cart.rb", "  total # true and paid"),
    ])
    def test_nothing_in_it_is_broken(self, path, line):
        assert test_check.breaks_of(path, 1, line) == []

    @pytest.mark.parametrize("path, line, changed", [
        ("shipping.py", "    return total >= 50  # raise it later and tell True", "    return total < 50  # raise it later and tell True"),
        ("shipping.py", "    return '#' == mark", "    return '#' != mark"),
        ("shipping.py", "    return total // 2 == 1", "    return total // 2 != 1"),
        ("web/cart.ts", "  return url === 'https://shop.example'; // same", "  return url !== 'https://shop.example'; // same"),
    ])
    def test_the_code_before_it_still_is_and_the_remark_stays(self, path, line, changed):
        assert [found[2] for found in test_check.breaks_of(path, 1, line)] == [changed]

    def test_a_remark_over_several_lines_without_stars_is_left_alone(self, shop):
        (shop / "cart.js").write_text("/*\n  true when paid and shipped\n  a == b\n*/\nconst free = total >= 50;\n")

        assert {number for name, number, *_rest in test_check.choose(shop, 50, random.Random(1)) if name == "cart.js"} == {5}

    def test_the_test_module_inside_a_rust_file_is_not_the_new_code(self, shop):
        (shop / "cart.rs").write_text(
            "pub fn free(t: i64) -> bool {\n    t >= 50\n}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn it() {\n        assert!(super::free(50) == true);\n    }\n}\n")

        assert {number for name, number, *_rest in test_check.choose(shop, 50, random.Random(1)) if name == "cart.rs"} == {2}


class TestTheTimeItMayTake:
    def test_no_new_break_is_started_once_the_time_is_up_and_that_is_said(self, shop, monkeypatch):
        clock = [0.0]
        monkeypatch.setattr(test_check.time, "monotonic", lambda: clock[0])
        runs = []

        def slow():
            runs.append(1)
            clock[0] += 200
            return False, "ran"

        blocking, notes = test_check.check(shop, {"test_check_breaks": 5, "test_check_seconds": 100}, slow, random.Random(3))

        assert len(runs) == 1 and blocking == []
        assert "1 of 2" in notes[1] and "test_check_seconds" in notes[1]

    def test_a_break_that_makes_the_tests_hang_is_stopped_when_the_time_is_up_with_all_it_started(self, shop, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST")
        pid = shop / "pid"
        tool = shop / "node_modules" / ".bin" / "jest"  # a program of the project that gates.json may name
        tool.parent.mkdir(parents=True)
        tool.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > '{pid}'\nwait\n")
        tool.chmod(0o755)
        (shop / "shipping.py").write_text("def is_free(total):\n    return total >= 50\n")
        started = time.monotonic()

        blocking, notes = test_check.check(shop, {"test_command": "node_modules/.bin/jest", "test_check_seconds": 2}, rng=random.Random(3))

        assert time.monotonic() - started < 20
        assert blocking == [] and "0 of 1" in notes[0] and "test_check_seconds" in notes[0]
        assert (shop / "shipping.py").read_text() == "def is_free(total):\n    return total >= 50\n"
        time.sleep(0.2)
        with pytest.raises(OSError):
            os.kill(int(pid.read_text()), 0)


class TestWhatWasNotGuardedByATest:
    def test_a_line_that_holds_the_same_sign_but_is_another_line_now_is_not_broken(self):
        chosen = ("shipping.py", 1, "    if total < 50 and not express:", ">=", "<")

        assert test_check._broken_copy(b"    if weight >= 20:\n", chosen) is None

    def test_a_broken_line_whose_place_cannot_be_told_is_left_alone(self, shop):
        original = "def a(t):\n    if t >= 50:\n        return True\n    return False\n"
        broken = original.replace("return True", "return False")
        later = "x = 1\n        return False\ny = 2\n        return False\nz = 3\n"  # twice, and nothing around it is as it was
        (shop / "shipping.py").write_text(later)
        note = shop / test_check.RESTORE_RELATIVE
        note.parent.mkdir(parents=True, exist_ok=True)
        test_check._write_note(note, "shipping.py", original.encode(), broken.encode())

        assert test_check.restore_leftover(shop) is False
        assert (shop / "shipping.py").read_text() == later and not note.exists()

    def test_the_check_itself_first_puts_back_what_a_killed_one_left(self, shop):
        broken = SHIPPING.replace(">= 50", "< 50")
        (shop / "shipping.py").write_text(broken)
        note = shop / test_check.RESTORE_RELATIVE
        note.parent.mkdir(parents=True, exist_ok=True)
        test_check._write_note(note, "shipping.py", SHIPPING.encode(), broken.encode())

        test_check.check(shop, {"test_check_breaks": 1}, lambda: (False, "ran"), random.Random(3))

        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_a_file_nobody_may_write_is_checked_too_and_stays_read_only(self, shop):
        (shop / "shipping.py").chmod(0o444)
        seen = []

        blocking, _notes = test_check.check(
            shop, {"test_check_breaks": 1}, lambda: (seen.append((shop / "shipping.py").read_text()), (False, "ran"))[1], random.Random(3))

        assert blocking == [] and seen[0] != SHIPPING
        assert (shop / "shipping.py").read_text() == SHIPPING and (shop / "shipping.py").stat().st_mode & 0o777 == 0o444

    @pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no such signal")
    @pytest.mark.parametrize("name", ["SIGHUP", "SIGTERM"])
    def test_a_closed_terminal_puts_the_file_back(self, shop, name):
        script = shop.parent / "drive.py"
        script.write_text(
            f"import sys, time, random\nsys.path.insert(0, {str(ROOT / 'hooks')!r})\nimport pilot_assist_test_check as t\n"
            f"t.check({str(shop)!r}, {{'test_check_breaks': 1}}, lambda: (print('broken', flush=True), time.sleep(30)), random.Random(3))\n")
        driver = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
        try:
            assert driver.stdout.readline() == "broken\n"
            assert (shop / "shipping.py").read_text() != SHIPPING
            driver.send_signal(getattr(signal, name))
            driver.wait(timeout=10)
        finally:
            driver.kill()
            driver.wait()

        assert (shop / "shipping.py").read_text() == SHIPPING and not (shop / test_check.RESTORE_RELATIVE).exists()


class TestTwoChecksInOneFolder:
    """Found by the second review of 2026-12-24: a second session took the file the first had broken for the user's own."""

    BROKEN = SHIPPING.replace(">=", "<")

    @pytest.fixture
    def another(self):
        """A process that is alive and is not this one."""
        import subprocess
        import sys

        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        yield process
        process.kill()
        process.wait()

    def _being_checked_by(self, shop, pid, since=None):
        note = shop / test_check.RESTORE_RELATIVE
        test_check._write_note(note, "shipping.py", SHIPPING.encode(), self.BROKEN.encode())
        kept = json.loads(note.read_text())
        note.write_text(json.dumps({**kept, "pid": pid, "since": test_check._began(pid) if since is None else since}))
        (shop / "shipping.py").write_text(self.BROKEN)
        return note

    def _never(self):
        raise AssertionError("no test may run")

    def test_the_second_waits_for_its_turn_and_touches_nothing(self, shop, another):
        note = self._being_checked_by(shop, another.pid)

        blocking, _notes = test_check.check(shop, {}, self._never, random.Random(1))

        assert len(blocking) == 1 and blocking[0].startswith("test check busy")
        assert note.is_file() and (shop / "shipping.py").read_text() == self.BROKEN

    def test_it_also_waits_between_two_breaks_of_the_first(self, shop, another):
        lock = shop / test_check.LOCK_RELATIVE
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": another.pid, "since": test_check._began(another.pid)}))

        blocking, _notes = test_check.check(shop, {}, self._never, random.Random(1))

        assert blocking and lock.is_file()

    def test_a_number_that_now_belongs_to_another_program_holds_nothing_up(self, shop, another):
        self._being_checked_by(shop, another.pid, since="Thu Jan  1 00:00:00 1970")

        assert test_check.restore_leftover(shop) is True
        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_the_turn_is_given_back_also_after_a_crash(self, shop):
        def crash():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            test_check.check(shop, {}, crash, random.Random(1))

        assert not (shop / test_check.LOCK_RELATIVE).exists()
        assert (shop / "shipping.py").read_text() == SHIPPING
        assert test_check.check(shop, {}, lambda: (False, "ran"), random.Random(1))[0] == []

    def test_what_a_killed_check_left_does_not_hold_up_the_next(self, shop, another):
        since = test_check._began(another.pid)
        another.kill()
        another.wait()
        self._being_checked_by(shop, another.pid, since=since)
        (shop / test_check.LOCK_RELATIVE).write_text(json.dumps({"pid": another.pid, "since": since}))

        assert test_check.check(shop, {}, lambda: (False, "ran"), random.Random(1))[0] == []
        assert (shop / "shipping.py").read_text() == SHIPPING

    def test_a_turn_somebody_took_meanwhile_is_given_back(self, shop, another, monkeypatch):
        """Both saw the lock of a dead check; the other one was faster."""
        lock = shop / test_check.LOCK_RELATIVE
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": 999999, "since": "long ago"}))
        fresh = json.dumps({"pid": another.pid, "since": test_check._began(another.pid)})
        real = test_check._still_at_work

        def slower(mark, kept):
            answer = real(mark, kept)
            if kept.get("pid") == 999999:
                lock.unlink()
                lock.write_text(fresh)
            return answer

        monkeypatch.setattr(test_check, "_still_at_work", slower)

        assert test_check._take_turn(shop) is False
        assert lock.read_text() == fresh
        assert [path.name for path in lock.parent.glob("test-check-running*")] == [lock.name]
