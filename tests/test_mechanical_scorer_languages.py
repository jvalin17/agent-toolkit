"""The scorer judges a project in any supported language, not only Python."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "tests"))

import mechanical_scorer as ms
from test_languages import DART_TEST, GO_TEST, JAVA_TEST, KOTLIN_TEST, PGTAP_TEST, RUST_SOURCE, SCALA_TEST, SWIFT_TEST, TS_TEST


def project(tmp_path, files):
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


RUST_INTEGRATION = '#[test]\nfn api_returns_the_total() {\n    assert_eq!(shop::total_cents(&[]), 0);\n}\n'


class TestTestsAreFoundInEachLanguage:
    def test_a_rust_project_counts_inline_and_integration_tests(self, tmp_path):
        result = ms.check_test_quality(project(tmp_path, {
            "Cargo.toml": "[package]\nname = \"shop\"\n",
            "src/lib.rs": RUST_SOURCE,
            "tests/api.rs": RUST_INTEGRATION,
        }))

        assert (result["test_count"], result["test_files"], result["source_files"]) == (4, 2, 1)
        assert result["languages"] == ["rust"]
        # 50 for having tests + 35 (density, capped) + 0 (fewer than five tests)
        assert result["score"] == 85

    def test_a_rust_project_is_no_longer_scored_as_untested(self, tmp_path):
        scores = ms.score_codebase(project(tmp_path, {"src/lib.rs": RUST_SOURCE}))

        assert scores["test_quality"] > 0 and scores["completeness"] == ms.COMPLETENESS_WITH_TESTS

    def test_rust_code_with_no_tests_scores_zero_for_tests(self, tmp_path):
        result = ms.check_test_quality(project(tmp_path, {"src/lib.rs": "pub fn total() -> u64 { 0 }\n"}))

        assert (result["score"], result["test_count"], result["source_files"]) == (0, 0, 1)

    @pytest.mark.parametrize("files,tests,language", [
        ({"invoice/total.go": "package invoice\n\nfunc Total() int { return 0 }\n", "invoice/total_test.go": GO_TEST}, 2, "go"),
        ({"src/main/java/shop/Invoice.java": "public class Invoice {}\n",
          "src/test/java/shop/InvoiceTest.java": JAVA_TEST}, 2, "java"),
        ({"src/main/kotlin/Invoice.kt": "class Invoice\n", "src/test/kotlin/InvoiceTest.kt": KOTLIN_TEST}, 4, "kotlin"),
        ({"src/total.ts": "export const total = () => 0;\n", "src/total.test.ts": TS_TEST}, 2, "javascript"),
        ({"src/Cart.vue": "<script setup>\nconst n = 1\n</script>\n", "src/__tests__/Cart.spec.ts": TS_TEST}, 2, "javascript"),
        ({"src/main/scala/Invoice.scala": "case class Invoice()\n", "src/test/scala/InvoiceSpec.scala": SCALA_TEST}, 3, "scala"),
        ({"Sources/Shop/Invoice.swift": "struct Invoice {}\n", "Tests/ShopTests/InvoiceTests.swift": SWIFT_TEST}, 2, "swift"),
        ({"lib/cart.dart": "int total() => 0;\n", "test/cart_test.dart": DART_TEST}, 2, "dart"),
        ({"db/invoice_total.sql": "CREATE FUNCTION invoice_total(id bigint) RETURNS bigint AS $$ SELECT 1 $$;\n",
          "db/tests/invoice_total.sql": PGTAP_TEST}, 2, "sql"),
    ])
    def test_tests_are_counted(self, tmp_path, files, tests, language):
        result = ms.check_test_quality(project(tmp_path, files))

        assert (result["test_count"], result["test_files"], result["source_files"]) == (tests, 1, 1)
        assert result["languages"] == [language] and result["score"] >= ms.TEST_BASE_SCORE

    def test_each_dbt_test_query_is_one_test(self, tmp_path):
        result = ms.check_test_quality(project(tmp_path, {
            "models/orders.sql": "select * from raw.orders\n",
            "tests/assert_total_is_positive.sql": "select * from {{ ref('orders') }} where total < 0\n",
            "tests/assert_no_orphans.sql": "select * from {{ ref('orders') }} where customer_id is null\n",
        }))

        assert (result["test_count"], result["test_files"], result["source_files"]) == (2, 2, 1)

    def test_a_databricks_project_counts_notebook_and_file_tests(self, tmp_path):
        notebook = {"cells": [{"cell_type": "code", "source": ["%run ./etl\n", "def test_rows():\n", "    assert rows() == 3\n"]}]}
        result = ms.check_test_quality(project(tmp_path, {
            "databricks.yml": "bundle:\n  name: etl\n",
            "src/etl.py": "# Databricks notebook source\ndef rows():\n    return 3\n",
            "src/load.sql": "-- Databricks notebook source\nSELECT 1\n",
            "tests/test_etl.ipynb": json.dumps(notebook),
            "tests/test_load.py": "def test_load():\n    assert True is not False\n",
        }))

        assert (result["test_count"], result["test_files"], result["source_files"]) == (2, 2, 2)
        assert result["languages"] == ["python", "sql"]

    def test_a_python_service_with_a_typescript_front_end_counts_both(self, tmp_path):
        result = ms.check_test_quality(project(tmp_path, {
            "api/app.py": "def greet():\n    return 'hi'\n",
            "api/tests/test_app.py": "def test_greet():\n    assert greet() == 'hi'\n",
            "web/src/total.ts": "export const total = () => 0;\n",
            "web/src/total.test.ts": TS_TEST,
        }))

        assert (result["test_count"], result["source_files"]) == (3, 2)
        assert result["languages"] == ["javascript", "python"]

    def test_third_party_and_generated_folders_are_not_the_projects_code(self, tmp_path):
        result = ms.check_test_quality(project(tmp_path, {
            "src/lib.rs": "pub fn total() -> u64 { 0 }\n",
            "target/debug/build/gen.rs": RUST_INTEGRATION,
            "node_modules/pkg/index.test.js": TS_TEST,
            "vendor/dep/dep_test.go": GO_TEST,
            ".venv/lib/test_x.py": "def test_x():\n    pass\n",
        }))

        assert (result["test_count"], result["source_files"]) == (0, 1)


class TestQualityAndSecurityInEachLanguage:
    def test_a_long_rust_function_costs_code_quality_points(self, tmp_path):
        body = "\n".join(f"    let v{n} = {n};" for n in range(40))
        result = ms.check_code_quality(project(tmp_path, {"src/lib.rs": f"pub fn long() {{\n{body}\n}}\n"}))

        assert result["long_functions"] == 1 and result["score"] == 100 - ms.PENALTY_PER_LONG_FUNCTION

    def test_a_very_long_go_function_costs_efficiency_points(self, tmp_path):
        body = "\n".join(f"\tv{n} := {n}" for n in range(60))
        result = ms.check_efficiency(project(tmp_path, {"main.go": f"func long() {{\n{body}\n}}\n"}))

        assert result["very_long_functions"] == 1 and result["score"] == 100 - ms.PENALTY_PER_VERY_LONG_FUNCTION

    @pytest.mark.parametrize("name,code", [
        ("src/Load.java", "class Load {\n    public void run() {\n        try { read(); } catch (IOException e) {}\n    }\n}\n"),
        ("src/load.ts", "export function run() {\n  try { read(); } catch {}\n}\n"),
        ("src/Load.kt", "fun run() {\n    try { read() } catch (e: Exception) {\n    }\n}\n"),
    ])
    def test_an_error_caught_and_dropped_counts_like_a_bare_except(self, tmp_path, name, code):
        result = ms.check_code_quality(project(tmp_path, {name: code}))

        assert result["bare_excepts"] == 1 and result["score"] == 100 - ms.PENALTY_PER_BARE_EXCEPT

    def test_a_catch_that_handles_the_error_is_fine(self, tmp_path):
        code = "export function run() {\n  try { read(); } catch (error) {\n    log(error);\n  }\n}\n"
        assert ms.check_code_quality(project(tmp_path, {"src/load.ts": code}))["bare_excepts"] == 0

    @pytest.mark.parametrize("name,code", [
        ("main.go", 'func key() string {\n\tpassword := "hunter2-live"\n\treturn password\n}\n'),
        ("src/Config.kt", 'val apiKey: String = "sk-live-9f8e7d"\n'),
        ("src/config.rs", 'const TOKEN: &str = "ghp_abcdef123456";\n'),
        ("src/config.ts", 'export const authToken = "eyJhbGciOi";\n'),
    ])
    def test_a_secret_written_into_the_code_is_found(self, tmp_path, name, code):
        result = ms.check_security(project(tmp_path, {name: code}))

        assert result["hardcoded_secrets"] == 1 and result["score"] == 100 - ms.PENALTY_PER_HARDCODED_SECRET

    def test_a_secret_read_from_the_environment_is_fine(self, tmp_path):
        files = {"main.go": 'func key() string {\n\ttoken := os.Getenv("TOKEN")\n\treturn token\n}\n',
                 "src/config.ts": "export const token = process.env.TOKEN;\n"}
        assert ms.check_security(project(tmp_path, files))["hardcoded_secrets"] == 0

    @pytest.mark.parametrize("name,code", [
        ("main.go", 'func run(c string) {\n\texec.Command("sh", "-c", c).Run()\n}\n'),
        ("src/main.rs", 'fn run(c: &str) {\n    Command::new("sh").arg("-c").arg(c).status();\n}\n'),
        ("src/Run.java", "class Run {\n    void run(String c) throws Exception {\n        Runtime.getRuntime().exec(c);\n    }\n}\n"),
        ("src/run.ts", "export function run(c: string) {\n  execSync(`ls ${c}`);\n}\n"),
    ])
    def test_a_shell_given_a_built_command_counts_like_shell_true(self, tmp_path, name, code):
        result = ms.check_security(project(tmp_path, {name: code}))

        assert result["shell_true_count"] == 1 and result["score"] == 100 - ms.PENALTY_PER_SHELL_TRUE

    @pytest.mark.parametrize("name,code", [
        ("tests/api.rs", "#[test]\nfn works() {\n    assert!(true);\n}\n"),
        ("src/test/java/ATest.java", "class ATest {\n    @Test\n    void works() {\n        assertTrue(true);\n    }\n}\n"),
        ("a_test.go", "func TestWorks(t *testing.T) {\n\tassert.NotNil(t, New())\n}\n"),
        ("Tests/ATests.swift", "class ATests: XCTestCase {\n    func testWorks() {\n        XCTAssertNotNil(make())\n    }\n}\n"),
    ])
    def test_an_assertion_that_checks_next_to_nothing_costs_points(self, tmp_path, name, code):
        assert ms.check_test_quality(project(tmp_path, {name: code}))["sloppy_assertions"] == 1

    def test_secrets_and_shells_in_test_files_are_not_counted(self, tmp_path):
        files = {"a_test.go": 'func TestKey(t *testing.T) {\n\tpassword := "hunter2-live"\n\texec.Command("sh", "-c", password)\n}\n'}
        result = ms.check_security(project(tmp_path, files))

        assert (result["hardcoded_secrets"], result["shell_true_count"]) == (0, 0)


def test_a_broken_notebook_does_not_stop_the_scorer(tmp_path):
    import mechanical_scorer as scorer

    (tmp_path / "etl.ipynb").write_text('{"cells": null}')
    (tmp_path / "deep.ipynb").write_text("[" * 100000)
    (tmp_path / "app.py").write_text("def total(items):\n    return sum(items)\n")

    for check in (scorer.check_code_quality, scorer.check_security, scorer.check_test_quality, scorer.check_efficiency):
        assert isinstance(check(tmp_path)["score"], int)


def test_code_in_a_specs_folder_is_scored_as_source(tmp_path):
    import mechanical_scorer as scorer

    (tmp_path / "app" / "specs").mkdir(parents=True)
    (tmp_path / "app" / "specs" / "model.py").write_text(
        "import subprocess\npassword = 'hunter2hunter2'\nsubprocess.run('ls ' + name, shell=True)\n")

    result = scorer.check_security(tmp_path)

    assert (result["shell_true_count"], result["hardcoded_secrets"]) == (1, 1)
