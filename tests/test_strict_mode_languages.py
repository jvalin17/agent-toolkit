"""Strict mode recognises each language's test files, test commands and failures."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

from finalize_precommit import _changed_source_files
from strict_mode import is_test_command, is_test_failure, is_test_file


@pytest.mark.parametrize("path", [
    "/home/ana/shop/src/test/java/com/shop/InvoiceTest.java", "/home/ana/shop/invoice/total_test.go",
    "/home/ana/shop/crates/core/tests/api.rs", "/home/ana/shop/Tests/ShopTests/InvoiceTests.swift",
    "/home/ana/shop/test/cart_test.dart", "/home/ana/shop/app/src/androidTest/kotlin/CartTest.kt",
    "/home/ana/shop/src/Cart.spec.tsx", "/home/ana/shop/tests/test_cart.py", "src\\test\\java\\InvoiceTest.java",
])
def test_test_files_in_each_language_are_test_files(path):
    assert is_test_file(path) is True


@pytest.mark.parametrize("path", [
    "/home/ana/shop/src/main/java/com/shop/Invoice.java", "/home/ana/shop/invoice/total.go",
    "/home/ana/shop/src/lib.rs", "/home/ana/shop/lib/cart.dart", "/home/ana/shop/src/Cart.tsx", "",
])
def test_source_files_are_not(path):
    assert is_test_file(path) is False


@pytest.mark.parametrize("command", [
    "cargo test", "cargo nextest run", "go test ./...", "mvn -q test", "./mvnw verify", "./gradlew test",
    "./gradlew :app:connectedAndroidTest", "gradle check", "flutter test", "dart test", "swift test", "sbt test",
    "dbt test --select orders", "dbt build", "pnpm test", "bun test", "deno test", "npx playwright test",
    "npx cypress run", "npm run test", "python3 -m pytest -q", "xcodebuild -scheme Shop test",
])
def test_each_languages_test_command_is_a_test_run(command):
    assert is_test_command(command) is True


@pytest.mark.parametrize("command", [
    "cargo build", "go build ./...", "mvn -q package -DskipTests", "./gradlew assemble", "flutter run", "dbt run",
    "npm run build", "git commit -m 'add test for gradle'", "",
])
def test_builds_and_other_commands_are_not(command):
    assert is_test_command(command) is False


@pytest.mark.parametrize("output", [
    "--- FAIL: TestTotal (0.00s)\n    total_test.go:9: got 3\nFAIL\nFAIL\tshop/invoice\t0.2s",
    "thread 'tests::adds_items' panicked at src/lib.rs:20:9:\nassertion `left == right` failed",
    "test result: FAILED. 3 passed; 1 failed; 0 ignored",
    "[ERROR] Tests run: 12, Failures: 1, Errors: 0, Skipped: 0",
    "BUILD FAILED in 4s\n> There were failing tests.",
    "00:02 +3 -1: Some tests failed.",
    "FAILED tests/test_cart.py::test_total - AssertionError",
])
def test_each_runners_failure_output_is_a_failure(output):
    assert is_test_failure(output) is True


@pytest.mark.parametrize("output", [
    "ok  \tshop/invoice\t0.2s", "test result: ok. 4 passed; 0 failed; 0 ignored",
    "[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS",
    "00:02 +4: All tests passed!", "4 passed in 0.10s", "",
])
def test_a_passing_run_is_not(output):
    assert is_test_failure(output) is False


def test_changed_source_files_leaves_out_each_languages_tests_and_reads_paths_whole():
    def header(path):
        return f"diff --git a/{path} b/{path}\n"

    diff = "".join(header(path) for path in [
        "lib/cart.dart", "test/cart_test.dart", "src/main/java/Invoice.java", "src/test/java/InvoiceTest.java",
        "invoice/total.go", "invoice/total_test.go", "crates/core/src/lib.rs", "crates/core/tests/api.rs",
    ])

    assert _changed_source_files(diff) == [
        "lib/cart.dart", "src/main/java/Invoice.java", "invoice/total.go", "crates/core/src/lib.rs"]


@pytest.mark.parametrize("above", ["e2e", "cypress", "spec", "ShopTests", "src/latest"])
def test_folders_above_the_project_do_not_make_a_source_file_a_test(tmp_path, monkeypatch, above):
    project = tmp_path / above / "shop"
    (project / "src").mkdir(parents=True)
    monkeypatch.chdir(project)

    assert is_test_file(str(project / "src" / "Invoice.java")) is False
    assert is_test_file(str(project / "src" / "test" / "java" / "InvoiceTest.java")) is True
    assert is_test_file(str(project / "e2e" / "login.ts")) is True
