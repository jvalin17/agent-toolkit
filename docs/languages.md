# Language support

The hooks and gates read code in these languages. The table of what a test, a function and a skipped test look like in each one is `hooks/languages.py`; the scorer, the precommit checks, strict mode, the test-first hook and the test-tampering checks all read it. What skills should do in each language is in [`shared/languages.md`](../shared/languages.md).

## What is recognised

| Language | Files | A test file is | A test is |
|----------|-------|----------------|-----------|
| Python | `.py`, `.ipynb` (code cells) | `test_*.py`, `*_test.py`, anything under `tests/` | `def test_*`, Nutter `assertion_*` |
| JavaScript and TypeScript | `.js .jsx .mjs .cjs .ts .tsx .mts .cts .vue .svelte .astro` | `*.test.ts`, `*.spec.tsx` and the like, `__tests__/`, `spec/`, `e2e/`, `cypress/` | `it(…)`, `test(…)`, `Deno.test(…)` |
| Go | `.go` | `*_test.go` | `func Test…`, `Benchmark…`, `Fuzz…`, `Example…` |
| Rust | `.rs` | `tests/*.rs`, and any source file with a `#[cfg(test)]` module | `#[test]`, `#[tokio::test]`, `#[rstest]`, `#[test_case]` |
| Java | `.java` | `*Test.java`, `*Tests.java`, `*IT.java`, `*Spec.java`, `Test*.java`, anything under `src/test/`, `src/integrationTest/`, `src/testFixtures/` | `@Test`, `@ParameterizedTest`, `@RepeatedTest`, `@TestFactory` |
| Kotlin | `.kt`, `.kts` | as Java, plus `src/androidTest/`, `src/commonTest/` | `@Test` (names in backticks are read), Kotest strings |
| Scala | `.scala`, `.sc` | `*Spec.scala`, `*Suite.scala`, `*Test.scala`, `src/test/` | `test("…")`, `it("…")`, `"…" in`, `"…" should` |
| Swift | `.swift` | `*Tests.swift`, anything under `Tests/` or a top-level `…Tests/` folder | `func test…`, `@Test` |
| Dart and Flutter | `.dart` | `*_test.dart`, `test/`, `integration_test/` | `test(…)`, `testWidgets(…)` |
| SQL | `.sql .hql .pgsql .psql .plsql .tsql` | a `.sql` file under `tests/` (dbt singular tests, pgTAP, tSQLt, utPLSQL) | the file itself |
| Databricks | notebooks as `.ipynb` or `.py`, SQL files, `databricks.yml` | as Python and SQL | as Python and SQL; Nutter `assertion_*` |

Cypher, CQL, KQL, SPARQL, GraphQL and Prisma files (`.cypher .cql .kql .rq .sparql .graphql .gql .prisma`) and C, C++, C#, Ruby, PHP, Elixir and R files count as source files, with no rules that read inside them.

## What each check does with it

| Check | In every language above |
|-------|-------------------------|
| Test first (`tdd_enforce`) | An edit that adds a function needs a test that names the function, each one: by the test's name in Python, by its name or by using the function elsewhere. Any other source edit needs a test file where the language keeps it: beside the file (Go, JS), under `src/test/…` (Java, Kotlin, Scala), `Tests/` (Swift), `test/` (Dart), `tests/` (Rust, SQL, Python). A Rust file that holds, or is being given, a `#[cfg(test)]` module passes. |
| Precommit: new function without a test | A new function needs a new test that names or calls it. Python keeps its stricter rule: the function's name must be part of a new test's name. |
| Precommit: suppressions and empty assertions in tests | `noqa`, `eslint-disable`, `@ts-ignore`, `// nolint`, `#[allow(clippy::…)]`, `@Suppress`, `@SuppressWarnings`, `swiftlint:disable`, `// ignore:`; `assert!(true)`, `assertTrue(true)`, `expect(true).toBe(true)` and the like. |
| Scorer (`/evaluate`) | Counts tests, long functions and secrets in every language; empty `catch` blocks in the brace languages; shell calls in Python, JS, Go, Rust, the JVM languages and Dart. A Rust project's inline tests count. |
| Tests weakened during a run | A deleted test file, a removed test, an added `#[ignore]`, `@Disabled`, `t.Skip()` or `it.skip`, and a new test file with no test in it (Python, JS, Dart). |
| Strict mode | Knows the test commands (`cargo test`, `go test`, `mvn test`, `./gradlew test`, `flutter test`, `dbt test`, …) and what their failures look like. |
| The gate's own test run | With no `test_command` in `gates.json`, and no Python or `package.json` project (those run as before), runs `cargo test`, `go test ./...`, `mvn -q test` (or `./mvnw`), `./gradlew test` (or `gradle`), `sbt test`, `swift test`, `flutter test` or `dart test`, chosen by the project file. `go vet ./...` is the default lint for Go. A tool that is not installed is reported and skipped. dbt and Databricks projects need a `test_command`. |

`atk doctor` names the test and lint commands that suit the project when `gates.json` has none.

## Limits

- This is pattern matching on text, not parsing. Code laid out in the usual way is read correctly; a test built by a macro, or a function split over lines in an unusual way, can be missed.
- In languages other than Python, "has a test" means a new test mentions the function. It does not prove the test checks it.
- Not caught as a skipped test: JUnit `assumeTrue(false)`, a test body emptied out, a test renamed and gutted.
- A JS or TS function counts as new when it is a `function`, a top-level arrow function or a method with `public`, `private` or `protected`; other methods and nested arrow functions are not seen.
- `test_command` and `lint_command` accept only test and check subcommands of `sbt`, `dart`, `flutter` and `dbt` (`dbt test`, `dbt parse`, `dbt ls`); `dbt --target` and `--profiles-dir` are refused, so the repository cannot choose the warehouse. `dbt test` still runs the project's own hooks and SQL against the user's default target.
- A monorepo with several languages gets the default command of the project file at its root; set `test_command` to cover the rest.
- SQL injection in `spark.sql(f"…")`, missing Delta Live Tables expectations and the other Databricks rules in `shared/languages.md` are guidance for the skills, not checked by a hook.
