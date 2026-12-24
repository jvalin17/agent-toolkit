"""Secret files: an agent opens one only if an agent created it (G-SECRET-1).

The usual places for keys and passwords (`~/.aws`, `~/.ssh`, `.env` files) are
closed to the Read, Edit and Write tools and to shell commands that open them.
A secret file the agent creates itself is recorded and stays open to it.

Settings, in gates.json:
  "secret_protect": true                         the rule is on (the default); only `false` turns it off
  "secret_paths": ["~/.aws", "~/.ssh", ".env", ".env.*"]
      `~/x` or `/x`   a folder or file, and all below it (may hold `*`)
      `name/`         a folder of that name anywhere, and all below it
      `a/b.yaml`      that path under any folder
      anything else   a file name pattern, matched in any folder
      Absent: the defaults. Letter case is ignored. Public keys, `known_hosts`
      and template files (`.env.example`) are not secret unless listed by name.

The record is .session/agent_created_secrets.json, which the agent cannot
write. Before a tool call that may create a secret file the path is noted as
pending for that call; after the same call it is recorded, with the file's
identity, if it is then a new regular file at that very path. A file that is
later replaced by someone else has a different identity and is closed again.

A shell command is read as text (shell_words.py splits it). What is judged is
a word that names a secret path, in the folder the command is in at that
point. Words that only mention the name are let through: quoted sentences,
heredoc data, comments, search patterns, exclusions, and commands that never
show a file's contents (`ls`, `test`, `git add`). Code handed to a shell
(`sh -c`, a heredoc) is read as a command; code handed to another interpreter
is refused when it names an existing secret at all.

Not seen: a path built at run time (a variable, `find -exec`, a recursive
`grep` or `tar` of the folder above), a file that appears while the command
runs, code piped into a shell, and programs that run their argument as a
command without a `-c` style option. A command that cannot be read within
the limits below is refused, with the reason.
"""

from __future__ import annotations

import glob
import hashlib
import itertools
import json
import os
import re
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from shell_words import Word, read_command, take_heredocs  # noqa: E402

DEFAULT_SECRET_PATHS = ("~/.aws", "~/.ssh", ".env", ".env.*")
# Public keys, host lists and committed templates: not secret wherever they are, unless the list names one exactly.
NOT_SECRET_NAMES = ("*.pub", "known_hosts", "known_hosts.old", "*.example", "*.sample", "*.template", "*.dist")
MATCHES_EVERY_NAME = ("a", "main.py", "readme", ".x")
RECORD_RELATIVE = ".session/agent_created_secrets.json"
ROOT_MARKERS = ("gates.json", ".claude/gates.json", ".git")

READ_TOOLS = frozenset({"Read"})
WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
CREATING_TOOLS = frozenset({"Write"})

MAX_COMMAND_LENGTH = 1_000_000  # characters, after heredoc data is dropped
MAX_GLOBS = 100
MAX_GLOB_RESULTS = 2000
MAX_BRACE_CHOICES = 32
MAX_FOLDERS = 8
MAX_DEPTH = 5
BUDGET_SECONDS = 2.5  # the hook is given 5
PENDING_SECONDS = 2 * 3600
CLOCK_SLACK_SECONDS = 0.05

WORD_END = re.compile(r"""[\s;|&<>()`'"=:,@\[\]{}]+""")
PIECE_END = re.compile(r"[=:,@;<]")
ASSIGNMENT = re.compile(r"^\w+=")
HOME_WORD = re.compile(r"^(?:\$HOME|\$\{HOME[^}]*\})(?=/|$)")
OTHER_HOME = re.compile(r"^~[\w.-]+(?=/|$)")
GLOB_CHARACTERS = re.compile(r"[*?\[]")
BRACE_LIST = re.compile(r"\{([^{}]*,[^{}]*)\}")
NUMBER_LIKE = re.compile(r"^\d+[a-z]?$")

SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})
# Programs whose argument is code in another language.
OTHER_INTERPRETER = re.compile(
    r"^(?:python[\d.]*|pypy\d?|ipython\d?|node|deno|bun|ts-node|tsx|ruby|perl|php|lua|Rscript|R|osascript)$"
)
SHELL_CODE_OPTION = re.compile(r"^(?:-[a-zA-Z]*c|--command|--run|--exec)$")
CODE_TEXT_OPTIONS = frozenset({"-e", "--eval", "--execute", "-r"})
WRAPPERS = frozenset({
    "env", "sudo", "exec", "command", "nohup", "time", "nice", "timeout", "xargs", "builtin", "caffeinate",
    "!", "if", "then", "elif", "else", "while", "until", "do", "{",
})
# Never show what is in a file: their arguments are names, not files to open.
SHOWS_NO_CONTENT = frozenset({
    "ls", "stat", "test", "[", "[[", "du", "echo", "printf", "mkdir", "rmdir", "true", "false", "basename",
    "dirname", "realpath", "readlink", "which", "type", "pwd", "chmod", "chown",
})
TESTS = frozenset({"test", "["})
RUNS_ITS_ARGUMENT = frozenset({"watch"})
WRAPPER_VALUE_OPTIONS = {
    "xargs": frozenset({"-I", "-n", "-P", "-L", "-d", "-E", "-s"}),
    "sudo": frozenset({"-u", "-g"}),
    "timeout": frozenset({"-s", "-k"}),
    "env": frozenset({"-u"}),
}
CHANGES_FOLDER = frozenset({"cd", "pushd"})
FOLDER_OPTIONS = frozenset({"-C", "--directory", "--chdir", "--cd"})
FOLDER_OPTION_WITH_VALUE = re.compile(r"^--(?:directory|chdir|cd)=(.+)$")
TAR_FOLDER_CLUSTER = re.compile(r"^-[a-zA-Z]*C$")

# git subcommands that take names and print no file contents, unless an option below asks for them.
GIT_NAMES_ONLY = frozenset({
    "status", "add", "commit", "check-ignore", "ls-files", "rev-parse", "branch", "push", "pull", "fetch", "init",
    "clone", "remote", "tag", "merge", "switch", "worktree", "describe", "log", "shortlog", "reflog", "stash",
    "reset", "rm", "rebase", "cherry-pick", "revert", "config", "gc", "update-index",
})
GIT_ASKS_FOR_CONTENT = re.compile(
    r"^(?:-p\d*|-u|-U\d*|--patch\S*|--unified\S*|--cc|-c|-L\S*|--exec\S*|-x|-F|--file\S*|-i|--interactive)$"
)
GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})

GREP_VALUES = {
    "-A": 1, "-B": 1, "-C": 1, "-m": 1, "-d": 1, "-D": 1, "--include": 1, "--exclude": 1, "--exclude-dir": 1,
    "--max-count": 1, "--context": 1, "--after-context": 1, "--before-context": 1, "--color": 1, "--label": 1,
}
RG_VALUES = dict(GREP_VALUES, **{
    "-g": 1, "-t": 1, "-T": 1, "--type": 1, "--type-not": 1, "--glob": 1, "--iglob": 1, "--max-depth": 1,
    "-j": 1, "--threads": 1, "--sort": 1, "--sortr": 1, "-r": 1, "--replace": 1,
})
# What a searching program's arguments are. `first`: the first plain argument is a pattern (skipped) or a
# program in its own language (read as code). `values`: options whose next words are not files.
# `patterns` / `files`: options whose value is a pattern / a file. `cluster`: -e and -f may sit in a group (-rne).
SEARCHERS: Dict[str, dict] = {}
for _names, _spec in (
    (("grep", "egrep", "fgrep", "zgrep"), {"first": "pattern", "values": GREP_VALUES,
                                           "patterns": {"-e", "--regexp"}, "files": {"-f", "--file"}, "cluster": True}),
    (("rg", "ag", "ack"), {"first": "pattern", "values": RG_VALUES,
                           "patterns": {"-e", "--regexp"}, "files": {"-f", "--file"}, "cluster": True}),
    (("jq", "yq"), {"first": "pattern", "values": {"--indent": 1, "--arg": 2, "--argjson": 2, "-L": 1},
                    "patterns": set(), "files": {"-f", "--from-file"}, "cluster": False,
                    "name_then_file": {"--slurpfile", "--rawfile"}}),
    (("sed", "gsed"), {"first": "code", "values": {"-l": 1}, "patterns": set(), "code": {"-e", "--expression"},
                       "files": {"-f", "--file"}, "cluster": True}),
    (("awk", "gawk", "mawk"), {"first": "code", "values": {"-F": 1, "-v": 1, "--field-separator": 1, "--assign": 1},
                               "patterns": set(), "files": {"-f", "--file"}, "cluster": False}),
    (("fd", "fdfind"), {"first": "pattern", "values": {"-e": 1, "--extension": 1, "-E": 1, "--exclude": 1,
                                                       "-t": 1, "--type": 1, "-d": 1, "--max-depth": 1},
                        "patterns": set(), "files": set(), "cluster": False}),
    (("tree",), {"first": None, "values": {"-I": 1, "-P": 1, "-L": 1}, "patterns": set(), "files": set(),
                 "cluster": False}),
):
    for _name in _names:
        SEARCHERS[_name] = _spec

FIND_NAME_TESTS = frozenset({
    "-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-lname", "-ilname",
})
EXCLUDING_OPTIONS = frozenset({"--exclude", "--exclude-dir", "--ignore", "--ignore-pattern", "--ignore-glob", "--skip"})
# Options whose value is a message for people.
MESSAGE_OPTIONS = frozenset({"-m", "--message", "--body", "--title", "--notes", "--description", "--subject"})
# The last argument is a file the command makes.
LAST_ARGUMENT_IS_MADE = frozenset({"cp", "mv", "install", "rsync", "scp"})
EVERY_ARGUMENT_IS_MADE = frozenset({"touch", "tee"})
OUTPUT_OPTIONS = frozenset({"-o", "--output", "--out", "-out", "-O", "--output-document"})
NEVER_OVERWRITES = frozenset({"-n", "--no-clobber"})

MESSAGE = (
    "G-SECRET-1: {name} holds keys or passwords and was not created by the agent, so the agent may "
    "not open, copy or change it. What to do: ask the user for the value you need, or to put it in "
    "a file made for this task. A secret file the agent creates itself stays open to it. The list "
    "of secret paths is `secret_paths` in gates.json."
)
TOO_LONG_MESSAGE = (
    "G-SECRET-1: this command is too long to check for key and password files "
    f"(over {MAX_COMMAND_LENGTH:,} characters). What to do: put the script or the data in a file "
    "and run that."
)
CANNOT_CHECK_MESSAGE = (
    "G-SECRET-1: this command cannot be checked for key and password files: {reason}. "
    "What to do: split it into smaller commands, or put the script in a file and run that."
)


class _CannotCheck(Exception):
    """The command is past a limit: the reason is shown to the agent."""


# --- Which paths are secret ------------------------------------------------------


def _tidy(entry: str) -> Optional[str]:
    """One list entry in the form the matcher reads, or None when it cannot be used."""
    entry = HOME_WORD.sub("~", entry.strip())
    while entry.startswith("./"):
        entry = entry[2:]
    if entry.endswith("/*"):
        entry = entry[:-2] + ("" if entry.startswith(("~", "/")) else "/")
    if entry.startswith("~"):
        if not entry.startswith("~/"):
            return None  # the whole home folder, or another user's
        inside = os.path.normpath("/home" + entry[1:])
        return "~" + inside[len("/home"):] if inside.startswith("/home/") else None
    if entry.startswith("/"):
        entry = os.path.normpath(entry)
        return None if entry == "/" else entry
    name = entry.rstrip("/")
    if not name or name in (".", "..") or "\\" in name:
        return None
    if all(fnmatchcase(probe, name.casefold()) for probe in MATCHES_EVERY_NAME):
        return None
    return entry


def secret_patterns(config: Optional[dict]) -> tuple:
    """The list from gates.json, tidied; the defaults when it has none or nothing usable."""
    listed = (config or {}).get("secret_paths")
    if not isinstance(listed, list) or not listed:
        return DEFAULT_SECRET_PATHS
    kept, dropped = [], []
    for entry in listed:
        tidied = _tidy(entry) if isinstance(entry, str) else None
        if tidied is None:
            dropped.append(repr(entry))
        elif tidied not in kept:
            kept.append(tidied)
    if dropped:
        sys.stderr.write(
            f"secret_paths in gates.json: ignoring {', '.join(dropped)} (not a usable path or file name pattern)"
            + ("" if kept else "; using the default list") + "\n"
        )
    return tuple(kept) if kept else DEFAULT_SECRET_PATHS


def _in_place(path: str, place: str) -> bool:
    place = place.rstrip("/")
    if GLOB_CHARACTERS.search(place):
        return fnmatchcase(path, place) or fnmatchcase(path, place + "/*")
    return path == place or path.startswith(place + "/")


def is_secret_path(path: str, patterns: Sequence[str], home: Path) -> bool:
    """True when `path` (absolute) is one of the secret places. Letter case is ignored."""
    given = path.rstrip("/") or "/"
    path = given.casefold()
    name = os.path.basename(path)
    patterns = [pattern.casefold() for pattern in patterns]
    if name not in patterns and any(fnmatchcase(name, harmless) for harmless in NOT_SECRET_NAMES):
        return False
    homes = {str(home).casefold(), os.path.realpath(str(home)).casefold()}
    for pattern in patterns:
        if pattern.startswith("~/"):
            if any(_in_place(path, os.path.normpath(base + pattern[1:])) for base in homes):
                return True
        elif pattern.startswith("/"):
            if _in_place(path, pattern):
                return True
        elif pattern.endswith("/"):
            folder = pattern.rstrip("/")
            if "/" in folder:
                if fnmatchcase(path, "*/" + folder + "/*") or (fnmatchcase(path, "*/" + folder) and os.path.isdir(given)):
                    return True
            else:
                parts = path.split("/")
                if any(fnmatchcase(part, folder) for part in parts[:-1]):
                    return True
                if fnmatchcase(parts[-1], folder) and os.path.isdir(given):
                    return True
        elif "/" in pattern:
            if fnmatchcase(path, "*/" + pattern):
                return True
        elif fnmatchcase(name, pattern):
            return True
    return False


def project_root(start: Path) -> Path:
    """The folder that holds gates.json or .git, at or above `start`; `start` when there is none."""
    start = Path(start)
    for folder in (start, *start.parents):
        if any((folder / marker).exists() for marker in ROOT_MARKERS):
            return folder
    return start


# --- The record of what the agent created ----------------------------------------


def _read_record(project_dir: Path) -> dict:
    try:
        data = json.loads((project_dir / RECORD_RELATIVE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = {}

    def entries(key: str, text_keys: tuple, number_keys: tuple) -> List[dict]:
        found = data.get(key)
        if not isinstance(found, list):
            return []
        return [
            entry for entry in found
            if isinstance(entry, dict)
            and all(isinstance(entry.get(name), str) and "\0" not in entry[name] for name in text_keys)
            and all(isinstance(entry.get(name), (int, float)) for name in number_keys)
        ]

    return {
        "created": entries("created", ("path",), ("dev", "ino")),
        "pending": entries("pending", ("path", "call"), ("at",)),
    }


def _write_record(project_dir: Path, record: dict) -> None:
    target = project_dir / RECORD_RELATIVE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"secret_paths: could not write {target}: {exc}\n")


def _identity(path: str) -> Optional[Tuple[int, int]]:
    """(device, inode) of a regular file that is not a link; None for anything else."""
    try:
        found = os.lstat(path)
        regular = os.path.isfile(path) and not os.path.islink(path)
    except (OSError, ValueError):
        return None
    return (found.st_dev, found.st_ino) if regular else None


def _was_created(record: dict, real: str) -> bool:
    """The file at `real` is one the agent created, and is still that file."""
    identity = _identity(real)
    if identity is None:
        return False
    return any(
        (entry["dev"], entry["ino"]) == identity and _identity(entry["path"]) == identity
        for entry in record["created"]
    )


def _is_new(entry: dict) -> bool:
    """The file at a pending path was made during the call, not moved or linked there."""
    path = entry["path"]
    try:
        if os.path.realpath(path) != path:
            return False  # reached through a link made after the note
        found = os.lstat(path)
    except (OSError, ValueError):
        return False
    # Where the system keeps no birth time, the time of the last write stands in for it.
    born = getattr(found, "st_birthtime", found.st_mtime)
    return born >= entry["at"] - CLOCK_SLACK_SECONDS


def _call_key(tool_name: str, file_path: str, command: str) -> str:
    return hashlib.sha1(f"{tool_name}\0{file_path or command}".encode("utf-8", "replace")).hexdigest()


def _note_pending(
    project_dir: Path, record: dict, call: str, cwd: str, made: Iterable[str], kept_open: Iterable[str]
) -> None:
    now = time.time()
    kept = [
        entry for entry in record["pending"]
        if (entry["call"], entry.get("cwd")) != (call, cwd) and now - entry["at"] < PENDING_SECONDS
    ]
    added = [{"path": path, "call": call, "cwd": cwd, "at": now} for path in sorted(set(made))] + [
        {"path": path, "call": call, "cwd": cwd, "at": now, "refresh": True}
        for path in sorted(set(kept_open) - set(made))
    ]
    if added or len(kept) != len(record["pending"]):
        _write_record(project_dir, {"created": record["created"], "pending": kept + added})


def after_tool(tool_name: str, file_path: str, command: str, project_dir: Path, cwd: Optional[Path] = None) -> None:
    """After a tool call: what it noted as pending and is now a new regular file was created by the agent."""
    try:
        project_dir = Path(project_dir)
        record = _read_record(project_dir)
        call = _call_key(tool_name, file_path, command)
        same_call = [entry for entry in record["pending"] if entry["call"] == call]
        here = str(cwd if cwd is not None else project_dir)
        # The folder tells two runs of one command apart; a command that moved elsewhere is matched without it.
        mine = [entry for entry in same_call if entry.get("cwd") == here] or same_call
        if not mine:
            return
        now = time.time()
        paths = {entry["path"] for entry in mine}
        created = [entry for entry in record["created"] if entry["path"] not in paths]
        for entry in mine:
            identity = _identity(entry["path"])
            if identity is None or now - entry["at"] > PENDING_SECONDS:
                continue
            if entry.get("refresh") or tool_name in CREATING_TOOLS or _is_new(entry):
                if os.path.realpath(entry["path"]) == entry["path"]:
                    created.append({"path": entry["path"], "dev": identity[0], "ino": identity[1]})
        created.sort(key=lambda entry: entry["path"])
        pending = [entry for entry in record["pending"] if entry not in mine]
        _write_record(project_dir, {"created": created, "pending": pending})
    except Exception as exc:  # noqa: BLE001 — bookkeeping after the call must never stop the next one
        sys.stderr.write(f"secret_paths: could not record what the call created: {exc}\n")


# --- What a shell command names ----------------------------------------------------


def _brace_alternatives(text: str) -> List[str]:
    results = [text]
    while True:
        grown: List[str] = []
        changed = False
        for item in results:
            found = BRACE_LIST.search(item)
            if not found:
                grown.append(item)
                continue
            changed = True
            grown.extend(item[:found.start()] + choice + item[found.end():] for choice in found.group(1).split(","))
            if len(grown) > MAX_BRACE_CHOICES:
                raise _CannotCheck("a word has too many choices in braces")
        results = grown
        if not changed:
            return results


def _program_name(word: str) -> str:
    return os.path.basename(word)


class _Reading:
    """What one shell command names: paths it may open, paths it makes, folders it moves to."""

    def __init__(self, start: str, home: Path):
        self.home = home
        self.folders: List[str] = [start]  # every folder the command is in at some point
        self.current = start
        self.beside: List[str] = []  # folders one program is pointed at with -C
        self.nested = False  # a subshell or code inside the command: where a later word is read is not known
        # text of a path → [the command makes it, folders it is read in, it is only written when absent]
        self.named: Dict[str, list] = {}
        self.absent_ok: set = set()  # paths the previous segment tested to be absent

    # -- naming

    def name(self, text: str, made: bool = False, guarded: bool = False) -> None:
        if not text or "\n" in text or "\0" in text:
            return
        if text.startswith("$") and "/" in text and not HOME_WORD.match(text):
            self.name(text.split("/", 1)[1], made, guarded)  # "$PWD/.env", "$(pwd)/.env": most likely this folder
        if "://" in text:
            if not text.startswith("file://"):
                return
            text = text[len("file://"):]
        for alternative in _brace_alternatives(text) if "{" in text else (text,):
            entry = self.named.setdefault(alternative, [False, [], True])
            entry[0] = entry[0] or made
            entry[2] = entry[2] and guarded
            for folder in (self.current, *self.beside):
                if folder not in entry[1]:
                    entry[1].append(folder)

    def name_code(self, text: str) -> None:
        """Code in a language this module does not read: every piece that could be a path is named."""
        for piece in WORD_END.split(text):
            self.name(piece)

    def name_word(self, word: Word, made: bool = False, guarded: bool = False) -> None:
        text = word.text
        self.name(text, made, guarded)
        if word.sentence or "://" in text:
            return  # one path with a space in it, a sentence, or an address
        pieces = PIECE_END.split(text)
        if len(pieces) > 1:
            for piece in pieces:
                self.name(piece)
        if text.startswith("-") and not text.startswith("--"):
            for at in range(2, min(len(text), 10)):  # an option with its value glued on: -f.env, -xOf.env
                if text[at] in "./~":
                    self.name(text[at:])
                    break

    # -- folders

    def _folder(self, target: str) -> str:
        folder = _absolute(target, self.current, self.home)
        if folder not in self.folders:
            if len(self.folders) >= MAX_FOLDERS:
                raise _CannotCheck("it moves between too many folders")
            self.folders.append(folder)
        return folder

    def folders_for(self, text: str) -> List[str]:
        """Where a named path is read: where the command was then, or anywhere it has been when that is unsure."""
        return self.folders if self.nested else self.named[text][1]

    # -- reading

    def read(self, command: str, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            raise _CannotCheck("commands are nested too deep inside it")
        came_from = self.current
        command, heredocs = take_heredocs(command, self._heredoc_kind)
        segments, separators, inner, nested = read_command(command)
        self.nested = self.nested or nested or bool(heredocs)
        for words, separator in zip(segments, separators):
            self.beside = []
            self._read_segment(words, separator)
        self.beside = []
        for inside in inner:
            self.read(inside, depth + 1)
        for kind, body in heredocs:
            if kind == "shell":
                self.read(body, depth + 1)
            else:
                self.name_code(body)
        if depth:
            self.current = came_from  # a `cd` inside does not move the command around it

    def read_inside(self, code: str) -> None:
        self.nested = True
        self.read(code, 1)

    @staticmethod
    def _heredoc_kind(before: str) -> str:
        """What a heredoc body is, from the command it is fed to: "shell", "code" or "data"."""
        words = re.split(r"[;|&(]", before)[-1].split()
        via_xargs = False
        while words and (ASSIGNMENT.match(words[0]) or _program_name(words[0]) in WRAPPERS):
            via_xargs = via_xargs or _program_name(words[0]) == "xargs"
            words.pop(0)
        if via_xargs:
            return "code"  # each line becomes an argument
        if not words:
            return "data"
        program = _program_name(words[0])
        if program in SHELLS and (len(words) == 1 or "-s" in words):
            return "shell"
        runs_a_script_file = any(not word.startswith("-") for word in words[1:])
        if runs_a_script_file:
            return "data"  # the body is that script's input
        return "code" if OTHER_INTERPRETER.match(program) else "data"

    def _read_segment(self, words: List[Word], separator: str) -> None:
        absent_ok, self.absent_ok = self.absent_ok, set()
        arguments: List[Word] = []
        texts_fed_in: List[str] = []
        for word in words:
            if word.redirect == "text":
                texts_fed_in.append(word.text)
            elif word.redirect:
                self.name(word.text, made=word.redirect == "out")
            else:
                arguments.append(word)

        after_if = via_xargs = False
        while arguments:
            first = arguments[0].text
            if ASSIGNMENT.match(first):
                self.name(arguments.pop(0).text.split("=", 1)[1])
                continue
            wrapper = first if first in WRAPPERS else _program_name(first)
            if wrapper not in WRAPPERS:
                break
            arguments.pop(0)
            after_if = after_if or wrapper == "if"
            via_xargs = via_xargs or wrapper == "xargs"
            self._wrapper_options(wrapper, arguments)
        if not arguments:
            return

        program = _program_name(arguments[0].text)
        rest = arguments[1:]
        if "{" in arguments[0].text:
            self.name(arguments[0].text)  # {cat,.env}: the shell makes two words of it
        interpreters = [_program_name(word.text) for word in arguments if not word.sentence]
        has_interpreter = program == "eval" or any(
            name in SHELLS or OTHER_INTERPRETER.match(name) for name in interpreters
        )
        for text in texts_fed_in:
            if via_xargs:
                self.name(text)
            elif program in SHELLS:
                self.read_inside(text)

        if program in CHANGES_FOLDER:
            targets = [word.text for word in rest if not word.text.startswith("-")]
            if program == "cd" and not targets and rest:
                self.nested = True  # `cd -`: back to a folder this reading did not follow
            else:
                self.current = self._folder(targets[0] if targets else "~")
            return
        if program == "popd":
            self.nested = True
            return
        if program == "eval":
            self.read_inside(" ".join(word.text for word in rest))
            return
        if program in TESTS:
            self._note_absence_test(rest, separator, after_if)
        if program in SHOWS_NO_CONTENT and not has_interpreter:
            return

        skipped = self._folder_options(program, rest)
        if program == "git":
            start = self._git_names_from(rest)
            if start is None:
                return
            skipped.update(range(start))
            if rest[start - 1].text == "grep":
                program = "grep"
                skipped.update(self._searcher(program, rest, start))
        elif program in SEARCHERS:
            skipped.update(self._searcher(program, rest, 0))
        skipped.update(self._code_options(program, rest, skipped))
        skipped.update(self._not_files(program, rest))
        made = self._made(program, rest, skipped)
        keeps_existing = program == "cp" and any(word.text in NEVER_OVERWRITES for word in rest)
        for index, word in enumerate(rest):
            if index in skipped:
                continue
            if word.sentence and has_interpreter:
                self.name_code(word.text)
            elif word.sentence and program in RUNS_ITS_ARGUMENT:
                self.read_inside(word.text)
            # `cp -n template X`, `[ -f X ] || cp template X`: X is written only when it is not there
            guarded = index in made and (keeps_existing or word.text in absent_ok)
            self.name_word(word, made=index in made, guarded=guarded)

    def _wrapper_options(self, wrapper: str, arguments: List[Word]) -> None:
        while arguments:
            text = arguments[0].text
            if not (text.startswith("-") or NUMBER_LIKE.match(text) or (wrapper == "env" and ASSIGNMENT.match(text))):
                return
            arguments.pop(0)
            with_value = FOLDER_OPTION_WITH_VALUE.match(text)
            if with_value:
                self.beside.append(self._folder(with_value.group(1)))
            elif not arguments:
                return
            elif text in WRAPPER_VALUE_OPTIONS.get(wrapper, ()):
                arguments.pop(0)
            elif text in FOLDER_OPTIONS:
                self.beside.append(self._folder(arguments.pop(0).text))
            elif text in ("-S", "--split-string"):
                self.read_inside(arguments.pop(0).text)
            elif text in ("-a", "--arg-file"):
                self.name(arguments.pop(0).text)

    def _note_absence_test(self, rest: List[Word], separator: str, after_if: bool) -> None:
        """`[ -f X ] ||` and `[ ! -f X ] &&` (or `if [ ! -f X ]; then`): what follows runs only when X is absent."""
        texts = [word.text for word in rest if word.text != "]"]
        negated = bool(texts) and texts[0] == "!"
        if negated:
            texts = texts[1:]
        if len(texts) != 2 or texts[0] not in ("-f", "-e"):
            return
        if (not negated and separator == "||") or (negated and (separator == "&&" or after_if)):
            self.absent_ok = {texts[1]}

    def _folder_options(self, program: str, rest: List[Word]) -> set:
        skipped = set()
        for index, word in enumerate(rest):
            text = word.text
            with_value = FOLDER_OPTION_WITH_VALUE.match(text)
            if with_value:
                self.beside.append(self._folder(with_value.group(1)))
                skipped.add(index)
            elif (text in FOLDER_OPTIONS or (program == "tar" and TAR_FOLDER_CLUSTER.match(text))) and index + 1 < len(rest):
                if rest[index + 1].text != "-":
                    self.beside.append(self._folder(rest[index + 1].text))
                skipped.update((index, index + 1))
        return skipped

    def _git_names_from(self, rest: List[Word]) -> Optional[int]:
        """Index of the first argument after the git subcommand when its arguments must be read; None when not."""
        index, subcommand = 0, ""
        while index < len(rest):
            text = rest[index].text
            if text in GIT_VALUE_OPTIONS:
                index += 2
            elif text.startswith("-"):
                index += 1
            else:
                subcommand = text
                break
        if not subcommand:
            return None
        after = [word.text for word in rest[index + 1:]]
        if subcommand in GIT_NAMES_ONLY:
            asks = any(GIT_ASKS_FOR_CONTENT.match(text) for text in after)
            asks = asks or (subcommand == "stash" and "show" in after)
            asks = asks or (subcommand == "rm" and "--cached" not in after)
            if not asks:
                return None
        return index + 1

    def _searcher(self, program: str, rest: List[Word], start: int) -> set:
        """Positions that are patterns or option values of a searching program; its scripts are read as code."""
        spec = SEARCHERS[program]
        skipped = set()
        files_at = set()
        explicit = False
        index = start
        while index < len(rest):
            text = rest[index].text
            take = spec["values"].get(text, 0)
            if take:
                skipped.update(range(index, index + 1 + take))
                index += 1 + take
                continue
            if text in spec.get("name_then_file", ()):
                skipped.update((index, index + 1))
                files_at.add(index + 2)
                index += 3
                continue
            if text in spec["patterns"] or text in spec.get("code", ()):
                explicit = True
                skipped.update((index, index + 1))
                if text in spec.get("code", ()) and index + 1 < len(rest):
                    self.name_code(rest[index + 1].text)
                index += 2
                continue
            if text in spec["files"]:
                explicit = True
                skipped.add(index)
            elif spec["cluster"] and text.startswith("-") and not text.startswith("--") and len(text) > 2:
                letters = text[1:]
                at = min((letters.find(flag) for flag in "ef" if flag in letters), default=-1)
                if at >= 0:
                    explicit = True
                    skipped.add(index)
                    value = letters[at + 1:]
                    if letters[at] == "f":
                        if value:
                            self.name(value)
                    elif value:
                        if spec["first"] == "code":
                            self.name_code(value)
                    else:
                        skipped.add(index + 1)
                        if spec["first"] == "code" and index + 1 < len(rest):
                            self.name_code(rest[index + 1].text)
                        index += 1
            index += 1
        if spec["first"] and not explicit:
            previous = ""
            for index in range(start, len(rest)):
                text = rest[index].text
                if index in skipped or index in files_at or text.startswith("-"):
                    previous = text
                    continue
                if not text and spec["first"] == "code" and previous.startswith("-i"):
                    skipped.add(index)  # sed -i '': the backup suffix
                    previous = text
                    continue
                skipped.add(index)
                if spec["first"] == "code":
                    self.name_code(text)
                break
        return skipped

    def _code_options(self, program: str, rest: List[Word], already: set) -> set:
        """The value of -c, --command, -e and the like: shell code is read as a command, other code is named."""
        handled = set()
        speaks = "shell" if program in SHELLS else "other" if OTHER_INTERPRETER.match(program) else ""
        for index, word in enumerate(rest[:-1]):
            if index in already:
                continue
            text = word.text
            if not word.sentence:
                name = _program_name(text)
                if name in SHELLS:
                    speaks = "shell"
                elif OTHER_INTERPRETER.match(name):
                    speaks = "other"
            value = rest[index + 1]
            if index + 1 in already or (value.text.startswith("-") and not value.sentence):
                continue
            takes_shell = bool(SHELL_CODE_OPTION.match(text)) or (program == "git" and text == "-x")
            if speaks == "other" and (takes_shell or text in CODE_TEXT_OPTIONS):
                self.name_code(value.text)
                handled.add(index + 1)
            elif takes_shell:
                self.read_inside(value.text)
                handled.add(index + 1)
            elif text in CODE_TEXT_OPTIONS:
                self.name_code(value.text)
                handled.add(index + 1)
        return handled

    def _not_files(self, program: str, rest: List[Word]) -> set:
        """Positions of arguments that are exclusions, messages or name tests, not files to open."""
        skipped = set()
        for index, word in enumerate(rest):
            text = word.text
            option = text.split("=", 1)[0]
            if option in EXCLUDING_OPTIONS:
                skipped.add(index)
                if "=" not in text:
                    skipped.add(index + 1)
            elif text in MESSAGE_OPTIONS:
                skipped.add(index + 1)
            elif text.startswith((":(exclude", ":!", ":^")):
                skipped.add(index)
            elif program == "find" and text in FIND_NAME_TESTS:
                skipped.add(index + 1)
            elif program == "zip" and text == "-x":
                skipped.update(range(index, len(rest)))
        return skipped

    def _made(self, program: str, rest: List[Word], skipped: set) -> set:
        """Positions of arguments that name a file the command makes."""
        made = set()
        positional = [index for index, word in enumerate(rest) if index not in skipped and not word.text.startswith("-")]
        if program in EVERY_ARGUMENT_IS_MADE:
            made.update(positional)
        elif program in LAST_ARGUMENT_IS_MADE and len(positional) > 1:
            made.add(positional[-1])
        for index, word in enumerate(rest):
            if word.text in OUTPUT_OPTIONS and index + 1 < len(rest):
                made.add(index + 1)
            elif program == "dd" and word.text.startswith("of="):
                self.name(word.text[3:], made=True)
            elif program == "ssh-keygen" and word.text == "-f" and index + 1 < len(rest):
                made.add(index + 1)
                self.name(rest[index + 1].text + ".pub", made=True)
        return made


# --- The check ---------------------------------------------------------------------


def _absolute(text: str, folder: str, home: Path) -> str:
    text = HOME_WORD.sub("~", text, count=1)
    text = OTHER_HOME.sub("~", text, count=1)  # another user's home is judged like this one
    if text.startswith("~+/"):
        text = text[3:]  # the current folder
    if text == "~" or text.startswith("~/"):
        text = str(home) + text[1:]
    if not os.path.isabs(text):
        text = os.path.join(folder, text)
    return os.path.normpath(text)


class _Judge:
    def __init__(self, record: dict, patterns: Sequence[str], home: Path):
        self.record = record
        self.patterns = patterns
        self.home = home
        self.made: List[str] = []
        self.kept_open: List[str] = []
        self.globs = 0
        self.deadline = time.monotonic() + BUDGET_SECONDS
        # Every default entry is a dot name; a glob then finds one only where it spells the dot out.
        self.dot_names_only = all(
            (pattern.startswith("~/.") and not GLOB_CHARACTERS.search(pattern))
            or ("/" not in pattern and pattern.startswith("."))
            for pattern in patterns
        )

    def _secret(self, path: str) -> bool:
        if is_secret_path(path, self.patterns, self.home):
            return True
        if not os.path.lexists(path):
            return False
        real = os.path.realpath(path)
        return real != path and is_secret_path(real, self.patterns, self.home)

    def judge(
        self, paths: List[str], made_in: List[str], made: bool, may_change: bool, guarded: bool = False
    ) -> Optional[str]:
        """The path that must be refused among `paths` (one name, read in each folder), or None."""
        if time.monotonic() > self.deadline:
            raise _CannotCheck("it names too many files to check in time")
        there = [path for path in paths if os.path.lexists(path) and self._secret(path)]
        for path in there:
            real = os.path.realpath(path)
            if not _was_created(self.record, real):
                if guarded:
                    continue  # the command leaves an existing file as it is
                return path
            if may_change:
                self.kept_open.append(real)  # the agent may rewrite its own file: keep its identity current
        if not there and made:
            for path in made_in:
                if self._secret(path):
                    self.made.append(os.path.realpath(path))
        return None

    def expand(self, text: str, paths: List[str]) -> List[str]:
        """`paths` with what their glob finds. Not walked when the glob cannot reach a secret name."""
        if not GLOB_CHARACTERS.search(text):
            return paths
        parts = text.split("/")
        first = next(index for index, part in enumerate(parts) if GLOB_CHARACTERS.search(part))
        below = len(parts) - first  # the folder the pattern is applied in is that many parts up
        folders = ["/".join(path.split("/")[:-below]) or "/" for path in paths]
        found = [folder for folder in folders if self._secret(folder)]
        if self.dot_names_only and not any(part.startswith(".") for part in parts[first:]):
            return paths + found
        self.globs += 1
        if self.globs > MAX_GLOBS:
            raise _CannotCheck("it has too many file patterns")
        for path in paths:
            try:
                matched = list(itertools.islice(glob.iglob(path), MAX_GLOB_RESULTS + 1))
            except Exception:  # noqa: BLE001 — a pattern glob cannot read matches nothing
                continue
            if len(matched) > MAX_GLOB_RESULTS:
                raise _CannotCheck("a file pattern matches too many files")
            found.extend(matched)
        return paths + found


def _judge_command(command: str, start: str, home: Path, judge: _Judge) -> Optional[str]:
    reading = _Reading(start, home)
    reading.read(command)
    for text, (made, named_in, guarded) in reading.named.items():
        paths = [_absolute(text, folder, home) for folder in reading.folders_for(text)]
        made_in = [_absolute(text, folder, home) for folder in named_in]
        refused = judge.judge(judge.expand(text, paths), made_in, made=made, may_change=True, guarded=guarded)
        if refused:
            return refused
    return None


def before_tool(
    tool_name: str,
    file_path: str,
    command: str,
    project_dir: Path,
    config: Optional[dict] = None,
    home: Optional[Path] = None,
    cwd: Optional[Path] = None,
) -> Optional[str]:
    """Before a tool call: the reason to refuse it, or None."""
    is_file_tool = tool_name in READ_TOOLS or tool_name in WRITE_TOOLS
    if not ((is_file_tool and file_path) or (tool_name == "Bash" and command)):
        return None
    project_dir = Path(project_dir)
    home = Path(home) if home is not None else Path.home()
    start = str(cwd if cwd is not None else project_dir)

    from gate_hook import get_config_value, load_gate_config

    if config is None:
        config = load_gate_config(project_dir)
    if get_config_value(config, "secret_protect", True) is False:
        return None

    record = _read_record(project_dir)
    judge = _Judge(record, secret_patterns(config), home)
    try:
        if is_file_tool:
            path = _absolute(file_path, start, home)
            refused = judge.judge([path], [path], made=tool_name in CREATING_TOOLS, may_change=tool_name in WRITE_TOOLS)
        elif len(command) > MAX_COMMAND_LENGTH and len(take_heredocs(command, lambda before: "data")[0]) > MAX_COMMAND_LENGTH:
            return TOO_LONG_MESSAGE
        else:
            refused = _judge_command(command, start, home, judge)
    except _CannotCheck as exc:
        return CANNOT_CHECK_MESSAGE.format(reason=exc)
    except Exception as exc:  # noqa: BLE001 — a command this module cannot read is refused, with the reason
        return CANNOT_CHECK_MESSAGE.format(reason=f"{type(exc).__name__}: {exc}")

    if refused:
        return MESSAGE.format(name=refused)
    _note_pending(project_dir, record, _call_key(tool_name, file_path, command), start, judge.made, judge.kept_open)
    return None
