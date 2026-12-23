"""Mechanical code quality scoring — no agent self-reporting.

Scans the project for objective, measurable quality signals.
Called by finalize_report.py to compute evaluate dimension scores.
The agent cannot raise these scores — they come from the code itself.

Every threshold and penalty is a named constant below so the scoring policy
can be read (and tuned) in one place.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path
from typing import List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from languages import (  # noqa: E402
    SKIPPED_FOLDERS, Language, count_tests, function_lengths, is_test_path, language_for, read_code,
)

# --- Thresholds ---------------------------------------------------------------
LONG_FUNCTION_LINES = 30        # code_quality: a function longer than this is "long"
VERY_LONG_FUNCTION_LINES = 50   # efficiency: longer than this is "very long"
LARGE_FILE_LINES = 500          # code_quality: a module longer than this is "large"

# --- Code quality penalties (start at 100) ------------------------------------
PENALTY_PER_LONG_FUNCTION = 3
MAX_PENALTY_LONG_FUNCTIONS = 30
PENALTY_PER_LARGE_FILE = 10
MAX_PENALTY_LARGE_FILES = 20
PENALTY_PER_BARE_EXCEPT = 5
MAX_PENALTY_BARE_EXCEPTS = 15

# --- Security penalties (start at 100) ----------------------------------------
PENALTY_PER_SHELL_TRUE = 15
MAX_PENALTY_SHELL_TRUE = 40
PENALTY_PER_HARDCODED_SECRET = 20
MAX_PENALTY_HARDCODED_SECRETS = 40

# --- Test quality (start at TEST_BASE_SCORE, add bonuses, subtract penalties) --
TEST_BASE_SCORE = 50            # for having any tests at all
DENSITY_POINTS_PER_TEST_PER_FILE = 15
MAX_DENSITY_BONUS = 35
TESTS_PER_COUNT_BONUS_POINT = 5
MAX_COUNT_BONUS = 10
PENALTY_PER_SLOPPY_ASSERTION = 5
MAX_PENALTY_SLOPPY_ASSERTIONS = 20

# --- Efficiency (start at 100) -------------------------------------------------
PENALTY_PER_VERY_LONG_FUNCTION = 5
MAX_PENALTY_VERY_LONG_FUNCTIONS = 30
EFFICIENCY_SCORE_NO_SOURCE = 90  # nothing to measure; not a perfect 100

# --- Completeness proxy ---------------------------------------------------------
COMPLETENESS_WITH_TESTS = 100
COMPLETENESS_WITHOUT_TESTS = 30

# A secret written into the code: `password = "..."`, Go's `:=`, a typed `val apiKey: String = "..."`
SECRET_PATTERNS = re.compile(
    r"""(?:password|secret|api_key|apikey|token|auth_token)"""
    r"""(?:\s*:\s*[\w&<>\[\]?' ]+)?\s*:?=\s*['"][^'"]{4,}['"]""",
    re.IGNORECASE,
)

# Assertions that check next to nothing, in each test framework's spelling
SLOPPY_ASSERTIONS = re.compile(
    r"assert\s+True\b|assertTrue\s*\(\s*[Tt]rue\s*\)|assertIsNotNone|toBeTruthy"
    r"|assert!\(\s*true\s*\)|assertNotNull\s*\(|assert\.True\(\s*t\s*,\s*true\s*\)|assert\.NotNil\("
    r"|XCTAssert(?:True)?\(\s*true\s*\)|XCTAssertNotNil\(|expect\(\s*true\s*,\s*(?:isTrue|true)\s*\)"
)


def _code_files(project_dir: Path) -> List[Tuple[Path, str, Language]]:
    """Every file the language table has rules for: (path, path from the project, language).

    Hidden folders and folders of generated or third-party code are left out.
    """
    found = []
    for folder, subfolders, names in os.walk(project_dir):
        subfolders[:] = sorted(d for d in subfolders if not d.startswith(".") and d not in SKIPPED_FOLDERS)
        for name in sorted(names):
            language = language_for(name)
            if language is None or name.startswith("."):
                continue
            path = Path(folder) / name
            found.append((path, path.relative_to(project_dir).as_posix(), language))
    return found


def _source_files(project_dir: Path) -> List[Tuple[Path, Language]]:
    return [(path, language) for path, relative, language in _code_files(project_dir) if not is_test_path(relative)]


def _count_long_functions(path: Path, language: Language, threshold: int = LONG_FUNCTION_LINES) -> int:
    """Count functions longer than threshold lines: Python by its syntax tree, brace languages by their braces."""
    content = read_code(path)
    if content is None:
        return 0
    if language.name != "python":
        return sum(1 for length in function_lengths(language, content) if length > threshold)
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return 0
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.end_lineno - node.lineno + 1 > threshold:
                count += 1
    return count


def _matches(pattern, content: str) -> int:
    return len(pattern.findall(content)) if pattern is not None else 0


def _capped(count: int, per_item: int, cap: int) -> int:
    """Penalty or bonus for `count` items at `per_item` each, capped at `cap`."""
    return min(count * per_item, cap)


def check_code_quality(project_dir: Path) -> dict:
    """Scan for code quality signals. Returns score and details."""
    source_files = _source_files(project_dir)
    if not source_files:
        return {"score": 100, "long_functions": 0, "large_files": 0,
                "bare_excepts": 0, "source_files": 0}

    long_functions = large_files = bare_excepts = 0
    for path, language in source_files:
        long_functions += _count_long_functions(path, language)
        content = read_code(path)
        if content is None:
            continue
        if content.count("\n") > LARGE_FILE_LINES:
            large_files += 1
        bare_excepts += _matches(language.swallowed_error, content)

    score = 100
    score -= _capped(long_functions, PENALTY_PER_LONG_FUNCTION, MAX_PENALTY_LONG_FUNCTIONS)
    score -= _capped(large_files, PENALTY_PER_LARGE_FILE, MAX_PENALTY_LARGE_FILES)
    score -= _capped(bare_excepts, PENALTY_PER_BARE_EXCEPT, MAX_PENALTY_BARE_EXCEPTS)

    return {
        "score": max(0, score),
        "long_functions": long_functions,
        "large_files": large_files,
        "bare_excepts": bare_excepts,
        "source_files": len(source_files),
    }


def check_security(project_dir: Path) -> dict:
    """Scan for security issues. Returns score and details."""
    shell_true_count = hardcoded_secrets = 0
    for path, language in _source_files(project_dir):
        content = read_code(path)
        if content is None:
            continue
        shell_true_count += _matches(language.shell, content)
        hardcoded_secrets += len(SECRET_PATTERNS.findall(content))

    score = 100
    score -= _capped(shell_true_count, PENALTY_PER_SHELL_TRUE, MAX_PENALTY_SHELL_TRUE)
    score -= _capped(hardcoded_secrets, PENALTY_PER_HARDCODED_SECRET, MAX_PENALTY_HARDCODED_SECRETS)

    return {
        "score": max(0, score),
        "shell_true_count": shell_true_count,
        "hardcoded_secrets": hardcoded_secrets,
    }


def check_test_quality(project_dir: Path) -> dict:
    """Scan tests for quality signals, wherever the language keeps them. Returns score and details."""
    files = _code_files(project_dir)
    source_count = sum(1 for _, relative, _ in files if not is_test_path(relative))
    languages_seen = sorted({language.name for _, _, language in files})

    test_count = sloppy_assertions = files_with_tests = 0
    for path, relative, language in files:
        in_test_file = is_test_path(relative)
        content = read_code(path)
        if content is None:
            continue
        found = count_tests(language, content, in_test_file)
        test_count += found
        if in_test_file or found:  # a Rust source file with a test module carries assertions too
            files_with_tests += 1
            sloppy_assertions += len(SLOPPY_ASSERTIONS.findall(content))

    if not files_with_tests:
        return {"score": 0, "test_count": 0, "test_files": 0, "sloppy_assertions": 0,
                "source_files": source_count, "languages": languages_seen}

    score = TEST_BASE_SCORE
    if source_count:
        density = test_count / source_count
        score += min(int(density * DENSITY_POINTS_PER_TEST_PER_FILE), MAX_DENSITY_BONUS)
    score += min(test_count // TESTS_PER_COUNT_BONUS_POINT, MAX_COUNT_BONUS)
    score -= _capped(sloppy_assertions, PENALTY_PER_SLOPPY_ASSERTION, MAX_PENALTY_SLOPPY_ASSERTIONS)

    return {
        "score": max(0, min(100, score)),
        "test_count": test_count,
        "test_files": files_with_tests,
        "sloppy_assertions": sloppy_assertions,
        "source_files": source_count,
        "languages": languages_seen,
    }


def check_efficiency(project_dir: Path) -> dict:
    """Check for efficiency issues. Returns score and details."""
    source_files = _source_files(project_dir)
    if not source_files:
        return {"score": EFFICIENCY_SCORE_NO_SOURCE, "very_long_functions": 0, "source_files": 0}

    very_long_functions = sum(
        _count_long_functions(path, language, threshold=VERY_LONG_FUNCTION_LINES) for path, language in source_files
    )
    score = 100 - _capped(
        very_long_functions, PENALTY_PER_VERY_LONG_FUNCTION, MAX_PENALTY_VERY_LONG_FUNCTIONS
    )

    return {
        "score": max(0, score),
        "very_long_functions": very_long_functions,
        "source_files": len(source_files),
    }


def score_codebase(project_dir: Path) -> dict:
    """Run all mechanical checks and return dimension scores.

    Returns dict with keys matching EVAL_DIMENSION_WEIGHTS:
    completeness, code_quality, security, test_quality, efficiency.
    All values are integers 0-100. Completeness here is only a proxy
    (tests exist); finalize_report adjusts it from the real test/lint re-run.
    """
    quality = check_code_quality(project_dir)
    security = check_security(project_dir)
    tests = check_test_quality(project_dir)
    efficiency = check_efficiency(project_dir)
    completeness = COMPLETENESS_WITH_TESTS if tests["test_count"] > 0 else COMPLETENESS_WITHOUT_TESTS

    return {
        "completeness": completeness,
        "code_quality": quality["score"],
        "security": security["score"],
        "test_quality": tests["score"],
        "efficiency": efficiency["score"],
    }
