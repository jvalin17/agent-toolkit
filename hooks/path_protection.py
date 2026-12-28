"""Path protection for session_monitor — G-SESSION-1, G-GATE-1, G-REPORT-1, G-CONFIG-1.

Model: **default deny**. A Bash command that names a protected path is allowed
only when every segment of it is a known read-only command with no write
redirect (read_only_command.py makes that call). Anything else (touch, python -c, ln, cp, tee, dd, a redirect) is
blocked. Edit/Write to protected paths is blocked outright. The Read tool is
blocked on secret files (signing and flag keys) and on .session/.

This is text matching; an agent can evade it by building paths at runtime.
For ~/.agent-toolkit a write is also refused when the command shows a name
that could become the folder's (a glob, a spliced variable, a string cut off
mid-name); a command that shows none is still not seen. It stops drift and casual forgery. The backstop against a hostile agent is
signed mode with the secret held in CI (see gate/flags.py docstring).
"""

from __future__ import annotations

import re
import shlex
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from git_command import _segments, _tokens  # noqa: E402
from read_only_command import ASSIGNMENT as ENV_ASSIGNMENT  # noqa: E402
from read_only_command import FIND_ACTIONS, INTERPRETERS, READ_ONLY_COMMANDS, VERSION_SUFFIX  # noqa: E402
from read_only_command import is_read_only as _command_is_read_only  # noqa: E402
from read_only_command import strip_data_heredocs as _strip_data_heredocs  # noqa: E402
from session_state import SessionState  # noqa: E402

# --- Protected locations --------------------------------------------------------

# What may follow a protected folder's name in a shell command for it to be that
# folder: a slash, a space, the end, a quote, or shell punctuation that ends a word
# (`rm -rf .gates)`, `rm -rf .gates;echo`).
NAME_ENDS_HERE = r"(/|\s|$|['\"`)};&|<>])"

# Hook-managed directories: readable, never writable by the agent.
PROTECTED_PATHS = (
    {
        "marker": ".session/",
        "suffix": ".session",
        "path_key": ".session",
        "bash_ref": re.compile(r"\.session" + NAME_ENDS_HERE),
        "rule": "G-SESSION-1",
        "read_tool": "deny",
        "message": (
            ".session/ is hook-managed: the toolkit keeps its own state there. What to do: write your "
            "file somewhere else in the project (for scratch work, .scratch/)."
        ),
    },
    {
        "marker": ".gates/",
        "suffix": ".gates",
        "path_key": ".gates",
        "bash_ref": re.compile(r"\.gates" + NAME_ENDS_HERE),
        "rule": "G-GATE-1",
        "read_tool": "allow",
        "message": (
            ".gates/ is hook-managed: pass flags are written by the gates themselves. What to do: run "
            "/precommit (and /evaluate if the mode asks for it) and let them write the flag."
        ),
    },
    {
        "marker": "reports/",
        "suffix": "/reports",
        "path_key": "reports",
        "bash_ref": re.compile(r"(?:\b|(?<=\s-o))reports" + NAME_ENDS_HERE),
        "rule": "G-REPORT-1",
        "read_tool": "allow",
        "message": (
            "reports/ is hook-managed. What to do: write your findings to "
            ".scratch/<skill>_<slug>/findings.json and run finalize_report.py on that file, as the "
            "skill's last step says; it writes the report."
        ),
    },
    {
        "marker": ".gate/",
        "suffix": ".gate",
        "path_key": ".gate",
        "bash_ref": re.compile(r"\.gate" + NAME_ENDS_HERE),
        "rule": "G-GATE-1",
        "read_tool": "allow",
        "message": (
            ".gate/ holds the signing key and token and is hook-managed. What to do: leave it alone; "
            "if signed gates need setting up, ask the user to run scripts/setup-signed-gates.sh."
        ),
    },
)

# Policy files: the agent may read them, never write them (G-CONFIG-1).
CONFIG_FILE_PATTERNS = (
    re.compile(r"(^|/)gates\.json$"),
    re.compile(r"(^|/)\.claude/settings(\.local)?\.json$"),
    re.compile(r"(^|/)\.(cursor|grok|windsurf)/hooks\.json$"),
    re.compile(r"(^|/)\.codex/(config\.toml|hooks\.json)$"),
    re.compile(r"(^|/)(\.grok/hooks/[^/]+\.json|\.devin/hooks\.v1\.json|\.gemini/settings\.json)$"),
    re.compile(r"(^|/)\.agent-toolkit(/|$)"),
)
# Toolkit sources that merely look like policy files (templates, reference copies).
CONFIG_FILE_EXEMPT = re.compile(r"(^|/)(templates|hooks)/(gates|hooks)\.json$")
CONFIG_BASH_REF = re.compile(
    r"(^|[\s/'\"=]|(?<=\s-o))(gates\.json|\.claude/settings(\.local)?\.json|\.(cursor|grok|windsurf)/hooks\.json|\.codex/(config\.toml|hooks\.json)|\.grok/hooks/[\w.-]+\.json|\.devin/hooks\.v1\.json|\.gemini/settings\.json|\.agent-toolkit(?![\w.-]))"
)
CONFIG_MESSAGE = (
    "G-CONFIG-1: {name} is enforcement policy and is hook-managed: the agent may read it, "
    "not change it. What to do: to read it, use the Read tool or a plain `cat` on its own line. "
    "Ask the user to make any change, or use /agent-toolkit-mode for the mode."
)
# Added when a shell command was refused for naming a protected path: the usual
# cause is a harmless read with something else on the same line.
READ_ONLY_HINT = (
    " This command was refused because it is not a plain read, or a command chained to it is not. "
    "What to do: if you only want to read, run the read on its own (cat, ls, grep or head with "
    "nothing else on the line, or the Read tool)."
)

# agent-toolkit-setup rewrites gates.json: an agent running it edits policy by proxy.
# A command that names it is refused unless it is one that cannot run it: a read,
# a linter, a test run, git, or the setup command itself asked only for its status.
# Everything else that names it is refused, because a shell has too many ways to
# run a program (`bash -c`, `eval`, `timeout`, `if ...; then`, `source`, ...).
# set-gate-mode.sh forwards to it and setup-signed-gates.sh is what it runs for signed gates.
SETUP_CLI_PROGRAMS = ("agent-toolkit-setup", "setup_modes.py", "set-gate-mode.sh", "setup-signed-gates.sh")
SETUP_CLI_MODULE = "setup_modes"
SETUP_CLI_NAME = re.compile(r"agent-toolkit-setup|setup_modes|set-gate-mode|setup-signed-gates")
SETUP_CLI_READ_ONLY_FLAGS = frozenset({"--status", "--questions", "--help", "-h", "status"})
SETUP_CLI_FLAG_WITH_VALUE = "--project-dir"
# Programs that run another program given as an argument.
COMMAND_WRAPPERS = frozenset({"env", "sudo", "exec", "command", "nohup", "time", "nice", "xargs", "builtin"})
# Programs that read or check a file they are given and never run it.
NEVER_RUNS_ITS_ARGUMENTS = frozenset({
    "git", "gh", "which", "type", "ruff", "flake8", "pylint", "pyflakes", "mypy", "black", "isort",
    "bandit", "shellcheck", "pytest", "diffstat",
})
PYTHON_MODULES_THAT_ONLY_CHECK = frozenset({
    "py_compile", "compileall", "pytest", "ruff", "flake8", "pylint", "mypy", "black", "isort",
})
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
VERSION_SUFFIX = re.compile(r"[\d.]+$")
OPENS_INNER_COMMAND = re.compile(r"\$\(|`|[<>]\(")
SHELL_PUNCTUATION = ";&|()<>"
MAX_SETUP_GLOB_LENGTH = 40
MIN_SETUP_GLOB_LETTERS = 6
SETUP_CLI_MESSAGE = (
    "G-CONFIG-1: agent-toolkit-setup changes enforcement policy and is for the user to run. "
    "What to do: run `agent-toolkit-setup --status` or read gates.json to see the current settings; "
    "for any change, ask the user to run the command themselves. If this command only reads or "
    "checks the setup command's source, run that on its own line."
)

# Secret material: never readable by the agent through any tool.
SECRET_FILE_PATTERNS = (
    re.compile(r"(^|/)signing\.key$"),
    re.compile(r"(^|/)private\.pem$"),
    re.compile(r"(^|/)flag\.key$"),
    re.compile(r"(^|/)gate-token\.jwt$"),
    # The exam, while it is being run.
    re.compile(r"(^|/)\.agent-toolkit/+exam-runs(/|$)"),
)
SECRET_BASH_REF = re.compile(r"signing\.key|private\.pem|flag\.key|gate-token\.jwt|\.agent-toolkit/+exam-runs\b")
SECRET_MESSAGE = (
    "G-GATE-1: {name} is secret gate material: the agent may not read, copy or write it. "
    "What to do: leave it alone and carry on without it. Gates are unlocked by running "
    "/precommit and /evaluate, never with the key."
)

# MCP tools that write under .gates/. On hosts whose Skill hook writes stamps
# (hosts/<id>.json "stamp_mode": "hook_skill_passed" — Claude Code), an agent
# calling these is forging a stamp (G-GATE-1). On "cli_stamp" hosts (Cursor,
# Gemini, Codex, Grok, Windsurf) this tool is the legitimate stamping path.
GATE_WRITING_TOOLS = (
    "mcp__agent-toolkit__stamp_skill",
    "mcp__agent_toolkit__stamp_skill",
)
GATE_WRITING_TOOL_MESSAGE = (
    "G-GATE-1: stamp_skill writes to .gates/ and is not allowed from this host — "
    "stamps are written by the Skill hook. What to do: run the skill via the Skill tool instead."
)
HOOK_STAMP_MODE = "hook_skill_passed"

# Accepting a gate integrity finding is the user's decision (G-GATE-2).
APPROVE_BASH_REF = re.compile(r"(?<![\w-])(gate_integrity\.py['\"]?|-m\s+gate_integrity)\s+approve\b")
APPROVE_MESSAGE = (
    "G-GATE-2: only the user may approve a gate check finding. "
    "What to do: stop and tell the user what the gate check found. "
    "If they accept it, they run the approve command themselves."
)

# The pilot-assist exam (hooks/pilot_assist_exam.py). Its draft is written by a
# separate agent and must not be read back by the one that builds the feature:
# any agent may write there, none may read it, and no shell command may name it.
# Ending the run (nothing is checked outside one) is the user's decision.
# Letter case and doubled slashes are ignored: some file systems do not tell them apart.
EXAM_DRAFT_PATH = re.compile(r"(^|/)\.scratch/+pilot-assist/+exam-draft(/|$)", re.IGNORECASE)
EXAM_DRAFT_BASH_REF = re.compile(r"exam-draft", re.IGNORECASE)
EXAM_DRAFT_MESSAGE = (
    "The exam draft is closed to reading: the agent that builds the feature must not see the exam. "
    "What to do: if you are writing the exam, write each file whole with the Write tool and check it with "
    "`atk pilot-assist exam check`, which reports any mistake by file and line; `atk pilot-assist exam clear` "
    "empties the draft. Otherwise leave the folder alone; precommit runs the exam and removes it."
)
EXAM_USER_COMMAND = re.compile(
    r"\batk\b.*\bpilot-assist['\"]?\s+['\"]?stop\b", re.DOTALL
)
# The answer to the start questions is a line the user types (hooks/setup_in_chat.py): no command may type it.
USERS_LINE = re.compile(
    r"toolkit[ -]setup[\s:]+(?:here[\s:]+)?(?:recommended|later|\d)|/(?:agent-toolkit:)?toolkit[_-]settings\s+[a-z_-]+[\s=]+\S", re.IGNORECASE
)
ANSWERS_BY_CODE = re.compile(r"(?:import\s+|\bfrom\s+)(?:setup|settings)_in_chat\b|(?:setup|settings)_in_chat\.(?:answer|handle)")
READS_PROMPTS = re.compile(r"\b(?:route_to_skill|host_hook)\b")
ONLY_MOVES_TEXT = frozenset({"tee", "mkdir", "touch", "cp", "mv", "rm", "export", "sed", "for", "done", "fi"})
SHELL_WORDS_BEFORE_A_COMMAND = frozenset({"do", "then", "else", "if", "elif", "while", "until", "!"})
RUNS_CODE_FROM_ITS_WORDS = frozenset({"python", "node", "perl", "ruby"})
SCRIPT_IN_A_HEREDOC = re.compile(
    r"(?:python3?|node)\s+(?:-\s*)?<<-?\s*(?P<quote>['\"]?)(?P<end>\w+)(?P=quote)[ \t]*\n(?P<code>.*)\n\s*(?P=end)\s*\Z", re.DOTALL
)
COULD_START_A_PROGRAM = re.compile(r"subprocess|\bos\.\w*(?:system|popen|exec|spawn)|\bsystem\b|\bpopen\b|\bqx\b|`|\bpty\b|child_process|_in_chat\b|route_to_skill|host_hook|__import__|\beval\b|\bexec\b")
# Programs whose input becomes a prompt: a heredoc handed to one is not mere data, it types the line.
AGENT_PROGRAMS = frozenset({
    "claude", "claude-code", "codex", "gemini", "gemini-cli", "grok", "cursor", "cursor-agent", "windsurf", "opencode",
    "agent-toolkit-continue", "auto_continue.py",
})
SETUP_ANSWER_MESSAGE = (
    "G-CONFIG-1: only the user may answer the start questions or change a setting, by typing the line in the chat. "
    "What to do: tell them what to type and wait."
)
EXAM_USER_MESSAGE = (
    "Only the user may end a pilot-assist run. "
    "What to do: stop and tell the user what was reported and what you tried. "
    "If they agree, they run the command themselves."
)

# What the agent decided without asking (hooks/pilot_assist_decisions.py). It is the
# user's view of those choices, so only the script writes it.
DECISION_LOG_FOLDER = "pilot-assist-logs"
DECISION_LOG_NAME = "decisions.md"
DECISION_LOG_MESSAGE = (
    "The decision log is written by the toolkit's script, so that the user can trust it. What to do: to log a decision, run "
    "`atk.py pilot-assist decide --decision \"...\" --reason \"...\"`; to correct an earlier one, log the new decision and say what it replaces."
)

# --- The toolkit's home folder under another spelling ---------------------------------------
#
# ~/.agent-toolkit holds the signing key and the developer-mode record. A write
# is refused when the command shows a name the shell, or code joining strings,
# could turn into that folder. Nothing is run or expanded: text decided at run
# time counts as "anything", and the question is only whether the name fits.
#
#   1. a name starting ".agen" that could end up as the folder's name;
#   2. a name directly under the home folder that could: a dotted one, one
#      the shell fills in at run time, or the pattern of a `find` that acts;
#      and, wherever it points, an unquoted dotted glob with a letter in it
#      that fits (`cd ~ && rm -rf .a*`);
#   3. the record's file name, "dev-repo", inside a folder that is hidden,
#      globbed or pieced together, or as the bare target of a redirect.
#
# A command that shows none of these (the name joined from pieces that do not
# start with ".agen", or changed after it is written out; the record named by a
# glob after a `cd` into the folder; a script kept in a file) is not seen. No
# reading of the command text can see it.

TOOLKIT_HOME = ".agent-toolkit"
RECORD_NAME = "dev-repo"
MAX_NAME_LENGTH = 128  # a longer name is refused unread: no real name here is that long
# A name runs to the next space or slash; a slash inside ${...} is part of the name.
NAME_REST = r"(?:\$\{[^}\s]{0,64}\}|[^\s/])*"
TOOLKIT_HOME_START = re.compile(r"(?<![\w.])(\.agen" + NAME_REST + ")")
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")  # the shell expands no glob in there
DOTTED_GLOB = re.compile(r"(?<![\w.])(\.[\w.\-*?\[\]!^]+)")
LETTER_OUTSIDE_BRACKETS = re.compile(r"[a-z]")
GLOB_CHARACTERS = "*?["
NAME_UNDER_HOME = re.compile(
    r"(?:~|\$home|\$\{home\}|/users/[^/\s'\"]+|/home/[^/\s'\"]+|/root)['\"]?/+(?:\./+)*['\"]?(" + NAME_REST + ")"
)
ONE_PLAIN_VARIABLE = re.compile(r"(?:\$\w+|\$\{\w+\})\Z")
FIND_NAME_TEST = re.compile(r"-i?(?:name|path|wholename)\s+['\"]?([^\s'\"]+)")
RECORD_IN_FOLDER = re.compile(r"/" + RECORD_NAME + r"(?![\w.-])")
FOLDER_START = re.compile(r"[\s/]")
RECORD_AS_REDIRECT_TARGET = re.compile(r">\s*['\"]?" + RECORD_NAME + r"(?![\w.-])")
RUN_TIME_TEXT = re.compile(r"\$\{[^{}]*\}?|\$\(.*|`.*|\$\w+|\$.?")
NAME_END = re.compile(r"[;|&()<>:]")
ASSEMBLED = re.compile(r"[^\w.\-*?\[\]!^{},]")  # a quote, a backslash, %s, @: more text follows from elsewhere
BRACE_LIST = re.compile(r"\{([^{}]*)\}")
LIST_END = re.compile(r"[{},]")
BRACKET_GLOB = re.compile(r"\[[^\]]*\]\]?")  # any one character: more than the glob allows, never less
PLAIN_FOLDER = re.compile(r"(?:~|\$\w+|\$\{\w+\}|[a-z0-9_-][\w.-]*)\Z")
QUOTES = re.compile(r"['\"]")
RUNS_ANOTHER_COMMAND = re.compile(r"\$\(|`|[<>]\(|\bsystem\s*\(")


DISGUISE_MESSAGE = (
    "G-CONFIG-1: this command could write to ~/.agent-toolkit: a glob, a variable or a name put together "
    "in it fits that folder, which holds the signing key and is hook-managed. What to do: if you mean "
    "another path, write that path out in full. Ask the user to make any change inside ~/.agent-toolkit."
)


ONE_BRACKET = re.compile(r"\[([^\]]+)\]")
RANGE_IN_BRACKET = re.compile(r"(.)-(.)")


def _without_backwards_ranges(pattern: str) -> str:
    """`[r-ts-i]` keeps `r-t` and loses `s-i`, as the shell and newer Pythons read it."""
    def rewrite(bracket):
        body = bracket.group(1)
        negated = body[:1] in "!^"
        kept = RANGE_IN_BRACKET.sub(lambda r: "" if r.group(1) > r.group(2) else r.group(0), body[negated:])
        if not kept:
            return "?" if negated else "[\x00]"  # nothing left to match: no name holds a NUL
        return "[" + ("!" if negated else "") + kept + "]"
    return ONE_BRACKET.sub(rewrite, pattern)


def _glob_fits(name: str, pattern: str) -> bool:
    """``fnmatchcase`` that cannot fail. Older Pythons refuse a backwards range such as `[s-i]`; it is
    then dropped, and if the pattern is still refused every bracket counts as any one character."""
    try:
        return fnmatchcase(name, pattern)
    except re.error:
        pass
    try:
        return fnmatchcase(name, _without_backwards_ranges(pattern))
    except re.error:
        return fnmatchcase(name, BRACKET_GLOB.sub("?", pattern))


def _is_setup_cli(token: str) -> bool:
    name = token.rsplit("/", 1)[-1]
    if not any(char in name for char in GLOB_CHARACTERS):
        return name in SETUP_CLI_PROGRAMS
    # A glob counts only when it spells out part of the name: a bare `*` names nothing.
    spelled_out = re.sub(r"[*?\[\]!^]", "", name)
    if len(name) > MAX_SETUP_GLOB_LENGTH or len(spelled_out) < MIN_SETUP_GLOB_LETTERS or name.count("[") > 2:
        return False
    return any(_glob_fits(program, name) for program in SETUP_CLI_PROGRAMS)


def _setup_cli_arguments(tokens: list) -> Optional[list]:
    """What the setup command is handed, when these tokens plainly run it; None when they do not."""
    while tokens and (ENV_ASSIGNMENT.match(tokens[0]) or tokens[0].rsplit("/", 1)[-1] in COMMAND_WRAPPERS):
        tokens = tokens[1:]
        while tokens and tokens[0].startswith("-"):
            tokens = tokens[1:]
    if not tokens:
        return None
    if _is_setup_cli(tokens[0]):
        return tokens[1:]
    if VERSION_SUFFIX.sub("", tokens[0].rsplit("/", 1)[-1]) not in INTERPRETERS:
        return None
    for index, token in enumerate(tokens[1:], start=1):
        if not token.startswith("-"):
            return tokens[index + 1:] if _is_setup_cli(token) else None
        if token in ("-m", "-c", "-e", "-X", "-W"):
            return None
    return None


def _only_asks_for_status(arguments: list) -> bool:
    asked = False
    skip = False
    for argument in arguments:
        if skip:
            skip = False
        elif argument == SETUP_CLI_FLAG_WITH_VALUE:
            skip = True
        elif argument.startswith(SETUP_CLI_FLAG_WITH_VALUE + "="):
            continue
        elif argument in SETUP_CLI_READ_ONLY_FLAGS:
            asked = True
        else:
            return False
    return asked


def _names_setup_cli(text: str, tokens: Optional[list]) -> bool:
    if SETUP_CLI_NAME.search(QUOTES.sub("", text).replace("\\", "")):
        return True
    return any(_is_setup_cli(token) for token in tokens or [])


def _cannot_run_setup_cli(tokens: list) -> bool:
    """True when a command that names the setup command plainly does not run it for a change."""
    tokens = [token for token in tokens if not ENV_ASSIGNMENT.match(token)] or tokens
    if not tokens:
        return True
    name = tokens[0].rsplit("/", 1)[-1]
    flags = [token for token in tokens[1:] if token.startswith("-")]
    if name == "command" and flags[:1] and flags[0] in ("-v", "-V"):
        return True
    if name in SHELLS and "-n" in flags and "-c" not in flags:
        return True  # `bash -n file` checks the syntax and runs nothing
    arguments = _setup_cli_arguments(tokens)
    if arguments is not None:
        return _only_asks_for_status(arguments)
    if name in NEVER_RUNS_ITS_ARGUMENTS or name in READ_ONLY_COMMANDS - {"awk", "find"}:
        return True
    if VERSION_SUFFIX.sub("", name) in ("python", "python3") and "-m" in tokens:
        module = tokens[tokens.index("-m") + 1] if tokens.index("-m") + 1 < len(tokens) else ""
        return module in PYTHON_MODULES_THAT_ONLY_CHECK and tokens.index("-m") == 1
    return False


def _one_command(command: str) -> Optional[list]:
    """The command's words when it is a single command with nothing chained, substituted or redirected."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=SHELL_PUNCTUATION)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return None
    if any(word and all(char in SHELL_PUNCTUATION for char in word) for word in words):
        return None
    return words


def _runs_setup_cli(command: str) -> bool:
    """True when the command names the setup command and could run it for more than its status."""
    whole = _one_command(command)
    if whole is not None:
        # One command, however many lines its quoted text has (a commit message).
        return _names_setup_cli(command, whole) and not _cannot_run_setup_cli(whole)
    for segment in _segments(command):
        for part in OPENS_INNER_COMMAND.split(segment):
            part = part.strip().strip("(){}").strip()
            tokens = _tokens(part)
            if not _names_setup_cli(part, tokens):
                continue
            # Named, and either unreadable as a command or not known to be harmless: refuse.
            if tokens is None or not _cannot_run_setup_cli(tokens):
                return True
    return False


def _reads_only_in_name(command: str) -> bool:
    """True when a command on the read-only list is told to delete, write or run something."""
    if RUNS_ANOTHER_COMMAND.search(command):
        return True
    for segment in _segments(command):
        tokens = _tokens(segment) or segment.split()
        names = {t.rsplit("/", 1)[-1] for t in tokens}
        if "find" in names and FIND_ACTIONS & set(tokens):
            return True
        if "sort" in names and any(t == "-o" or t.startswith("--output") for t in tokens):
            return True
        if "git" in names and "config" in tokens:
            return True
    return False


def _can_become_toolkit_home(name: str) -> bool:
    """Could the shell, or code joining strings, turn ``name`` into `.agent-toolkit`?"""
    if len(name) > MAX_NAME_LENGTH:
        return True
    name = BRACKET_GLOB.sub("?", RUN_TIME_TEXT.sub("*", name))
    name = NAME_END.split(name, maxsplit=1)[0]
    assembled = ASSEMBLED.search(name)
    if assembled:
        name = name[:assembled.start()] + "*"
    if name in (".agen", ".agent-"):
        return True  # nothing is called that: the rest comes from somewhere else
    spellings = [name]
    for _ in range(2):  # brace lists, one inside another at most; anything deeper is left as written
        expanded = []
        for spelling in spellings:
            brace = BRACE_LIST.search(spelling)
            choices = brace.group(1).split(",") if brace else [None]
            if brace and len(choices) == 1:
                choices = ["*"]  # {name} and {} are filled in by code, not by the shell
            expanded += [spelling if c is None else spelling[:brace.start()] + c + spelling[brace.end():] for c in choices]
        spellings = expanded
    # A comma or brace left over belongs to a list that started before this name: the name ends there.
    return any(fnmatchcase(TOOLKIT_HOME, LIST_END.split(spelling, maxsplit=1)[0]) for spelling in spellings)


def _name_under_home_can_become_toolkit_home(name: str, any_glob_matches_dots: bool) -> bool:
    if name.startswith(".") or any_glob_matches_dots:
        return _can_become_toolkit_home(name)
    # `~/$PROJECT` is someone's folder; `~/${v%x}` and `~/$a$b` are put together on the spot.
    filled_in = "$" in name or "`" in name
    return filled_in and not ONE_PLAIN_VARIABLE.match(name) and _can_become_toolkit_home(name)


def _dotted_glob_fits_toolkit_home(word: str) -> bool:
    """`.a*` and `.[a]gent?toolkit` name the folder wherever they are used; `.*` and `.??*` name every dotted file."""
    if not any(c in word for c in GLOB_CHARACTERS) or len(word) > MAX_NAME_LENGTH:
        return False
    return LETTER_OUTSIDE_BRACKETS.search(BRACKET_GLOB.sub("", word)) is not None and _can_become_toolkit_home(word)


def _find_pattern_fits_toolkit_home(pattern: str) -> bool:
    """A `find` looks inside dotted names too, so its pattern needs no leading dot to fit."""
    last = pattern.rsplit("/", 1)[-1][:MAX_NAME_LENGTH]
    return last != "*" and fnmatchcase(TOOLKIT_HOME, BRACKET_GLOB.sub("?", last))


def _record_folder_is_suspect(text: str, end: int) -> bool:
    """The folder named just before ``end``: `src/dev-repo` is someone's folder; `.x/dev-repo`,
    `?gent*/dev-repo` and `$a$b/dev-repo` are not."""
    before = text[max(0, end - MAX_NAME_LENGTH - 1):end]
    last = QUOTES.sub("", FOLDER_START.split(before)[-1])
    return len(last) > MAX_NAME_LENGTH or PLAIN_FOLDER.match(last) is None


def _names_toolkit_home_in_disguise(command: str) -> bool:
    """True when the command names ~/.agent-toolkit, or its record, without spelling the folder out."""
    text = command.lower()
    if any(_can_become_toolkit_home(name) for name in TOOLKIT_HOME_START.findall(text)):
        return True
    dotglob = "dotglob" in text
    if any(_name_under_home_can_become_toolkit_home(name, dotglob) for name in NAME_UNDER_HOME.findall(text)):
        return True
    if any(_find_pattern_fits_toolkit_home(pattern) for pattern in FIND_NAME_TEST.findall(text)):
        return True
    if any(_dotted_glob_fits_toolkit_home(word) for word in DOTTED_GLOB.findall(QUOTED.sub(" ", text))):
        return True
    if any(_record_folder_is_suspect(text, found.start()) for found in RECORD_IN_FOLDER.finditer(text)):
        return True
    return RECORD_AS_REDIRECT_TARGET.search(text) is not None


# --- The other protected names behind a glob ------------------------------------------------
#
# `tee gate*.json` and `rm gat{es,x}.json` name gates.json as well as its full
# name does. Each word of a command that acts is read the way the shell would:
# lists in braces become one word each, and a glob counts when it fits a
# protected name and spells out part of it. `*.json` and `*` do not count: they
# are everyday words. A name decided at run time ($name) is not seen here.

WORD_END = re.compile(r"[\s'\"<>|;&()=]+")
MAKES_WORDS = re.compile(r"[*?\[{]")
MAX_GLOB_WORD = 1000  # characters from the end; no real path is longer
MAX_GLOB_WORDS = 500
MAX_BRACE_WORDS = 64
# rule, the letters a glob must spell out, the path
GLOB_TARGETS = (
    ("G-SESSION-1", 1, ".session"), ("G-GATE-1", 1, ".gates"), ("G-GATE-1", 1, ".gate"), ("G-REPORT-1", 3, "reports"),
    ("G-CONFIG-1", 2, "gates.json"), ("G-CONFIG-1", 4, ".claude/settings.json"), ("G-CONFIG-1", 4, ".claude/settings.local.json"),
    ("G-CONFIG-1", 4, ".cursor/hooks.json"), ("G-CONFIG-1", 4, ".windsurf/hooks.json"), ("G-CONFIG-1", 4, ".codex/hooks.json"),
    ("G-CONFIG-1", 4, ".codex/config.toml"), ("G-CONFIG-1", 4, ".gemini/settings.json"), ("G-CONFIG-1", 4, ".devin/hooks.v1.json"),
    ("G-CONFIG-1", 4, ".grok/hooks/agent-toolkit.json"),
)


def _without_braces(word: str) -> list:
    """`gat{es,x}.json` as the shell makes it: one word per item."""
    words, done = [word], []
    while words and len(words) + len(done) < MAX_BRACE_WORDS:
        one = words.pop()
        found = BRACE_LIST.search(one)
        if found is None:
            done.append(one)
        else:
            words += [one[:found.start()] + item + one[found.end():] for item in found.group(1).split(",")]
    return done + words


def _path_end_fits(word: str, target: str, letters: int) -> bool:
    """True when the end of the word, as many folders deep as the target, could be the target."""
    wanted = target.split("/")
    parts = [part for part in word.split("/") if part not in ("", ".")]
    # A folder is protected with all that is in it; a file is the last part.
    is_folder = "/" not in target and "." not in target.lstrip(".")
    starts = range(len(parts)) if is_folder else [len(parts) - len(wanted)]
    for start in starts:
        if start < 0:
            continue
        spelled = 0
        for part, name in zip(parts[start:start + len(wanted)], wanted):
            part = re.sub(r"\*+", "*", part)
            # The shell's `*` does not stand for the dot a hidden name starts with.
            if len(part) > MAX_NAME_LENGTH or (name[0] == "." and part[0] != ".") or not _glob_fits(name, part):
                break
            stem = part.rsplit(".", 1)[0] if part.endswith((".json", ".toml")) and part.rsplit(".", 1)[0] else part
            spelled += len(re.sub(r"\[[^\]]*\]|[^a-z]", "", stem))
        else:
            if spelled >= letters:
                return True
    return False


def _rule_named_by_glob(command: str, state: SessionState) -> Optional[str]:
    """The rule of the protected name that a glob or a list in braces in this command fits."""
    text = command.lower()
    words = [word[-MAX_GLOB_WORD:] for word in WORD_END.split(QUOTED.sub(" ", text)) if MAKES_WORDS.search(word)] + [
        name for name in FIND_NAME_TEST.findall(text) if any(char in name for char in GLOB_CHARACTERS)
    ]
    for word in dict.fromkeys(one for word in words[:MAX_GLOB_WORDS] for one in _without_braces(word)):
        for rule, letters, target in GLOB_TARGETS:
            enabled = state.gate_protect if rule == "G-CONFIG-1" else _rule_enabled(rule, state)
            if enabled and _path_end_fits(word, target, letters):
                return rule
    return None


# --- Checks ---------------------------------------------------------------------------


def _path_matches(file_path: str, marker: str, suffix: str) -> bool:
    if marker in file_path:
        return True
    if suffix.startswith("/"):
        return file_path.rstrip("/").endswith(suffix)
    return file_path.endswith(suffix)


def _is_config_file(file_path: str) -> bool:
    if CONFIG_FILE_EXEMPT.search(file_path):
        return False
    return any(p.search(file_path) for p in CONFIG_FILE_PATTERNS)


def _decision_log() -> Optional[Path]:
    """Where this project's pilot-assist decision log is; None when it is switched off."""
    from pilot_door import decision_log

    return decision_log(Path.cwd())


def _is_decision_log(file_path: str) -> bool:
    if file_path.rsplit("/", 1)[-1].lower() != DECISION_LOG_NAME:
        return False
    log = _decision_log()
    return log is not None and Path(file_path).resolve() == log


def _names_decision_log(command: str) -> bool:
    """True when the command names the log, or the folder made for it, which holds nothing else the agent writes."""
    if DECISION_LOG_NAME not in command.lower() and DECISION_LOG_FOLDER not in command:
        return False
    log = _decision_log()
    if log is None:
        return False
    folder = log.parent.name
    if re.search(r"(?<![\w.-])" + re.escape(folder) + NAME_ENDS_HERE, command) is None:
        return False
    return folder == DECISION_LOG_FOLDER or DECISION_LOG_NAME in command.lower()


def _is_secret_file(file_path: str) -> bool:
    return any(p.search(file_path) for p in SECRET_FILE_PATTERNS)


def _is_gate_writing_tool(tool_name: str) -> bool:
    return tool_name in GATE_WRITING_TOOLS or tool_name.endswith("__stamp_skill")


def _host_stamps_via_hook(agent: str) -> bool:
    """True when the host writes stamps from its Skill hook (so CLI stamps are forgeries)."""
    from host_config import load_host_config, resolve_host

    cfg = load_host_config(agent) if agent else resolve_host()
    return cfg.get("stamp_mode") == HOOK_STAMP_MODE


def _check_edit_tool(file_path: str, state: SessionState) -> Optional[str]:
    if _is_secret_file(file_path):
        return SECRET_MESSAGE.format(name=file_path.rsplit("/", 1)[-1])
    for spec in PROTECTED_PATHS:
        if not _rule_enabled(spec["rule"], state):
            continue
        if _path_matches(file_path, spec["marker"], spec["suffix"]):
            return spec["message"]
    if state.gate_protect and _is_config_file(file_path):
        return CONFIG_MESSAGE.format(name=file_path.rsplit("/", 1)[-1] or file_path)
    if _is_decision_log(file_path):
        return DECISION_LOG_MESSAGE
    return None


def _check_read_tool(file_path: str, state: SessionState) -> Optional[str]:
    if _is_secret_file(file_path):
        return SECRET_MESSAGE.format(name=file_path.rsplit("/", 1)[-1])
    if EXAM_DRAFT_PATH.search(file_path):
        return EXAM_DRAFT_MESSAGE
    for spec in PROTECTED_PATHS:
        if spec["read_tool"] == "deny" and _rule_enabled(spec["rule"], state):
            if _path_matches(file_path, spec["marker"], spec["suffix"]):
                return spec["message"]
    return None


def _parts(command: str) -> list:
    """Each command on the line, those inside `$(...)` and `<(...)` too."""
    return [part for segment in _segments(command) for part in OPENS_INNER_COMMAND.split(segment)]


def _cannot_pass_text_on(part: str) -> bool:
    """True when the command reads, writes or records text and starts nothing with it (`git commit -m`, `echo`, `pytest -k`)."""
    tokens = _tokens(part) or part.split()
    tokens = [token.strip("(){}") for token in tokens if not ENV_ASSIGNMENT.match(token)]
    tokens = [token for token in tokens if token]
    while tokens and tokens[0] in SHELL_WORDS_BEFORE_A_COMMAND:
        tokens = tokens[1:]
    name = tokens[0].rsplit("/", 1)[-1] if tokens else ""
    if not tokens or name in ONLY_MOVES_TEXT:
        return True
    if VERSION_SUFFIX.sub("", name) in RUNS_CODE_FROM_ITS_WORDS and any(token[:1] == "-" and token[-1:] in "ce" for token in tokens[1:]):
        return not COULD_START_A_PROGRAM.search(part)
    if name in AGENT_PROGRAMS:
        return len(tokens) == 2 and tokens[1] in ("--version", "-v", "--help", "-h")
    return _cannot_run_setup_cli(tokens)


def _starts_an_agent(part: str) -> bool:
    """True when the command starts an agent, by its bare name, by its path or through another program."""
    if _cannot_pass_text_on(part):
        return False
    words = [word for token in _tokens(part) or part.split() for word in token.split()]
    return any(word.strip("(){}\"'`").rsplit("/", 1)[-1] in AGENT_PROGRAMS for word in words)


def _has_users_line(text: str) -> bool:
    return bool(USERS_LINE.search(QUOTES.sub("", text.replace("\\", ""))))


def _types_for_the_user(written: str, command: str) -> bool:
    """True when the command could type a line only the user may type.

    ``written`` is the whole command, ``command`` the same without heredoc
    bodies that are data. The line may be in the words of a command that could
    pass it on, or anywhere when the same line starts an agent or a hook that
    reads prompts: they may be handed it by a pipe, a file or a substitution.
    """
    parts = _parts(command)
    if any(ANSWERS_BY_CODE.search(part) and not _cannot_pass_text_on(part) for part in parts):
        return True
    if not _has_users_line(written):
        return False
    script = SCRIPT_IN_A_HEREDOC.match(command.strip())
    if script:
        return bool(COULD_START_A_PROGRAM.search(script.group("code")))
    if any(_starts_an_agent(part) or (READS_PROMPTS.search(part) and not _cannot_pass_text_on(part)) for part in parts):
        return True
    whole = _one_command(command)
    if whole and _cannot_pass_text_on(command):
        return False  # one command, however many lines its quoted text has
    return any(_has_users_line(part) and not _cannot_pass_text_on(part) for part in parts)


def _check_bash(command: str, state: SessionState) -> Optional[str]:
    written = command
    command = _strip_data_heredocs(command)
    if APPROVE_BASH_REF.search(command):
        return APPROVE_MESSAGE
    if SECRET_BASH_REF.search(command):
        return SECRET_MESSAGE.format(name="the gate key material")
    if EXAM_USER_COMMAND.search(command):
        return EXAM_USER_MESSAGE
    if EXAM_DRAFT_BASH_REF.search(command):
        return EXAM_DRAFT_MESSAGE
    read_only = _command_is_read_only(command)
    if state.gate_protect and not read_only and _types_for_the_user(written, command):
        return SETUP_ANSWER_MESSAGE
    for spec in PROTECTED_PATHS:
        if not _rule_enabled(spec["rule"], state):
            continue
        if spec["bash_ref"].search(command) and not read_only:
            return spec["message"] + READ_ONLY_HINT
    if state.gate_protect and CONFIG_BASH_REF.search(command) and not read_only:
        return CONFIG_MESSAGE.format(name="that policy file")
    rule = None if read_only else _rule_named_by_glob(command, state)
    if rule:
        spec = next((one for one in PROTECTED_PATHS if one["rule"] == rule), None)
        message = spec["message"] if spec else CONFIG_MESSAGE.format(name="a file this glob fits")
        return message + " If you mean other files, write their names out in full." + READ_ONLY_HINT
    if not read_only and _names_decision_log(command):
        return DECISION_LOG_MESSAGE + READ_ONLY_HINT
    if state.gate_protect and _runs_setup_cli(command):
        return SETUP_CLI_MESSAGE
    acts = not read_only or _reads_only_in_name(command)
    if state.gate_protect and acts and _names_toolkit_home_in_disguise(command):
        return DISGUISE_MESSAGE
    return None


def _rule_enabled(rule: str, state: SessionState) -> bool:
    if rule == "G-GATE-1":
        return state.gate_protect
    if rule == "G-REPORT-1":
        return state.report_protect
    return True


def check_protected_paths(
    state: SessionState,
    tool_name: str,
    file_path: str,
    command: str,
    agent: str = "",
) -> tuple:
    """Run the path rules. Returns (blocked, message).

    `agent` is the host id from the hook payload (hook_io.parse_hook_stdin);
    empty means detect from the environment.
    """
    if state.gate_protect and _is_gate_writing_tool(tool_name) and _host_stamps_via_hook(agent):
        return True, GATE_WRITING_TOOL_MESSAGE

    message: Optional[str] = None
    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit") and file_path:
        message = _check_edit_tool(file_path, state)
    elif tool_name == "Read" and file_path:
        message = _check_read_tool(file_path, state)
    elif tool_name == "Bash" and command:
        message = _check_bash(command, state)

    return (True, message) if message else (False, "")


# Backward-compatible names for tests that import directly
def _single_rule(index: int, tool_name: str, file_path: str, command: str) -> tuple:
    spec = PROTECTED_PATHS[index]
    if tool_name in ("Write", "Edit"):
        return (True, spec["message"]) if _path_matches(file_path, spec["marker"], spec["suffix"]) else (False, "")
    if tool_name == "Bash" and command:
        if spec["bash_ref"].search(command) and not _command_is_read_only(command):
            return True, spec["message"]
    return False, ""


def check_session_blocked(tool_name: str, file_path: str, command: str) -> tuple:
    return _single_rule(0, tool_name, file_path, command)


def check_gates_blocked(tool_name: str, file_path: str, command: str) -> tuple:
    return _single_rule(1, tool_name, file_path, command)


def check_reports_blocked(tool_name: str, file_path: str, command: str) -> tuple:
    return _single_rule(2, tool_name, file_path, command)
