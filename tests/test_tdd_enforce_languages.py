"""Test-first enforcement finds a file's test wherever its language keeps it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

from tdd_enforce import find_test_file, run_tdd_enforce


def project(tmp_path, *files):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "gates.json").write_text(json.dumps({"mode": "default"}))
    for relative in files:
        default = "#[test]\nfn checks() {}\n" if str(relative).endswith(".rs") else "// test\n"
        relative, content = relative if isinstance(relative, tuple) else (relative, default)
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return tmp_path


def edit(tmp_path, relative, **tool_input):
    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(tmp_path / relative), **tool_input}}
    exit_code, output = run_tdd_enforce(json.dumps(payload), tmp_path)
    assert exit_code == 0
    return json.loads(output)["decision"] if output else "allow"


RUST_WITH_TESTS = "pub fn total() -> u64 { 0 }\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() { assert_eq!(super::total(), 0); }\n}\n"


class TestWhereEachLanguageKeepsItsTests:
    @pytest.mark.parametrize("source,test", [
        ("invoice/total.go", "invoice/total_test.go"),
        ("src/main/java/com/shop/Invoice.java", "src/test/java/com/shop/InvoiceTest.java"),
        ("src/main/java/com/shop/Invoice.java", "src/test/java/com/shop/billing/InvoiceTests.java"),
        ("src/main/java/com/shop/Invoice.java", "src/integrationTest/java/com/shop/InvoiceIT.java"),
        ("app/src/main/kotlin/com/shop/Cart.kt", "app/src/test/kotlin/com/shop/CartTest.kt"),
        ("app/src/main/kotlin/com/shop/CartScreen.kt", "app/src/androidTest/kotlin/com/shop/CartScreenTest.kt"),
        ("shared/src/commonMain/kotlin/Total.kt", "shared/src/commonTest/kotlin/TotalTest.kt"),
        ("src/main/scala/shop/Invoice.scala", "src/test/scala/shop/InvoiceSpec.scala"),
        ("src/components/Cart.tsx", "src/components/Cart.test.tsx"),
        ("src/components/Cart.tsx", "src/components/__tests__/Cart.test.tsx"),
        ("src/components/Cart.vue", "src/components/Cart.spec.ts"),
        ("src/lib/total.ts", "tests/unit/total.test.ts"),
        ("src/routes/Cart.svelte", "src/routes/Cart.test.js"),
        ("Sources/Shop/Invoice.swift", "Tests/ShopTests/InvoiceTests.swift"),
        ("lib/src/cart.dart", "test/src/cart_test.dart"),
        ("lib/widgets/cart_page.dart", "test/cart_page_test.dart"),
        ("crates/core/src/rounding.rs", "crates/core/tests/rounding.rs"),
        ("src/rounding.rs", "tests/rounding_test.rs"),
        ("models/marts/orders.sql", "tests/assert_orders_total_is_positive.sql"),
        ("db/functions/invoice_total.sql", "db/tests/test_invoice_total.sql"),
        ("notebooks/etl.ipynb", "tests/test_etl.py"),
        ("src/etl.py", "tests/test_etl.ipynb"),
    ])
    def test_a_source_file_whose_test_exists_may_be_edited(self, tmp_path, source, test):
        root = project(tmp_path, test)

        assert find_test_file(root / source, root) is True
        assert edit(root, source) == "allow"

    @pytest.mark.parametrize("source,other", [
        ("invoice/total.go", "invoice/tax_test.go"),
        ("src/main/java/com/shop/Invoice.java", "src/test/java/com/shop/CartTest.java"),
        ("app/src/main/kotlin/com/shop/Cart.kt", "app/src/test/kotlin/com/shop/InvoiceTest.kt"),
        ("src/components/Cart.tsx", "src/components/Total.test.tsx"),
        ("Sources/Shop/Invoice.swift", "Tests/ShopTests/CartTests.swift"),
        ("lib/src/cart.dart", "test/src/total_test.dart"),
        ("src/rounding.rs", "tests/api.rs"),
        ("models/marts/orders.sql", "tests/assert_customers_exist.sql"),
        ("src/lib/total.ts", "node_modules/pkg/total.test.ts"),
    ])
    def test_another_files_test_does_not_unlock_this_one(self, tmp_path, source, other):
        root = project(tmp_path, other)

        assert find_test_file(root / source, root) is False
        assert edit(root, source) == "block"


class TestRustKeepsTestsInTheSameFile:
    def test_a_file_that_already_holds_its_tests_may_be_edited(self, tmp_path):
        root = project(tmp_path, ("src/lib.rs", RUST_WITH_TESTS))

        assert edit(root, "src/lib.rs", old_string="0", new_string="1") == "allow"

    def test_a_new_file_written_with_its_tests_is_allowed(self, tmp_path):
        assert edit(project(tmp_path), "src/money.rs", content=RUST_WITH_TESTS) == "allow"

    def test_an_edit_that_adds_the_test_module_is_allowed(self, tmp_path):
        root = project(tmp_path, ("src/lib.rs", "pub fn total() -> u64 { 0 }\n"))

        assert edit(root, "src/lib.rs", old_string="}", new_string="}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}") == "allow"

    def test_edits_given_as_a_list_are_read_too(self, tmp_path):
        root = project(tmp_path, ("src/lib.rs", "pub fn total() -> u64 { 0 }\n"))
        edits = [{"old_string": "0", "new_string": "1"}, {"old_string": "}", "new_string": "}\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}"}]

        assert edit(root, "src/lib.rs", edits=edits) == "allow"

    def test_a_rust_file_with_no_tests_anywhere_is_still_blocked(self, tmp_path):
        root = project(tmp_path, ("src/lib.rs", "pub fn total() -> u64 { 0 }\n"))

        assert edit(root, "src/lib.rs", old_string="0", new_string="1") == "block"
        assert edit(root, "src/new.rs", content="pub fn x() {}\n") == "block"

    def test_the_word_test_in_a_comment_is_not_a_test_module(self, tmp_path):
        root = project(tmp_path, ("src/lib.rs", "// TODO: add #[cfg(test)] later\npub fn total() -> u64 { 0 }\n"))

        assert edit(root, "src/lib.rs", old_string="0", new_string="1") == "block"

    def test_python_gets_no_such_allowance(self, tmp_path):
        text = "def total():\n    return 0\n\ndef test_total():\n    assert total() == 0\n"
        assert edit(project(tmp_path), "src/money.py", content=text) == "block"


class TestTestFilesThemselves:
    @pytest.mark.parametrize("path", [
        "src/test/java/com/shop/Fixtures.java", "app/src/androidTest/kotlin/Robot.kt", "integration_test/app_test.dart",
        "Tests/ShopTests/Helpers.swift", "invoice/total_test.go", "tests/common/mod.rs", "src/commonTest/kotlin/Fakes.kt",
    ])
    def test_a_test_or_test_helper_file_is_never_blocked(self, tmp_path, path):
        assert edit(project(tmp_path), path) == "allow"

    def test_the_block_message_suggests_a_test_file_in_the_languages_own_style(self, tmp_path):
        root = project(tmp_path)
        payload = {"tool_input": {"file_path": str(root / "invoice" / "total.go")}}
        reason = json.loads(run_tdd_enforce(json.dumps(payload), root)[1])["reason"]

        assert "total_test.go" in reason and "tests/test_total.go" not in reason


RUST_TEST = "use model::Sheet;\n\n#[test]\nfn a_new_sheet_is_empty() {\n    assert_eq!(Sheet::new().len(), 0);\n}\n"
CRATE = "[package]\nname = \"{name}\"\nversion = \"0.1.0\"\n"


class TestRustTestsNamedAfterTheCrate:
    """A workspace crate tested through its public API: crates/model/tests/model.rs."""

    def test_any_file_of_the_crate_is_covered_by_the_test_named_after_the_crate(self, tmp_path):
        root = project(
            tmp_path, ("crates/model/Cargo.toml", CRATE.format(name="model")), ("crates/model/tests/model.rs", RUST_TEST),
            ("crates/model/src/lib.rs", "pub mod sheet;\n"), ("crates/model/src/sheet/cell.rs", "pub struct Cell;\n"))

        assert edit(root, "crates/model/src/lib.rs", old_string="sheet", new_string="sheets") == "allow"
        assert edit(root, "crates/model/src/sheet/cell.rs", old_string="Cell", new_string="Cell2") == "allow"

    def test_the_package_name_counts_when_the_folder_is_named_differently(self, tmp_path):
        root = project(
            tmp_path, ("crates/core/Cargo.toml", CRATE.format(name="pebbles-model")),
            ("crates/core/tests/pebbles_model.rs", RUST_TEST), ("crates/core/src/lib.rs", "pub fn x() {}\n"))

        assert edit(root, "crates/core/src/lib.rs", old_string="{}", new_string="{ }") == "allow"

    def test_another_crates_test_does_not_cover_this_crate(self, tmp_path):
        root = project(
            tmp_path, ("crates/model/Cargo.toml", CRATE.format(name="model")), ("crates/model/tests/model.rs", RUST_TEST),
            ("crates/engine/Cargo.toml", CRATE.format(name="engine")), ("crates/engine/src/calc.rs", "pub fn x() {}\n"))

        assert edit(root, "crates/engine/src/calc.rs", old_string="{}", new_string="{ }") == "block"

    def test_a_crate_test_file_with_no_test_in_it_does_not_count(self, tmp_path):
        root = project(
            tmp_path, ("crates/model/Cargo.toml", CRATE.format(name="model")),
            ("crates/model/tests/model.rs", "// later\n"), ("crates/model/src/lib.rs", "pub fn x() {}\n"))

        assert edit(root, "crates/model/src/lib.rs", old_string="{}", new_string="{ }") == "block"

    def test_a_test_with_some_other_name_does_not_cover_the_whole_crate(self, tmp_path):
        root = project(
            tmp_path, ("crates/app/Cargo.toml", CRATE.format(name="app")), ("crates/app/tests/window.rs", RUST_TEST),
            ("crates/app/src/menu.rs", "pub fn x() {}\n"), ("crates/app/src/window.rs", "pub fn w() {}\n"))

        assert edit(root, "crates/app/src/menu.rs", old_string="{}", new_string="{ }") == "block"
        assert edit(root, "crates/app/src/window.rs", old_string="{}", new_string="{ }") == "allow"


class TestTheSearchStaysInsideTheProject:
    def test_a_file_outside_the_project_has_no_test_here(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_thing.py").write_text("def test_x():\n    assert 1 + 1 == 2\n")
        root = project(tmp_path / "shop")
        outside = tmp_path / "other" / "pkg" / "thing.py"
        outside.parent.mkdir(parents=True)
        outside.write_text("x = 1\n")

        assert find_test_file(outside, root) is False

    def test_a_project_reached_through_a_link_does_not_search_above_itself(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_thing.py").write_text("def test_x():\n    assert 1 + 1 == 2\n")
        real = project(tmp_path / "real", ("src/thing.py", "x = 1\n"))
        (tmp_path / "link").symlink_to(real)

        assert find_test_file(tmp_path / "link" / "src" / "thing.py", tmp_path / "link") is False

    def test_a_tests_folder_that_is_a_link_out_of_the_project_is_not_searched(self, tmp_path):
        elsewhere = tmp_path / "elsewhere" / "deep"
        elsewhere.mkdir(parents=True)
        (elsewhere / "test_thing.py").write_text("def test_x():\n    assert 1 + 1 == 2\n")
        root = project(tmp_path / "shop", ("src/thing.py", "x = 1\n"))
        (root / "tests").symlink_to(tmp_path / "elsewhere")

        assert find_test_file(root / "src" / "thing.py", root) is False

    def test_rust_file_names_that_say_nothing_are_not_matched_by_name(self, tmp_path):
        root = project(tmp_path, ("src/app/mod.rs", "pub fn x() {}\n"), "tests/mod.rs")

        assert find_test_file(root / "src/app/mod.rs", root) is False

    def test_a_sql_test_must_name_the_model_as_a_whole_word(self, tmp_path):
        root = project(tmp_path, ("models/ord.sql", "select 1\n"), ("tests/test_coordinates.sql", "select 1\n"))
        assert find_test_file(root / "models/ord.sql", root) is False
        (root / "tests" / "assert_ord_total_positive.sql").write_text("select 1\n")
        assert find_test_file(root / "models/ord.sql", root) is True

    def test_a_test_module_with_no_test_in_it_does_not_count(self, tmp_path):
        root = project(tmp_path, ("src/lib.rs", "pub fn total() -> u64 { 0 }\n"))

        assert edit(root, "src/lib.rs", old_string="}", new_string="}\n#[cfg(test)]\nuse std::fmt;") == "block"


def test_a_broken_notebook_can_still_be_edited_to_repair_it(tmp_path):
    root = project(tmp_path, ("nb/etl.ipynb", '{"cells": null}'), ("tests/test_etl.py", "def test_x():\n    assert 1 + 1 == 2\n"))

    assert edit(root, "nb/etl.ipynb", content='{"cells": []}') == "allow"
