#!/usr/bin/env python3
"""Learning mode of /pilot-assist: what was built, where, why, and which tests cover it. Read by a script.

With learning on, the agent writes one note for each thing it writes (a
method; in infrastructure and schema files a resource, a service, a build
stage, a table), at the moment it writes it: the file, the method, the plan item (slab) it
belongs to, and one or two plain sentences saying why it is there and why it
is written this way. Anything the reader may not know (an interface, an
abstraction, a construct of the language) is named in the note's
``concept``.

The reading is done here, with no model: for each note the script finds the
method in the file (by text, so any language), takes its parameters from
that line, joins the reason the plan gives for the slab, and names the
tests that mention the method. That is the explanation the user reads once
per slab; they ask questions or approve to go on.

Notes are kept beside the feature log (``docs/feature-notes.jsonl``) so
they can become documentation. Each stores the commit it was written on;
``stale`` reports notes whose method is gone or was changed since, for
/explore. It only reports.

A thing the reader may not know (Postgres, a connection pool) is explained
once per project: the text is kept in the same file (``learn idea``), later
slabs only name it, and it is read back with no model.

Learning is on. The user switches it off for a run with ``learning=off`` in
what they type, and for a project with ``"pilot_assist_learning": false`` in
gates.json; ``learning=on`` in what they type wins over the project's setting.

Standard library only.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from project_files import agents_file
import pilot_assist_record as work_record

CONFIG_SWITCH = "pilot_assist_learning"
CONFIG_NOTES = "pilot_assist_notes"
DEFAULT_NOTES = "docs/feature-notes.jsonl"
PROMPT_FILE = Path(__file__).resolve().parent.parent / "skills" / "learning" / "after-slab.md"
BOOK_NOTES = Path(__file__).resolve().parent.parent / "roles" / "books-knowledge.json"
PLAN_RELATIVE = Path(".scratch") / "execution-plan.json"
MAX_TEXT_CHARS = 400
MAX_TESTS = 6
MAX_LISTED = 8


def _config(project_dir: Path) -> dict:
    try:
        from gate_hook import load_gate_config

        return load_gate_config(project_dir) or {}
    except Exception:  # noqa: BLE001
        return {}


def is_on(project_dir: Path) -> bool:
    """True unless the user switched it off: with `learning=off` in what they typed, or for the project.

    What the agent writes in its own plan is not asked.
    """
    said = (work_record._read_run(Path(project_dir)) or {}).get("learning")
    if said in ("on", "off"):
        return said == "on"
    return str(_config(project_dir).get(CONFIG_SWITCH)).strip().lower() not in ("false", "off", "no", "0")


def notes_path(project_dir: Path) -> Tuple[Optional[Path], str]:
    project_dir = Path(project_dir).resolve()
    setting = _config(project_dir).get(CONFIG_NOTES)
    name = setting.strip() if isinstance(setting, str) and setting.strip() else DEFAULT_NOTES
    target = (project_dir / name).resolve()
    try:
        target.relative_to(project_dir)
    except ValueError:
        return None, f'"{CONFIG_NOTES}": "{name}" in gates.json is not a file inside the project'
    return target, ""


def _clean(value: object) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAX_TEXT_CHARS else text[: MAX_TEXT_CHARS - 1] + "…"


def _head(project_dir: Path) -> str:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(project_dir), capture_output=True, text=True, timeout=30)
        return done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# Words a note cannot be about: they stand in every file and name nothing.
NOT_A_METHOD = frozenset(
    "return if else elif for while do switch case break continue import from as with try except catch finally raise throw "
    "new delete in is not and or def func function fn fun class var let const val public private protected static void "
    "int str string float bool true false null none nil self this super print len sum min max range list dict set map".split()
)
MODIFIERS = r"(?:(?:export|default|public|private|protected|internal|static|final|abstract|override|open|virtual|async|suspend|inline|synchronized|pub(?:\([^)]*\))?)\s+)"
DEFINED = (
    # def name(, func (receiver) Name(, function name(, fn name(, fun name(
    re.compile(r"^\s*" + MODIFIERS + r"*(?:def|func|function\*?|fn|fun|sub)\s+(?:\([^)]*\)\s*)?([A-Za-z_$][\w$]*)"),
    # const name = (...) =>, const name = function
    re.compile(r"^\s*" + MODIFIERS + r"*(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)"),
    # public static Type name(
    re.compile(r"^\s*" + MODIFIERS + r"+(?:(?!(?:with|for|if|while|return|await|yield|throw|new|else|in|default|export|async)\b)[\w<>\[\],.?]+\s+)+([A-Za-z_]\w*)\s*\("),
)


def methods_defined(lines: Dict[int, str]) -> List[str]:
    """Names of the methods these lines define, in the order they stand."""
    found: List[str] = []
    for _number, line in sorted(lines.items()):
        for shape in DEFINED:
            match = shape.match(line)
            if match and match.group(1).lower() not in NOT_A_METHOD and match.group(1) not in found:
                found.append(match.group(1))
                break
    return found


def _inside(project_dir: Path, relative: str) -> bool:
    try:
        (Path(project_dir).resolve() / relative).resolve().relative_to(Path(project_dir).resolve())
        return not Path(relative).is_absolute() and ".." not in Path(relative).parts
    except (ValueError, OSError):
        return False


def _pending(project_dir: Path, relative: str, line: int) -> bool:
    """True when the method on this line has work that is not committed yet: the commit that takes it in is not a later change."""
    import pilot_assist_code_check as code_check

    try:
        added = code_check.added_lines(Path(project_dir)).get(relative, {})
        lines = (Path(project_dir) / relative).read_bytes().decode("utf-8", errors="replace").split("\n")
    except OSError:
        return False
    indent = len(lines[line - 1]) - len(lines[line - 1].lstrip())
    end = line
    for text in lines[line:]:  # to the next line that stands as far left and does not close the method
        if text.strip() and len(text) - len(text.lstrip()) <= indent and not re.match(r"\s*[)\]}]", text):
            break
        end += 1
    return any(line <= number <= end for number in added)


def _methods_moved(project_dir: Path) -> Dict[str, int]:
    """The defining lines of methods in files this work took away: found again elsewhere, they are moved, not new."""
    import pilot_assist_code_check as code_check

    moved: Dict[str, int] = {}
    gone = code_check._git(Path(project_dir), "diff", "--name-only", "--no-renames", "--diff-filter=D", "--relative", "HEAD") or ""
    for name in (code_check._unquoted(one) for one in gone.split("\n") if one):
        for line in (code_check._git(Path(project_dir), "show", f"HEAD:./{name}") or "").split("\n"):
            if any(shape.match(line) for shape in DEFINED):
                moved[line.strip()] = moved.get(line.strip(), 0) + 1
    return moved


def find_method(project_dir: Path, relative: str, method: str) -> Tuple[int, str]:
    """(line number, the line) where the method is defined, found by its name followed by `(`. (0, "") when it is not there."""
    try:
        lines = (Path(project_dir) / relative).read_bytes().decode("utf-8", errors="replace").split("\n")
    except OSError:
        return 0, ""
    named = re.compile(r"(?<![\w.])" + re.escape(method) + r"\s*(?:<[^>]*>)?\s*[(=:]")
    # In infrastructure, settings and schema files a thing is named, not called: a Terraform resource
    # ("shop"), a Compose service (api:), a build stage (AS build), a table (CREATE TABLE refunds).
    mentioned = re.compile(r"(?<![\w-])" + re.escape(method) + r"(?![\w-])")
    first = anywhere = 0
    for number, line in enumerate(lines, start=1):
        if named.search(line):
            if re.search(r"\b(?:def|func|function|fn|fun|class|void|public|private|protected|static|async|const|let|var|sub)\b", line):
                return number, line.strip()
            first = first or number
        if not anywhere and mentioned.search(line) and not re.match(r"^\s*(?:#|//|--|/\*|\*)", line):
            anywhere = number
    found = first or anywhere
    return (found, lines[found - 1].strip()) if found else (0, "")


def _parameters(line: str, method: str) -> str:
    found = re.search(re.escape(method) + r"\s*(?:<[^>]*>)?\s*(?:=\s*(?:async\s*)?)?\(([^)]*)\)", line)
    if not found:
        return ""
    names = [part.strip() for part in found.group(1).split(",") if part.strip() and part.strip() not in ("self", "cls", "this")]
    return ", ".join(names) if names else "nothing"


def _append(path: Path, entry: dict) -> str:
    """Add one line to the notes file. Returns what went wrong, or ""."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
    except OSError as exc:
        return str(exc)
    return ""


def _entries(project_dir: Path) -> List[dict]:
    path, _why = notes_path(project_dir)
    if path is None or not path.is_file():
        return []
    found = []
    for line in path.read_bytes().decode("utf-8", errors="replace").split("\n"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found


def read_ideas(project_dir: Path) -> Dict[str, str]:
    """What was explained once in this project: name to text. A later entry for the same name replaces the earlier one."""
    ideas: Dict[str, Tuple[str, str]] = {}
    for entry in _entries(project_dir):
        name, text = entry.get("idea"), entry.get("text")
        if isinstance(name, str) and isinstance(text, str):
            ideas[name.lower()] = (_clean(name), _clean(text))
    return dict(ideas.values())


def idea(project_dir: Path, name: str, text: str = "", replace: bool = False) -> Tuple[bool, str]:
    """Without a text: what was saved about this thing. With one: save it, unless it was explained before."""
    name, text = _clean(name), _clean(text)
    if not name:
        return False, "pilot-assist: give --name, the thing that is explained"
    known = {one.lower(): (one, said) for one, said in read_ideas(project_dir).items()}.get(name.lower())
    if not text:
        return (True, f"{known[0]}: {known[1]}") if known else (False, f'pilot-assist: "{name}" was not explained yet')
    if known and not replace:
        return True, f"pilot-assist: already explained, nothing saved (--replace saves it again). {known[0]}: {known[1]}"
    if len(text.split()) < 4:
        return False, "pilot-assist: nothing saved: explain it in a sentence (--text), at least four words"
    path, problem = notes_path(project_dir)
    problem = problem if path is None else _append(path, {"date": time.strftime("%Y-%m-%d", time.localtime()), "idea": name, "text": text})
    return (False, f"pilot-assist: nothing saved: {problem}") if problem else (True, f"pilot-assist: saved: {name}")


# Book notes that speak of one platform's own classes, and the files they are for.
PLATFORM_NOTES = {"android": (".kt", ".java"), "ios": (".swift", ".m")}


def _pattern_name(text: str) -> str:
    """"The Adapter Pattern: why" and "adapter" are one name."""
    return re.sub(r"^the\s+|\s+(?:design\s+)?(?:pattern|principle)s?$", "", text.split(":", 1)[0].strip().lower()).strip()


def _is_entry_of(title: str, name: str) -> bool:
    """An entry is found by its whole name or the first it lists; by its beginning only when that is two words or more."""
    first = re.split(r"[,(/]", title)[0].strip()
    return name in (title, first) or name + "s" in (title, first) or (" " in name and title.startswith(name + " "))


def from_the_books(pattern: str, relative: str = "") -> str:
    """What the toolkit's book notes say of this pattern, with the books they name as their source. "" when it is not in them.

    Only the name an entry carries counts (its bold words), not a word somewhere in a sentence: no book is credited by chance.
    """
    name = _pattern_name(pattern)
    if len(name) < 4:
        return ""
    try:
        notes = json.loads(BOOK_NOTES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    found: List[Tuple[int, int, str]] = []
    for role, text in notes.items() if isinstance(notes, dict) else ():
        if role in PLATFORM_NOTES and not relative.endswith(PLATFORM_NOTES[role]):
            continue
        named = re.search(r"(?m)^\*(?:Primary source|Sources): *([^*\n]+)\*", str(text))
        drawn_from = f"{role}, drawn from {named.group(1).strip()}" if named else role
        for line in str(text).split("\n"):
            entry = re.match(r"\s*(?:[-|]|\d+\.)\s*\*\*([^*]+)\*\*(.*)", line)
            title = _pattern_name(entry.group(1).rstrip(".:")) if entry else ""
            if entry and _is_entry_of(title, name):
                said = re.sub(r"^[\s|:.—-]+|[\s|]+$", "", entry.group(2)).replace("**", "")
                found.append((title != name, not named, f"({drawn_from}):** {entry.group(1).rstrip('.:')}: {_clean(said)}"))
    return min(found, key=lambda one: one[:2])[2] if found else ""


def after_slab(project_dir: Path) -> str:
    """The prompt that turns the facts of a slab into the explanation, with the names of what the user was already told. "" with learning off."""
    if not is_on(project_dir):
        return ""
    known = ", ".join(sorted(read_ideas(project_dir), key=str.lower)) or "nothing yet"
    return f"\n---\n\n{PROMPT_FILE.read_text(encoding='utf-8').strip()}\n\nAlready explained, do not explain again: {known}\n"


def add_note(project_dir: Path, relative: str, method: str, item: str, why: str, concept: str = "", pattern: str = "") -> Tuple[bool, str]:
    """Record why one method is there. Returns (written, what to tell the caller)."""
    project_dir = Path(project_dir)
    relative, method, item, why, concept = _clean(relative), _clean(method), _clean(item), _clean(why), _clean(concept)
    missing = [name for name, value in (("--file", relative), ("--method", method), ("--item", item), ("--why", why)) if not value]
    if missing:
        return False, f"no note written: give {', '.join(missing)}"
    if relative and ".." not in Path(relative).parts:
        relative = Path(relative).as_posix()  # "./cart/total.py" and "cart/total.py" are one file
    if not _inside(project_dir, relative):
        return False, f"no note written: {relative} is not a file inside the project"
    if method.lower() in NOT_A_METHOD:
        return False, f"no note written: {method} is a word of the language, not a method; name the method the note is about"
    if len(why.split()) < 4:
        return False, "no note written: say why in a sentence (--why), at least four words"
    line, _text = find_method(project_dir, relative, method)
    if not line:
        return False, f"no note written: {method} is not in {relative}; write the note when the method is there"
    path, why_not = notes_path(project_dir)
    if path is None:
        return False, f"no note written: {why_not}"
    entry = {
        "date": time.strftime("%Y-%m-%d", time.localtime()), "run": (work_record._read_run(project_dir) or {}).get("number", 0),
        "file": relative, "method": method, "item": item, "why": why, "concept": concept, "pattern": _clean(pattern), "commit": _head(project_dir),
        "pending": _pending(project_dir, relative, line),
    }
    problem = _append(path, entry)
    if problem:
        return False, f"no note written: {problem}"
    work_record.record(project_dir, "note", file=relative, method=method)
    return True, f"noted: {relative}:{line} {method}"


def read_notes(project_dir: Path) -> List[dict]:
    notes: Dict[Tuple[str, str], dict] = {}
    for entry in _entries(project_dir):
        if isinstance(entry.get("file"), str) and isinstance(entry.get("method"), str):
            notes[(entry["file"], entry["method"])] = entry  # a later note for the same method replaces the earlier one
    return list(notes.values())


def _plan_reasons(project_dir: Path) -> Dict[str, str]:
    try:
        plan = json.loads((agents_file(project_dir, PLAN_RELATIVE)).read_text(encoding="utf-8"))
        slabs = plan.get("slabs")
        return {str(slab.get("name")): _clean(slab.get("reason")) for slab in slabs if isinstance(slab, dict)} if isinstance(slabs, list) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _covering_tests(project_dir: Path, method: str) -> List[str]:
    """Tests that mention the method, as file::test for Python and file:line elsewhere."""
    import pilot_assist_requirements as requirements

    named = re.compile(r"(?<![\w])" + re.escape(method) + r"(?![\w])")
    found: List[str] = []
    for name in requirements.test_files(project_dir):
        try:
            lines = (Path(project_dir) / name).read_bytes().decode("utf-8", errors="replace").split("\n")
        except OSError:
            continue
        for index, line in enumerate(lines):
            if not named.search(line):
                continue
            if name.endswith(".py"):
                test = requirements._python_test_at(lines, index)
                where = f"{name}::{test}" if test else ""
            else:
                where = f"{name}:{index + 1}"
            if where and where not in found:
                found.append(where)
    return found


def explain(project_dir: Path, item: str = "") -> str:
    """The explanation of this run's notes (one plan item when named), ready to show the user."""
    project_dir = Path(project_dir)
    run = (work_record._read_run(project_dir) or {}).get("number", 0)
    notes = [note for note in read_notes(project_dir) if note.get("run") == run and (not item or item.lower() in str(note.get("item", "")).lower())]
    if not notes:
        return "Nothing to explain: no note was written" + (f' for "{item}"' if item else " in this run") + ".\n"
    reasons = _plan_reasons(project_dir)
    known = {_pattern_name(name) for name in read_ideas(project_dir)}  # explained before: only named now
    out: List[str] = []
    by_item: Dict[str, List[dict]] = {}
    for note in notes:
        by_item.setdefault(str(note.get("item", "")), []).append(note)
    for name, group in by_item.items():
        out.append(f"## {name}\n")
        out.append(f"Why this is in the plan: {reasons.get(name) or 'the plan gives no reason for this item'}\n")
        for note in group:
            line, text = find_method(project_dir, note["file"], note["method"])
            where = f"{note['file']}:{line}" if line else f"{note['file']} (the method is no longer there)"
            out.append(f"### `{note['method']}` — {where}\n")
            out.append(f"- **What it is for:** {note.get('why', '')}")
            takes = _parameters(text, note["method"]) if line else ""
            if takes:
                out.append(f"- **What goes in:** {takes}")
            if note.get("concept"):
                out.append(f"- **New idea here:** {note['concept']}")
            if note.get("pattern"):
                out.append(f"- **Pattern used:** {note['pattern']}")
                told = _pattern_name(note["pattern"])
                book = "" if told in known else from_the_books(note["pattern"], note["file"])
                known.add(told)
                if book:
                    out.append(f"- **From the toolkit's book notes {book}")
            tests = _covering_tests(project_dir, note["method"])
            shown = ", ".join(f"`{test}`" for test in tests[:MAX_TESTS]) + (f" and {len(tests) - MAX_TESTS} more" if len(tests) > MAX_TESTS else "")
            out.append(f"- **Tests that cover it:** {shown or 'none mention it by name'}\n")
    out.append("Ask about anything above, or say go on.\n")
    return "\n".join(out)


def stale(project_dir: Path) -> List[str]:
    """Notes that no longer match the code: the method is gone, or it was changed after the note was written."""
    project_dir = Path(project_dir)
    found: List[str] = []
    for note in read_notes(project_dir):
        line, _text = find_method(project_dir, note["file"], note["method"])
        if not line:
            found.append(f"{note['file']}: {note['method']} is no longer there (note of {note.get('date', '?')})")
            continue
        commit = str(note.get("commit") or "")
        if not re.fullmatch(r"[0-9a-f]{7,64}", commit):  # the notes file is committed and may be edited: only a commit goes to git
            continue
        try:
            done = subprocess.run(
                ["git", "log", "--format=%h", "-s", f"-L:{note['method']}:{note['file']}", f"{commit}..HEAD"],
                cwd=str(project_dir), capture_output=True, text=True, timeout=60,
            )
            if done.returncode != 0:  # git cannot find the method by name in this language: fall back to the file
                done = subprocess.run(
                    ["git", "log", "--format=%h", f"{commit}..HEAD", "--", note["file"]],
                    cwd=str(project_dir), capture_output=True, text=True, timeout=60,
                )
        except (OSError, subprocess.SubprocessError):
            continue
        changed = [one for one in done.stdout.split() if one]
        if note.get("pending") and changed:
            changed = changed[:-1]  # the oldest is the commit that took in the work the note was written beside
        if done.returncode == 0 and changed:
            found.append(
                f"{note['file']}:{line} {note['method']} was changed in {', '.join(changed[:3])} after its note of {note.get('date', '?')}"
            )
    return found


TAUGHT_SETTINGS = ("terraform", "docker", "yaml", "sql")


def _is_taught(relative: str) -> bool:
    """Files a learner is told about: code, infrastructure (Terraform, Dockerfile, Kubernetes and Compose YAML), schema and migrations."""
    import pilot_assist_code_check as code_check
    import pilot_assist_infra_check as infra

    return code_check._is_source(relative) or infra.kind_of(relative) in TAUGHT_SETTINGS or (
        infra.is_migration(relative) and relative.endswith(code_check.CODE)
    )


def precommit_reasons(project_dir: Path) -> Tuple[List[str], List[str]]:
    """With learning on: every code, infrastructure and schema file the run changed has a note, and every plan item has a reason."""
    try:
        from pilot_assist_state import run_is_going

        import pilot_assist_code_check as code_check

        project_dir = Path(project_dir)
        if not run_is_going(project_dir) or not is_on(project_dir):
            return [], []
        run = (work_record._read_run(project_dir) or {}).get("number", 0)
        this_run = [note for note in read_notes(project_dir) if note.get("run") == run]
        noted = {note["file"] for note in this_run}
        noted_methods = {(note["file"], note["method"]) for note in this_run}
        added = {name: lines for name, lines in sorted(code_check.added_lines(project_dir).items()) if lines and _is_taught(name)}
        moved = _methods_moved(project_dir)
        blocking: List[str] = []
        missing: List[str] = []
        wanted = 0
        for name, lines in added.items():
            # A method of its own needs a note of its own; a file that defines none (settings, a schema) needs one note.
            methods = methods_defined(lines) if code_check._is_source(name) else []
            if methods and moved:
                methods = methods_defined({number: line for number, line in lines.items() if line.strip() not in moved})
                if not methods:
                    continue  # the file only moved
            wanted += len(methods) or 1
            without = [method for method in methods if (name, method) not in noted_methods]
            if without:
                missing.append(f"{name}: {', '.join(without)}")
            elif not methods and name not in noted:
                missing.append(name)
        if missing:
            count = sum(len(one.split(": ", 1)[1].split(", ")) if ": " in one else 1 for one in missing)
            blocking.append(
                f"learning notes missing: learning is on and {count} of {wanted} new methods or files have no note — "
                + "; ".join(missing[:MAX_LISTED])
            )
        unreasoned = [name for name, reason in _plan_reasons(project_dir).items() if not reason]
        if unreasoned:
            blocking.append("learning notes missing: these plan items give no reason — " + ", ".join(unreasoned[:MAX_LISTED]))
        notes = [f"LEARNING (non-blocking): on; {len(noted)} files have notes in this run"]
        return blocking, notes
    except Exception as exc:  # noqa: BLE001
        return [
            f"The learning notes could not be checked ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []
