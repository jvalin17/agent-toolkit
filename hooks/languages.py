"""What a test, a function and a skipped test look like in each language.

One table, read by the scorer (mechanical_scorer), the precommit diff checks
(compliance_diff), strict mode and the test-tampering checks, so that a Rust,
Go, Java, Kotlin, front-end, Databricks or SQL project is judged by the same
rules as a Python one. docs/languages.md lists what is recognised.

Everything here is pattern matching on text, not parsing: it is right for code
laid out in the usual way and can miss unusual layouts.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

M = re.MULTILINE
MI = re.MULTILINE | re.IGNORECASE


@dataclass(frozen=True)
class Language:
    name: str
    suffixes: Tuple[str, ...]
    # A path (relative, forward slashes) that is a test file by its name alone.
    test_file: "re.Pattern[str]"
    # A line that is a test and carries its name in a group: `def test_x(`, `it("x"`, `func TestX(`.
    named_test: Optional["re.Pattern[str]"] = None
    # A line that marks the next function as a test: `#[test]`, `@Test`.
    test_marker: Optional["re.Pattern[str]"] = None
    # A line that starts a function; group 1 is its name.
    function: Optional["re.Pattern[str]"] = None
    # A line after which the rest of a source file is tests (Rust's `#[cfg(test)]`).
    inline_tests: Optional["re.Pattern[str]"] = None
    # A test switched off.
    skip: Optional["re.Pattern[str]"] = None
    # An error caught and dropped.
    swallowed_error: Optional["re.Pattern[str]"] = None
    # A shell given a command built at run time.
    shell: Optional["re.Pattern[str]"] = None
    braces: bool = True             # function bodies are in { }
    file_is_a_test: bool = False    # a test file with no test line in it is itself one test (a dbt test query)
    name_must_match: bool = False   # a new function needs a test *named* after it (Python's long-standing rule)


# `src/test/`, `src/androidTest/`, `src/integrationTest/`, `src/testFixtures/`; not `src/latest/` or `src/contest/`
JVM_TEST_FOLDER = r"(?:^|/)src/(?:test|testFixtures|[a-z]\w*Test)/"
# `InvoiceTest`, `InvoiceTests`, `InvoiceIT`, `InvoiceSpec`, `TestInvoice`; not `Testimonial` or `UNIT`
JVM_TEST_FILE = r"(?:^|/)(?:\w*Tests?|\w*[a-z0-9]IT|\w+Spec|Test[A-Z]\w*)\.%s$|" + JVM_TEST_FOLDER
JVM_MARKER = re.compile(r"^\s*@(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate|Property)\b", M)
JVM_SKIP = re.compile(r"@(?:Disabled|Ignore)\b|\bx(?:test|it|describe|context)\s*\(|\.config\(\s*enabled\s*=\s*false")
EMPTY_CATCH = re.compile(r"catch\s*(?:\([^)]*\))?\s*\{\s*\}")
JVM_SHELL = re.compile(r"Runtime\.getRuntime\(\)\.exec\(")
JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte", ".astro")

PYTHON = Language(
    name="python",
    suffixes=(".py", ".ipynb"),
    test_file=re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.(?:py|ipynb)$"),
    # `assertion_*` is how a Databricks Nutter fixture names its checks
    named_test=re.compile(r"^\s*(?:async\s+)?def\s+(test\w*|assertion_\w+)\s*\(", M),
    function=re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\("),
    skip=re.compile(r"pytest\.mark\.(?:skip|skipif|xfail)|unittest\.skip|pytest\.skip\("),
    swallowed_error=re.compile(r"except\s*:"),
    shell=re.compile(r"shell\s*=\s*True"),
    braces=False,
    name_must_match=True,
)

JAVASCRIPT = Language(
    name="javascript",
    suffixes=JS_SUFFIXES,
    test_file=re.compile(r"\.(?:test|spec|e2e|cy)\.[cm]?[jt]sx?$"),
    named_test=re.compile(
        r"^\s*(?:it|test|Deno\.test)(?:\.(?:only|concurrent|skip|todo|fails))?\s*\(\s*['\"`](.+?)['\"`]", M),
    function=re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)\s*[(<]"
        # a top-level arrow function: `export const add = (a, b) =>`
        # a class method with an access word: `private total(a: number): number {`
        r"|^\s*(?:public|private|protected)\s+(?:static\s+)?(?:async\s+)?(\w+)\s*[(<]"
        r"|^(?:export\s+)?(?:const|let)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:<[^>]*>\s*)?(?:\([^)]*\)|\w+)\s*(?::[^=]+?)?=>"
    ),
    skip=re.compile(r"\b(?:it|test|describe)\.(?:skip|todo|fixme)\s*\(|\bx(?:it|describe|test)\s*\("),
    swallowed_error=EMPTY_CATCH,
    shell=re.compile(r"\bexec(?:Sync)?\s*\(\s*`[^`]*\$\{"),
)

GO = Language(
    name="go",
    suffixes=(".go",),
    test_file=re.compile(r"_test\.go$"),
    named_test=re.compile(r"^func\s+((?:Test|Benchmark|Fuzz|Example)\w*)\s*\(", M),
    function=re.compile(r"^func\s+(?:\([^)]*\)\s+)?(\w+)\s*[(\[]"),
    skip=re.compile(r"\b[tb]\.Skip(?:f|Now)?\("),
    shell=re.compile(r"exec\.Command(?:Context)?\((?:[^,()]+,\s*)?\"(?:sh|bash)\"\s*,\s*\"-c\""),
)

RUST = Language(
    name="rust",
    suffixes=(".rs",),
    test_file=re.compile(r"(?:^|/)tests/[^/]+\.rs$"),
    test_marker=re.compile(
        r"^\s*#\[(?:(?:\w+::)*test\b|rstest\b|test_case\b|quickcheck\b|wasm_bindgen_test\b)", M),
    function=re.compile(
        r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
        r"(?:extern\s+\"[^\"]*\"\s+)?fn\s+(\w+)\s*[(<]"),
    inline_tests=re.compile(r"^\s*#\[cfg\((?:test|all\(test\b|any\(test\b)"),
    skip=re.compile(r"#\[ignore\b"),
    shell=re.compile(r"Command::new\(\s*\"(?:sh|bash)\"\s*\)"),
)

JAVA = Language(
    name="java",
    suffixes=(".java",),
    test_file=re.compile(JVM_TEST_FILE % "java"),
    test_marker=JVM_MARKER,
    function=re.compile(
        r"^\s*(?:(?:public|private|protected|static|final|abstract|synchronized|default|native)\s+)+"
        r"(?:<[^>]+>\s+)?[\w<>\[\],.?]+(?:\s+[\w<>\[\],.?]+)*?\s+(\w+)\s*\("),
    skip=JVM_SKIP,
    swallowed_error=EMPTY_CATCH,
    shell=JVM_SHELL,
)

KOTLIN = Language(
    name="kotlin",
    suffixes=(".kt", ".kts"),
    test_file=re.compile(JVM_TEST_FILE % "kts?"),
    # Kotest and Spek name a test with a string
    named_test=re.compile(
        r"^\s*(?:test|it|should|scenario|then|expect)\s*\(\s*\"(.+?)\"|^\s*\"([^\"\n]+)\"\s*(?:-\s*)?\{", M),
    test_marker=JVM_MARKER,
    function=re.compile(
        r"^\s*(?:(?:public|private|protected|internal|override|open|abstract|suspend|inline|operator|infix|"
        r"tailrec|external|actual|expect|final)\s+)*fun\s+(?:<[^>]+>\s+)?(?:[\w<>?,.]+\.)?(\w+|`[^`]+`)\s*\("),
    skip=JVM_SKIP,
    swallowed_error=EMPTY_CATCH,
    shell=JVM_SHELL,
)

SCALA = Language(
    name="scala",
    suffixes=(".scala", ".sc"),
    test_file=re.compile(r"(?:^|/)\w+(?:Tests?|Spec|Suite|[a-z0-9]IT)\.scala$|" + JVM_TEST_FOLDER),
    named_test=re.compile(
        r"^\s*(?:test|it|property|scenario)\s*\(\s*\"(.+?)\""
        r"|^\s*(?:it|\"[^\"\n]+\")\s+(?:should|must|can)\s+\"([^\"\n]+)\"\s+in\b"
        r"|^\s*\"([^\"\n]+)\"\s+in\s*\{", M),
    test_marker=JVM_MARKER,
    function=re.compile(
        r"^\s*(?:(?:private|protected|override|final|implicit|inline)(?:\[\w+\])?\s+)*def\s+(\w+)\s*[(\[:=]"),
    skip=re.compile(r"^\s*ignore\s*\(|\"\s+ignore\s*\{|^\s*pending\s*$|\(pending\)|@Ignore\b", M),
    swallowed_error=EMPTY_CATCH,
    shell=JVM_SHELL,
)

SWIFT = Language(
    name="swift",
    suffixes=(".swift",),
    # `Tests/…` (a Swift package) and a `ShopTests/` or `ShopUITests/` target folder at the top (an Xcode project)
    test_file=re.compile(r"(?:^|/)\w*Tests?\.swift$|(?:^|/)Tests/|^\w+Tests/"),
    named_test=re.compile(r"^\s*(?:(?:public|private|internal|override)\s+)*func\s+(test\w+)\s*\(", M),
    test_marker=re.compile(r"^\s*@Test\b", M),
    function=re.compile(
        r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|private|fileprivate|internal|open|static|class|final|"
        r"override|mutating|nonisolated)\s+)*func\s+(\w+)\s*[(<]"),
    skip=re.compile(r"\bXCTSkip\w*\(|\.disabled\("),
    swallowed_error=EMPTY_CATCH,
)

DART = Language(
    name="dart",
    suffixes=(".dart",),
    test_file=re.compile(r"_test\.dart$"),
    named_test=re.compile(r"^\s*(?:test|testWidgets|blocTest(?:<[^>]*>)?)\s*\(\s*['\"](.+?)['\"]", M),
    # a return type, a name and a body on one line: `Future<int> total(List<int> items) async {`
    function=re.compile(
        r"^\s*(?:static\s+)?(?:void|int|double|num|bool|String|dynamic|[A-Z]\w*(?:<[^>]*>)?)\??\s+(\w+)"
        r"\s*\([^;]*\)\s*(?:async\*?\s*)?(?:\{|=>)"),
    skip=re.compile(r"\bskip:\s*(?:true|['\"])"),
    swallowed_error=EMPTY_CATCH,
    shell=re.compile(r"Process\.run(?:Sync)?\(\s*['\"](?:sh|bash)['\"]"),
)

SQL = Language(
    name="sql",
    suffixes=(".sql", ".hql", ".pgsql", ".psql", ".plsql", ".tsql"),
    test_file=re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*[_.]test)\.\w+$"),
    named_test=re.compile(
        # pgTAP assertions, tSQLt test procedures, utPLSQL annotations
        r"^\s*SELECT\s+(?:\w+\.)?((?:is|isnt|ok|matches|cmp_ok|is_empty|isnt_empty|row_eq|fk_ok|performs_ok|"
        r"results_eq|results_ne|set_eq|bag_eq|throws_ok|lives_ok|has_\w+|hasnt_\w+|col_\w+))\s*\("
        r"|^\s*CREATE\s+(?:OR\s+ALTER\s+)?PROC(?:EDURE)?\s+\[?\w+\]?\.\[?(test[^\]\n(]*)"
        r"|^\s*--\s*%(test)\b", MI),
    function=re.compile(
        r"^\s*CREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?(?:TEMP(?:ORARY)?\s+)?(?:FUNCTION|PROCEDURE|PROC|MACRO)\s+"
        r"(?:IF\s+NOT\s+EXISTS\s+)?(?:[\w\"`\[\]]+\.)*[\"`\[]?(\w+)"
        r"|^\s*\{%-?\s*macro\s+(\w+)\s*\(", re.IGNORECASE),
    braces=False,
    file_is_a_test=True,
)

LANGUAGES: Tuple[Language, ...] = (PYTHON, JAVASCRIPT, GO, RUST, JAVA, KOTLIN, SCALA, SWIFT, DART, SQL)
BY_SUFFIX: Dict[str, Language] = {suffix: language for language in LANGUAGES for suffix in language.suffixes}

# Query languages with no test convention of their own: their tests live in the host language.
QUERY_SUFFIXES = (".cypher", ".cql", ".kql", ".rq", ".sparql", ".graphql", ".gql", ".prisma")
# Source files of languages the table has no rules for yet.
OTHER_SOURCE_SUFFIXES = (".c", ".cpp", ".h", ".rb", ".php", ".cs", ".ex", ".exs", ".r")
SOURCE_SUFFIXES = frozenset(BY_SUFFIX) | frozenset(QUERY_SUFFIXES) | frozenset(OTHER_SOURCE_SUFFIXES)

# Folders that hold tests in any language.
TEST_FOLDER = re.compile(
    r"(?:^|/)(?:tests?|Tests|__tests__|spec|e2e|cypress|integration_test)/")
# Folders that are not the project's own code.
SKIPPED_FOLDERS = frozenset({
    "__pycache__", "node_modules", "target", "build", "dist", "out", "vendor", "venv", "site-packages", "Pods",
    "DerivedData", "coverage", "dbt_packages",
})

# A lint or type check switched off, in any language's spelling.
SUPPRESSION = re.compile(
    r"[^\"']\s+#\s*noqa\b"
    r"|//\s*eslint-disable|/\*\s*eslint-disable|@ts-ignore|@ts-nocheck"
    r"|//\s*nolint\b"
    r"|#!?\[allow\(clippy::"
    r"|@SuppressWarnings\b|@Suppress\s*\("
    r"|//\s*swiftlint:disable"
    r"|//\s*ignore(?:_for_file)?:"
    r"|//\s*scalastyle:off|//\s*scalafix:off"
)

FUNCTION_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "new", "else", "when", "match"})
MAX_SIGNATURE_LINES = 6
MAX_LINE = 2000  # longer lines are generated or minified; some patterns get slow on them
STRINGS_AND_COMMENTS = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])'|//.*")
NOTEBOOK_MAGIC = re.compile(r"^\s*[%!]")


def language_for(path) -> Optional[Language]:
    """The language of a file, by its suffix; None when the table has no rules for it."""
    return BY_SUFFIX.get(Path(str(path)).suffix.lower())


def is_test_path(relative: str) -> bool:
    """Is this file a test, by its name or the folder it is in? ``relative`` uses forward slashes."""
    language = language_for(relative)
    if language is not None and language.test_file.search(relative):
        return True
    return TEST_FOLDER.search(relative) is not None


def is_named_test_file(relative: str) -> bool:
    """A test file by its own name, not only by its folder: `tests/helpers.py` is not one."""
    language = language_for(relative)
    return language is not None and language.test_file.search(relative) is not None


def read_code(path: Path) -> Optional[str]:
    """The code in a file; for a notebook, its code cells with the `%` and `!` lines taken out."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if path.suffix.lower() != ".ipynb":
        return text
    try:
        cells = json.loads(text).get("cells", [])
    except (ValueError, AttributeError, RecursionError):
        return None
    if not isinstance(cells, list):
        return None
    lines: List[str] = []
    for cell in cells:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        source = cell.get("source") or ""
        if isinstance(source, list):
            if not all(isinstance(part, str) for part in source):
                return None
            source = "".join(source)
        elif not isinstance(source, str):
            return None
        lines += [line for line in source.splitlines() if not NOTEBOOK_MAGIC.match(line)]
        lines.append("")
    return "\n".join(lines)


NOTEBOOK_LINE = re.compile(r'^\s*"(.*?)(?:\\n)?",?\s*$')


def notebook_line(text: str) -> str:
    """A line of a notebook file as the code it holds: `"def test_x():\\n",` is `def test_x():`."""
    cell_line = NOTEBOOK_LINE.match(text)
    return cell_line.group(1).replace('\\"', '"') if cell_line else text


def function_name(language: Language, line: str) -> Optional[str]:
    """The name of the function this line starts, or None."""
    if language.function is None or len(line) > MAX_LINE:
        return None
    match = language.function.match(line)
    if not match:
        return None
    name = next((group for group in match.groups() if group), "").strip("`")
    return name if name and name not in FUNCTION_KEYWORDS else None


def defined_tests(language: Language, lines: List[str]) -> List[str]:
    """The names of the tests these lines define, in order."""
    names: List[str] = []
    marked = False
    for line in lines:
        if len(line) > MAX_LINE:
            line = ""  # generated or minified: not searched
        named = language.named_test.match(line) if language.named_test else None
        if named:
            names.append(next(group for group in named.groups() if group))
            marked = False
        elif language.test_marker is not None and language.test_marker.match(line):
            if marked:
                names.append("")  # two markers in a row: a case of the same test (`#[test_case(1)]`)
            marked = True
        elif marked:
            name = function_name(language, line) or _plain_method_name(line)
            if name:
                names.append(name)
                marked = False
            elif line.strip() and not line.lstrip().startswith(("#[", "@", "//", "///")):
                names.append("")  # a marked test whose name is not on a line this table can read
                marked = False
    if marked:
        names.append("")
    return names


PLAIN_METHOD = re.compile(r"^\s*(?:\w+\s+)*(\w+)\s*\(")


def _plain_method_name(line: str) -> Optional[str]:
    """`void addsTwoNumbers() {`: a JUnit 5 test needs no `public`."""
    match = PLAIN_METHOD.match(line) if len(line) <= MAX_LINE else None
    return match.group(1) if match and match.group(1) not in FUNCTION_KEYWORDS else None


def count_tests(language: Language, content: str, in_test_file: bool) -> int:
    """How many tests a file holds. A source file counts only for languages that keep tests inline."""
    lines = content.splitlines()
    if not in_test_file:
        if language.inline_tests is None:
            return 0
        start = next((index for index, line in enumerate(lines) if language.inline_tests.match(line)), None)
        if start is None:
            return 0
        lines = lines[start:]
    found = len(defined_tests(language, lines))
    if not found and in_test_file and language.file_is_a_test and content.strip():
        return 1
    return found


def function_lengths(language: Language, content: str) -> List[int]:
    """The length in lines of each function body in a language that uses braces."""
    if not language.braces or language.function is None:
        return []
    lines = [STRINGS_AND_COMMENTS.sub("", line) for line in content.splitlines()]
    lengths = []
    starts = [index for index, line in enumerate(lines) if function_name(language, line) is not None]
    for start, following in zip(starts, starts[1:] + [len(lines)]):
        end = _body_end(lines, start, following)
        if end is not None:
            lengths.append(end - start + 1)
    return lengths


def _body_end(lines: List[str], start: int, following: int) -> Optional[int]:
    """The line on which the body opened at or after ``start`` closes.

    None for a declaration with no body in braces: `fun small(a: Int) = a + 1` ends before the next
    function starts on line ``following``, and must not be given that function's body.
    """
    depth, opened = 0, False
    for index in range(start, len(lines)):
        text = lines[index]
        if not opened and (index - start >= MAX_SIGNATURE_LINES or index >= following):
            return None
        for char in text:
            if char == "{":
                depth, opened = depth + 1, True
            elif char == "}":
                depth -= 1
                if opened and depth == 0:
                    return index
            elif char == ";" and not opened:
                return None
    return None


# --- What to run -------------------------------------------------------------

# (file that marks the project, what it is, test command, lint command)
PROJECT_MARKERS = (
    # dbt test needs the models already built in the target the user's profile points at
    ("dbt_project.yml", "dbt", "dbt test", "dbt parse"),
    ("databricks.yml", "Databricks bundle", "python3 -m pytest -q", "python3 -m ruff check ."),
    ("Cargo.toml", "Rust", "cargo test", "cargo clippy --all-targets -- -D warnings"),
    ("go.mod", "Go", "go test ./...", "go vet ./..."),
    ("pom.xml", "Java (Maven)", "mvn -q test", "mvn -q -DskipTests verify"),
    ("build.gradle.kts", "Kotlin or Java (Gradle)", "gradle test", "gradle check -x test"),
    ("build.gradle", "Java or Kotlin (Gradle)", "gradle test", "gradle check -x test"),
    ("build.sbt", "Scala", "sbt test", "sbt compile"),
    ("pubspec.yaml", "Dart or Flutter", "dart test", "dart analyze"),
    ("Package.swift", "Swift", "swift test", "swift build"),
    ("pyproject.toml", "Python", "python3 -m pytest -q", "python3 -m ruff check ."),
    ("package.json", "JavaScript or TypeScript", "npm test", "npm run lint"),
)
# A build tool's wrapper script at the project root is used in place of the tool, as the gate does.
WRAPPERS = {"mvn": "mvnw", "gradle": "gradlew"}


def suggested_commands(project_dir: Path) -> Optional[Tuple[str, str, str]]:
    """(what the project looks like, test command, lint command), from the first marker file found."""
    for marker, kind, test_command, lint_command in PROJECT_MARKERS:
        if not (project_dir / marker).is_file():
            continue
        tool = test_command.split()[0]
        wrapper = project_dir / WRAPPERS.get(tool, "")
        if tool in WRAPPERS and wrapper.is_file() and os.access(wrapper, os.X_OK):
            test_command = "./" + WRAPPERS[tool] + test_command[len(tool):]
            lint_command = "./" + WRAPPERS[tool] + lint_command[len(tool):]
        if marker == "pubspec.yaml" and _is_flutter(project_dir / marker):
            test_command = "flutter test"
        return kind, test_command, lint_command
    return None


def _is_flutter(pubspec: Path) -> bool:
    try:
        return "sdk: flutter" in pubspec.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


# --- Where a file's test lives -------------------------------------------------

TEST_ROOT_NAME = re.compile(r"^(?:tests?|__tests__|spec|e2e|cypress|integration_test|[A-Za-z]*Tests|[a-z]\w*Test|testFixtures)$")
TEST_NAME_SHAPES = (
    "test_{stem}{ext}", "{stem}_test{ext}", "{stem}.test{ext}", "{stem}.spec{ext}", "{stem}Test{ext}",
    "{stem}Tests{ext}", "{stem}IT{ext}", "{stem}Spec{ext}", "{stem}Suite{ext}",
)
SUGGESTED_TEST = {
    "go": "{stem}_test.go beside it",
    "rust": "a `#[cfg(test)] mod tests` in the same file, or tests/{stem}.rs",
    "java": "src/test/java/…/{stem}Test.java",
    "kotlin": "src/test/kotlin/…/{stem}Test.kt",
    "scala": "src/test/scala/…/{stem}Spec.scala",
    "javascript": "{stem}.test{ext} beside it",
    "swift": "Tests/…/{stem}Tests.swift",
    "dart": "test/{stem}_test.dart",
    "sql": "tests/test_{stem}.sql",
}
MIN_STEM_IN_TEST_NAME = 3


def test_file_names(path: Path) -> frozenset:
    """Every name a test file for this source file may have, in its language's suffixes."""
    language = language_for(path)
    suffixes = language.suffixes if language is not None else (path.suffix,)
    return frozenset(shape.format(stem=path.stem, ext=suffix) for shape in TEST_NAME_SHAPES for suffix in suffixes)


test_file_names.__test__ = False  # a helper, not a test, whatever its name starts with


def _test_roots(path: Path, project_dir: Path) -> List[Path]:
    """Test folders beside the file or beside any folder above it, up to the project and no further."""
    roots: List[Path] = []
    folder = path.parent
    for _ in range(32):
        for holder in (folder, folder / "src"):
            try:
                children = sorted(child for child in holder.iterdir() if child.is_dir() and not child.is_symlink())
            except OSError:
                continue
            roots += [child for child in children if TEST_ROOT_NAME.match(child.name) and child not in roots]
        if folder == project_dir or folder == folder.parent:
            break
        folder = folder.parent
    return roots


NOT_A_MODULE_NAME = frozenset({"mod", "lib", "main"})  # Rust file names that say nothing about what is in them


def _holds_a_test(path: Path) -> bool:
    language = language_for(path)
    text = read_code(path)
    return bool(language and text and count_tests(language, text, True))


def has_test_file(path: Path, project_dir: Path) -> bool:
    """Is there a test file for this source file where its language keeps tests?

    Go keeps it beside the file, the JVM languages under `src/test/…`, Swift under `Tests/`,
    Dart under `test/`, Rust under `tests/` with the file's own name, and a dbt or SQL test
    is named after the model or function it checks. A file outside the project has none.
    """
    project_dir = Path(os.path.realpath(str(project_dir)))
    path = Path(os.path.realpath(os.path.join(str(project_dir), str(path))))
    if project_dir != path and project_dir not in path.parents:
        return False
    names = test_file_names(path)
    if any((path.parent / name).is_file() for name in names):
        return True
    language = language_for(path)
    if language is RUST and _crate_has_its_own_test(path, project_dir):
        return True
    stem = path.stem.lower()
    in_sql_name = re.compile(r"(?<![a-z0-9])" + re.escape(stem) + r"(?![a-z0-9])")
    for root in _test_roots(path, project_dir):
        for folder, subfolders, files in os.walk(root):
            subfolders[:] = [d for d in subfolders if not d.startswith(".") and d not in SKIPPED_FOLDERS]
            for filename in files:
                if filename in names:
                    return True
                if (language is RUST and filename == path.name and path.stem not in NOT_A_MODULE_NAME
                        and _holds_a_test(Path(folder) / filename)):
                    return True
                if (language is SQL and len(stem) >= MIN_STEM_IN_TEST_NAME and language_for(filename) is SQL
                        and in_sql_name.search(Path(filename).stem.lower())):
                    return True
    return False


PACKAGE_NAME = re.compile(r"^\s*name\s*=\s*\"([^\"]+)\"", M)


def _crate_has_its_own_test(path: Path, project_dir: Path) -> bool:
    """A Rust crate tested through its public API: `tests/<crate>.rs` holding at least one test."""
    crate = path.parent
    for _ in range(32):
        if (crate / "Cargo.toml").is_file():
            break
        if crate == project_dir or crate == crate.parent:
            return False
        crate = crate.parent
    else:
        return False
    names = {crate.name}
    try:
        declared = PACKAGE_NAME.search((crate / "Cargo.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        declared = None
    if declared:
        names.add(declared.group(1))
    for name in sorted(names):
        text = read_code(crate / "tests" / (name.replace("-", "_") + ".rs"))
        if text and count_tests(RUST, text, True):
            return True
    return False


def has_inline_tests(path, text: str) -> bool:
    """Does this text carry its own tests, in a language that keeps them beside the code?"""
    language = language_for(path)
    if language is None or language.inline_tests is None:
        return False
    return count_tests(language, text, False) > 0  # a `#[cfg(test)]` with at least one test after it


def suggested_test_file(path: Path) -> str:
    """Where to put the test for this file, said the way its language does it."""
    language = language_for(path)
    shape = SUGGESTED_TEST.get(language.name if language is not None else "", "tests/test_{stem}{ext}")
    return shape.format(stem=path.stem, ext=path.suffix)
