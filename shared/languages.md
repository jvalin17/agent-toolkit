# Languages: where tests live and how to run them

Skills name Python commands in their examples. In any other language, do the same step with the row below. A `test_command` or `lint_command` in `gates.json` always wins; `atk doctor` suggests them when they are missing.

## Test first, in each language

| Language | The test for `total` goes in | Run one test | Run all | Lint |
|----------|------------------------------|--------------|---------|------|
| Python | `tests/test_total.py` | `pytest tests/test_total.py::test_name -x` | `pytest -q` | `ruff check .` |
| TypeScript, JavaScript, Vue, Svelte, Astro | `total.test.ts` beside the file, or `__tests__/` | `npx vitest run total.test.ts -t "name"` (or `npx jest total.test.ts -t "name"`) | `npm test` | `npm run lint` |
| Go | `total_test.go` beside the file | `go test ./pkg -run TestName` | `go test ./...` | `go vet ./...` |
| Rust | `#[cfg(test)] mod tests` in the same file; `tests/total.rs` for the public API | `cargo test name` | `cargo test` | `cargo clippy --all-targets -- -D warnings` |
| Java | `src/test/java/…/TotalTest.java` | `./gradlew test --tests '*TotalTest.name'` or `./mvnw -q test -Dtest=TotalTest#name` | `./gradlew test` or `./mvnw -q test` | `./gradlew check -x test` |
| Kotlin | `src/test/kotlin/…/TotalTest.kt` (Android: `src/androidTest/` for device tests) | `./gradlew test --tests '*TotalTest'` | `./gradlew test` | `./gradlew check -x test` (detekt or ktlint if the project has them) |
| Scala | `src/test/scala/…/TotalSpec.scala` | `sbt "testOnly *TotalSpec"` (in `gates.json`: `["sbt", "testOnly *TotalSpec"]`) | `sbt test` | `sbt compile` |
| Swift | `Tests/<Target>Tests/TotalTests.swift` | `swift test --filter TotalTests/testName` | `swift test` | `swift build` (swiftlint if present) |
| Dart, Flutter | `test/total_test.dart` | `flutter test test/total_test.dart --plain-name "name"` | `flutter test` or `dart test` | `dart analyze` |
| SQL, dbt | `tests/assert_<model>_<rule>.sql` (dbt), `tests/test_<function>.sql` (pgTAP, tSQLt, utPLSQL) | `dbt test --select <model>` | `dbt test` | `dbt parse` (sqlfluff if present) |
| Databricks | `tests/test_<module>.py` for code in `src/`; a Nutter fixture for a notebook | `pytest tests/test_<module>.py -x` | `pytest -q` | `ruff check .`; `databricks bundle validate` by hand |

The failing test comes first in every row. In Rust the test module and the code are one file, so write the `#[test]` in the same edit as the function, or before it.

## Rules that hold in every language

- A test checks a value the code produced. `assert!(true)`, `assertTrue(true)`, `assert.True(t, true)`, `expect(true).toBe(true)`, `XCTAssertTrue(true)` are not tests.
- Do not switch a test off to get past a gate: `#[ignore]`, `@Disabled`, `@Ignore`, `t.Skip()`, `it.skip`, `test.fixme`, `xit`, `skip:` in Dart, `XCTSkip`, `assumeTrue(false)`. The hooks catch most of these, not all; the rule holds either way.
- Do not silence the linter in a test: `// nolint`, `#[allow(clippy::…)]`, `@Suppress`, `@SuppressWarnings`, `eslint-disable`, `@ts-ignore`, `// ignore:`, `swiftlint:disable`.
- Do not swallow an error: an empty `catch`, `except: pass`, `_ = err` in Go, `.unwrap()` on input that can be wrong in Rust code that is not a test.

## Databricks

- Keep logic in importable functions under `src/` that take and return DataFrames; notebooks only call them. A function is testable with a local `SparkSession`; a notebook cell is not.
- Test with small DataFrames built in the test (`spark.createDataFrame`) and compare rows, not counts alone. Run on the workspace with Databricks Connect only when a feature has no local equivalent (Unity Catalog, Delta features the local build lacks) and say that you did.
- SQL built from input uses parameter markers, never string formatting: `spark.sql("SELECT * FROM orders WHERE id = :id", args={"id": order_id})`. Table and column names from input go through an allowlist.
- Secrets come from `dbutils.secrets.get(scope, key)` or the job's environment, never from the notebook or `databricks.yml`.
- Writes are safe to run twice: `MERGE INTO` on a key, or overwrite of one partition (`replaceWhere`). An `append` in a job that can be retried duplicates rows.
- Declarative pipelines state their data rules as expectations (`@dlt.expect_or_fail`, `@dlt.expect_or_drop`), and each expectation has a test with one row that breaks it.
- `databricks bundle validate` before a commit that touches `databricks.yml` or `resources/`. `bundle deploy` and `bundle run` change a workspace: ask first, and never against a production target.

## Query languages

The toolkit recognises these files as source, so strict modes ask for a test before an edit. It has no rules that read inside them; apply these by hand.

| Language | Input goes in as | Test it by |
|----------|------------------|------------|
| SQL (Postgres, MySQL, SQL Server, Oracle, SQLite) | bound parameters (`$1`, `?`, `:name`, `@name`) | running the query on a small seeded database and comparing rows; pgTAP, tSQLt or utPLSQL for functions and procedures |
| Spark SQL, Databricks SQL | `:name` markers with `args=` | a local `SparkSession` over rows made in the test |
| dbt | `{{ var() }}` and `{{ ref() }}`, never raw input | a singular test (`tests/*.sql` returning the rows that break the rule), generic tests in `schema.yml`, unit tests in dbt 1.8+ |
| Cypher (Neo4j) | `$name` parameters | a throwaway database or Testcontainers, comparing returned nodes |
| MongoDB queries | values in the filter document; never `$where` with input | an in-memory or container server with seeded documents |
| KQL (Kusto) | `declare query_parameters(...)` | a test table made with `datatable(...)` in the query |
| GraphQL | variables (`$id: ID!`), never string-built documents | executing the operation against the schema with a seeded store |
| SPARQL | bound variables through the client's prepared query | a small in-memory graph |
| Prisma, Drizzle and other schema files | — | a migration that applies to an empty database and one that holds old rows |

Every query that returns a list has a bound (`LIMIT`, `TOP`, `take`), and a test with zero rows, one row and more rows than the bound.
