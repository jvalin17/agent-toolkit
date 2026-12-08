"""Is a shell command read-only?

path_protection refuses a command that names a hook-managed path unless the
whole command only reads. This module makes that call, and it denies by
default: a program, a git subcommand or an option not known to only read makes
the command a write.

What counts as a write, beyond the obvious redirect:

  * a program that is not on the read-only list, or one run from a folder that
    is not a system folder (`.scratch/cat` is not `cat`);
  * a variable that decides which program runs or what it loads (PATH, GIT_*,
    LESSOPEN, LD_PRELOAD, HOME, ...), set anywhere on the line;
  * an option that makes a reading program write a file (`sort -o`,
    `less -o`, `awk -i inplace`, `git diff --output`) or run another program
    (`rg --pre`, `find -exec`, `git -c core.pager=...`, `git grep -O`);
  * a git subcommand outside the two short lists below.

This reads the command's text. It cannot see what a script kept in a file
does, or a setting made by an earlier command (see path_protection's notes).
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_right
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from git_command import _segments, _tokens  # noqa: E402

READ_ONLY_COMMANDS = frozenset({
    "cat", "ls", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ag",
    "stat", "file", "wc", "find", "diff", "cmp", "md5sum", "shasum", "sha256sum",
    "test", "[", "[[", "true", "jq", "awk", "cut", "sort", "uniq", "tr", "column",
    "printf", "echo", "pwd", "realpath", "readlink", "basename", "dirname", "du", "tree",
    "cd", "git",
})
# A program named with a folder is trusted only from where the system keeps its own.
SYSTEM_FOLDERS = frozenset({
    "/bin", "/usr/bin", "/usr/local/bin", "/sbin", "/usr/sbin", "/opt/homebrew/bin", "/opt/local/bin",
    "/home/linuxbrew/.linuxbrew/bin", "/run/current-system/sw/bin",
})

# Variables that decide which program runs, what code it loads or which settings it reads.
RISKY_VARIABLES = frozenset({
    "PATH", "IFS", "ENV", "HOME", "CDPATH", "SHELLOPTS", "BASHOPTS", "PROMPT_COMMAND", "PS4",
    "MANPAGER", "EDITOR", "VISUAL", "AWKPATH", "AWKLIBPATH", "GREP_OPTIONS", "RIPGREP_CONFIG_PATH",
    "XDG_CONFIG_HOME", "TERMINFO",
})
RISKY_VARIABLE_PREFIXES = ("LD_", "DYLD_", "GIT_", "LESS", "BASH_", "JQ_")
# GIT_ variables that only say who made a commit and when.
HARMLESS_GIT_VARIABLES = ("GIT_AUTHOR_", "GIT_COMMITTER_")
# Variables that name the pager: harmless when the pager is one of these and nothing else.
PAGER_VARIABLES = frozenset({"PAGER", "GIT_PAGER"})
PLAIN_PAGERS = frozenset({"", "cat", "less", "more"})
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)", re.DOTALL)

# git subcommands that only read.
GIT_READS = frozenset({
    "status", "diff", "log", "show", "blame", "annotate", "ls-files", "ls-tree", "ls-remote", "rev-parse",
    "rev-list", "describe", "cat-file", "shortlog", "reflog", "grep", "merge-base", "name-rev",
    "for-each-ref", "show-ref", "count-objects", "check-ignore", "check-attr", "diff-tree", "diff-index",
    "diff-files", "whatchanged", "cherry", "range-diff", "show-branch", "verify-commit", "verify-tag",
    "version", "var", "help",
})
# git subcommands that change the repository's own data and never a file in the working tree.
GIT_REPOSITORY_ONLY = frozenset({"add", "commit", "push", "fetch", "tag", "branch", "remote"})
# Subcommands that read only in the forms named here.
GIT_READ_FORMS = {"stash": frozenset({"list", "show"}), "worktree": frozenset({"list"})}
# git's own options that take the next word as their value.
GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix"})
# Settings a `-c name=value` may give: none of these names a program to run.
GIT_SAFE_SETTINGS = (
    "color.", "advice.", "user.name=", "user.email=", "core.quotepath=", "core.abbrev=", "commit.gpgsign=",
    "tag.gpgsign=", "diff.renames=", "diff.algorithm=", "core.autocrlf=", "core.filemode=", "log.showsignature=",
    "log.date=",
)
# `pager.<command>` may switch the pager on or off, and `core.pager` may name a plain one.
GIT_PAGER_SWITCH = re.compile(r"pager\.[a-z-]+=(true|false|cat)?\Z")
GIT_CORE_PAGER = re.compile(r"core\.pager=(cat|less|more)?\Z")
# git's own options that take no value. Any other option before the subcommand is refused:
# one that takes a value would hide the real subcommand behind its value.
GIT_PLAIN_OPTIONS = frozenset({
    "--no-pager", "-p", "--paginate", "-P", "--no-replace-objects", "--bare", "--literal-pathspecs",
    "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs", "--no-optional-locks", "--no-lazy-fetch",
    "--version", "--help", "-h",
})
GIT_VALUE_PREFIXES = ("--git-dir=", "--work-tree=", "--namespace=")
# Options, on any subcommand, that write a named file or run a program.
GIT_OPTIONS_THAT_ACT = ("--output", "--ext-diff", "--open-files-in-pager", "--upload-pack", "--receive-pack", "--exec")
GIT_CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"})
GIT_CONFIG_WRITES = frozenset({
    "--add", "--unset", "--unset-all", "--replace-all", "--rename-section", "--remove-section", "--edit", "-e",
})
GIT_CONFIG_LONG_WRITES = tuple(sorted(option for option in GIT_CONFIG_WRITES if option.startswith("--")))
GIT_CONFIG_READ_VERBS = frozenset({"get", "list"})
GIT_CONFIG_WRITE_VERBS = frozenset({"set", "unset", "edit", "rename-section", "remove-section"})

# `cmd > file` or `cmd >> file` writes; `2>/dev/null` and `>/dev/null` do not.
WORD_END = r"(?=\s|$|[;|&)])"
WRITE_REDIRECT = re.compile(r">{1,2}\s*(?!/dev/null" + WORD_END + ")")
# `2>&1`, `>&2`, `2>&-`: one descriptor pointed at another. Nothing is written to a file.
# A name that only starts with a digit (`>&2file`, `1>2024/x`) is a file.
DESCRIPTOR_COPY = re.compile(r"[0-9]*>&(?:[0-9]+|-)" + WORD_END)
# Programs that execute a heredoc body as code; for anything else the body is data.
INTERPRETERS = {
    "bash", "sh", "zsh", "dash", "ksh", "fish", "python", "python3", "pypy", "pypy3", "node", "deno", "bun",
    "perl", "ruby", "php", "lua", "Rscript", "osascript", "tclsh",
}
# What `find` can be told to do to the files it finds, beyond listing them.
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
# An awk program that runs a command or sends its output into one.
AWK_RUNS_OR_PIPES = re.compile(r"\bsystem\s*\(|\|")
# awk options that load a program, a library or an extension from a file.
AWK_LOADS_A_FILE = ("-f", "-i", "-l", "-E", "--file", "--include", "--load", "--exec")
MAX_SUBSTITUTION_DEPTH = 8
# `less +G`, `+F`, `+120`, `+/pattern`: where to start. Any other `+` command can run or save something.
LESS_POSITIONS = re.compile(r"\+(?:G|F|[0-9]+|/[^!|:]*)\Z")
SINGLE_QUOTED = re.compile(r"'[^']*'")
# `{a,b}` with no space in it: the shell makes one word for each part. The closing
# brace is not asked for: the segment splitter trims one from the end of a command.
BRACE_LIST = re.compile(r"\{[^{}\s]*,")
# A word that starts with a dash and has a variable in it, or any `${...}`: the option is not what is written.
EXPANDS_INSIDE_AN_OPTION = re.compile(r"(?:^|\s)-[^\s]*\$|\$\{")
# Programs that print text made up on the command line: their output can be any option at all.
PRINTS_GIVEN_TEXT = re.compile(r"(?:^|[\s;|&(/])(?:echo|printf)(?:\s|$)")
# Stands in the outer command for a `$(...)`: its output is not known when the command is read.
SUBSTITUTED = "SUBSTITUTED"
# The same, for one whose output is text written on the line (`$(echo -o)`): it can be an option.
SUBSTITUTED_TEXT = "SUBSTITUTEDTEXT"
# Programs with an option that writes or runs something: a substitution must not supply their options.
OPTIONS_MATTER = frozenset({"git", "awk", "find", "sort", "tree", "rg", "ag", "less", "more", "file", "uniq"})
# Stands in for a heredoc body that is data. No `<` or `>`: it must not read as a redirect.
HEREDOC_DATA = "heredoc-data"
# `<<<` is a here-string, not a heredoc.
HEREDOC_OPENER = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)(\w+)\1")
# What ends one pipeline and starts the next on a line.
COMMAND_SEQUENCE = re.compile(r"&&|\|\||;")
# uniq options that take a value as the next word.
UNIQ_VALUE_OPTIONS = frozenset({"-f", "-s", "-w"})
CLOSES_AFTER_HEREDOC = (")", "`", '"', "'")
# Programs that take the files to change from a heredoc body (a diff), besides interpreters.
READS_PATHS_FROM_BODY = frozenset({"patch"})
GIT_READS_PATHS_FROM_BODY = frozenset({"apply", "am"})
VERSION_SUFFIX = re.compile(r"[\d.]+$")


def _heredoc_body_acts(before: str, after: str) -> bool:
    """True when the heredoc's pipeline runs its body, or takes file names from it.

    The pipeline is the command the heredoc is attached to and whatever that
    is piped into: `cat <<EOF | bash` runs the body as much as `bash <<EOF`
    does. Earlier and later commands on the line (`pytest && git commit -F -
    <<EOF`) do not read the body.
    """
    pipeline = COMMAND_SEQUENCE.split(before)[-1] + " " + COMMAND_SEQUENCE.split(after)[0]
    for segment in _segments(pipeline):
        tokens = _tokens(segment) or segment.split()
        names = [token.rsplit("/", 1)[-1] for token in tokens]
        if any(VERSION_SUFFIX.sub("", name) in INTERPRETERS or name in READS_PATHS_FROM_BODY for name in names):
            return True
        if "git" in names and GIT_READS_PATHS_FROM_BODY.intersection(tokens):
            return True
    return False


def _in_quotes(text: str) -> bool:
    """True when ``text`` ends inside a quoted string. A `$(` starts a command of its own."""
    text = text[text.rfind("$(") + 2:] if "$(" in text else text
    return text.count('"') % 2 == 1 or text.count("'") % 2 == 1


def strip_data_heredocs(command: str) -> str:
    """Drop heredoc bodies that are data (commit messages, file contents).

    A body fed to an interpreter (`bash <<EOF`, `python3 - <<EOF`) stays, because
    those lines run as commands; so does a diff fed to `patch` or `git apply`,
    because it names the files that change. The body and its end marker go, and
    a bracket or quote that closed on the line after the marker is pulled up, so
    the command still reads as one command. Read line by line: the time taken
    grows with the length of the command, not faster.
    """
    if "<<" not in command:
        return command
    lines = command.split("\n")
    line_numbers: dict = {}
    for number, line in enumerate(lines):
        line_numbers.setdefault(line.strip(), []).append(number)
    kept = []
    number = 0
    while number < len(lines):
        line = lines[number]
        opener = HEREDOC_OPENER.search(line) if "<<" in line else None
        end = None
        if opener and not _in_quotes(line[:opener.start()]):
            candidates = line_numbers.get(opener.group(2), ())
            following = bisect_right(candidates, number)
            end = candidates[following] if following < len(candidates) else None
        if end is None:
            kept.append(line)
            number += 1
            continue
        body_runs = not opener.group(1) and any("$(" in body or "`" in body for body in lines[number + 1:end])
        if body_runs or _heredoc_body_acts(line[:opener.start()], line[opener.end():]):
            kept.extend(lines[number:end + 1])
        else:
            joined = line + " " + HEREDOC_DATA
            after = lines[end + 1].lstrip() if end + 1 < len(lines) else ""
            if after.startswith(CLOSES_AFTER_HEREDOC):
                joined += after
                end += 1
            kept.append(joined)
        number = end + 1
    return "\n".join(kept)


def _is_risky_assignment(name: str, value: str) -> bool:
    if name in PAGER_VARIABLES:
        return value not in PLAIN_PAGERS
    if name.startswith(HARMLESS_GIT_VARIABLES):
        return False
    return name in RISKY_VARIABLES or name.startswith(RISKY_VARIABLE_PREFIXES)


def _has_option(tokens: list, options: tuple) -> bool:
    """True when a word is one of these options, alone or with its value attached (`--pre=x`, `-ofile`)."""
    return any(_is_option(token, option) for token in tokens for option in options)


def _is_option(token: str, option: str) -> bool:
    if not option.startswith("--"):
        return token.startswith(option)  # `-o`, `-ofile`
    # Long options may be shortened to any prefix no other option shares (`--comp=x`).
    name = token.split("=", 1)[0]
    return len(name) > 2 and name.startswith("--") and option.startswith(name)


def _short_cluster_has(tokens: list, letters: str) -> bool:
    """True when a single-dash word holds one of these letters (`-o`, `-RO`, `-ofile`)."""
    return any(
        token.startswith("-") and not token.startswith("--") and any(letter in token[1:] for letter in letters)
        for token in tokens
    )


def _git_parts(tokens: list) -> Optional[tuple]:
    """(subcommand, the words after it), or None when git's own options make it a write."""
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token == "-c" or (token.startswith("-c") and not token.startswith("--") and len(token) > 2):
            setting = tokens[index + 1] if token == "-c" and index + 1 < len(tokens) else token[2:]
            if not _git_setting_is_safe(setting):
                return None
            index += 2 if token == "-c" else 1
        elif token in GIT_OPTIONS_WITH_VALUE:
            index += 2
        elif token in GIT_PLAIN_OPTIONS or token.startswith(GIT_VALUE_PREFIXES):
            index += 1
        elif token.startswith("-"):
            return None
        else:
            return token, tokens[index + 1:]
    return "", []


def _git_setting_is_safe(setting: str) -> bool:
    lowered = setting.lower() if "=" in setting else setting.lower() + "="
    name, _, value = lowered.partition("=")
    lowered = name + "=" + value
    if GIT_PAGER_SWITCH.match(lowered) or GIT_CORE_PAGER.match(lowered):
        return True
    return lowered.startswith(GIT_SAFE_SETTINGS)


def _git_config_only_reads(rest: list) -> bool:
    """`git config name` reads one setting; `git config name value` sets it."""
    if GIT_CONFIG_WRITES.intersection(rest) or _has_option(rest, GIT_CONFIG_LONG_WRITES):
        return False
    named = [token for token in rest if not token.startswith("-")]
    if named and named[0] in GIT_CONFIG_WRITE_VERBS:
        return False
    if named and named[0] in GIT_CONFIG_READ_VERBS:
        return True
    return bool(GIT_CONFIG_READS.intersection(rest)) or len(named) <= 1


def _git_is_read_only(tokens: list) -> bool:
    parts = _git_parts(tokens)
    if parts is None:
        return False
    subcommand, rest = parts
    if _has_option(rest, GIT_OPTIONS_THAT_ACT) or any("ext::" in token for token in rest):
        return False
    if subcommand == "config":
        return _git_config_only_reads(rest)
    if subcommand in GIT_READ_FORMS:
        return bool(rest) and rest[0] in GIT_READ_FORMS[subcommand]
    if subcommand == "grep" and _short_cluster_has(rest, "O"):
        return False
    if subcommand == "help" and (_short_cluster_has(rest, "wi") or _has_option(rest, ("--web", "--info"))):
        return False
    return subcommand in GIT_READS or subcommand in GIT_REPOSITORY_ONLY


def _program_is_read_only(program: str, tokens: list) -> bool:
    """A program on the read-only list, checked for the options that make it write or run something."""
    arguments = tokens[1:]
    if program in OPTIONS_MATTER and any(_could_be_an_option(argument) for argument in arguments):
        return False
    if program == "git":
        return _git_is_read_only(tokens)
    if program == "awk":
        return not (_has_option(arguments, AWK_LOADS_A_FILE) or any(AWK_RUNS_OR_PIPES.search(a) for a in arguments))
    if program == "find":
        return not FIND_ACTIONS & set(arguments)
    if program == "sort":
        return not (any(_is_output_flag(a) for a in arguments) or _has_option(arguments, ("--compress-program",)))
    if program == "tree":
        return not any(_is_output_flag(a) for a in arguments)
    if program in ("rg", "ag"):
        return not _has_option(arguments, ("--pre", "--hostname-bin", "--pager"))
    if program in ("less", "more"):
        return not (
            any(a.startswith("+") and not LESS_POSITIONS.match(a) for a in arguments)
            or _short_cluster_has(arguments, "oOk")
            or _has_option([a.lower() for a in arguments], ("--log-file", "--lesskey-file", "--lesskey-src"))
        )
    if program == "file":
        return not (_short_cluster_has(arguments, "C") or _has_option(arguments, ("--compile",)))
    if program == "uniq":
        return _uniq_names_one_file(arguments)
    return True


def _could_be_an_option(argument: str) -> bool:
    """True when a substitution could hand this program an option.

    One that reads something (`$(git merge-base main HEAD)`, `$(pwd)/reports`)
    stands for a revision or a path. One that prints text given on the line
    (`$(echo -o)`) can be anything, and so can one inside a word that already
    starts with a dash.
    """
    return SUBSTITUTED_TEXT in argument or (argument.startswith("-") and SUBSTITUTED in argument)


def _uniq_names_one_file(arguments: list) -> bool:
    """`uniq input output` writes its second file."""
    files, skip = 0, False
    for token in arguments:
        if skip:
            skip = False
        elif token in UNIQ_VALUE_OPTIONS:
            skip = True
        elif token == "-" or not token.startswith("-"):
            files += 1
    return files <= 1


def _shell_would_rewrite_a_word(segment: str) -> bool:
    """True when the shell turns a word into something a plain reading of the words does not show.

    `$'-delete'`, `-{delete,print}` and `--out${u}put=x` all reach the program
    as options. Text in single quotes is left alone by the shell, so it is by this.
    """
    if "$'" in segment:
        return True
    outside_single_quotes = SINGLE_QUOTED.sub("''", segment)
    return bool(BRACE_LIST.search(outside_single_quotes) or EXPANDS_INSIDE_AN_OPTION.search(outside_single_quotes))


def _segment_is_read_only(segment: str) -> bool:
    if WRITE_REDIRECT.search(segment):
        return False
    tokens = _tokens(segment)
    if tokens is None:
        return False  # unparseable → fail closed
    while tokens and ASSIGNMENT.match(tokens[0]):
        if _is_risky_assignment(*ASSIGNMENT.match(tokens[0]).groups()):
            return False
        tokens = tokens[1:]
    if not tokens:
        return True
    folder, slash, program = tokens[0].rpartition("/")
    if slash and folder not in SYSTEM_FOLDERS:
        return False
    if program not in READ_ONLY_COMMANDS:
        return False
    if program in OPTIONS_MATTER and _shell_would_rewrite_a_word(segment):
        return False
    return _program_is_read_only(program, tokens)


def _is_output_flag(token: str) -> bool:
    """`-o`, `-ofile`, a cluster holding it (`-uo`), or `--output`."""
    if token.startswith("--"):
        # sort accepts any unambiguous shortening of --output (`--o=file`, `--out file`).
        return token.startswith("--o")
    return token.startswith("-") and "o" in token[1:]


def _substitutions(command: str) -> Optional[list]:
    """(start, end, text) for each `$(...)`, backtick pair and `<(...)` / `>(...)`, outermost only.

    Text in single quotes and after a `#` that starts a word is not a command
    (`grep '$(' file`). None when a bracket or backtick is never closed: what
    would run cannot be read, so the caller treats the command as a write.
    """
    found = []
    position, length = 0, len(command)
    in_double = False
    while position < length:
        char = command[position]
        if char == "\\":
            position += 2
            continue
        if char == "'" and not in_double:
            end = command.find("'", position + 1)
            if end < 0:
                return None
            position = end + 1
            continue
        if char == '"':
            in_double = not in_double
        elif char == "#" and not in_double and (position == 0 or command[position - 1] in " \t\n;&|("):
            end = command.find("\n", position)
            position = length if end < 0 else end
            continue
        elif char == "`":
            end = command.find("`", position + 1)
            if end < 0:
                return None
            found.append((position, end + 1, command[position + 1:end]))
            position = end + 1
            continue
        elif (
            (char == "$" or (char in "<>" and not in_double))
            and command.startswith("(", position + 1)
            and not command.startswith("((", position + 1)
        ):
            depth, end = 1, position + 2
            while end < length and depth:
                depth += (command[end] == "(") - (command[end] == ")")
                end += 1
            if depth:
                return None
            found.append((position, end, command[position + 2:end - 1]))
            position = end
            continue
        position += 1
    return found


def is_read_only(command: str, depth: int = 0) -> bool:
    """Every segment must be a read-only command; one writer poisons the whole line.

    A command run inside another (`echo $(rm -rf .gates)`) is judged the same
    way, so reading through a substitution stays allowed and acting through
    one does not. In the outer command each substitution is one word,
    SUBSTITUTED: what it will turn into is not known here.
    """
    if depth > MAX_SUBSTITUTION_DEPTH:
        return False
    command = DESCRIPTOR_COPY.sub(" ", command)
    found = _substitutions(command)
    if found is None:
        return False
    outer, position = [], 0
    for start, end, text in found:
        outer += [command[position:start], SUBSTITUTED_TEXT if PRINTS_GIVEN_TEXT.search(text) else SUBSTITUTED]
        position = end
    outer.append(command[position:])
    if not all(_segment_is_read_only(segment) for segment in _segments("".join(outer))):
        return False
    return all(is_read_only(text, depth + 1) for _, _, text in found)
