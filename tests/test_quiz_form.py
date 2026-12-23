"""The browser form for a round of requirements questions.

The server tests talk to the real server over HTTP on this machine.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import quiz_form
from quiz_form import (
    INVALID,
    SAVED,
    TIMED_OUT,
    build_page,
    load_quiz,
    main,
    read_answers,
    serve,
    summary_lines,
    validate_quiz,
    write_answers,
)


def recipe_quiz() -> dict:
    return {
        "title": "Recipe finder",
        "round": 2,
        "rounds": 4,
        "questions": [
            {
                "id": "alerts",
                "title": "Alerts",
                "question": "How are people told a saved recipe changed?",
                "why": "no app to build",
                "options": [
                    {"label": "Email only", "detail": "cheapest"},
                    {"label": "Push and email", "detail": "needs a mobile app"},
                ],
            },
            {
                "id": "diets",
                "title": "Diets",
                "question": "Which diets can be filtered?",
                "multi": True,
                "options": [{"label": "Vegetarian"}, {"label": "Vegan"}, {"label": "Gluten-free"}],
            },
            {
                "id": "flow",
                "title": "Main flow",
                "question": "Is this the main flow?",
                "draft": "1. Paste a link\n2. See the recipe",
            },
        ],
    }


class TestValidateQuiz:
    def test_a_well_formed_quiz_has_no_problems(self):
        assert validate_quiz(recipe_quiz()) == []

    def test_a_list_is_not_a_quiz(self):
        assert validate_quiz([1, 2]) == ["the questions file must hold one JSON object"]

    def test_no_questions_is_a_problem(self):
        assert validate_quiz({"questions": []}) == ["`questions` must be a list with at least one question"]

    def test_one_option_is_not_a_choice(self):
        quiz = recipe_quiz()
        quiz["questions"][0]["options"] = [{"label": "Email only"}]
        assert validate_quiz(quiz) == ["question 1: `options` must hold two to four answers"]

    def test_five_options_are_too_many(self):
        quiz = recipe_quiz()
        quiz["questions"][0]["options"] = [{"label": name} for name in "vwxyz"]
        assert validate_quiz(quiz) == ["question 1: `options` must hold two to four answers"]

    def test_the_same_option_twice_is_padding(self):
        quiz = recipe_quiz()
        quiz["questions"][0]["options"] = [{"label": "Email only"}, {"label": "email only "}]
        assert validate_quiz(quiz) == ["question 1: two options have the same label"]

    def test_an_option_without_a_label_is_named_by_its_letter(self):
        quiz = recipe_quiz()
        quiz["questions"][0]["options"][1] = {"detail": "needs a mobile app"}
        assert validate_quiz(quiz) == ["question 1: option b needs a `label`"]

    def test_a_question_needs_options_or_a_draft_and_not_both(self):
        quiz = recipe_quiz()
        quiz["questions"][2]["options"] = [{"label": "Yes"}, {"label": "No"}]
        del quiz["questions"][0]["options"]
        wanted = "give either `options` or `draft`, not both and not neither"
        assert validate_quiz(quiz) == [f"question 1: {wanted}", f"question 3: {wanted}"]

    def test_an_empty_draft_is_refused(self):
        quiz = recipe_quiz()
        quiz["questions"][2]["draft"] = "  "
        assert "question 3: `draft` is empty" in validate_quiz(quiz)[0]

    def test_ids_must_be_plain_and_unique(self):
        quiz = recipe_quiz()
        quiz["questions"][1]["id"] = "alerts"
        quiz["questions"][2]["id"] = "main flow"
        assert validate_quiz(quiz) == [
            "question 2: id `alerts` is used twice",
            "question 3: `id` must be 1 to 40 letters, digits, `_` or `-`",
        ]

    def test_thirteen_questions_are_too_many_for_a_round(self):
        quiz = recipe_quiz()
        quiz["questions"] = [dict(quiz["questions"][0], id=f"q{n}") for n in range(13)]
        assert validate_quiz(quiz) == ["13 questions is too many for one round; the limit is 12"]


class TestReadAnswers:
    def test_a_picked_option_comes_back_with_its_label(self):
        form = {"alerts": ["b"], "diets": ["a"], "flow__text": ["1. Paste a link\n2. See the recipe"]}
        answers, missing = read_answers(recipe_quiz(), form)
        assert missing == []
        assert answers[0] == {"id": "alerts", "title": "Alerts", "choice": "b", "answer": "Push and email", "recommended": False}

    def test_the_first_option_is_marked_as_the_recommended_one(self):
        answers, _ = read_answers(recipe_quiz(), {"alerts": ["a"], "diets": ["b"], "flow__text": ["x"]})
        assert answers[0]["recommended"] is True
        assert answers[1]["recommended"] is False

    def test_typed_text_wins_over_a_picked_option(self):
        form = {"alerts": ["a"], "alerts__other": [" In-app banner only "], "diets": ["a"], "flow__text": ["x"]}
        answers, _ = read_answers(recipe_quiz(), form)
        assert answers[0]["choice"] == "other"
        assert answers[0]["answer"] == "In-app banner only"
        assert answers[0]["recommended"] is False

    def test_a_note_is_kept_with_the_choice(self):
        form = {"alerts": ["a"], "alerts__note": ["weekly digest, not per change"], "diets": ["a"], "flow__text": ["x"]}
        answers, _ = read_answers(recipe_quiz(), form)
        assert answers[0]["note"] == "weekly digest, not per change"

    def test_several_picks_and_typed_text_all_count_on_a_multi_question(self):
        form = {"alerts": ["a"], "diets": ["a", "c"], "diets__other": ["Halal"], "flow__text": ["x"]}
        answers, _ = read_answers(recipe_quiz(), form)
        assert answers[1]["choices"] == ["a", "c", "other"]
        assert answers[1]["answers"] == ["Vegetarian", "Gluten-free", "Halal"]

    def test_an_untouched_draft_is_accepted_not_changed(self):
        form = {"alerts": ["a"], "diets": ["a"], "flow__text": ["1. Paste a link\r\n2. See the recipe\r\n"]}
        answers, _ = read_answers(recipe_quiz(), form)
        assert answers[2]["changed"] is False

    def test_an_edited_draft_is_marked_changed(self):
        form = {"alerts": ["a"], "diets": ["a"], "flow__text": ["1. Scan a photo\n2. See the recipe"]}
        answers, _ = read_answers(recipe_quiz(), form)
        assert answers[2]["changed"] is True
        assert answers[2]["answer"] == "1. Scan a photo\n2. See the recipe"

    def test_unanswered_questions_are_listed_and_left_out(self):
        answers, missing = read_answers(recipe_quiz(), {"alerts": ["a"], "flow__text": ["  "]})
        assert missing == ["diets", "flow"]
        assert [answer["id"] for answer in answers] == ["alerts"]

    def test_a_letter_that_is_not_an_option_is_not_an_answer(self):
        _, missing = read_answers(recipe_quiz(), {"alerts": ["c"], "diets": ["z"], "flow__text": ["x"]})
        assert missing == ["alerts", "diets"]


class TestSummaryLines:
    def test_one_line_per_answer_for_the_play_back(self):
        quiz = recipe_quiz()
        form = {
            "alerts": ["b"],
            "alerts__note": ["weekly"],
            "diets": ["a", "b"],
            "flow__text": ["1. Paste a link\n2. See the recipe"],
        }
        answers, _ = read_answers(quiz, form)
        assert summary_lines(quiz, answers) == [
            "Q1 Alerts → b: Push and email (note: weekly)",
            "Q2 Diets → a: Vegetarian; b: Vegan",
            "Q3 Main flow → accepted as drafted",
        ]

    def test_a_changed_draft_is_shown_in_full(self):
        quiz = recipe_quiz()
        answers, _ = read_answers(quiz, {"alerts": ["a"], "diets": ["a"], "flow__text": ["1. Scan\n2. Cook"]})
        assert summary_lines(quiz, answers)[2] == "Q3 Main flow → changed: 1. Scan / 2. Cook"


class TestBuildPage:
    def test_the_page_shows_the_round_the_options_and_the_recommendation(self):
        page = build_page(recipe_quiz(), "tok")
        assert "Round 2 of about 4 · 3 questions" in page
        assert "a) Email only" in page and "b) Push and email" in page
        assert "recommended: no app to build" in page
        assert "— needs a mobile app" in page
        assert "Something else:" in page
        assert 'name="token" value="tok"' in page

    def test_a_multi_question_uses_checkboxes_and_a_single_one_radios(self):
        page = build_page(recipe_quiz(), "tok")
        assert '<input type="radio" name="alerts" value="a">' in page
        assert '<input type="checkbox" name="diets" value="c">' in page

    def test_the_draft_is_filled_in_for_the_user_to_accept_or_change(self):
        page = build_page(recipe_quiz(), "tok")
        assert '<textarea name="flow__text" maxlength="20000">1. Paste a link\n2. See the recipe</textarea>' in page

    def test_text_from_the_quiz_cannot_become_markup(self):
        quiz = recipe_quiz()
        quiz["title"] = "<script>alert(1)</script>"
        quiz["questions"][0]["question"] = 'Use <b>bold</b> & "quotes"?'
        quiz["questions"][0]["options"][0] = {"label": "<img src=x onerror=1>", "detail": "</label>"}
        quiz["questions"][2]["draft"] = "</textarea><script>steal()</script>"
        page = build_page(quiz, "tok")
        assert "<script>" not in page and "<img" not in page and "<b>" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
        assert "&lt;/textarea&gt;" in page
        assert page.count("</textarea>") == 1

    def test_what_the_user_already_entered_survives_a_resubmit(self):
        form = {"alerts": ["b"], "alerts__other": ['say "hi"'], "flow__text": ["my own flow"]}
        page = build_page(recipe_quiz(), "tok", form, missing=["diets"])
        assert '<input type="radio" name="alerts" value="b" checked>' in page
        assert 'value="say &quot;hi&quot;"' in page
        assert ">my own flow</textarea>" in page
        assert "1 still to answer" in page
        assert page.count('class="missing"') == 1


class TestWriteAnswers:
    def test_the_file_is_written_whole_into_a_new_folder(self, tmp_path):
        target = tmp_path / "requirements_recipes" / "round-2.answers.json"
        write_answers(target, {"answers": [{"answer": "Crème brûlée"}]})
        assert json.loads(target.read_text(encoding="utf-8")) == {"answers": [{"answer": "Crème brûlée"}]}
        assert [path.name for path in target.parent.iterdir()] == ["round-2.answers.json"]


class Running:
    """The real server on a free port, in a thread."""

    def __init__(self, out_path: Path, timeout: float = 20):
        self.address = None
        self.result = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(out_path, timeout), daemon=True)

    def _run(self, out_path, timeout):
        self.result = serve(recipe_quiz(), out_path, timeout=timeout, announce=self._announce)

    def _announce(self, address):
        self.address = address
        self._ready.set()

    def __enter__(self):
        self._thread.start()
        assert self._ready.wait(5), "the server did not start"
        return self

    def __exit__(self, *exc):
        self._thread.join(25)

    def get(self, path="", host=None):
        request = urllib.request.Request(self.address.rstrip("/") + "/" + path.lstrip("/"))
        if host:
            request.add_header("Host", host)
        return _open(request)

    def post(self, fields, path="submit"):
        data = urlencode(fields, doseq=True).encode("utf-8")
        return _open(urllib.request.Request(self.address + path, data=data))

    def token(self):
        _, page = self.get()
        return re.search(r'name="token" value="([^"]+)"', page).group(1)


def _open(request):
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8")


FULL = {"alerts": "b", "diets": ["a", "c"], "flow__text": "1. Paste a link\n2. See the recipe"}


class TestServe:
    def test_submitting_the_form_saves_the_answers_and_stops_the_server(self, tmp_path):
        out = tmp_path / "answers.json"
        with Running(out) as running:
            status, page = running.post(dict(FULL, token=running.token()))
        assert status == 200 and "Answers saved" in page
        assert "Q1 Alerts → b: Push and email" in page
        assert running.result == SAVED
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert saved["title"] == "Recipe finder" and saved["round"] == 2
        assert [answer["id"] for answer in saved["answers"]] == ["alerts", "diets", "flow"]
        assert saved["summary"][1] == "Q2 Diets → a: Vegetarian; c: Gluten-free"

    def test_a_form_with_a_gap_is_shown_again_and_nothing_is_saved(self, tmp_path):
        out = tmp_path / "answers.json"
        with Running(out) as running:
            token = running.token()
            status, page = running.post({"alerts": "b", "flow__text": "x", "token": token})
            assert status == 422 and "1 still to answer" in page
            assert not out.exists()
            assert running.post(dict(FULL, token=token))[0] == 200
        assert running.result == SAVED and out.exists()

    def test_a_post_without_the_page_token_is_refused(self, tmp_path):
        out = tmp_path / "answers.json"
        with Running(out) as running:
            assert running.post(dict(FULL, token="guess"))[0] == 403
            assert running.post(FULL)[0] == 403
            assert not out.exists()
            running.post(dict(FULL, token=running.token()))

    def test_a_request_addressed_to_another_name_is_refused(self, tmp_path):
        out = tmp_path / "answers.json"
        with Running(out) as running:
            status, page = running.get(host="evil.example:80")
            assert status == 403 and "token" not in page
            running.post(dict(FULL, token=running.token()))

    def test_other_paths_are_not_served(self, tmp_path):
        out = tmp_path / "answers.json"
        with Running(out) as running:
            assert running.get("answers.json")[0] == 404
            assert running.post({"token": "x"}, path="other")[0] == 404
            running.post(dict(FULL, token=running.token()))

    def test_too_much_text_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr(quiz_form, "MAX_BODY", 200)
        out = tmp_path / "answers.json"
        with Running(out) as running:
            token = running.token()
            assert running.post(dict(FULL, token=token, alerts__note="n" * 500))[0] == 413
            assert not out.exists()
            monkeypatch.setattr(quiz_form, "MAX_BODY", 200_000)
            running.post(dict(FULL, token=token))

    def test_the_form_is_only_reachable_on_this_machine(self, tmp_path):
        with Running(tmp_path / "answers.json") as running:
            assert running.address.startswith("http://127.0.0.1:")
            running.post(dict(FULL, token=running.token()))

    def test_no_submission_before_the_time_limit_writes_nothing(self, tmp_path):
        out = tmp_path / "answers.json"
        assert serve(recipe_quiz(), out, timeout=0.3, announce=lambda address: None) == TIMED_OUT
        assert not out.exists()


class TestLoadQuiz:
    def test_a_missing_file_is_a_problem_not_a_crash(self, tmp_path):
        quiz, problems = load_quiz(tmp_path / "none.json")
        assert quiz is None and problems[0].startswith("cannot read ")

    def test_broken_json_is_a_problem_not_a_crash(self, tmp_path):
        path = tmp_path / "round.json"
        path.write_text("{not json", encoding="utf-8")
        quiz, problems = load_quiz(path)
        assert quiz is None and "is not valid JSON" in problems[0]


class TestMain:
    def _file(self, tmp_path, quiz):
        path = tmp_path / "round.json"
        path.write_text(json.dumps(quiz), encoding="utf-8")
        return path

    def test_check_accepts_a_good_file(self, tmp_path, capsys):
        assert main([str(self._file(tmp_path, recipe_quiz())), "--check"]) == SAVED
        assert "3 questions, ready to show" in capsys.readouterr().out

    def test_a_bad_file_is_refused_with_every_reason(self, tmp_path, capsys):
        quiz = recipe_quiz()
        quiz["questions"][0]["options"] = []
        quiz["questions"][2]["draft"] = ""
        assert main([str(self._file(tmp_path, quiz)), "--out", str(tmp_path / "a.json")]) == INVALID
        errors = capsys.readouterr().err
        assert "question 1: `options` must hold two to four answers" in errors
        assert "question 3: `draft` is empty" in errors

    def test_serving_needs_somewhere_to_write(self, tmp_path, capsys):
        assert main([str(self._file(tmp_path, recipe_quiz()))]) == INVALID
        assert "--out is needed" in capsys.readouterr().err

    def test_a_timeout_says_nothing_was_written(self, tmp_path, capsys):
        out = tmp_path / "a.json"
        assert main([str(self._file(tmp_path, recipe_quiz())), "--out", str(out), "--timeout", "0.3"]) == TIMED_OUT
        captured = capsys.readouterr()
        assert "Answer the questions at http://127.0.0.1:" in captured.out
        assert "nothing was written" in captured.err
        assert not out.exists()
