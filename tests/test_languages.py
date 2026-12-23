"""One table says what a test, a function and a skipped test look like in each language."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import languages
from languages import (
    DART, GO, JAVA, JAVASCRIPT, KOTLIN, PYTHON, RUST, SCALA, SQL, SWIFT,
    count_tests, function_lengths, function_name, is_named_test_file, is_test_path, language_for,
    read_code, suggested_commands, defined_tests,
)

RUST_SOURCE = '''\
pub fn total_cents(items: &[Item]) -> u64 {
    items.iter().map(|item| item.cents).sum()
}

pub(crate) async fn fetch_rate(code: &str) -> Result<f64, Error> {
    client().get(code).await
}

#[cfg(test)]
mod tests {
    use super::*;

    fn two_items() -> Vec<Item> {
        vec![Item { cents: 250 }, Item { cents: 199 }]
    }

    #[test]
    fn total_cents_adds_every_item() {
        assert_eq!(total_cents(&two_items()), 449);
    }

    #[tokio::test]
    async fn fetch_rate_fails_for_an_unknown_code() {
        assert!(fetch_rate("ZZZ").await.is_err());
    }

    #[test]
    #[ignore]
    fn slow_one() {}
}
'''

GO_TEST = '''\
package invoice

import "testing"

func TestTotalAddsEveryLine(t *testing.T) {
	if got := Total([]Line{{Cents: 250}, {Cents: 199}}); got != 449 {
		t.Fatalf("got %d", got)
	}
}

func BenchmarkTotal(b *testing.B) {}

func helper(t *testing.T) {}
'''

JAVA_TEST = '''\
class InvoiceTest {
    @Test
    void totalAddsEveryLine() {
        assertEquals(449, new Invoice(250, 199).total());
    }

    @ParameterizedTest
    @ValueSource(ints = {0, -1})
    public void rejectsBadQuantity(int quantity) {
        assertThrows(IllegalArgumentException.class, () -> new Line(quantity));
    }

    private Invoice sample() { return new Invoice(1); }
}
'''

KOTLIN_TEST = '''\
class InvoiceTest {
    @Test
    fun `total adds every line`() {
        assertEquals(449, Invoice(250, 199).total())
    }

    @Test
    fun rejectsBadQuantity() {
        assertFailsWith<IllegalArgumentException> { Line(0) }
    }
}

class InvoiceSpec : StringSpec({
    "an empty invoice totals zero" {
        Invoice().total() shouldBe 0
    }
    test("a refund is negative") { }
})
'''

TS_TEST = '''\
import { describe, it, expect, test } from "vitest";

describe("total", () => {
  it("adds every line", () => {
    expect(total([250, 199])).toBe(449);
  });
  test.each([[0], [-1]])("rejects quantity %i", (quantity) => {});
  it.skip('is slow', () => {});
});
'''

SCALA_TEST = '''\
class InvoiceSpec extends AnyFlatSpec with Matchers {
  "An invoice" should "add every line" in {
    Invoice(250, 199).total shouldBe 449
  }
  it should "reject a bad quantity" in {
    an[IllegalArgumentException] should be thrownBy Line(0)
  }
}
class InvoiceSuite extends AnyFunSuite {
  test("an empty invoice totals zero") { assert(Invoice().total == 0) }
}
'''

SWIFT_TEST = '''\
final class InvoiceTests: XCTestCase {
    func testTotalAddsEveryLine() {
        XCTAssertEqual(Invoice(lines: [250, 199]).total, 449)
    }
    func makeInvoice() -> Invoice { Invoice(lines: []) }
}

@Test
func refundIsNegative() {
    #expect(Invoice.refund(100).total == -100)
}
'''

DART_TEST = '''\
void main() {
  test('total adds every line', () {
    expect(total([250, 199]), 449);
  });
  testWidgets("shows the total", (tester) async {});
}
'''

PGTAP_TEST = '''\
BEGIN;
SELECT plan(2);
SELECT has_table('invoices');
SELECT is(invoice_total(42), 449, 'total adds every line');
SELECT * FROM finish();
ROLLBACK;
'''


class TestLanguageFor:
    @pytest.mark.parametrize("path,name", [
        ("src/lib.rs", "rust"), ("cmd/main.go", "go"), ("src/main/java/App.java", "java"),
        ("app/Main.kt", "kotlin"), ("build.gradle.kts", "kotlin"), ("src/Total.tsx", "javascript"),
        ("src/Cart.vue", "javascript"), ("src/Cart.svelte", "javascript"), ("src/pages/index.astro", "javascript"),
        ("lib/cart.dart", "dart"), ("Sources/App/Cart.swift", "swift"), ("jobs/Load.scala", "scala"),
        ("models/orders.sql", "sql"), ("notebooks/etl.ipynb", "python"), ("jobs/etl.py", "python"),
        ("SRC/LIB.RS", "rust"),
    ])
    def test_a_file_is_known_by_its_suffix(self, path, name):
        assert language_for(path).name == name

    @pytest.mark.parametrize("path", ["README.md", "Cargo.toml", "styles/app.css", "Makefile", "schema.graphql"])
    def test_a_file_the_table_has_no_rules_for_has_no_language(self, path):
        assert language_for(path) is None

    def test_query_languages_count_as_source_files(self):
        assert {".cypher", ".kql", ".graphql", ".sql", ".rs", ".kt", ".dart", ".ipynb"} <= languages.SOURCE_SUFFIXES


class TestIsTestPath:
    @pytest.mark.parametrize("path", [
        "tests/test_cart.py", "cart_test.py", "notebooks/test_etl.ipynb",
        "src/cart.test.ts", "src/Cart.spec.tsx", "src/__tests__/cart.js", "e2e/checkout.ts", "cypress/e2e/cart.cy.js",
        "invoice/total_test.go",
        "tests/api.rs", "crates/core/tests/rounding.rs",
        "src/test/java/com/shop/InvoiceTest.java", "src/test/java/com/shop/Fixtures.java", "InvoiceIT.java",
        "app/src/androidTest/java/CartScreenTest.kt", "src/commonTest/kotlin/TotalTest.kt",
        "src/test/scala/InvoiceSpec.scala", "InvoiceSuite.scala",
        "Tests/ShopTests/InvoiceTests.swift", "ShopUITests/CartTests.swift",
        "test/cart_test.dart", "integration_test/app_test.dart",
        "tests/assert_total_is_positive.sql", "db/test_invoice_total.sql",
    ])
    def test_test_files_are_recognised(self, path):
        assert is_test_path(path) is True

    @pytest.mark.parametrize("path", [
        "src/cart.py", "src/contest.py", "src/latest.ts", "src/lib.rs", "src/main/java/com/shop/Invoice.java",
        "src/main/kotlin/Attestation.kt", "lib/cart.dart", "Sources/Shop/Invoice.swift", "models/orders.sql",
        "invoice/total.go", "src/protest/handler.go",
    ])
    def test_source_files_are_not_tests(self, path):
        assert is_test_path(path) is False

    def test_a_helper_in_a_test_folder_is_a_test_path_but_not_a_named_test_file(self):
        assert is_test_path("tests/helpers.py") and not is_named_test_file("tests/helpers.py")
        assert is_test_path("src/test/java/Fixtures.java") and is_named_test_file("src/test/java/Fixtures.java")
        assert is_named_test_file("invoice/total_test.go") and not is_named_test_file("invoice/total.go")


class TestTestNames:
    def test_rust_tests_are_the_functions_under_a_test_attribute(self):
        names = defined_tests(RUST, RUST_SOURCE.splitlines())
        assert names == ["total_cents_adds_every_item", "fetch_rate_fails_for_an_unknown_code", "slow_one"]

    def test_go_tests_are_the_test_and_benchmark_functions(self):
        assert defined_tests(GO, GO_TEST.splitlines()) == ["TestTotalAddsEveryLine", "BenchmarkTotal"]

    def test_java_tests_need_no_public_and_may_carry_more_annotations(self):
        assert defined_tests(JAVA, JAVA_TEST.splitlines()) == ["totalAddsEveryLine", "rejectsBadQuantity"]

    def test_kotlin_tests_may_be_named_in_backticks_or_strings(self):
        assert defined_tests(KOTLIN, KOTLIN_TEST.splitlines()) == [
            "total adds every line", "rejectsBadQuantity", "an empty invoice totals zero", "a refund is negative"]

    def test_javascript_tests_are_it_and_test_calls(self):
        assert defined_tests(JAVASCRIPT, TS_TEST.splitlines()) == ["adds every line", "is slow"]

    def test_scala_tests_in_flat_spec_and_fun_suite(self):
        assert defined_tests(SCALA, SCALA_TEST.splitlines()) == [
            "add every line", "reject a bad quantity", "an empty invoice totals zero"]

    def test_swift_tests_in_xctest_and_swift_testing(self):
        assert defined_tests(SWIFT, SWIFT_TEST.splitlines()) == ["testTotalAddsEveryLine", "refundIsNegative"]

    def test_dart_tests(self):
        assert defined_tests(DART, DART_TEST.splitlines()) == ["total adds every line", "shows the total"]

    def test_pgtap_assertions_are_tests(self):
        assert defined_tests(SQL, PGTAP_TEST.splitlines()) == ["has_table", "is"]

    def test_python_tests_and_nutter_assertions(self):
        lines = ["def test_total():", "    async def test_later(self):", "def assertion_row_count(self):", "def helper():"]
        assert defined_tests(PYTHON, lines) == ["test_total", "test_later", "assertion_row_count"]

    def test_three_cases_of_one_rust_test_count_three_times(self):
        lines = ["#[test_case(1)]", "#[test_case(2)]", "#[test_case(3)]", "fn doubles(n: u32) {}"]
        assert len(defined_tests(RUST, lines)) == 3


class TestCountTests:
    def test_rust_inline_tests_count_in_a_source_file(self):
        assert count_tests(RUST, RUST_SOURCE, in_test_file=False) == 3

    def test_a_rust_source_file_without_a_test_module_has_none(self):
        assert count_tests(RUST, "pub fn total() -> u64 { 0 }\n", in_test_file=False) == 0

    def test_a_test_attribute_above_the_test_module_does_not_count_for_source(self):
        # only what follows #[cfg(test)] is the file's test part
        assert count_tests(RUST, "// #[test]\nfn x() {}\n", in_test_file=False) == 0

    def test_go_source_never_holds_tests(self):
        assert count_tests(GO, GO_TEST, in_test_file=False) == 0
        assert count_tests(GO, GO_TEST, in_test_file=True) == 2

    def test_a_dbt_test_query_is_one_test(self):
        assert count_tests(SQL, "select * from {{ ref('orders') }} where total < 0\n", in_test_file=True) == 1
        assert count_tests(SQL, "  \n", in_test_file=True) == 0
        assert count_tests(SQL, PGTAP_TEST, in_test_file=True) == 2


class TestFunctionName:
    @pytest.mark.parametrize("language,line,name", [
        (RUST, "pub fn total_cents(items: &[Item]) -> u64 {", "total_cents"),
        (RUST, "    pub(crate) async fn fetch_rate(code: &str) -> Result<f64, Error> {", "fetch_rate"),
        (RUST, "    const unsafe fn raw<T>(p: *const T) -> T {", "raw"),
        (GO, "func Total(lines []Line) int {", "Total"),
        (GO, "func (i *Invoice) Total() int {", "Total"),
        (GO, "func Map[T any](xs []T) []T {", "Map"),
        (JAVA, "    public static BigDecimal total(List<Line> lines) {", "total"),
        (JAVA, "    private Map<String, List<Line>> byCustomer() {", "byCustomer"),
        (KOTLIN, "    suspend fun fetchRate(code: String): Double {", "fetchRate"),
        (KOTLIN, "fun List<Line>.total(): Int = sumOf { it.cents }", "total"),
        (KOTLIN, "    override fun toString() = name", "toString"),
        (JAVASCRIPT, "export async function fetchRate(code) {", "fetchRate"),
        (JAVASCRIPT, "export const total = (lines: Line[]): number => lines.reduce(add, 0);", "total"),
        (JAVASCRIPT, "const Cart = ({ lines }) => {", "Cart"),
        (JAVASCRIPT, "function* walk(tree) {", "walk"),
        (SCALA, "  def total(lines: Seq[Line]): Int = lines.map(_.cents).sum", "total"),
        (SCALA, "  private[shop] def rate: Double = 1.0", "rate"),
        (SWIFT, "    public func total(of lines: [Line]) -> Int {", "total"),
        (SWIFT, "    @discardableResult mutating func add(_ line: Line) -> Int {", "add"),
        (DART, "  Future<int> total(List<int> lines) async {", "total"),
        (DART, "int cents(String text) => int.parse(text);", "cents"),
        (SQL, "CREATE OR REPLACE FUNCTION billing.invoice_total(id bigint) RETURNS bigint AS $$", "invoice_total"),
        (SQL, "create procedure dbo.[CloseMonth] @month int as", "CloseMonth"),
        (SQL, "{% macro cents_to_dollars(column) %}", "cents_to_dollars"),
        (PYTHON, "    async def fetch_rate(self, code):", "fetch_rate"),
    ])
    def test_the_start_of_a_function_gives_its_name(self, language, line, name):
        assert function_name(language, line) == name

    @pytest.mark.parametrize("language,line", [
        (RUST, "    let total = total_cents(&items);"),
        (GO, "    return Total(lines)"),
        (JAVA, "        return total(lines);"),
        (JAVA, "        if (lines.isEmpty()) {"),
        (JAVA, "    public Invoice(List<Line> lines) {"),
        (KOTLIN, "    val total = lines.total()"),
        (JAVASCRIPT, "  const handle = () => setOpen(true);"),
        (JAVASCRIPT, "const total = lines.reduce(add, 0);"),
        (JAVASCRIPT, "  items.forEach((item) => {"),
        (DART, "    final cents = total(lines);"),
        (DART, "  int total(List<int> lines);"),
        (SQL, "SELECT invoice_total(42);"),
        (SQL, "CREATE TABLE functions (id int);"),
    ])
    def test_a_call_or_other_statement_is_not_a_function(self, language, line):
        assert function_name(language, line) is None


class TestFunctionLengths:
    def test_each_rust_function_is_measured_to_its_closing_brace(self):
        assert function_lengths(RUST, RUST_SOURCE)[:2] == [3, 3]

    def test_braces_inside_strings_and_comments_do_not_count(self):
        code = 'func Render() string {\n\ts := "}{"\n\t// }\n\treturn s\n}\n'
        assert function_lengths(GO, code) == [5]

    def test_a_declaration_without_a_body_is_not_measured(self):
        assert function_lengths(JAVA, "interface Shop {\n    public abstract int total(int a);\n}\n") == []
        assert function_lengths(RUST, "trait Shop {\n    fn total(&self) -> u64;\n}\n") == []

    def test_a_long_function_is_as_long_as_its_lines(self):
        body = "\n".join(f"    let v{n} = {n};" for n in range(40))
        assert function_lengths(RUST, f"fn long() {{\n{body}\n}}\n") == [42]

    def test_languages_without_braces_are_left_to_their_own_measure(self):
        assert function_lengths(PYTHON, "def f():\n    return 1\n") == []
        assert function_lengths(SQL, "CREATE FUNCTION f() RETURNS int AS $$ SELECT 1 $$;") == []


class TestSkipAndSuppression:
    @pytest.mark.parametrize("language,line", [
        (RUST, "    #[ignore]"), (RUST, '    #[ignore = "slow"]'), (GO, '\tt.Skip("flaky")'), (GO, "\tt.Skipf(\"no %s\", x)"),
        (JAVA, "    @Disabled"), (JAVA, '    @Ignore("later")'), (KOTLIN, "    @Disabled"), (KOTLIN, '    xtest("later") {'),
        (JAVASCRIPT, "  it.skip('later', () => {});"), (JAVASCRIPT, "  xit('later', () => {});"),
        (JAVASCRIPT, "  test.todo('later');"), (SCALA, '  ignore("later") {'), (SWIFT, '        throw XCTSkip("later")'),
        (DART, "  test('later', () {}, skip: true);"), (PYTHON, "@pytest.mark.skip"), (PYTHON, "@pytest.mark.xfail"),
    ])
    def test_a_switched_off_test_is_seen(self, language, line):
        assert language.skip.search(line)

    @pytest.mark.parametrize("language,line", [
        (RUST, "    fn ignore_case() {}"), (GO, "\tskipped := t.Name()"), (JAVA, "    void disabledUsersCannotLogIn() {"),
        (JAVASCRIPT, "  it('skips blank lines', () => {});"), (DART, "  test('skip: nothing', () {});"),
    ])
    def test_a_test_about_skipping_is_not_a_skipped_test(self, language, line):
        assert not language.skip.search(line)

    @pytest.mark.parametrize("line", [
        "x = compute()  # no" "qa: E501", "// eslint-disable-next-line no-console", "  // @ts-ignore",
        "\tresult, _ := run() //nolint:errcheck", "#[allow(clippy::unwrap_used)]", '@SuppressWarnings("unchecked")',
        '@Suppress("UNCHECKED_CAST")', "// swiftlint:disable force_cast", "// ignore: avoid_print",
        "// scalastyle:off",
    ])
    def test_a_lint_check_switched_off_is_seen_in_every_spelling(self, line):
        assert languages.SUPPRESSION.search(line)

    @pytest.mark.parametrize("line", [
        "#[allow(dead_code)]", "// @ts-expect-error: wrong type on purpose", "let ignore = true;",
        'print("# noqa")', "// nolinting is discouraged",
    ])
    def test_ordinary_lines_are_not_suppressions(self, line):
        assert not languages.SUPPRESSION.search(line)


class TestReadCode:
    def test_a_notebook_gives_its_code_cells_without_magic_lines(self, tmp_path):
        notebook = {"cells": [
            {"cell_type": "markdown", "source": ["# def not_code():"]},
            {"cell_type": "code", "source": ["%pip install chispa\n", "def test_rows():\n", "    assert count() == 3\n"]},
            {"cell_type": "code", "source": "!ls\ndef helper():\n    return 1\n"},
        ]}
        path = tmp_path / "test_etl.ipynb"
        path.write_text(json.dumps(notebook), encoding="utf-8")

        code = read_code(path)

        assert "not_code" not in code and "%pip" not in code and "!ls" not in code
        assert count_tests(PYTHON, code, in_test_file=True) == 1
        compile(code, "notebook", "exec")

    def test_a_broken_notebook_or_a_binary_file_gives_nothing(self, tmp_path):
        (tmp_path / "bad.ipynb").write_text("{not json", encoding="utf-8")
        (tmp_path / "blob.rs").write_bytes(b"\xff\xfe\x00")
        assert read_code(tmp_path / "bad.ipynb") is None
        assert read_code(tmp_path / "blob.rs") is None
        assert read_code(tmp_path / "missing.rs") is None

    def test_a_databricks_source_notebook_is_plain_python(self, tmp_path):
        path = tmp_path / "test_etl.py"
        path.write_text("# Databricks notebook source\n# MAGIC %sql\n# COMMAND ----------\ndef test_rows():\n    pass\n")
        assert count_tests(PYTHON, read_code(path), in_test_file=True) == 1


class TestSuggestedCommands:
    @pytest.mark.parametrize("marker,kind,test_command", [
        ("Cargo.toml", "Rust", "cargo test"), ("go.mod", "Go", "go test ./..."), ("pom.xml", "Java (Maven)", "mvn -q test"),
        ("build.gradle.kts", "Kotlin or Java (Gradle)", "gradle test"), ("pubspec.yaml", "Dart or Flutter", "dart test"),
        ("dbt_project.yml", "dbt", "dbt test"), ("databricks.yml", "Databricks bundle", "python3 -m pytest -q"),
        ("package.json", "JavaScript or TypeScript", "npm test"),
    ])
    def test_the_project_file_says_what_to_run(self, tmp_path, marker, kind, test_command):
        (tmp_path / marker).write_text("")
        assert suggested_commands(tmp_path)[:2] == (kind, test_command)

    def test_a_folder_with_no_project_file_gets_no_suggestion(self, tmp_path):
        assert suggested_commands(tmp_path) is None

    def test_a_rust_project_with_a_package_json_for_tooling_is_still_rust(self, tmp_path):
        (tmp_path / "Cargo.toml").write_text("")
        (tmp_path / "package.json").write_text("{}")
        assert suggested_commands(tmp_path)[0] == "Rust"


class TestSourceFilesThatOnlyLookLikeTests:
    @pytest.mark.parametrize("path", [
        "src/latest/Foo.java", "src/contest/Main.kt", "src/attestation/Sign.scala", "src/main/java/Testimonial.java",
        "src/main/kotlin/TestimonialService.kt", "src/main/java/UNIT.java", "src/specs/model.py", "specs/api.py",
        "lib/playwright/driver.py", "ABTests/experiment.py", "LabTests/models.py", "Sources/SplitTests/Engine.swift",
        "src/testing/util.py", "app/contest.py", "latest/a.py", "Requests/a.py",
    ])
    def test_they_are_source_files(self, path):
        assert is_test_path(path) is False

    @pytest.mark.parametrize("path", [
        "src/test/java/Fixtures.java", "src/integrationTest/java/A.java", "app/src/androidTest/kotlin/A.kt",
        "shared/src/commonTest/kotlin/A.kt", "src/testFixtures/java/A.java", "TestInvoice.java", "InvoiceIT.java",
        "InvoiceTests.kt", "Tests/ShopTests/Helpers.swift", "ShopTests/CartTests.swift", "ShopUITests/Flow.swift",
        "e2e/login.ts", "cypress/support/commands.js", "integration_test/app.dart", "spec/cart.js",
    ])
    def test_real_test_places_still_are_tests(self, path):
        assert is_test_path(path) is True


class TestOddFilesDoNotCrash:
    @pytest.mark.parametrize("text", [
        '{"cells": null}', '{"cells": 5}', '{"cells":[{"cell_type":"code","source":[1,2]}]}', "[" * 100000, "[]", "7",
    ])
    def test_a_broken_notebook_reads_as_no_code(self, tmp_path, text):
        path = tmp_path / "etl.ipynb"
        path.write_text(text)

        assert read_code(path) is None

    def test_a_cell_with_no_source_adds_nothing(self, tmp_path):
        path = tmp_path / "etl.ipynb"
        path.write_text('{"cells":[{"cell_type":"code","source":null},{"cell_type":"code","source":"x = 1"}]}')

        assert read_code(path) == "\nx = 1\n"

    def test_a_very_long_line_is_not_searched(self):
        import time
        line = "public static " * 20000 + "int total() {"
        started = time.time()

        assert function_name(JAVA, line) is None and defined_tests(JAVA, ["@Test", line]) == [""]
        assert time.time() - started < 1


class TestSkipsAndLengths:
    @pytest.mark.parametrize("line", ['  "total" should "add" ignore {', "    pending", '  ignore("adds") {', "  it(\"adds\") (pending)"])
    def test_scala_tests_switched_off(self, line):
        assert SCALA.skip.search(line)

    @pytest.mark.parametrize("line", ["// still pending review", "val pendingOrders = 3", 'log("pending")'])
    def test_the_word_pending_elsewhere_is_not_a_skip(self, line):
        assert SCALA.skip.search(line) is None

    def test_go_benchmarks_and_playwright_fixme_are_skips(self):
        assert GO.skip.search("\tb.Skip(\"slow\")") and JAVASCRIPT.skip.search("test.fixme('x', async () => {")

    def test_a_one_line_function_is_not_given_the_next_functions_body(self):
        body = "".join(f"    val v{n} = {n}\n" for n in range(40))
        kotlin = "fun small(a: Int) = a + 1\n\nfun big(a: Int): Int {\n" + body + "    return a\n}\n"

        assert function_lengths(KOTLIN, kotlin) == [43]

    @pytest.mark.parametrize("line,name", [
        ("  private total(a: number): number {", "total"), ("  public async save(x) {", "save"),
        ("  protected static build(): Cart {", "build"),
    ])
    def test_typescript_methods_with_an_access_word_are_functions(self, line, name):
        assert function_name(JAVASCRIPT, line) == name


class TestSuggestionsMatchWhatTheGateRuns:
    def test_a_maven_wrapper_is_used_when_it_can_run(self, tmp_path):
        (tmp_path / "pom.xml").write_text("")
        (tmp_path / "mvnw").write_text("")
        (tmp_path / "mvnw").chmod(0o755)

        assert suggested_commands(tmp_path)[1:] == ("./mvnw -q test", "./mvnw -q -DskipTests verify")

    def test_gradle_without_a_wrapper_is_plain_gradle(self, tmp_path):
        (tmp_path / "build.gradle").write_text("")

        assert suggested_commands(tmp_path)[1:] == ("gradle test", "gradle check -x test")

    def test_a_dart_project_that_is_not_flutter_gets_dart_test(self, tmp_path):
        (tmp_path / "pubspec.yaml").write_text("name: shop\n")
        assert suggested_commands(tmp_path)[1] == "dart test"
        (tmp_path / "pubspec.yaml").write_text("name: shop\ndependencies:\n  flutter:\n    sdk: flutter\n")
        assert suggested_commands(tmp_path)[1] == "flutter test"

    def test_python_beside_javascript_is_python_as_the_gate_runs_it(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text("")
        (tmp_path / "package.json").write_text("{}")

        assert suggested_commands(tmp_path)[0] == "Python"
