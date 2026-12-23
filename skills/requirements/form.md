# A round as a form in the browser

Sub-skill for the requirements agent. Use it when the user asks for a form, or when a round has five or more questions. The rules of Phase 1 still hold: real choices only, recommended answer first, play the answers back.

The form is served from the user's own machine (`127.0.0.1`). Nothing is sent anywhere else, and it works on any host that can run a command.

## Steps

1. Write the round to `.scratch/requirements_<slug>/round-<n>.json`:

   ```json
   {"title": "Recipe finder", "round": 2, "rounds": 4,
    "questions": [
      {"id": "alerts", "title": "Alerts", "question": "How are people told a saved recipe changed?",
       "why": "no app to build",
       "options": [{"label": "Email only", "detail": "cheapest"},
                   {"label": "Push and email", "detail": "needs a mobile app"}]},
      {"id": "diets", "title": "Diets", "question": "Which diets can be filtered?", "multi": true,
       "options": [{"label": "Vegetarian"}, {"label": "Vegan"}, {"label": "Gluten-free"}]},
      {"id": "flow", "title": "Main flow", "question": "Is this the main flow?",
       "draft": "1. Paste a link\n2. See the recipe"}
    ]}
   ```

   - `options`: two to four, the first is your recommendation and `why` is its one-line reason. `multi` lets the user pick several.
   - `draft`: for a question that cannot be a choice. The user accepts your text or rewrites it.
   - The form adds "Something else" and a note to every choice by itself. At most 12 questions.

2. Run it and wait for it to exit:

   ```
   python3 <toolkit>/scripts/quiz_form.py .scratch/requirements_<slug>/round-<n>.json --out .scratch/requirements_<slug>/round-<n>.answers.json
   ```

   It prints `Answer the questions at http://127.0.0.1:<port>/`. Give the user that address. Add `--open` to open their browser, only when you run on the user's own machine. Where the host can run a command in the background, do that, so the user sees the address at once.

3. Read the exit code:

   | Code | Meaning | Do |
   |------|---------|----|
   | 0 | answers saved | read the answers file |
   | 2 | the questions file is wrong | fix what it printed, run again |
   | 3 | nobody submitted in 30 minutes | ask the round in chat instead |

4. Play back the `summary` lines from the answers file, then compute the next round. An answer with `"choice": "other"` or a `note` is the user's own words: check it for vagueness like any other answer. A draft with `"changed": true` was rewritten; read it in full.

Never write the answers file yourself. No file means no answers.
