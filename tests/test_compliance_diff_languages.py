"""The precommit diff checks read tests the way each language writes them."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

from compliance_diff import (
    added_lines,
    check_diff_for_noqa_in_tests,
    check_diff_for_tautological_tests,
    check_diff_for_untested_functions,
    is_test_file_in_diff,
)


def diff(*files):
    """A unified diff that adds the given (path, text) files; a third item is the hunk header's trailing text."""
    parts = []
    for path, text, *context in files:
        text = "\n".join(text) if isinstance(text, list) else text
        lines = text.rstrip("\n").split("\n")
        parts.append(f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
                     f"@@ -1,0 +1,{len(lines)} @@ {context[0] if context else ''}\n" + "\n".join("+" + line for line in lines))
    return "\n".join(parts) + "\n"


RUST_FN = "pub fn total_cents(items: &[Item]) -> u64 {\n    items.iter().map(|i| i.cents).sum()\n}\n"
RUST_INLINE_TEST = (
    "#[cfg(test)]\nmod tests {\n    use super::*;\n\n    fn two_items() -> Vec<Item> {\n        vec![]\n    }\n\n"
    "    #[test]\n    fn adds_every_item() {\n        assert_eq!(total_cents(&two_items()), 0);\n    }\n}\n")


class TestUntestedFunctionsInEachLanguage:
    def test_a_rust_function_with_a_test_in_the_same_file_is_tested(self):
        assert check_diff_for_untested_functions(diff(("src/lib.rs", RUST_FN + "\n" + RUST_INLINE_TEST))) == []

    def test_a_rust_function_with_no_test_is_reported(self):
        assert check_diff_for_untested_functions(diff(("src/lib.rs", RUST_FN))) == [
            "src/lib.rs: new function 'total_cents' has no corresponding test"]

    def test_rust_test_functions_and_their_helpers_are_not_code_that_needs_tests(self):
        # before: `two_items` and `adds_every_item` were themselves reported as untested functions
        warnings = check_diff_for_untested_functions(diff(("src/lib.rs", RUST_INLINE_TEST)))
        assert warnings == []

    def test_a_rust_test_added_inside_an_existing_test_module_is_seen_through_the_hunk_header(self):
        test_only = "    #[test]\n    fn rounds_half_up() {\n        assert_eq!(round_cents(250.5), 251);\n    }\n"
        change = diff(("src/money.rs", "pub fn round_cents(value: f64) -> u64 {\n    value.round() as u64\n}\n"),
                      ("src/money.rs", test_only, "mod tests {"))
        assert check_diff_for_untested_functions(change) == []

    def test_a_rust_test_attribute_marks_a_test_even_with_no_sign_of_the_test_module(self):
        test_only = "    #[tokio::test]\n    async fn fetch_rate_fails_for_an_unknown_code() {\n    }\n"
        change = diff(("src/rates.rs", "pub async fn fetch_rate(code: &str) -> f64 {\n    1.0\n}\n" + test_only))
        assert check_diff_for_untested_functions(change) == []

    def test_a_rust_integration_test_covers_the_function_it_calls(self):
        change = diff(("src/lib.rs", RUST_FN),
                      ("tests/api.rs", "#[test]\nfn empty_cart_is_free() {\n    assert_eq!(shop::total_cents(&[]), 0);\n}\n"))
        assert check_diff_for_untested_functions(change) == []

    def test_a_rust_test_that_never_touches_the_function_does_not_cover_it(self):
        change = diff(("src/lib.rs", RUST_FN),
                      ("tests/api.rs", "#[test]\nfn empty_cart_is_free() {\n    assert_eq!(shop::count(&[]), 0);\n}\n"))
        assert check_diff_for_untested_functions(change) == [
            "src/lib.rs: new function 'total_cents' has no corresponding test"]

    @pytest.mark.parametrize("source,test", [
        (("invoice/total.go", "func Total(lines []Line) int {\n\treturn 0\n}\n"),
         ("invoice/total_test.go", "func TestTotalAddsEveryLine(t *testing.T) {\n\tif Total(nil) != 0 {\n\t}\n}\n")),
        (("src/main/java/shop/Invoice.java", "    public int total() {\n        return 0;\n    }\n"),
         ("src/test/java/shop/InvoiceTest.java", "    @Test\n    void totalAddsEveryLine() {\n        assertEquals(0, invoice.total());\n    }\n")),
        (("src/main/kotlin/Invoice.kt", "    fun total(): Int = lines.sumOf { it.cents }\n"),
         ("src/test/kotlin/InvoiceTest.kt", "    @Test\n    fun `total adds every line`() {\n        assertEquals(449, invoice.total())\n    }\n")),
        (("src/cart.ts", "export const cartTotal = (lines: Line[]): number => lines.length;\n"),
         ("src/cart.test.ts", "  it('adds every line', () => {\n    expect(cartTotal([])).toBe(0);\n  });\n")),
        (("src/Cart.vue", "function cartTotal(lines) {\n  return lines.length\n}\n"),
         ("src/__tests__/Cart.spec.ts", "  test('cart total counts lines', () => {});\n")),
        (("src/main/scala/Invoice.scala", "  def total(lines: Seq[Line]): Int = 0\n"),
         ("src/test/scala/InvoiceSpec.scala", '  "An invoice" should "add every line" in {\n    Invoice.total(Nil) shouldBe 0\n  }\n')),
        (("Sources/Shop/Invoice.swift", "    public func total() -> Int {\n        0\n    }\n"),
         ("Tests/ShopTests/InvoiceTests.swift", "    func testTotalAddsEveryLine() {\n    }\n")),
        (("lib/cart.dart", "int cartTotal(List<int> lines) {\n  return 0;\n}\n"),
         ("test/cart_test.dart", "  test('adds every line', () {\n    expect(cartTotal([]), 0);\n  });\n")),
        (("db/invoice_total.sql", "CREATE OR REPLACE FUNCTION invoice_total(id bigint) RETURNS bigint AS $$\nSELECT 1\n$$;\n"),
         ("db/tests/totals.sql", "SELECT is(invoice_total(42), 449::bigint, 'adds every line');\n")),
        (("macros/money.sql", "{% macro cents_to_dollars(column) %}\n  {{ column }} / 100\n{% endmacro %}\n"),
         ("tests/assert_dollars.sql", "select * from t where {{ cents_to_dollars('cents') }} < 0\n")),
        (("src/etl.py", "def clean_rows(frame):\n    return frame\n"),
         ("tests/test_etl.ipynb", '    "def test_clean_rows():\\n",\n')),
    ])
    def test_a_new_function_with_a_test_passes_and_without_one_is_reported(self, source, test):
        assert check_diff_for_untested_functions(diff(source, test)) == []
        [warning] = check_diff_for_untested_functions(diff(source))
        assert warning.startswith(source[0] + ": new function '") and warning.endswith("has no corresponding test")

    def test_java_tests_under_src_test_are_tests_not_code(self):
        # before: `src/test/java/...Test.java` did not match the test-file pattern at all
        change = diff(("src/test/java/shop/InvoiceTest.java", "    public void totalAddsEveryLine() {\n    }\n"))
        assert check_diff_for_untested_functions(change) == []

    def test_python_still_needs_a_test_named_after_the_function(self):
        change = diff(("src/cart.py", "def cart_total(lines):\n    return 0\n"),
                      ("tests/test_cart.py", "def test_empty():\n    assert cart_total([]) == 0\n"))
        assert check_diff_for_untested_functions(change) == [
            "src/cart.py: new function 'cart_total' has no corresponding test"]

    @pytest.mark.parametrize("path,text", [
        ("cmd/app/main.go", "func main() {\n\trun()\n}\n"),
        ("src/main.rs", "fn main() {\n    run();\n}\n"),
        ("cmd/app/setup.go", "func init() {\n}\n"),
        ("lib/cart_page.dart", "  @override\n  Widget build(BuildContext context) {\n    return Text('x');\n  }\n"),
    ])
    def test_entry_points_and_overridden_framework_methods_are_not_asked_for_tests(self, path, text):
        assert check_diff_for_untested_functions(diff((path, text))) == []

    def test_a_python_main_is_still_asked_for_a_test(self):
        assert len(check_diff_for_untested_functions(diff(("src/cli.py", "def main():\n    pass\n")))) == 1

    def test_a_function_name_inside_a_longer_word_is_not_a_use_of_it(self):
        change = diff(("src/cart.ts", "export function total(lines) {\n  return 0;\n}\n"),
                      ("src/cart.test.ts", "  it('works', () => {\n    expect(subtotals([])).toEqual([]);\n  });\n"))
        assert len(check_diff_for_untested_functions(change)) == 1

    def test_an_indented_callback_is_not_a_new_function(self):
        change = diff(("src/Cart.tsx", "  const handleClick = () => setOpen(true);\n  items.forEach((item) => {\n  });\n"))
        assert check_diff_for_untested_functions(change) == []


class TestTestFilesInADiff:
    @pytest.mark.parametrize("path", [
        "src/test/java/shop/InvoiceTest.java", "invoice/total_test.go", "tests/api.rs", "test/cart_test.dart",
        "Tests/ShopTests/InvoiceTests.swift", "src/cart.spec.ts", "tests/test_cart.py", "app/src/androidTest/kotlin/CartTest.kt",
    ])
    def test_each_languages_test_files_are_recognised(self, path):
        assert is_test_file_in_diff(path)

    def test_added_lines_says_which_lines_are_test_code(self):
        lines = list(added_lines(diff(("src/lib.rs", RUST_FN + RUST_INLINE_TEST))))
        flags = [in_tests for _, _, _, in_tests in lines]
        # test code starts at `mod tests`, the line after `#[cfg(test)]`
        assert flags[:4] == [False, False, False, False] and all(flags[4:]) and len(flags) == 16
        assert {language.name for _, language, _, _ in lines} == {"rust"}


class TestSuppressionsInTests:
    @pytest.mark.parametrize("path,line", [
        ("src/cart.test.ts", "  // eslint-disable-next-line @typescript-eslint/no-explicit-any"),
        ("src/cart.test.ts", "  // @ts-ignore"),
        ("invoice/total_test.go", "\tresult, _ := run() //nolint:errcheck"),
        ("tests/api.rs", "#[allow(clippy::unwrap_used)]"),
        ("src/test/java/ATest.java", '    @SuppressWarnings("unchecked")'),
        ("src/test/kotlin/ATest.kt", '    @Suppress("UNCHECKED_CAST")'),
        ("test/cart_test.dart", "  // ignore: avoid_print"),
        ("Tests/ATests.swift", "    // swiftlint:disable force_cast"),
        ("tests/test_cart.py", "    x = compute()  # no" "qa: E501"),
    ])
    def test_a_lint_check_switched_off_in_a_test_is_reported(self, path, line):
        [warning] = check_diff_for_noqa_in_tests(diff((path, line + "\n")))
        assert warning.startswith(path + ": added '") and "fix the lint issue" in warning

    def test_a_suppression_in_a_rust_test_module_is_reported_too(self):
        text = RUST_FN + "#[cfg(test)]\nmod tests {\n    #[allow(clippy::unwrap_used)]\n    #[test]\n    fn t() {}\n}\n"
        assert len(check_diff_for_noqa_in_tests(diff(("src/lib.rs", text)))) == 1

    @pytest.mark.parametrize("path,line", [
        ("src/cart.ts", "  // eslint-disable-next-line no-console"),
        ("src/lib.rs", "#[allow(clippy::too_many_arguments)]"),
        ("tests/api.rs", "#[allow(dead_code)]"),
        ("src/cart.test.ts", "  // @ts-expect-error: the wrong type on purpose"),
        ("src/cart.test.ts", "  const rule = '// eslint-disable';"),
    ])
    def test_suppressions_outside_tests_and_ordinary_lines_are_left_alone(self, path, line):
        assert check_diff_for_noqa_in_tests(diff((path, line + "\n"))) == []


class TestTautologiesInEachLanguage:
    @pytest.mark.parametrize("path,line", [
        ("tests/api.rs", "    assert!(true);"),
        ("tests/api.rs", "    assert_eq!(total, total);"),
        ("src/test/java/ATest.java", "        assertTrue(true);"),
        ("src/test/java/ATest.java", "        assertEquals(invoice, invoice);"),
        ("a_test.go", "\tassert.True(t, true)"),
        ("a_test.go", "\trequire.Equal(t, got, got)"),
        ("Tests/ATests.swift", "        XCTAssertTrue(true)"),
        ("Tests/ATests.swift", "        XCTAssertEqual(total, total)"),
        ("test/a_test.dart", "    expect(true, isTrue);"),
        ("test/a_test.dart", "    expect(total, equals(total));"),
        ("src/test/scala/ASpec.scala", "    assert(true)"),
    ])
    def test_an_assertion_that_cannot_fail_is_reported(self, path, line):
        assert check_diff_for_tautological_tests(diff((path, line + "\n"))) == [f"{path}: {line.strip()}"]

    def test_one_inside_a_rust_test_module_is_reported(self):
        text = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {\n        assert!(true);\n    }\n}\n"
        assert check_diff_for_tautological_tests(diff(("src/lib.rs", text))) == ["src/lib.rs: assert!(true);"]

    @pytest.mark.parametrize("path,line", [
        ("tests/api.rs", "    assert_eq!(total_cents(&items), 449);"),
        ("tests/api.rs", "    assert!(truthy(value));"),
        ("src/test/java/ATest.java", "        assertEquals(449, invoice.total());"),
        ("a_test.go", "\trequire.Equal(t, 449, got)"),
        ("test/a_test.dart", "    expect(total, 449);"),
        ("src/lib.rs", "    assert!(true);"),
    ])
    def test_real_assertions_and_code_outside_tests_are_left_alone(self, path, line):
        assert check_diff_for_tautological_tests(diff((path, line + "\n"))) == []


class TestTheFileNamedByADiffHeader:
    def test_a_path_with_b_slash_inside_it_is_read_whole(self):
        # before: `lib/cart.py` was read as `cart.py b/lib/cart.py`
        [(path, language, text, in_tests)] = list(added_lines(diff(("lib/cart.py", "x = 1\n"))))
        assert (path, language.name, text, in_tests) == ("lib/cart.py", "python", "x = 1", False)

    def test_a_warning_names_the_file_as_it_is(self):
        assert check_diff_for_untested_functions(diff(("lib/cart.py", "def cart_total():\n    pass\n"))) == [
            "lib/cart.py: new function 'cart_total' has no corresponding test"]


class TestReviewFindings:
    def test_a_query_in_a_source_file_is_not_a_new_function(self):
        text = diff(("models/q.sql", ["SELECT has_role(user_id, 'x') FROM t", "select is(a, b)"]))

        assert check_diff_for_untested_functions(text) == []

    def test_a_kotlin_map_entry_in_a_source_file_is_not_a_new_function(self):
        text = diff(("src/main/kotlin/Config.kt", ['    "key" {', '    expect("x") {']))

        assert check_diff_for_untested_functions(text) == []

    def test_a_java_override_needs_no_test_of_its_own(self):
        text = diff(("src/main/java/Money.java", ["    @Override", "    public int hashCode() {"]))

        assert check_diff_for_untested_functions(text) == []

    def test_a_comment_in_a_test_file_is_not_a_use_of_the_function(self):
        text = diff(("src/math.ts", ["export function add(a: number, b: number) {"]),
                    ("src/other.test.ts", ["// add more later", "it('works', () => {"]))

        assert check_diff_for_untested_functions(text) == ["src/math.ts: new function 'add' has no corresponding test"]

    def test_a_short_name_inside_another_word_of_a_test_title_is_not_a_test(self):
        text = diff(("src/user.ts", ["export function id(user: User) {"]),
                    ("src/other.test.ts", ["it('handles invalid input', () => {"]))

        assert check_diff_for_untested_functions(text) == ["src/user.ts: new function 'id' has no corresponding test"]

    def test_a_short_name_that_is_a_word_of_the_title_is(self):
        text = diff(("src/user.ts", ["export function id(user: User) {"]),
                    ("src/user.test.ts", ["it('gives the id of a user', () => {"]))

        assert check_diff_for_untested_functions(text) == []

    def test_one_item_under_cfg_test_does_not_make_the_rest_of_the_file_tests(self):
        text = diff(("src/lib.rs", ["#[cfg(test)]", "use std::fmt;", "", "pub fn real_new_fn() -> u64 {"]))

        assert check_diff_for_untested_functions(text) == ["src/lib.rs: new function 'real_new_fn' has no corresponding test"]

    def test_a_typescript_method_with_an_access_word_still_needs_a_test(self):
        text = diff(("src/cart.ts", ["  private total(a: number): number {"]))

        assert check_diff_for_untested_functions(text) == ["src/cart.ts: new function 'total' has no corresponding test"]

    def test_a_document_among_the_tests_may_name_a_suppression(self):
        text = diff(("docs/tests/readme.md", ["Do not add @SuppressWarnings to a test."]))

        assert check_diff_for_noqa_in_tests(text) == []

    def test_a_path_with_a_space_and_a_b_folder_is_read_whole(self):
        text = "diff --git a/src/a b/x.py b/src/a b/x.py\n+++ b/src/a b/x.py\n@@ -0,0 +1 @@\n+def total():\n"

        assert check_diff_for_untested_functions(text) == ["src/a b/x.py: new function 'total' has no corresponding test"]


class TestChecksStayInTheirOwnLanguage:
    """A Python test of this very check holds other languages' code in strings."""

    @pytest.mark.parametrize("line", [
        '    ("tests/api.rs", "    assert!(true);"),', '    ("src/test/java/ATest.java", "        assertEquals(invoice, invoice);"),',
        '    ("Tests/ATests.swift", "        XCTAssertTrue(true)"),', "    line = 'assert.True(t, true)'",
    ])
    def test_another_languages_empty_assertion_in_a_python_test_is_data(self, line):
        assert check_diff_for_tautological_tests(diff(("tests/test_checks.py", line))) == []

    @pytest.mark.parametrize("line", ["    # @ts-ignore is what the check looks for", "    // nolint", "    #[allow(clippy::all)]"])
    def test_another_languages_suppression_in_a_python_test_is_not_one(self, line):
        assert check_diff_for_noqa_in_tests(diff(("tests/test_checks.py", line))) == []

    def test_each_language_still_gets_its_own(self):
        assert check_diff_for_tautological_tests(diff(("tests/api.rs", "    assert!(true);"))) == ["tests/api.rs: assert!(true);"]
        assert check_diff_for_tautological_tests(diff(("tests/test_x.py", "    assert True"))) == ["tests/test_x.py: assert True"]
        assert len(check_diff_for_noqa_in_tests(diff(("src/test/kotlin/ATest.kt", '    @Suppress("UNCHECKED_CAST")')))) == 1
