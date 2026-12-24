#!/usr/bin/env python3
"""The pilot-assist code check: common errors and security flaws on the lines a run changed.

A script, no agent, and the same for every language: it takes the lines the
run added from git and holds each against a table of patterns. A pattern
either applies to every language or names the file endings it is for.

What it looks for:

- a value that can be null used as if it never were (the "null pointer" kind
  of crash), in the forms that can be read off one line:
  ``re.match(...).group()``, ``data.get("user")["name"]``,
  ``document.querySelector(...).value``, ``x!!``, ``.unwrap()``,
  ``Optional.get()`` straight after a lookup;
- common errors: an ``except``/``catch`` that hides every error, a list or
  dict as a default argument, ``is`` compared with a literal;
- security flaws: a password or key written into the code, SQL built by
  putting values into the text, ``eval`` on a value, a shell command built
  from a value, unsafe loading, a switched-off certificate check, a page
  built from unescaped values, a file opened to everyone.

A finding blocks precommit. Lines the run did not change are left alone, and
so are tests. This is a pattern check: it finds the direct forms, not a null
that travels through three functions; the project's own type checker and
linter (the `lint` command in gates.json) are what find those.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pilot_assist_record as work_record
from strict_mode import is_test_file

CONFIG_SWITCH = "pilot_assist_code_check"
MAX_LISTED = 10
MAX_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 2000
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
COMMENT_LINE = re.compile(r"^\s*(//|/\*|\*|--\s|<!--)")
HASH_COMMENT_LINE = re.compile(r"^\s*#")
HASH_COMMENTS = (".py", ".rb", ".sh", ".php")  # where a line that starts with # is a remark (in JS it is a private field)
TRAILING_COMMENT = {"#": re.compile(r"\s+#\s.*$"), "//": re.compile(r"\s+//\s.*$")}
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|specs|e2e|testdata|fixtures)/|(_test|_spec|\.test|\.spec|Test|Tests)\.\w+$")

PY = (".py",)
JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")
TS = (".ts", ".tsx")
JAVA = (".java",)
KOTLIN = (".kt", ".kts")
SWIFT = (".swift",)
RUST = (".rs",)
CSHARP = (".cs",)
RUBY = (".rb",)
PHP = (".php",)
GO = (".go",)
BRACES = JS + JAVA + KOTLIN + SWIFT + CSHARP + PHP
CODE = PY + JS + JAVA + KOTLIN + SWIFT + RUST + CSHARP + RUBY + PHP + GO + (".c", ".cc", ".cpp", ".h", ".hpp", ".sh", ".scala", ".dart")

NULL = "Handle the missing case before using the value"
SECRET_NAME = r"(?:password|passwd|pwd|secret|api_?key|access_?key|token|private_?key)"
SECRET = re.compile(
    r"(?P<name>[\w.\-\"']*" + SECRET_NAME + r"[\w\"']*)\s*(?::\s*[\w\[\]<>?]+\s*)?(?:=|:|=>|:=)\s*(?P<quote>[\"'`])(?P<value>[^\"'`\s]{6,})(?P=quote)",
    re.IGNORECASE,
)
NOT_A_SECRET_NAME = re.compile(
    r"(name|header|field|param|url|uri|path|file|prefix|suffix|env|type|label|message|error|prompt|hint|regex|pattern|"
    r"key_?id|length|bytes|ttl|expiry|timeout|placeholder|selector|input|typ|kind|scheme|alg|algorithm|cookie|endpoint|"
    r"storage|route|event|action|claim|attr|attribute|column|title)s?[\"']?$",
    re.IGNORECASE,
)
SQL_TEXT = re.compile(r"select\s.+\sfrom\s|insert\s+into\s|update\s+\S+\s+set\s|delete\s+from\s", re.IGNORECASE)
SQL_WORDS_IN_CAPITALS = re.compile(r"SELECT\s.+\sFROM\s|INSERT\s+INTO\s|UPDATE\s+\S+\s+SET\s|DELETE\s+FROM\s")
# What a sentence that happens to hold "select ... from" does not have.
SQL_SHAPE = re.compile(
    r"\bwhere\b|\bvalues\b|\bjoin\b|\border\s+by\b|\blimit\b|\*|\bexecute|\bquery|\bcursor\b|\bset\s+\w+\s*=|\binto\s+\w+\s*\(|"
    r"\bfrom\s+(?:\$?\{|#\{|%s|[\"']\s*\+)|\bsql\b|\bq\b\s*=",
    re.IGNORECASE,
)
# `$1` is a placeholder (the safe way); `$name` is a PHP or shell value put into the text.
VALUE_IN_TEXT = re.compile(r"\bf[\"']|\$\{|#\{|[\"']\s*\+\s*\w|\w\s*\+\s*[\"']|[\"']\s*%\s*[\w(]|\.format\(|\"\s*\.\s*\$|\$[A-Za-z_]\w*")
# An HTTP call, or a lookup that raises when there is nothing (Django's objects.get), not one that gives None.
HTTP_OWNER = re.compile(r"(requests|httpx|session|client|http|api|app|router|axios|fetch|objects|queryset)\s*$", re.IGNORECASE)
PY_GET_THEN_USE = re.compile(r"(?P<owner>[\w.\]\)]*)\.get\(\s*(?P<key>[\"'][^\"']*[\"']|\w+)\s*\)\s*(?:\[|\.(?!get\b|items\b|keys\b|values\b)\w)")


def _secret(line: str) -> bool:
    for found in SECRET.finditer(line):
        value = found.group("value")
        if NOT_A_SECRET_NAME.search(found.group("name").strip("\"'")):
            continue
        if len(set(value)) <= 2 or value.startswith(("<", "${", "{", "$", "%")) or re.fullmatch(r"[A-Z][A-Z0-9_]*", value):
            continue  # a placeholder, a reference to a setting, or the name of one
        if re.fullmatch(r"[A-Za-z_\-./: ]+", value) and re.search(SECRET_NAME, value, re.IGNORECASE):
            continue  # the name of the thing, not the thing ("auth_token", "Password", "/oauth/token")
        if re.search(r"(getenv|environ|process\.env|ENV\[|config\.|settings\.)", line):
            continue
        return True
    return False


def _sql_from_values(line: str) -> bool:
    if not (SQL_TEXT.search(line) and VALUE_IN_TEXT.search(line)):
        return False
    return bool(SQL_WORDS_IN_CAPITALS.search(line) or SQL_SHAPE.search(line))


JS_FIND_THEN_USE = re.compile(
    r"(?P<owner>[\w$.\]\)]*)\.(?P<call>find|match|exec)\((?P<args>(?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)\s*(?:\.(?!then\b|catch\b|finally\b)\w|\[)"
)
NOT_AN_ARRAY = re.compile(r"(?:^|[.(])\$\w*$|\$\([^()]*\)$|(?:^|\.)[A-Z][a-z]\w*$")  # a page selection, or a Model (not a CONSTANT)
LIST_INDEX = re.compile(r"^(?:\d+|[ijkn]|idx|pos|position|\w*[iI]ndex|\w+\s*[-+]\s*1|\w+\.(?:size|length)\(\)\s*-\s*1)$")
JAVA_GET_THEN_USE = re.compile(r"\.get\(\s*(?P<key>[\"\w.+\- ()]+?)\s*\)\s*\.(?!get\b)\w+\(")
GO_ERROR_DROPPED = re.compile(r"^\s*\w+\s*,\s*_\s*:?=\s*.+\(.*\)\s*$")
GO_TYPE_ASSERTION = re.compile(r"\.\(\s*[\w.*\[\]]+\s*\)\s*$")
WEAK_RANDOM_SECRET = re.compile(
    r"(?P<name>\w*(?:password|passwd|secret|token|api_?key|otp|nonce|salt)\w*)\s*(?::\s*\w+\s*)?:?=\s*.*"
    r"(?:\brandom\.\w+\(|Math\.random\(|\bnew Random\(|\brand\(|\bmt_rand\(|math/rand|rand\.Intn\()",
    re.IGNORECASE,
)
A_COUNT = re.compile(r"^(?:num|n|count|max|min|len|total)_|_(?:count|length|len|size|limit)$", re.IGNORECASE)


def _js_find_then_use(line: str) -> bool:
    for found in JS_FIND_THEN_USE.finditer(line):
        if found.group("call") == "find":
            owner, args = found.group("owner"), found.group("args").strip()
            # A database model's or a page selection's find() gives a query or a selection, never nothing.
            if NOT_AN_ARRAY.search(owner) or re.fullmatch(r"[\"'`][^\"'`]*[\"'`]", args):
                continue
        return True
    return False


def _java_get_then_use(line: str) -> bool:
    """A map's get() used at once. A list's get(0) or get(i) throws when it is out of range and gives no null."""
    return any(not LIST_INDEX.match(found.group("key").strip()) for found in JAVA_GET_THEN_USE.finditer(line))


def _go_error_dropped(line: str) -> bool:
    return bool(GO_ERROR_DROPPED.search(line)) and not GO_TYPE_ASSERTION.search(line)  # `v, _ := x.(string)` gives no error


def _weak_random_secret(line: str) -> bool:
    return any(not A_COUNT.search(found.group("name")) for found in WEAK_RANDOM_SECRET.finditer(line))


PLAIN_HTTP = re.compile(
    r"\b(?:fetch|get|post|put|patch|delete|request|axios|urlopen|curl|connect|open|base_?url|api_?url|endpoint|host|url|uri|webhook)\w*\b"
    r"[^\"'`]*[\"'`]http://(?!localhost\b|127\.|0\.0\.0\.0|\[::1\]|host\.docker\.internal|[\w.-]*\.(?:local|test|internal)\b|www\.w3\.org|"
    r"schemas\.|xmlns|json-schema\.org|example\.)",
    re.IGNORECASE,
)
LOG_CALL = re.compile(r"\b(?:log(?:ger|ging)?|console|print\w*|println|puts|fmt\.Print\w*|System\.out|Log)\b\s*[.(]", re.IGNORECASE)
PERSONAL = re.compile(
    r"\b\w*(?:password|passwd|ssn|social_?security|card_?number|credit_?card|cvv|iban|date_?of_?birth|\bdob)\w*\b", re.IGNORECASE)
INTERPOLATED = re.compile(r"\$?\{[^{}]*\}|#\{[^{}]*\}")


def _plain_http(line: str) -> bool:
    return bool(PLAIN_HTTP.search(line))


def _personal_data_logged(line: str) -> bool:
    """A personal value handed to a log call: as a variable, or put into the text. The word in a message is not one."""
    call = LOG_CALL.search(line)
    if not call:
        return False
    rest = line[call.start():]
    for found in PERSONAL.finditer(rest):
        if not _in_quotes(rest, found.start()):
            return True
    return any(PERSONAL.search(part) for part in INTERPOLATED.findall(rest))


IS_LITERAL = re.compile(r"\bis\s+(?:not\s+)?(?:[\"']|-?\d)")


def _in_quotes(line: str, position: int) -> bool:
    before = re.sub(r"\\.", "", line[:position])
    return any(before.count(mark) % 2 for mark in ("\"", "'", "`"))


def _is_with_a_literal(line: str) -> bool:
    return any(not _in_quotes(line, found.start()) for found in IS_LITERAL.finditer(line))


TRIPLE_QUOTES = ('"""', "'''")
LONG_MARKS = {
    (".py",): TRIPLE_QUOTES, (".kt", ".kts", ".swift", ".java", ".scala", ".cs"): ('"""',),
    (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".go"): ("`",),
}


def in_long_strings(lines: List[str], relative: str = "") -> set:
    """Numbers of the lines that are text, not code: wholly inside a string that runs over several lines.

    The line that opens such a string and the line that closes it hold code
    too, so they are not in the set. A quote mark inside a comment or inside
    an ordinary string opens nothing: each line is read character by
    character, the way the language reads it.
    """
    marks: Tuple[str, ...] = next((found for endings, found in LONG_MARKS.items() if relative.endswith(endings)), ())
    if not marks:
        return set()
    comment = "#" if relative.endswith(HASH_COMMENTS) else "//"
    inside: set = set()
    open_mark = ""
    for number, line in enumerate(lines, start=1):
        started_inside = bool(open_mark)
        position, plain = 0, ""  # plain: the quote of an ordinary one-line string we are in
        while position < len(line):
            if open_mark:
                end = line.find(open_mark, position)
                if end < 0:
                    break
                position, open_mark = end + len(open_mark), ""
                continue
            char = line[position]
            if plain:
                if char == "\\":
                    position += 2
                    continue
                if char == plain:
                    plain = ""
                position += 1
                continue
            if line.startswith(comment, position):
                break
            mark = next((found for found in marks if line.startswith(found, position)), "")
            if mark:
                open_mark, position = mark, position + len(mark)
            else:
                if char in "\"'":
                    plain = char
                position += 1
        if started_inside and open_mark:
            inside.add(number)
    return inside


def _python_get_then_use(line: str) -> bool:
    for found in PY_GET_THEN_USE.finditer(line):
        key = found.group("key").strip("\"'")
        if HTTP_OWNER.search(found.group("owner")) or key.startswith(("/", "http")):
            continue  # an HTTP call, not a lookup
        return True
    return False


Check = Tuple[Optional[Tuple[str, ...]], object, str]
# (file endings it is for, or None for every language; a pattern or a function of the line; what is wrong and what to do)
CHECKS: List[Check] = [
    # --- a null used as if it never were ---
    (PY, re.compile(r"\b(?:re|\w*(?:pattern|regex|_re))\.(?:match|search|fullmatch)\((?:[^()]|\([^()]*\))*\)\s*(?:\.\w|\[)", re.IGNORECASE),
     f"match()/search() gives None when nothing matches, and its result is used at once. {NULL}"),
    (PY, _python_get_then_use, f".get() gives None when the key is missing, and its result is used at once. {NULL}"),
    (PY, re.compile(r"\bos\.getenv\(\s*[^,()]+\)\s*(?:\.\w|\[)"), f"os.getenv() gives None when the variable is not set. {NULL}"),
    (PY, re.compile(r"\bshutil\.which\([^()]*\)\s*(?:\.\w|\[)"), f"shutil.which() gives None when the program is not installed. {NULL}"),
    (JS, re.compile(r"\b(?:getElementById|querySelector|closest|namedItem)\((?:[^()]|\([^()]*\))*\)\s*(?:\.|\[)"),
     f"a lookup in the page gives null when nothing is found, and its result is used at once. {NULL} (or use ?.)"),
    (JS, _js_find_then_use,
     f"find()/match() gives nothing when there is no hit, and its result is used at once. {NULL} (or use ?.)"),
    (JS, re.compile(r"\b(?:localStorage|sessionStorage)\.getItem\([^()]*\)\s*\."), f"getItem() gives null when the key is not stored. {NULL}"),
    (JS, re.compile(r"\bJSON\.parse\(\s*(?:localStorage|sessionStorage)\.getItem\("), f"getItem() gives null when the key is not stored, and JSON.parse(null) gives null. {NULL}"),
    (TS, re.compile(r"[\w\)\]]!\s*(?:\.|\[)(?!=)"), f"`!` tells the compiler a value is never null without checking it. {NULL}"),
    (KOTLIN, re.compile(r"!!"), f"`!!` crashes when the value is null. {NULL} (?., ?:, or a check)"),
    (SWIFT, re.compile(r"\btry!|\bas!|[\w\)\]]!\s*\.(?!=)"), f"a forced unwrap crashes when the value is nil. {NULL} (if let, guard let, ??)"),
    (RUST, re.compile(r"\.unwrap\(\)"), f"unwrap() panics on None or Err. {NULL} (?, match, unwrap_or)"),
    (JAVA, re.compile(r"\.(?:findFirst|findAny|findById|max|min|reduce)\((?:[^()]|\([^()]*\))*\)\s*\.get\(\)"),
     f"Optional.get() throws when nothing was found. {NULL} (orElse, orElseThrow with a message, ifPresent)"),
    (JAVA + KOTLIN, re.compile(r"\.orElse\(\s*null\s*\)\s*\."), f"orElse(null) gives null, and it is used at once. {NULL}"),
    (JAVA + KOTLIN, _java_get_then_use, f"a map's get() gives null when the key is missing, and its result is used at once. {NULL}"),
    (CSHARP, re.compile(r"\.(?:FirstOrDefault|SingleOrDefault|LastOrDefault|Find)\((?:[^()]|\([^()]*\))*\)\s*\.(?!\?)"),
     f"...OrDefault() gives null when nothing is found, and its result is used at once. {NULL} (or use ?.)"),
    (CSHARP, re.compile(r"[\w\)\]]!\s*\.(?!=)"), f"`!` tells the compiler a value is never null without checking it. {NULL}"),
    (RUBY, re.compile(r"\.(?:find_by|find|detect|match)\b(?:\([^()]*\)|\s*\{[^{}]*\})\s*\.(?!nil\?|present\?|blank\?)\w"),
     f"find/match gives nil when there is no hit, and its result is used at once. {NULL} (or use &.)"),
    (PHP, re.compile(r"->(?:find|first|fetch)\((?:[^()]|\([^()]*\))*\)\s*->"), f"find()/first() gives null when nothing is found, and its result is used at once. {NULL}"),
    (GO, _go_error_dropped, "the error this call returns is thrown away, so the value may be empty or nil. Check the error"),
    # --- common errors ---
    (PY, re.compile(r"^\s*except\s*:"), "this except hides every error, including the ones nobody expected. Catch the error you mean and handle or log it"),
    (PY, re.compile(r"^\s*except\s+(?:Exception|BaseException)\s*(?:as\s+\w+\s*)?:\s*pass\b"), "this except hides every error, including the ones nobody expected. Catch the error you mean and handle or log it"),
    (BRACES, re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}"), "this catch hides every error. Handle it or log it"),
    (RUBY, re.compile(r"\brescue\s*(?:=>\s*\w+\s*)?(?:;\s*end|\s+nil)\b|rescue\s+Exception\b"), "this rescue hides every error. Rescue the error you mean and handle or log it"),
    (PY, re.compile(r"^\s*(?:async\s+)?def\s+\w+\(.*=\s*(?:\[\]|\{\}|set\(\)|list\(\)|dict\(\))\s*[,)]"),
     "a list, dict or set as a default argument is shared by every call. Use None and create it inside"),
    (PY, _is_with_a_literal, "`is` compares identity, not value, so this can be False for equal values. Use == or !="),
    # --- security flaws ---
    (None, _secret, "a password, key or token is written into the code. Read it from the environment or a secrets store"),
    (None, re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY"), "a private key is written into the code. Keep it outside the project and read it at run time"),
    (None, _sql_from_values, "SQL built by putting values into the text lets a value change the query. Use placeholders and pass the values apart"),
    (PY + JS + PHP + RUBY, re.compile(r"(?<![\w.])eval\s*\((?!\s*[\"'`][^\"'`]*[\"'`]\s*\))"), "eval() runs whatever text it is given. Parse the value instead"),
    (JS, re.compile(r"\bnew\s+Function\s*\("), "new Function() runs whatever text it is given. Use a lookup table or a parser"),
    (PY, re.compile(r"\bshell\s*=\s*True\b"), "shell=True lets a value in the command run other commands. Pass the command as a list and drop shell=True"),
    (PY, re.compile(r"\bos\.(?:system|popen)\((?!\s*[\"'][^\"']*[\"']\s*\))"), "os.system() with a command built from a value lets that value run commands. Use subprocess.run([...]) with a list"),
    (JS, re.compile(r"(?:(?<![\w.$])|\bchild_process\.|\bcp\.)(?:exec|execSync)\(\s*(?:`[^`]*\$\{|[\"'][^\"']*[\"']\s*\+|\w+\s*[,)])"), "exec() with a command built from a value lets that value run commands. Use execFile() or spawn() with a list of arguments"),
    (PHP, re.compile(r"\b(?:shell_exec|exec|system|passthru|popen)\(\s*[^)]*\$\w"), "a shell command built from a value lets that value run commands. Use escapeshellarg() on every value, or avoid the shell"),
    (RUBY, re.compile(r"`[^`]*#\{[^`]*`|\b(?:system|exec)\(\s*\"[^\"]*#\{"), "a shell command built from a value lets that value run commands. Pass the arguments as a list"),
    (GO, re.compile(r"exec\.Command\(\s*\"(?:sh|bash|cmd)\"\s*,\s*\"(?:-c|/c)\"\s*,\s*(?!\"[^\"]*\"\s*\))"), "a shell command built from a value lets that value run commands. Call the program directly with its arguments"),
    (PY, re.compile(r"\b(?:pickle|cPickle|marshal|shelve)\.(?:loads?|open)\("), "this runs code hidden in the data it loads. Use json, or load only data this program wrote and signed"),
    (PY, re.compile(r"\byaml\.load\((?!.*(?:Loader\s*=\s*(?:yaml\.)?(?:Safe|CSafe)Loader))"), "yaml.load() without a safe loader runs code hidden in the file. Use yaml.safe_load()"),
    (PHP, re.compile(r"\bunserialize\(\s*\$"), "unserialize() on a value runs code hidden in it. Use json_decode()"),
    (RUBY, re.compile(r"\bMarshal\.load\(|\bYAML\.load\((?!.*permitted_classes)"), "this runs code hidden in the data it loads. Use JSON or YAML.safe_load"),
    (None, re.compile(
        r"\bverify\s*=\s*False\b|rejectUnauthorized\s*:\s*false|InsecureSkipVerify\s*:\s*true|NODE_TLS_REJECT_UNAUTHORIZED[\"'\]]*\s*=\s*[\"']?0|"
        r"CURLOPT_SSL_VERIFY(?:PEER|HOST)\s*,\s*(?:false|0)|VERIFY_NONE\b|check_hostname\s*=\s*False|_create_unverified_context"),
     "this switches the certificate check off, so anyone on the network can read or change the traffic. Remove it"),
    (JS, re.compile(r"\.(?:innerHTML|outerHTML)\s*\+?=(?!=)(?!\s*[\"'`][^\"'`$+]*[\"'`]\s*;?\s*$)|\bdocument\.write\((?!\s*[\"'][^\"']*[\"']\s*\))|dangerouslySetInnerHTML|\bv-html\s*="),
     "a page built from an unescaped value lets that value run script in the visitor's browser. Use textContent, or escape the value"),
    (None, _plain_http, "traffic over plain http can be read and changed on the way. Use https"),
    (None, _personal_data_logged, "personal data is written to a log, where it stays in plain text. Log an ID, or mask the value"),
    (None, re.compile(r"\bchmod\b.*\b0?o?777\b|\bchmod\s+(?:-R\s+)?a\+rwx"), "mode 777 lets every account on the machine change this. Use the narrowest mode that works"),
    (PY, re.compile(r"\btempfile\.mktemp\("), "tempfile.mktemp() gives a name another program can take first. Use mkstemp() or NamedTemporaryFile()"),
    (PY, re.compile(r"\.run\([^)]*\bdebug\s*=\s*True"), "debug=True on a server lets a visitor run code through the debugger. Read it from a setting that is off by default"),
    (PY + JS + JAVA + KOTLIN + RUBY + PHP + GO + CSHARP, _weak_random_secret,
     "a secret made with an ordinary random generator can be predicted. Use the language's cryptographic one"),
]

Finding = Tuple[str, int, str]


# --- Which lines the run changed ---------------------------------------------------------


def _git(project_dir: Path, *args: str) -> Optional[str]:
    try:
        # File names as they are on disk, not quoted or escaped, whatever the user's git is set to.
        done = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=str(project_dir), capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    # Bytes decoded here, not text mode: text mode would turn a lone carriage return into a line end.
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None


ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\"": "\"", "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def _unquoted(name: str) -> str:
    """A file name as it is on disk. Git puts a name with a quote or a backslash in it between quotes and escapes it."""
    if not (len(name) >= 2 and name.startswith("\"") and name.endswith("\"")):
        return name
    out = bytearray()
    text = name[1:-1]
    position = 0
    while position < len(text):
        char = text[position]
        if char == "\\" and position + 1 < len(text):
            following = text[position + 1]
            if following in "01234567":
                digits = re.match(r"[0-7]{1,3}", text[position + 1:]).group(0)  # type: ignore[union-attr]
                out.append(int(digits, 8) & 0xFF)
                position += 1 + len(digits)
                continue
            out += ESCAPES.get(following, following).encode("utf-8")
            position += 2
            continue
        out += char.encode("utf-8")
        position += 1
    return out.decode("utf-8", errors="replace")


def _lines(text: str) -> List[str]:
    """Lines as git counts them: ended by a line feed only (a form feed inside a line does not start a new one)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _whole_file(project_dir: Path, relative: str) -> Dict[int, str]:
    path = project_dir / relative
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            return {}
        return dict(enumerate(_lines(path.read_bytes().decode("utf-8", errors="replace")), start=1))
    except OSError:
        return {}


def _untracked(project_dir: Path) -> List[str]:
    return [_unquoted(name) for name in (_git(project_dir, "ls-files", "--others", "--exclude-standard") or "").split("\n") if name]


def _base(project_dir: Path) -> str:
    """What the added lines are counted from: the last commit, or the commit before this run's first slab was merged.

    A slab built in its own worktree is committed when it is merged. Counted
    from the last commit its lines would never be checked.
    """
    try:
        for entry in work_record.read_record(project_dir):
            before = str(entry.get("before", ""))
            if entry["event"] == "slab_merged" and re.fullmatch(r"[0-9a-f]{7,64}", before):
                if _git(project_dir, "merge-base", "--is-ancestor", before, "HEAD") is not None:
                    return before
                return "HEAD"  # history was rewritten since: only the last commit can be trusted
    except Exception:  # noqa: BLE001 — a record that cannot be read must not stop the checks
        pass
    return "HEAD"


def added_lines(project_dir: Path) -> Dict[str, Dict[int, str]]:
    """The lines this work added, per file (path from the project's folder): line number to text.

    The diff is asked for in one fixed form, so that a user's git settings
    (other prefixes, an external diff tool) cannot hide a file from the checks.
    """
    project_dir = Path(project_dir)
    diff = _git(
        project_dir, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", "--relative",
        "--src-prefix=a/", "--dst-prefix=b/", _base(project_dir),
    )
    if diff is None:  # not a git project, or no commit yet: every file the project or the run has counts as new
        names = [_unquoted(name) for name in (_git(project_dir, "ls-files") or "").split("\n") if name] + _untracked(project_dir)
        names += list(work_record.summary(project_dir).get("source_files_edited", []))
        return {name: _whole_file(project_dir, name) for name in dict.fromkeys(names) if name}
    added: Dict[str, Dict[int, str]] = {}
    current, number, left_new, left_old = "", 0, 0, 0
    for line in diff.split("\n"):
        if left_new or left_old:  # inside a hunk: only its own count of lines belongs to it, whatever they look like
            if line.startswith("+") and left_new:
                if current:
                    added.setdefault(current, {})[number] = line[1:-1] if line.endswith("\r") else line[1:]
                number, left_new = number + 1, left_new - 1
            elif line.startswith("-") and left_old:
                left_old -= 1
            continue
        if line.startswith("+++ "):
            # A name with a space in it is followed by a tab.
            name = _unquoted(line[4:].split("\t")[0])
            current = name[2:] if name.startswith("b/") else ""
        elif line.startswith("@@"):
            found = HUNK.match(line)
            if found:
                left_old = int(found.group(1)) if found.group(1) is not None else 1
                number = int(found.group(2))
                left_new = int(found.group(3)) if found.group(3) is not None else 1
    for name in _untracked(project_dir):
        added[name] = _whole_file(project_dir, name)
    return added


def _is_source(relative: str) -> bool:
    if not relative.endswith(CODE) or relative.startswith(".") or "/." in relative:
        return False
    return not is_test_file("/" + relative) and not TEST_PATH.search(relative) and Path(relative).name != "conftest.py"


# --- Checking a line ---------------------------------------------------------------------


TEXT_CHECKS = ("a password, key or token is written into the code", "a private key is written into the code")


def check_line(relative: str, line: str, text_only: bool = False) -> List[str]:
    """What is wrong with this one line of this file, each finding once.

    ``text_only`` is for a line inside a string that runs over several lines:
    it is not code, so only what may not be written anywhere is looked for.
    """
    if COMMENT_LINE.match(line) or len(line) > MAX_LINE_CHARS:
        return []
    if relative.endswith(HASH_COMMENTS) and HASH_COMMENT_LINE.match(line):
        return []
    # A remark after the code is not code: `LIMIT = 30  # a function longer than this is "long"`.
    line = TRAILING_COMMENT["#" if relative.endswith((".py", ".rb", ".sh")) else "//"].sub("", line)
    found: List[str] = []
    for endings, test, message in CHECKS:
        if endings is not None and not relative.endswith(endings):
            continue
        if text_only and not message.startswith(TEXT_CHECKS):
            continue
        hit = test(line) if callable(test) else test.search(line)  # type: ignore[union-attr]
        if hit and message not in found:
            found.append(message)
    return found


def check_project(project_dir: Path) -> Tuple[List[Finding], int]:
    """(findings on the added lines, source files checked)."""
    findings: List[Finding] = []
    checked = 0
    import pilot_assist_infra_check as infra

    for relative, lines in sorted(added_lines(Path(project_dir)).items()):
        if TEST_PATH.search(relative) and infra.kind_of(relative):
            continue  # settings that are test data
        if lines and infra.kind_of(relative):  # a settings or infrastructure file: its own checks
            checked += 1
            findings += infra.findings(relative, list(_whole_file(Path(project_dir), relative).values()), lines)
            continue
        if not _is_source(relative) or not lines:
            continue
        checked += 1
        text_lines = in_long_strings(list(_whole_file(Path(project_dir), relative).values()), relative)
        for number, text in sorted(lines.items()):
            findings += [(relative, number, message) for message in check_line(relative, text, text_only=number in text_lines)]
    return findings, checked


# --- Precommit ------------------------------------------------------------------------------


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001 — an unreadable policy file must not switch the check off
        return {}


def precommit_reasons(project_dir: Path) -> Tuple[List[str], List[str]]:
    """(what blocks this precommit, notes that block nothing). Both empty when no run is going."""
    from pilot_assist_state import run_is_going

    project_dir = Path(project_dir)
    if not run_is_going(project_dir):
        return [], []
    if _config(project_dir).get(CONFIG_SWITCH) is False:
        return [], [f'CODE CHECK (non-blocking): switched off for this project ("{CONFIG_SWITCH}": false in gates.json)']
    findings, checked = check_project(project_dir)
    notes = [f"CODE CHECK (non-blocking): the added lines of {checked} source and settings files were checked for common errors and security flaws"]
    if not findings:
        return [], notes
    listed = "; ".join(f"{name}:{line} {text}" for name, line, text in findings[:MAX_LISTED])
    more = f"; and {len(findings) - MAX_LISTED} more" if len(findings) > MAX_LISTED else ""
    return [f"code check: {len(findings)} findings on added lines — {listed}{more}"], notes


def checked_at_precommit(project_dir: Path) -> Tuple[List[str], List[str]]:
    """What precommit finalize calls. A crash here must read as "not checked", never as "passed"."""
    try:
        return precommit_reasons(project_dir)
    except Exception as exc:  # noqa: BLE001
        return [
            f"The code check could not be done ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []

