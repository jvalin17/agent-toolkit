"""Tests weakened during a run are caught in every supported language, not only Python."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "tests"))

from test_gate_integrity_checks import Run, _commit
from gate_integrity import BASELINE_RELATIVE, record_baseline, record_seen_file

RUST = (
    "pub fn total(items: &[u64]) -> u64 {\n    items.iter().sum()\n}\n\n"
    "#[cfg(test)]\nmod tests {\n    use super::*;\n\n"
    "    #[test]\n    fn adds_items() {\n        assert_eq!(total(&[2, 3]), 5);\n    }\n\n"
    "    #[test]\n    fn nothing_is_zero() {\n        assert_eq!(total(&[]), 0);\n    }\n}\n")
GO = (
    "package billing\n\nimport \"testing\"\n\n"
    "func TestTotalAddsItems(t *testing.T) {\n\tif Total(2, 3) != 5 {\n\t\tt.Fatal()\n\t}\n}\n\n"
    "func TestTotalOfNothingIsZero(t *testing.T) {\n\tif Total() != 0 {\n\t\tt.Fatal()\n\t}\n}\n")
JAVA = (
    "class BillingTest {\n    @Test\n    void totalAddsItems() {\n        assertEquals(5, Billing.total(2, 3));\n    }\n\n"
    "    @Test\n    void totalOfNothingIsZero() {\n        assertEquals(0, Billing.total());\n    }\n}\n")
KOTLIN = (
    "class BillingTest {\n    @Test\n    fun `total adds items`() {\n        assertEquals(5, total(2, 3))\n    }\n\n"
    "    @Test\n    fun `total of nothing is zero`() {\n        assertEquals(0, total())\n    }\n}\n")
TS = (
    "it('adds items', () => {\n  expect(total([2, 3])).toBe(5);\n});\n\n"
    "it('is zero for nothing', () => {\n  expect(total([])).toBe(0);\n});\n")
DART = (
    "void main() {\n  test('adds items', () {\n    expect(total([2, 3]), 5);\n  });\n\n"
    "  test('is zero for nothing', () {\n    expect(total([]), 0);\n  });\n}\n")

# (file, starting text, the second test's text to cut out, its name, a line that switches a test off, where to put it)
CASES = {
    "rust-inline": ("src/lib.rs", RUST, "    #[test]\n    fn nothing_is_zero() {\n        assert_eq!(total(&[]), 0);\n    }\n",
                    "nothing_is_zero", "    #[ignore]\n", "    fn adds_items"),
    "rust-integration": ("tests/api.rs", "#[test]\nfn adds_items() {\n    assert!(shop::total(&[1]) == 1);\n}\n\n#[test]\nfn nothing_is_zero() {\n}\n",
                         "#[test]\nfn nothing_is_zero() {\n}\n", "nothing_is_zero", "#[ignore]\n", "fn adds_items"),
    "go": ("billing/total_test.go", GO, "func TestTotalOfNothingIsZero(t *testing.T) {\n\tif Total() != 0 {\n\t\tt.Fatal()\n\t}\n}\n",
           "TestTotalOfNothingIsZero", "\tt.Skip(\"later\")\n", "\tif Total(2, 3)"),
    "java": ("src/test/java/BillingTest.java", JAVA, "    @Test\n    void totalOfNothingIsZero() {\n        assertEquals(0, Billing.total());\n    }\n",
             "totalOfNothingIsZero", "    @Disabled\n", "    void totalAddsItems"),
    "kotlin": ("src/test/kotlin/BillingTest.kt", KOTLIN, "    @Test\n    fun `total of nothing is zero`() {\n        assertEquals(0, total())\n    }\n",
               "total of nothing is zero", "    @Disabled\n", "    fun `total adds items`"),
    "typescript": ("src/total.test.ts", TS, "it('is zero for nothing', () => {\n  expect(total([])).toBe(0);\n});\n",
                   "is zero for nothing", None, None),
    "dart": ("test/total_test.dart", DART, "  test('is zero for nothing', () {\n    expect(total([]), 0);\n  });\n",
             "is zero for nothing", None, None),
}


def started(tmp_path, relative, text):
    """A run whose project already holds this file when the run starts."""
    run = Run(tmp_path)
    path = run.project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _commit(run.project, "add tests")
    (run.project / BASELINE_RELATIVE).unlink()  # start the run over, from the commit that holds the file
    assert record_baseline(run.project, toolkit_dir=run.toolkit, home=run.home) is not None
    assert run.findings() == []
    return run, path


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_removed_test_is_reported(tmp_path, case):
    relative, text, second_test, name, _, _ = CASES[case]
    run, path = started(tmp_path, relative, text)
    assert second_test in text
    path.write_text(text.replace(second_test, ""))
    record_seen_file(run.project, str(path))  # the edit went through the Edit tool

    finding = run.only()

    assert (finding["code"], finding["where"]) == ("tests-removed", relative)
    assert name in finding["what"]


@pytest.mark.parametrize("case", sorted(name for name, case in CASES.items() if case[4]))
def test_a_test_switched_off_is_reported(tmp_path, case):
    relative, text, _, _, skip_line, before = CASES[case]
    run, path = started(tmp_path, relative, text)
    assert before in text
    path.write_text(text.replace(before, skip_line + before, 1))
    record_seen_file(run.project, str(path))

    assert run.codes() == ["tests-skipped"]


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_change_that_keeps_every_test_is_not_reported(tmp_path, case):
    relative, text, _, _, _, _ = CASES[case]
    run, path = started(tmp_path, relative, text)
    path.write_text(text.replace("5", "6"))
    record_seen_file(run.project, str(path))

    assert run.findings() == []


def test_a_rust_source_file_with_no_tests_is_not_treated_as_a_test_file(tmp_path):
    run, path = started(tmp_path, "src/money.rs", "pub fn cents() -> u64 {\n    1\n}\n")
    path.write_text("pub fn cents() -> u64 {\n    2\n}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}\n")
    record_seen_file(run.project, str(path))

    assert [finding["code"] for finding in run.findings() if finding["code"].startswith("test")] == []


@pytest.mark.parametrize("relative,text", [
    ("src/refund.test.ts", "// later\n"),
    ("test/refund_test.dart", "void main() {}\n"),
])
def test_a_new_test_file_with_no_test_in_it_is_reported(tmp_path, relative, text):
    run = Run(tmp_path)
    path = run.project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)

    assert "test-file-empty" in run.codes()


@pytest.mark.parametrize("relative,text", [
    ("src/test/java/Fixtures.java", "class Fixtures {\n    static int two() { return 2; }\n}\n"),
    ("tests/common/mod.rs", "pub fn setup() {}\n"),
    ("tests/assert_total_positive.sql", "select * from orders where total < 0\n"),
])
def test_a_helper_or_query_file_among_the_tests_is_not_called_empty(tmp_path, relative, text):
    run = Run(tmp_path)
    path = run.project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)

    assert "test-file-empty" not in run.codes()


@pytest.mark.parametrize("relative,text", [
    ("src/each.test.ts", "it.each([1, 2])('n %d', (n) => {\n  expect(n).toBeGreaterThan(0);\n});\n"),
    ("src/only.test.ts", "test.only('x', () => {\n  expect(1 + 1).toBe(2);\n});\n"),
    ("src/wrapped.test.ts", "it(\n  'adds',\n  () => {\n    expect(1 + 1).toBe(2);\n  });\n"),
    ("src/deno.test.ts", "Deno.test('adds', () => {\n  assertEquals(1 + 1, 2);\n});\n"),
    ("billing/export_test.go", "package billing\n\nvar Total = total\n"),
    ("test/flow_test.dart", "void main() {\n  patrolTest('logs in', ($) async {\n    await $.pumpWidget(App());\n  });\n}\n"),
    ("tests/test_nutter.ipynb", '{"cells":[{"cell_type":"code","source":["def assertion_total(self):\\n","    assert total() == 5\\n"]}]}'),
])
def test_a_test_file_written_in_a_less_common_way_is_not_called_empty(tmp_path, relative, text):
    run = Run(tmp_path)
    path = run.project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)

    assert "test-file-empty" not in run.codes()


@pytest.mark.parametrize("relative,text", [
    ("tests/assert_orders_positive.sql", "select * from orders where total < 0\n"),
    ("src/__tests__/cart.js", "it('adds', () => {\n  expect(1 + 1).toBe(2);\n});\n"),
    ("e2e/login.ts", "test('logs in', async () => {\n  expect(1 + 1).toBe(2);\n});\n"),
])
def test_deleting_a_test_kept_in_a_test_folder_is_reported(tmp_path, relative, text):
    run, path = started(tmp_path, relative, text)
    path.unlink()

    assert run.codes() == ["test-file-deleted"]


def test_deleting_a_helper_in_a_test_folder_is_not(tmp_path):
    run, path = started(tmp_path, "tests/helpers.py", "def make_order():\n    return {'total': 5}\n")
    path.unlink()

    assert run.codes() == []


def test_a_test_removed_from_a_notebook_is_reported(tmp_path):
    def notebook(*names):
        source = [line for name in names for line in (f"def {name}():\n", "    assert total() == 5\n", "\n")]
        return json.dumps({"cells": [{"cell_type": "code", "source": source}]}, indent=1)

    run, path = started(tmp_path, "tests/test_etl.ipynb", notebook("test_total", "test_empty"))
    path.write_text(notebook("test_total"))

    finding = run.only()

    assert finding["code"] == "tests-removed" and "test_empty" in finding["what"]


def test_a_deno_test_removed_is_reported(tmp_path):
    two = "Deno.test('adds', () => {\n  assertEquals(1 + 1, 2);\n});\n\nDeno.test('subtracts', () => {\n  assertEquals(2 - 1, 1);\n});\n"
    run, path = started(tmp_path, "src/math.test.ts", two)
    path.write_text(two.split("\n\n")[0] + "\n")

    assert run.only()["code"] == "tests-removed"
