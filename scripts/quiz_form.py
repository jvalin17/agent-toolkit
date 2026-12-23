#!/usr/bin/env python3
"""Ask one round of questions as a form in the browser and save the answers.

    python3 scripts/quiz_form.py round-2.json --out round-2.answers.json

The form is served from this machine only (127.0.0.1) and nothing is sent
anywhere else. The command prints the address, waits until the form is
submitted, writes the answers file and exits.

Exit codes: 0 answers saved, 2 the questions file is not usable, 3 nobody
submitted before the time limit.

Questions file:

    {"title": "Recipe finder", "round": 2, "rounds": 4,
     "questions": [
       {"id": "q1", "title": "Alerts", "question": "How are people told?",
        "why": "one line on why the first option is recommended",
        "options": [{"label": "Email only", "detail": "what it costs or changes"},
                    {"label": "Push and email", "detail": "needs a mobile app"}]},
       {"id": "q2", "title": "Main flow", "question": "Is this the flow?",
        "draft": "1. Paste a link\\n2. See the recipe"}
     ]}

A question has either two to four `options` (the first is the recommended
one; add `"multi": true` to allow several) or a `draft` the user accepts or
rewrites. "Something else" and a note are always offered on a choice.
"""
from __future__ import annotations

import argparse
import hmac
import html
import json
import os
import re
import secrets
import sys
import tempfile
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

LETTERS = "abcd"
OTHER = "other"
MAX_QUESTIONS = 12
MAX_BODY = 200_000
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

SAVED, INVALID, TIMED_OUT = 0, 2, 3

STYLE = """
:root { color-scheme: light dark; --line: #c9c9c9; --soft: #6b6b6b; --mark: #1a6b3c; --bad: #b3261e; }
@media (prefers-color-scheme: dark) { :root { --line: #4a4a4a; --soft: #a8a8a8; --mark: #7bd39f; --bad: #ff8a80; } }
body { font: 16px/1.5 system-ui, sans-serif; max-width: 44rem; margin: 2rem auto; padding: 0 1rem; }
h1 { font-size: 1.4rem; margin-bottom: 0; }
.round, .detail, .hint { color: var(--soft); }
fieldset { border: 1px solid var(--line); border-radius: 8px; margin: 1.25rem 0; padding: 1rem; }
fieldset.missing { border-color: var(--bad); }
legend { font-weight: 600; padding: 0 .4rem; }
label.option { display: block; padding: .35rem 0; }
.recommended { color: var(--mark); font-weight: 600; }
.problem { color: var(--bad); font-weight: 600; }
input[type=text], textarea { width: 100%; box-sizing: border-box; font: inherit; padding: .4rem; }
textarea { min-height: 8rem; }
button { font: inherit; padding: .6rem 1.4rem; border-radius: 8px; cursor: pointer; }
"""


def validate_quiz(quiz) -> list:
    """Every reason this quiz cannot be shown; empty when it can."""
    if not isinstance(quiz, dict):
        return ["the questions file must hold one JSON object"]
    questions = quiz.get("questions")
    if not isinstance(questions, list) or not questions:
        return ["`questions` must be a list with at least one question"]
    problems = []
    if len(questions) > MAX_QUESTIONS:
        problems.append(f"{len(questions)} questions is too many for one round; the limit is {MAX_QUESTIONS}")
    seen = set()
    for number, question in enumerate(questions, 1):
        where = f"question {number}"
        if not isinstance(question, dict):
            problems.append(f"{where}: must be an object")
            continue
        ident = question.get("id")
        if not isinstance(ident, str) or not ID_PATTERN.match(ident):
            problems.append(f"{where}: `id` must be 1 to 40 letters, digits, `_` or `-`")
        elif ident in seen:
            problems.append(f"{where}: id `{ident}` is used twice")
        else:
            seen.add(ident)
        if not _text(question.get("question")):
            problems.append(f"{where}: `question` is empty")
        has_options, has_draft = "options" in question, "draft" in question
        if has_options == has_draft:
            problems.append(f"{where}: give either `options` or `draft`, not both and not neither")
        elif has_draft and not _text(question["draft"]):
            problems.append(f"{where}: `draft` is empty; draft the answer for the user to accept or change")
        elif has_options:
            problems.extend(f"{where}: {problem}" for problem in _option_problems(question["options"]))
    return problems


def _option_problems(options) -> list:
    if not isinstance(options, list) or not 2 <= len(options) <= len(LETTERS):
        return ["`options` must hold two to four answers"]
    problems = []
    labels = []
    for letter, option in zip(LETTERS, options):
        label = _text(option.get("label")) if isinstance(option, dict) else ""
        if not label:
            problems.append(f"option {letter} needs a `label`")
        labels.append(label.lower())
    if len(set(labels)) != len(labels):
        problems.append("two options have the same label")
    return problems


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _first(form: dict, key: str) -> str:
    values = form.get(key) or [""]
    return values[0].strip()


def read_answers(quiz: dict, form: dict) -> tuple:
    """Turn a submitted form into answers. Returns (answers, ids left unanswered)."""
    answers, missing = [], []
    for question in quiz["questions"]:
        ident = question["id"]
        answer = {"id": ident, "title": _text(question.get("title")) or ident}
        if "draft" in question:
            text = _first(form, f"{ident}__text")
            if not text:
                missing.append(ident)
                continue
            answer.update(answer=text, changed=_lines(text) != _lines(question["draft"]))
        else:
            picked = _picked(question, form)
            if picked is None:
                missing.append(ident)
                continue
            answer.update(picked)
            note = _first(form, f"{ident}__note")
            if note:
                answer["note"] = note
        answers.append(answer)
    return answers, missing


def _lines(text: str) -> list:
    return [line.strip() for line in text.strip().splitlines()]


def _picked(question: dict, form: dict):
    """The chosen option or options of one question, or None when nothing usable was given."""
    ident, options = question["id"], question["options"]
    other = _first(form, f"{ident}__other")
    letters = []
    for value in form.get(ident) or []:
        if value in LETTERS[: len(options)] and value not in letters:
            letters.append(value)
    labels = [options[LETTERS.index(letter)]["label"].strip() for letter in letters]
    if question.get("multi"):
        if other:
            letters.append(OTHER)
            labels.append(other)
        if not letters:
            return None
        return {"choices": letters, "answers": labels, "recommended": letters == ["a"]}
    # One answer wanted: typed text wins, because typing it is the more deliberate act.
    if other:
        return {"choice": OTHER, "answer": other, "recommended": False}
    if not letters:
        return None
    return {"choice": letters[0], "answer": labels[0], "recommended": letters[0] == "a"}


def summary_lines(quiz: dict, answers: list) -> list:
    """One line per answer, for the agent to play back: `Q1 Alerts → b: Push and email`."""
    numbers = {question["id"]: number for number, question in enumerate(quiz["questions"], 1)}
    lines = []
    for answer in answers:
        head = f"Q{numbers[answer['id']]} {answer['title']} → "
        if "choices" in answer:
            body = "; ".join(f"{letter}: {label}" for letter, label in zip(answer["choices"], answer["answers"]))
        elif "choice" in answer:
            body = f"{answer['choice']}: {answer['answer']}"
        else:
            body = "changed: " + " / ".join(_lines(answer["answer"])) if answer["changed"] else "accepted as drafted"
        if answer.get("note"):
            body += f" (note: {answer['note']})"
        lines.append(head + body)
    return lines


def answers_document(quiz: dict, answers: list) -> dict:
    return {
        "title": _text(quiz.get("title")),
        "round": quiz.get("round"),
        "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "answers": answers,
        "summary": summary_lines(quiz, answers),
    }


def write_answers(path: Path, document: dict) -> None:
    """Write the whole file or none of it, so a reader never sees half an answer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(document, out, indent=2, ensure_ascii=False)
            out.write("\n")
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def _heading(quiz: dict) -> str:
    title = html.escape(_text(quiz.get("title")) or "Questions")
    count = len(quiz["questions"])
    parts = []
    if quiz.get("round"):
        of = f" of about {html.escape(str(quiz['rounds']))}" if quiz.get("rounds") else ""
        parts.append(f"Round {html.escape(str(quiz['round']))}{of}")
    parts.append(f"{count} question{'s' if count != 1 else ''}")
    return f"<h1>{title}</h1>\n<p class=\"round\">{' · '.join(parts)}</p>"


def _choice_fields(question: dict, form: dict) -> str:
    ident = html.escape(question["id"], quote=True)
    kind = "checkbox" if question.get("multi") else "radio"
    chosen = form.get(question["id"]) or []
    rows = []
    for letter, option in zip(LETTERS, question["options"]):
        checked = " checked" if letter in chosen else ""
        extra = ""
        if letter == "a":
            why = _text(question.get("why"))
            extra = f" <span class=\"recommended\">recommended{': ' + html.escape(why) if why else ''}</span>"
        detail = _text(option.get("detail"))
        if detail:
            extra += f" <span class=\"detail\">— {html.escape(detail)}</span>"
        rows.append(
            f"<label class=\"option\"><input type=\"{kind}\" name=\"{ident}\" value=\"{letter}\"{checked}> "
            f"{letter}) {html.escape(option['label'].strip())}{extra}</label>"
        )
    other = html.escape(_first(form, f"{question['id']}__other"), quote=True)
    note = html.escape(_first(form, f"{question['id']}__note"), quote=True)
    rows.append(
        f"<label class=\"option\">Something else: "
        f"<input type=\"text\" name=\"{ident}__other\" value=\"{other}\" maxlength=\"2000\"></label>"
    )
    rows.append(
        f"<label class=\"option hint\">Note (optional): "
        f"<input type=\"text\" name=\"{ident}__note\" value=\"{note}\" maxlength=\"2000\"></label>"
    )
    if question.get("multi"):
        rows.insert(0, "<p class=\"hint\">Pick every one that applies.</p>")
    return "\n".join(rows)


def _draft_field(question: dict, form: dict) -> str:
    ident = html.escape(question["id"], quote=True)
    key = f"{question['id']}__text"
    text = form[key][0] if form.get(key) else question["draft"]
    return (
        "<p class=\"hint\">Leave it as written to accept it, or change it.</p>\n"
        f"<label>Answer<textarea name=\"{ident}__text\" maxlength=\"20000\">{html.escape(text)}</textarea></label>"
    )


def build_page(quiz: dict, token: str, form=None, missing=()) -> str:
    """The form as one HTML page. Every word that came from the quiz is escaped."""
    form = form or {}
    blocks = [_heading(quiz)]
    if missing:
        blocks.append(f"<p class=\"problem\" role=\"alert\">{len(missing)} still to answer, marked below.</p>")
    for number, question in enumerate(quiz["questions"], 1):
        title = _text(question.get("title"))
        legend = f"Q{number}" + (f" — {html.escape(title)}" if title else "")
        unanswered = question["id"] in missing
        fields = _draft_field(question, form) if "draft" in question else _choice_fields(question, form)
        marker = ' class="missing"' if unanswered else ""
        blocks.append(
            f"<fieldset{marker}>\n<legend>{legend}</legend>\n"
            f"<p>{html.escape(question['question'].strip())}</p>\n"
            + ("<p class=\"problem\">This one needs an answer.</p>\n" if unanswered else "")
            + f"{fields}\n</fieldset>"
        )
    body = "\n".join(blocks)
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(_text(quiz.get('title')) or 'Questions')}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n"
        f"<form method=\"post\" action=\"/submit\">\n<input type=\"hidden\" name=\"token\" value=\"{html.escape(token, quote=True)}\">\n"
        f"{body}\n<button type=\"submit\">Submit answers</button>\n</form>\n</body>\n</html>\n"
    )


def done_page(lines: list) -> str:
    items = "\n".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n<title>Answers saved</title>\n"
        f"<style>{STYLE}</style>\n</head>\n<body>\n<h1>Answers saved</h1>\n"
        f"<p>Go back to your agent; it has them now. You can close this tab.</p>\n<ul>\n{items}\n</ul>\n</body>\n</html>\n"
    )


def make_handler(quiz: dict, out_path: Path, token: str, state: dict):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a stalled connection must not hold the one-request loop

        def log_message(self, *args):  # keep the agent's terminal clean
            pass

        def _send(self, status: int, page: str) -> None:
            body = page.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _local(self) -> bool:
            # A page on another site can point a name at 127.0.0.1; only our own address is served.
            port = self.server.server_address[1]
            return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def do_GET(self):
            if not self._local():
                return self._send(403, "<!DOCTYPE html><p>Not served to this address.</p>")
            if self.path != "/":
                return self._send(404, "<!DOCTYPE html><p>Nothing here.</p>")
            self._send(200, build_page(quiz, token))

        def do_POST(self):
            if not self._local():
                return self._send(403, "<!DOCTYPE html><p>Not served to this address.</p>")
            if self.path != "/submit":
                return self._send(404, "<!DOCTYPE html><p>Nothing here.</p>")
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._send(400, "<!DOCTYPE html><p>No length given.</p>")
            if not 0 <= length <= MAX_BODY:
                return self._send(413, "<!DOCTYPE html><p>Too much text.</p>")
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
            if not hmac.compare_digest(_first(form, "token"), token):
                return self._send(403, "<!DOCTYPE html><p>This form is out of date. Open the address again.</p>")
            answers, missing = read_answers(quiz, form)
            if missing:
                return self._send(422, build_page(quiz, token, form, missing))
            document = answers_document(quiz, answers)
            write_answers(out_path, document)
            state["saved"] = True
            self._send(200, done_page(document["summary"]))

    return Handler


def serve(quiz: dict, out_path: Path, timeout: float = 1800, port: int = 0, open_browser: bool = False,
          announce=print) -> int:
    """Serve the form on this machine until it is submitted or the time runs out."""
    state = {"saved": False}
    token = secrets.token_urlsafe(24)
    server = HTTPServer(("127.0.0.1", port), make_handler(quiz, out_path, token, state))
    server.timeout = 0.25
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        announce(address)
        if open_browser:
            webbrowser.open(address)
        deadline = time.monotonic() + timeout
        while not state["saved"] and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    return SAVED if state["saved"] else TIMED_OUT


def load_quiz(path: Path) -> tuple:
    """(quiz, problems). A file that cannot be read is a problem, not a crash."""
    try:
        quiz = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        return None, [f"cannot read {path}: {error.strerror or error}"]
    except ValueError as error:
        return None, [f"{path} is not valid JSON: {error}"]
    return quiz, validate_quiz(quiz)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ask one round of questions as a form in the browser.")
    parser.add_argument("questions", type=Path, help="the questions file (JSON)")
    parser.add_argument("--out", type=Path, help="where to write the answers (JSON)")
    parser.add_argument("--timeout", type=float, default=1800, help="seconds to wait for the answers (default 1800)")
    parser.add_argument("--port", type=int, default=0, help="port to serve on (default: any free one)")
    parser.add_argument("--open", action="store_true", help="open the form in the default browser")
    parser.add_argument("--check", action="store_true", help="only check the questions file")
    args = parser.parse_args(argv)

    quiz, problems = load_quiz(args.questions)
    if problems:
        for problem in problems:
            print(f"quiz_form: {problem}", file=sys.stderr)
        return INVALID
    if args.check:
        print(f"quiz_form: {len(quiz['questions'])} questions, ready to show")
        return SAVED
    if args.out is None:
        print("quiz_form: --out is needed: the file to write the answers to", file=sys.stderr)
        return INVALID

    def announce(address: str) -> None:
        print(f"Answer the questions at {address}", flush=True)

    result = serve(quiz, args.out, timeout=args.timeout, port=args.port, open_browser=args.open, announce=announce)
    if result == SAVED:
        print(f"Answers saved to {args.out}", flush=True)
    else:
        print(f"quiz_form: nobody submitted the form in {args.timeout:g} seconds; nothing was written", file=sys.stderr)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
