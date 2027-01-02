"""Git diff analysis — detect untested functions, noqa abuse, UI changes.

Extracted from compliance.py. Contains:
- check_diff_for_untested_functions: scan diff for new functions without tests
- check_diff_for_noqa_in_tests: detect noqa suppression in test files
- detect_ui_files_in_diff: find UI/frontend files in a diff
- check_diff_for_ui_without_e2e: check UI changes without E2E test updates
"""

import re
import sys
from pathlib import Path
from typing import Collection, Dict, Iterator, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from languages import MAX_LINE, SUPPRESSION, Language, function_name, is_test_path, language_for  # noqa: E402


# Patterns for function/method definitions (added lines only)
FUNCTION_DEF_PATTERNS = [
    # Python: def func_name(
    re.compile(r"^\+\s*def\s+(\w+)\s*\("),
    # JS/TS: function funcName(  or  const funcName = (  or  funcName(
    re.compile(r"^\+\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*\("),
    # Go: func FuncName(
    re.compile(r"^\+\s*func\s+(?:\(\w+\s+\*?\w+\)\s+)?(\w+)\s*\("),
    # Rust: fn func_name(
    re.compile(r"^\+\s*(?:pub\s+)?fn\s+(\w+)\s*\("),
    # Java/C#: public void methodName(
    re.compile(r"^\+\s*(?:public|private|protected)\s+(?:static\s+)?(?:\w+\s+)*(\w+)\s*\("),
]

# `diff --git a/lib/cart.py b/lib/cart.py`: the file is what follows the last ` b/`, not the `b/` inside `lib/`
DIFF_SAME_FILE = re.compile(r"^diff --git a/(.+) b/\1$")


class _DiffFile:
    """The file a `diff --git a/x b/x` line names, also when its path holds a space or a ` b/`."""

    @staticmethod
    def search(line: str):
        same = DIFF_SAME_FILE.match(line)
        if same:
            return same
        cut = line.rfind(" b/")  # a rename: the new name is what follows the last ` b/`
        return re.match(r"(.+)$", line[cut + 3:]) if cut != -1 else None


DIFF_FILE = _DiffFile()
NOTEBOOK_LINE = re.compile(r'^\s*"(.*?)(?:\\n)?",?\s*$')
IN_QUOTES = re.compile(r"['\"`]")

# Dunder / magic methods to ignore
DUNDER_RE = re.compile(r"^__\w+__$")

# Files/dirs exempt from TDD diff check
DIFF_TDD_EXEMPT_DIRS = re.compile(
    r"(^|/)(hooks|scripts|migrations|\.github|\.agent-toolkit|templates|config|docs|static|demos)(/|$)"
)

DIFF_TEST_FILE_PATTERN = re.compile(
    r"(test_|_test\.|\.test\.|\.spec\.|tests/|__tests__/|spec/)",
    re.IGNORECASE,
)

# Documentation and data files: a `def` inside a Markdown code example is prose,
# not a source function that needs a test.
DIFF_NON_CODE_FILE_PATTERN = re.compile(
    r"\.(md|markdown|rst|txt|json|ya?ml|toml|html?|csv)$",
    re.IGNORECASE,
)

# UI file patterns — detect frontend component/style changes
# Two conditions: file has a UI extension, OR file has a UI extension AND lives in a UI directory.
# Directory-only matches (components/README.md) are excluded by requiring an extension match.
UI_FILE_EXTENSIONS = re.compile(
    r"\.(tsx|jsx|vue|svelte|astro|css|scss|less|styl"
    r"|swift|xib|storyboard"  # iOS
    r"|xml|kt)$",  # Android layouts + Kotlin UI
    re.IGNORECASE,
)
UI_DIR_PATTERN = re.compile(
    r"components?/|pages?/|views?/|screens?/|layouts?/"
    r"|styles?/|theme/",
    re.IGNORECASE,
)

# E2E test patterns — detect existing Playwright/Cypress tests
E2E_TEST_PATTERN = re.compile(
    r"\.e2e\.\w+$|e2e/|cypress/|playwright/|__e2e__/",
    re.IGNORECASE,
)


def detect_ui_files_in_diff(diff_text: str) -> List[str]:
    """Find UI/frontend files in a git diff. Returns list of file paths.

    A file is considered UI if it has a UI extension (.tsx, .jsx, .vue, .css, etc.).
    Files in UI directories (components/, pages/) are included only if they also
    have a UI extension — prevents matching README.md in components/.
    """
    if not diff_text.strip():
        return []
    ui_files = []
    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            match = DIFF_FILE.search(line)
            if match:
                filepath = match.group(1)
                if DIFF_TEST_FILE_PATTERN.search(filepath):
                    continue  # skip test files
                if UI_FILE_EXTENSIONS.search(filepath):
                    ui_files.append(filepath)
    return ui_files


def check_diff_for_ui_without_e2e(diff_text: str) -> List[str]:
    """Check if UI files changed without corresponding E2E test updates.

    Returns list of warning strings. Empty = all UI changes have E2E coverage.
    """
    ui_files = detect_ui_files_in_diff(diff_text)
    if not ui_files:
        return []

    # Check if any E2E test files were also changed
    e2e_updated = False
    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            match = DIFF_FILE.search(line)
            if match and E2E_TEST_PATTERN.search(match.group(1)):
                e2e_updated = True
                break

    if e2e_updated:
        return []

    return [
        f"UI component '{Path(f).name}' changed without E2E test update"
        for f in ui_files[:5]  # cap at 5 to avoid noise
    ]


MODULE_START = re.compile(r"(?:^|\]|\s)(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+")
HUNK_IN_TEST_MODULE = re.compile(r"^@@[^@]*@@.*\bmod\s+tests?\b")
NOT_A_WORD = re.compile(r"[\W_]+")
# Entry points the language runs itself; no test calls them by name.
RUN_BY_THE_LANGUAGE = frozenset({"main", "init"})


def is_test_file_in_diff(filepath: str) -> bool:
    """A test file by the long-standing name patterns or by its language's own convention."""
    return bool(DIFF_TEST_FILE_PATTERN.search(filepath)) or is_test_path(filepath)


def added_lines(diff_text: str) -> Iterator[Tuple[str, Optional[Language], str, bool]]:
    """Each added line of a unified diff: (file, its language, the line without its `+`, is it test code).

    Test code is a line in a test file, or below `#[cfg(test)]` in a language that keeps tests
    beside the code. Git names the enclosing `mod tests` in a hunk header, which counts too.
    """
    current_file: Optional[str] = None
    language: Optional[Language] = None
    in_tests = False
    after_marker = False  # the last code line was `#[cfg(test)]`: tests start if a module follows
    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            match = DIFF_FILE.search(line)
            current_file = match.group(1) if match else None
            language = language_for(current_file) if current_file else None
            in_tests = bool(current_file) and is_test_file_in_diff(current_file)
            after_marker = False
            continue
        if current_file is None or line.startswith(("+++ ", "--- ")):
            continue
        inline = language.inline_tests if language is not None else None
        if inline is not None and not in_tests:
            code = line[1:] if line[:1] in "+ " else None
            if HUNK_IN_TEST_MODULE.match(line):
                in_tests = True
            elif code is not None and len(code) <= MAX_LINE:
                if (after_marker or inline.match(code)) and MODULE_START.search(code):
                    in_tests = True
                elif inline.match(code):
                    after_marker = True
                elif code.strip() and not code.lstrip().startswith(("#[", "//")):
                    after_marker = False
        if line.startswith("+"):
            text = line[1:]
            if current_file.endswith(".ipynb"):  # a notebook's code is JSON strings, one per line
                cell_line = NOTEBOOK_LINE.match(text)
                text = cell_line.group(1).replace('\\"', '"') if cell_line else text
            yield current_file, language, text, in_tests


def _names_on_line(language: Optional[Language], text: str, in_tests: bool = False) -> List[str]:
    """The function this line starts, by its language (in test code, also the test it names)."""
    if len(text) > MAX_LINE:
        return []
    if language is None:
        for pattern in FUNCTION_DEF_PATTERNS:
            match = pattern.match("+" + text)
            if match:
                return [match.group(1)]
        return []
    named = language.named_test.match(text) if in_tests and language.named_test is not None else None
    if named:
        return [next(group for group in named.groups() if group)]
    name = function_name(language, text)
    return [name] if name else []


MIN_NAME_INSIDE_A_WORD = 4
COMMENT_STARTS = ("//", "#", "*", "/*", "--")


def _squashed(name: str) -> str:
    return NOT_A_WORD.sub("", name).lower()


def _has_test(name: str, language: Optional[Language], test_names: List[str], test_lines: List[str]) -> bool:
    """Is there a test for this new function among the tests the same change adds?

    Python keeps its rule: a test named after the function. Other languages name tests in
    sentences or CamelCase and often keep them in the same file, so there a test whose name
    holds the function's name, or added test code that uses the function, also counts.
    """
    if language is None or language.name_must_match:
        return any(name in test_name or name.lower() in test_name.lower() for test_name in test_names)
    used = re.compile(r"(?<![\w])" + re.escape(name) + r"(?![\w])", re.IGNORECASE)
    squashed = _squashed(name)
    if len(squashed) >= MIN_NAME_INSIDE_A_WORD:
        if any(squashed in _squashed(test_name) for test_name in test_names):
            return True
    elif any(used.search(test_name) for test_name in test_names):  # `id` is not found inside `invalid`
        return True
    return any(used.search(line) for line in test_lines if not line.lstrip().startswith(COMMENT_STARTS))


def _functions_taken_out(diff_text: str) -> Dict[str, set]:
    """The functions whose line the diff removes, by file. One that is also added was changed, not written new."""
    current_file, language, gone = None, None, {}
    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            match = DIFF_FILE.search(line)
            current_file = match.group(1) if match else None
            language = language_for(current_file) if current_file else None
        elif current_file and line.startswith("-") and not line.startswith("--- "):
            gone.setdefault(current_file, set()).update(_names_on_line(language, line[1:]))
    return gone


def check_diff_for_untested_functions(diff_text: str) -> List[str]:
    """Scan a unified diff for new functions/methods without corresponding tests.

    Returns list of warning strings, one per untested function.
    Empty list = all new functions have tests (or no new functions).
    """
    return [f"{filepath}: new function '{name}' has no corresponding test" for filepath, name in untested_functions(diff_text)]


def untested_functions(diff_text: str, among: Optional[Collection[Tuple[str, str]]] = None) -> List[Tuple[str, str]]:
    """(file, name) of each new function in a unified diff without a test in it; only those in ``among`` when given."""
    if not diff_text.strip():
        return []

    source_functions: Dict[str, List[Tuple[str, Optional[Language]]]] = {}
    test_names: List[str] = []
    test_lines: List[str] = []
    marked_file, previous = None, ""

    for filepath, language, text, in_tests in added_lines(diff_text):
        was_marked = marked_file == filepath
        is_marker = language is not None and language.test_marker is not None and language.test_marker.match(text)
        overridden = previous.strip().lower() == "@override"
        previous = text
        if in_tests:
            test_lines.append(text)
        if is_marker:
            marked_file = filepath
            continue
        names = [name for name in _names_on_line(language, text, in_tests or was_marked) if not DUNDER_RE.match(name)]
        if not names:
            if text.strip() and not text.lstrip().startswith(("#[", "@", "//")):
                marked_file = None
            continue
        marked_file = None
        if in_tests or was_marked:
            test_names.extend(names)
            continue
        if DIFF_TDD_EXEMPT_DIRS.search(filepath) or DIFF_NON_CODE_FILE_PATTERN.search(filepath):
            continue
        if language is not None and not language.name_must_match and (overridden or names[0] in RUN_BY_THE_LANGUAGE):
            continue
        source_functions.setdefault(filepath, []).append((names[0], language))

    untested = []
    had = _functions_taken_out(diff_text)
    for filepath, functions in source_functions.items():
        for name, language in functions:
            if among is not None and (filepath, name) not in among:
                continue
            if name in had.get(filepath, ()):  # its line was changed: not a new function
                continue
            if not _has_test(name, language, test_names, test_lines):
                untested.append((filepath, name))
    return untested


def check_diff_for_noqa_in_tests(diff_text: str) -> List[str]:
    """Scan a unified diff for lint checks switched off in test code.

    Adding `# noqa` (or `// eslint-disable`, `//nolint`, `#[allow(clippy::...)]`,
    `@SuppressWarnings`, and the like) to tests is almost always a sign the agent is
    fighting the linter instead of fixing the actual issue.

    Returns list of warning strings, one per offending line.
    """
    if not diff_text.strip():
        return []

    warnings: List[str] = []
    for filepath, language, code, in_tests in added_lines(diff_text):
        if not in_tests or code.startswith("+"):  # `++`: a diff quoted inside a test string
            continue
        if len(code) > MAX_LINE or language is None:
            continue  # generated lines and documents are not test code
        if re.search(r"[^\"']\s+#\s*noqa\b", code):
            # actual code with a directive at end-of-line, not a string or docstring that mentions it
            if not code.lstrip().startswith(("#", '"""', "'''")):
                warnings.append(
                    f"{filepath}: added '# noqa' suppression in test file — "
                    "fix the lint issue instead of suppressing it"
                )
            continue
        found = SUPPRESSION.search(code)
        if (found and _suppression_fits(found.group(0), language)
                and len(IN_QUOTES.findall(code[:found.start()])) % 2 == 0):  # in its own language, not inside a string
            warnings.append(
                f"{filepath}: added '{found.group(0).strip()}' suppression in test code — "
                "fix the lint issue instead of suppressing it"
            )
    return warnings


# Assertions that cannot fail, on added lines in test files. Expected values
# must come from an independent source (a literal, a worked example, the
# spec); an assertion that compares a thing to itself, or asserts a constant
# truth, passes by construction and proves nothing.
TAUTOLOGY_PATTERNS = [
    re.compile(r"^\s*assert\s+True\s*(#.*)?$"),
    re.compile(r"assertTrue\(\s*True\s*\)"),
    re.compile(r"expect\(\s*true\s*\)\.(toBe\(\s*true\s*\)|toBeTruthy\(\))"),
    re.compile(r"^\s*assert\s+(?P<a>[^=!<>]+?)\s*==\s*(?P=a)\s*(#.*)?$"),
    re.compile(r"expect\(\s*(?P<e>[^()]+?)\s*\)\.(toBe|toEqual|toStrictEqual)\(\s*(?P=e)\s*\)"),
]
# The same, in the spelling of one language, looked for only in that language's files: a Python
# test that holds `assert!(true)` in a string is testing this check, not using it.
JVM_TAUTOLOGIES = [
    re.compile(r"\bassertTrue\(\s*true\s*\)|^\s*assert\(\s*true\s*\)"),
    re.compile(r"\bassertEquals\(\s*(?P<j>[^,()]+?)\s*,\s*(?P=j)\s*\)"),
]
TAUTOLOGIES_BY_LANGUAGE = {
    "rust": [
        re.compile(r"\bassert!\(\s*true\s*\)"),
        re.compile(r"\bassert_eq!\(\s*(?P<r>[^,()]+?)\s*,\s*(?P=r)\s*\)"),
    ],
    "java": JVM_TAUTOLOGIES, "kotlin": JVM_TAUTOLOGIES, "scala": JVM_TAUTOLOGIES,
    "go": [
        re.compile(r"\bassert\.True\(\s*t\s*,\s*true\s*\)"),
        re.compile(r"\b(?:assert|require)\.Equal\(\s*t\s*,\s*(?P<g>[^,()]+?)\s*,\s*(?P=g)\s*\)"),
    ],
    "swift": [
        re.compile(r"\bXCTAssert(?:True)?\(\s*true\s*\)"),
        re.compile(r"\bXCTAssertEqual\(\s*(?P<s>[^,()]+?)\s*,\s*(?P=s)\s*\)"),
    ],
    "dart": [
        re.compile(r"\bexpect\(\s*true\s*,\s*(?:isTrue|true)\s*\)"),
        re.compile(r"\bexpect\(\s*(?P<d>[^,()]+?)\s*,\s*(?:equals\(\s*)?(?P=d)\s*\)"),
    ],
}
# Which languages each way of switching a check off belongs to.
SUPPRESSION_LANGUAGES = (
    ("eslint-disable", "javascript"), ("@ts-", "javascript"), ("nolint", "go"), ("allow(clippy", "rust"),
    ("@SuppressWarnings", "java kotlin scala"), ("@Suppress", "kotlin"), ("swiftlint", "swift"),
    ("ignore", "dart"), ("scalastyle", "scala"), ("scalafix", "scala"),
)


def _suppression_fits(found: str, language: Language) -> bool:
    return any(mark in found and language.name in names.split() for mark, names in SUPPRESSION_LANGUAGES)


def check_diff_for_tautological_tests(diff_text: str) -> List[str]:
    """Scan a unified diff for added test assertions that cannot fail.

    Returns one "<file>: <line>" string per offending added line of test code.
    """
    if not diff_text.strip():
        return []

    findings: List[str] = []
    for filepath, language, content, in_tests in added_lines(diff_text):
        if not in_tests or content.startswith("+") or len(content) > MAX_LINE:
            continue
        own = TAUTOLOGIES_BY_LANGUAGE.get(language.name, []) if language is not None else []
        if any(pattern.search(content) for pattern in TAUTOLOGY_PATTERNS + own):
            findings.append(f"{filepath}: {content.strip()}")
    return findings
