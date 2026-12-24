"""Split a shell command into the words each program is given.

Read as text, never run. Used by secret_paths.py (G-SECRET-1).

  take_heredocs(command, kind_of)   the command without heredoc bodies, and the bodies that are code
  read_command(command)             (segments, separators, inner commands, has a subshell)

A segment is the list of words of one program call; the separator is what
ended it (`&&`, `||`, `;`, `|`, `&`, a newline, `(` or `)`). An inner command
is the text of `$(…)`, backticks or `<(…)`, to be read on its own.
"""

from __future__ import annotations

import re
from typing import Callable, List, Tuple

MAX_REWRITES = 200  # `${name:-value}` forms replaced by their value in one command

PLAIN = re.compile(r"""[^\s;|&<>()`'"\\$#]+""")
QUOTED_PLAIN = re.compile(r"""[^"\\$`]+""")
BLANKS = re.compile(r"[ \t\r]+")
ANSI_QUOTED = re.compile(r"(?:\\.|[^'\\])*", re.S)
ANSI_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|[0-7]{1,3}|.)", re.S)
ANSI_LETTERS = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "v": "\v"}
DEFAULT_VALUE = re.compile(r"^[\w@*#?!]+:?[-=+](.*)$", re.S)
FD_TARGET = re.compile(r"[0-9]+-?|-")
PAREN_TOKEN = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|[()]|\b(?:case|esac)\b|<<<|<<-?[ \t]*['"\\]?([\w.-]+)['"]?[^\n]*\n""", re.S
)
HEREDOC_TOKEN = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|\(\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\)\)|<<<"""
    r"""|<<(-?)[ \t]*(?:'([^'\n]+)'|"([^"\n]+)"|(\\?)([^\s;|&<>()'"]+))|\n""",
    re.S,
)


class Word:
    """One word of a command. `sentence`: it was quoted and holds a space. `redirect`: "in", "out" or "text"."""

    __slots__ = ("text", "sentence", "redirect")

    def __init__(self, text: str, sentence: bool = False, redirect: str = ""):
        self.text = text
        self.sentence = sentence
        self.redirect = redirect

    def __repr__(self) -> str:
        return f"Word({self.text!r}, sentence={self.sentence}, redirect={self.redirect!r})"


def closing_paren(text: str, start: int) -> int:
    """Index of the `)` that closes a parenthesis opened just before `start`; len(text) when there is none."""
    depth, cases, at = 1, 0, start
    while True:
        found = PAREN_TOKEN.search(text, at)
        if not found:
            return len(text)
        at = found.end()
        token = found.group()
        if found.group(1):  # a heredoc: its body is not part of the command
            body_end = re.compile(r"^\t*" + re.escape(found.group(1)) + r"$", re.M).search(text, at)
            at = body_end.end() if body_end else at
        elif token == "(":
            depth += 1
        elif token == ")":
            if depth == 1 and cases:
                continue  # the `)` after a case pattern
            depth -= 1
            if depth == 0:
                return found.start()
        elif token == "case":
            cases += 1
        elif token == "esac":
            cases = max(0, cases - 1)


def _closing_backtick(text: str, start: int) -> int:
    at = start
    while at < len(text):
        if text[at] == "\\":
            at += 2
        elif text[at] == "`":
            return at
        else:
            at += 1
    return len(text)


def _closing_brace(text: str, start: int) -> int:
    depth = 1
    for at in range(start, len(text)):
        if text[at] == "{":
            depth += 1
        elif text[at] == "}":
            depth -= 1
            if depth == 0:
                return at
    return len(text)


def _substitutions(text: str) -> List[str]:
    """The commands inside `$(…)` and backticks in a piece of text."""
    found, at = [], 0
    while at < len(text):
        char = text[at]
        if char == "\\":
            at += 2
        elif char == "`":
            end = _closing_backtick(text, at + 1)
            found.append(text[at + 1:end])
            at = end + 1
        elif char == "$" and text.startswith("$(", at):
            end = closing_paren(text, at + 2)
            found.append(text[at + 2:end])
            at = end + 1
        else:
            at += 1
    return found


def take_heredocs(command: str, kind_of: Callable[[str], str]) -> Tuple[str, List[Tuple[str, str]]]:
    """The command without heredoc openers and bodies, and the bodies that are code.

    `kind_of(text before the opener on its line)` says what a body is: "shell", "code" or "data".
    Data is dropped; the commands a shell would run inside unquoted data come back as "shell".
    """
    if "<<" not in command:
        return command, []
    kept: List[str] = []
    bodies: List[Tuple[str, str]] = []
    waiting: List[tuple] = []
    at = line_start = 0
    while True:
        found = HEREDOC_TOKEN.search(command, at)
        if not found:
            kept.append(command[at:])
            break
        token = found.group()
        if token == "\n":
            kept.append(command[at:found.end()])
            at = found.end()
            for delimiter, strips_tabs, quoted, kind in waiting:
                lines = []
                while at < len(command):
                    end = command.find("\n", at)
                    line = command[at:end] if end >= 0 else command[at:]
                    at = end + 1 if end >= 0 else len(command)
                    if line == delimiter or (strips_tabs and line.lstrip("\t") == delimiter):
                        break
                    lines.append(line)
                body = "\n".join(lines)
                if kind != "data":
                    bodies.append((kind, body))
                elif not quoted:
                    inside = _substitutions(body)
                    if inside:
                        bodies.append(("shell", "\n".join(inside)))
            waiting = []
            line_start = at
        elif token.startswith("<<") and token != "<<<":
            delimiter = found.group(2) or found.group(3) or found.group(5)
            quoted = bool(found.group(2) or found.group(3) or found.group(4))
            kept.append(command[at:found.start()])
            kept.append(" ")
            waiting.append((delimiter, bool(found.group(1)), quoted, kind_of(command[line_start:found.start()])))
            at = found.end()
        else:
            kept.append(command[at:found.end()])
            at = found.end()
    return "".join(kept), bodies


def _ansi(text: str) -> str:
    def decode(found):
        escape = found.group(1)
        try:
            if escape[0] in "xu" and len(escape) > 1:
                return chr(int(escape[1:], 16))
            if escape[0] in "01234567":
                return chr(int(escape, 8))
        except ValueError:
            return ""
        return ANSI_LETTERS.get(escape, escape)

    return ANSI_ESCAPE.sub(decode, text)


def read_command(command: str) -> Tuple[List[List[Word]], List[str], List[str], bool]:
    """(segments, separators, inner commands, has a subshell) of one command, heredocs already taken out."""
    segments: List[List[Word]] = []
    separators: List[str] = []
    inner: List[str] = []
    state = {"nested": False, "rewrites": 0}
    words: List[Word] = []
    parts: List[str] = []
    flags = {"word": False, "sentence": False, "redirect": "", "brackets": False}

    def finish_word() -> None:
        if flags["word"]:
            text = "".join(parts)
            words.append(Word(text, flags["sentence"], flags["redirect"]))
            if text == "[[" and len(words) == 1:
                flags["brackets"] = True
            elif text == "]]":
                flags["brackets"] = False
            flags["redirect"] = ""
        parts.clear()
        flags["word"] = flags["sentence"] = False

    def finish_segment(separator: str) -> None:
        finish_word()
        if words:
            segments.append(list(words))
            separators.append(separator)
            words.clear()
        flags["redirect"] = ""
        flags["brackets"] = False

    def add(text: str) -> None:
        parts.append(text)
        flags["word"] = True

    def drop_descriptor() -> None:
        """`2>file`: the number glued before a redirect is not a word."""
        if flags["word"] and "".join(parts).isdigit():
            parts.clear()
            flags["word"] = False
        else:
            finish_word()

    at, in_quotes = 0, False
    while at < len(command):
        plain = (QUOTED_PLAIN if in_quotes else PLAIN).match(command, at)
        if plain:
            chunk = plain.group()
            add(chunk)
            if in_quotes and not flags["sentence"] and (" " in chunk or "\t" in chunk or "\n" in chunk):
                flags["sentence"] = True
            at = plain.end()
            continue
        char = command[at]
        following = command[at + 1] if at + 1 < len(command) else ""

        if char == "\\":
            if in_quotes and following not in '"\\$`\n':
                add("\\" + following)
            elif following != "\n":
                add(following)
            at += 2
        elif char == "`":
            end = _closing_backtick(command, at + 1)
            inner.append(command[at + 1:end])
            add("$()")
            at = end + 1
        elif char == "$":
            if following == "(":
                end = closing_paren(command, at + 2)
                if command[at + 2:end].strip():
                    inner.append(command[at + 2:end])
                    add("$()")
                at = end + 1
            elif following in "@*":  # no arguments here: they add nothing to the word
                at += 2
            elif following == "{":
                end = _closing_brace(command, at + 2)
                content = command[at + 2:end]
                default = DEFAULT_VALUE.match(content)
                if default and not content.startswith("HOME"):
                    state["rewrites"] += 1
                    if state["rewrites"] > MAX_REWRITES:
                        raise ValueError("too many ${…} forms with a default value")
                    command = command[:at] + default.group(1) + command[end + 1:]
                else:
                    add("${" + content + "}")
                    at = end + 1
            elif following == "'" and not in_quotes:
                quoted = ANSI_QUOTED.match(command, at + 2)
                text = _ansi(quoted.group())
                add(text)
                flags["sentence"] = flags["sentence"] or " " in text
                at = quoted.end() + 1
            elif following == '"' and not in_quotes:
                at += 1
            else:
                add("$")
                at += 1
        elif char == '"':
            in_quotes = not in_quotes
            flags["word"] = True
            at += 1
        elif in_quotes:
            add(char)
            at += 1
        elif char == "'":
            end = command.find("'", at + 1)
            end = len(command) if end < 0 else end
            text = command[at + 1:end]
            add(text)
            flags["sentence"] = flags["sentence"] or " " in text or "\t" in text or "\n" in text
            at = end + 1
        elif char in " \t\r":
            finish_word()
            at = BLANKS.match(command, at).end()
        elif char == "\n":
            finish_segment("\n")
            at += 1
        elif char == "#":
            if flags["word"]:
                add("#")
                at += 1
            else:
                end = command.find("\n", at)
                at = len(command) if end < 0 else end
        elif flags["brackets"] and char in "&|()<>":
            finish_word()
            add(char + following if following == char else char)
            at += 2 if following == char else 1
            finish_word()
        elif char == ";":
            finish_segment(";")
            at += 1
        elif char == "&":
            if following == "&":
                finish_segment("&&")
                at += 2
            elif following == ">":
                finish_word()
                at += 2
                at += 1 if command.startswith(">", at) else 0
                flags["redirect"] = "out"
            else:
                finish_segment("&")
                at += 1
        elif char == "|":
            finish_segment("||" if following == "|" else "|")
            at += 2 if following in "|&" and following else 1
        elif char == "(":
            state["nested"] = True
            finish_segment("(")
            at += 1
        elif char == ")":
            finish_segment(")")
            at += 1
        elif char in "<>":
            if following == "(":  # <(…) and >(…)
                end = closing_paren(command, at + 2)
                inner.append(command[at + 2:end])
                add("$()")
                at = end + 1
                continue
            drop_descriptor()
            if command.startswith("<<<", at):
                flags["redirect"] = "text"
                at += 3
                continue
            direction = "in" if char == "<" else "out"
            at += 1
            while at < len(command) and command[at] in "<>|-" and command[at] != "-":
                at += 1
            if command.startswith("&", at):
                at += 1
                descriptor = FD_TARGET.match(command, at)
                if descriptor:  # 2>&1, <&3: no file is named
                    at = descriptor.end()
                    continue
            flags["redirect"] = direction
        else:
            add(char)
            at += 1
    finish_segment("")
    return segments, separators, inner, state["nested"] or bool(inner)
