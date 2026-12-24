"""Where a test begins and ends in a file, and whether it is skipped: a requirement tag counts only at a test that runs.

Text only, no parser. In languages other than Python the end of a test is found twice, by its brackets and by its
indentation, and the later of the two counts: brackets are wrong when text such as JSX holds a lone quote, indentation
is wrong when the file is not laid out.

Standard library only.
"""

from __future__ import annotations

import re
from typing import List, NamedTuple, Optional, Tuple

JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
HASH_COMMENTS = (".rb", ".php")
# In these a single quote holds one character (or starts a Rust lifetime), not a text.
SINGLE_CHARACTER = (".go", ".rs", ".java", ".kt", ".scala", ".cs", ".swift")
# How far above a test a comment or decorator may start and still belong to it.
LINES_ABOVE_A_TEST = 12
MAX_TEST_LINES = 2000  # brackets that never close are not followed further than this
COMMENT_STARTS = ("//", "#", "/*", "*", "--", "@", "[")
ATTRIBUTE = re.compile(r"^\s*(?:@\w|#!?\[|\[\w)")

SKIP_MARK = re.compile(r"^\s*(?:@(?:Disabled|Ignore)\b|#\[ignore\b|\[(?:Ignore|Skip)\b|\[(?:Fact|Theory|Test|TestMethod)\([^\]]*\b(?:Skip|Ignore)\s*=)")
SKIPPED_JS = re.compile(r"(?<![\w.])(?:it|test)(?:\.\w+)*?\.(?:skip|todo|fixme)\b")
SKIPPED_JS_GROUP = re.compile(r"(?<![\w.])(?:xdescribe|(?:test\.)?describe(?:\.\w+)*?\.(?:skip|fixme))\b")
SKIPPED_RUBY = re.compile(r"\bskip:\s*(?!false\b|nil\b)")
SKIPS_FIRST = re.compile(r"^\s*(?:t\.Skip(?:f|Now)?\(|\$this->markTest(?:Skipped|Incomplete)\(|self::markTestSkipped\(|throw\s+XCTSkip\b|skip\b\s*(?:$|['\"(]))")

PYTHON_SKIP_MARK = re.compile(r"^\s*@(?:pytest\.mark\.skip|(?:unittest\.)?skip)\b(?!\.)")
PYTHON_FILE_SKIP = re.compile(r"^pytestmark\s*=.*\bmark\.skip\b", re.MULTILINE)
PYTHON_SKIPS_FIRST = re.compile(r"^\s*(?:pytest\.skip|self\.skipTest)\(")
PYTHON_CLASS = re.compile(r"^(\s*)class\s+\w+")


class Place(NamedTuple):
    start: int
    end: int  # the last line of the test
    runs: bool


def _blank(text: str, name: str) -> List[str]:
    """The file's lines with every comment and text taken out, so that the brackets left are code."""
    parts = [r"//[^\n]*", r"/\*.*?\*/", r'"""(?:\\.|[^\\])*?"""']
    if name.endswith(HASH_COMMENTS):
        parts.append(r"#(?!\[|\{)[^\n]*")
    if name.endswith(JS):  # a regular expression: only where a value can stand
        parts.append(r"(?<=[(,=:\[!&|?{};])[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/")
    parts.append(r'"(?:\\.|[^"\\\n])*"')
    parts.append(r"'(?:\\[^\n][^'\n]{0,8}|[^'\\\n])'" if name.endswith(SINGLE_CHARACTER) else r"'(?:\\.|[^'\\\n])*'")
    parts.append(r"`[^`]*`" if name.endswith(".go") else r"`(?:\\.|[^`\\])*`")
    return re.sub("|".join(parts), lambda hit: "\n" * hit.group(0).count("\n"), text, flags=re.DOTALL).split("\n")


def _bracket_counts(code: List[str], opening: str, closing: str) -> List[Tuple[int, int]]:
    return [(sum(map(line.count, opening)), sum(map(line.count, closing))) for line in code]


def _end_by_brackets(counts: List[Tuple[int, int]], start: int) -> int:
    """The line on which everything opened since ``start`` is closed again. Looked for within MAX_TEST_LINES."""
    depth, opened = 0, False
    last = min(len(counts), start + MAX_TEST_LINES)
    for at in range(start, last):
        opens, closes = counts[at]
        depth += opens - closes
        opened = opened or opens > 0
        if opened and depth <= 0:
            return at
    return last - 1


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _end_by_indent(lines: List[str], start: int) -> int:
    """The last line that is indented deeper than the test's first line, and what closes it."""
    own, end, inside = _indent(lines[start]), start, False
    for at in range(start + 1, len(lines)):
        line = lines[at]
        if not line.strip():
            continue
        if _indent(line) > own:
            inside, end = True, at
        elif inside or not (ATTRIBUTE.match(lines[at - 1]) or line.lstrip().startswith("{")):
            return at if inside and re.match(r"\s*(?:[})\]]|end\b)", line) else end
        else:
            end = at
    return end


def _marked_skipped(lines: List[str], start: int) -> bool:
    """A skip mark among the lines that stand directly above and below the test's first line."""
    at = start
    while at >= 0 and at > start - LINES_ABOVE_A_TEST and (at == start or lines[at].lstrip().startswith(COMMENT_STARTS)):
        if SKIP_MARK.match(lines[at]):
            return True
        at -= 1
    at = start
    while at < len(lines) and ATTRIBUTE.match(lines[at]):
        if SKIP_MARK.match(lines[at]):
            return True
        at += 1
    return False


def _skips_itself(lines: List[str], start: int, end: int) -> bool:
    """True when the first statement of the test's body skips it."""
    at = start
    while at < end and (ATTRIBUTE.match(lines[at]) or lines[at].strip() == "{"):
        at += 1
    body = (line for line in lines[at + 1:end + 1] if line.strip() and line.strip() != "{" and not line.lstrip().startswith(("//", "#", "*", "/*")))
    return bool(SKIPS_FIRST.match(next(body, "")))


def places(name: str, text: str, starts: "re.Pattern[str]") -> List[Place]:
    """Every test in a file of another language than Python."""
    lines, code = text.split("\n"), _blank(text, name)
    is_js = name.endswith(JS)
    counts = _bracket_counts(code, *(("({[", ")}]") if is_js else ("{", "}")))
    firsts = [at for at, line in enumerate(lines) if starts.search(line) and not line.lstrip().startswith(("//", "*", "/*"))
              or "@test" in line and name.endswith(".php")]
    groups = [
        range(at, _end_by_brackets(counts, at) + 1) for at, line in enumerate(code) if is_js and SKIPPED_JS_GROUP.search(line)
    ]
    found: List[Place] = []
    for position, start in enumerate(firsts):
        by_brackets = start if name.endswith(".rb") else _end_by_brackets(counts, start)
        end = max(by_brackets, _end_by_indent(lines, start))
        if not is_js:  # tests do not stand inside each other there, so one ends where the next begins
            end = min([end] + [one - 1 for one in firsts[position + 1:position + 3] if one > start + 1])
        skipped = (
            (is_js and SKIPPED_JS.search(lines[start])) or (name.endswith(".rb") and SKIPPED_RUBY.search(lines[start]))
            or _marked_skipped(lines, start) or _skips_itself(lines, start, end) or any(start in group for group in groups)
        )
        found.append(Place(start, end, not skipped))
    return found


def test_at(lines: List[str], index: int, tests: List[Place]) -> Optional[Place]:
    """The test that runs and that a tag on this line belongs to: the one just below its comment block, or one it stands in."""
    first = {one.start: one for one in tests}
    if index not in first and lines[index].lstrip().startswith(COMMENT_STARTS):
        for below in range(index + 1, min(index + 1 + LINES_ABOVE_A_TEST, len(lines))):
            if below in first:
                return first[below] if first[below].runs else None
            if not lines[below].lstrip().startswith(COMMENT_STARTS):
                break
    around = [one for one in tests if one.start <= index <= one.end and one.runs]
    return around[-1] if around else None


def python_is_skipped(lines: List[str], start: int) -> bool:
    """True when this Python test or test class is skipped always: by a mark on it or on a class around it, or by its first line."""
    if PYTHON_FILE_SKIP.search("\n".join(lines)):
        return True
    body = (line for line in lines[start + 1:] if line.strip() and not line.lstrip().startswith("#"))
    if PYTHON_SKIPS_FIRST.match(next(body, "")):
        return True
    at: Optional[int] = start
    while at is not None:
        indent = _indent(lines[at])
        above = at - 1
        while above >= 0 and lines[above].strip() and _indent(lines[above]) >= indent and not re.match(r"\s*(?:async\s+def|def|class)\b", lines[above]):
            if PYTHON_SKIP_MARK.match(lines[above]):
                return True
            above -= 1
        at = next((one for one in range(at - 1, -1, -1) if indent and PYTHON_CLASS.match(lines[one]) and _indent(lines[one]) < indent), None)
    return False
