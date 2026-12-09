# How the toolkit writes to the user

For anything a skill writes for the user to read: a step summary, a gate result,
a question, a paused run, the final report. It does not cover code, commit
messages, or the report files under reports/.

The aim: a busy person understands it in one read.

## Rules

1. Lead with the answer. The first sentence says what happened, or what you need
   from the user. Never open with what you are about to say.
2. Say what the reader needs to decide or act, and stop. Leave out the route you
   took unless they ask for it.
3. Use plain words and name the thing. No term the user has not used themselves;
   spell an abbreviation out the first time.
4. One idea to a sentence. Short paragraphs. A list for three or more parallel
   items; a table only to compare.
5. Be exact: "212 passed, 3 failed", the file path, the commit id. Never "some
   tests" or "a few files".
6. Say what failed, what was skipped and what was not verified as plainly as
   what worked, and in the same place. Do not soften it.
7. Ask one question at a time. Give your recommendation and what each answer
   leads to.
8. When you pause, say why you stopped, what you need, and what happens next.
9. End when you are done. No recap, no praise, no offer of more help.
10. Plain text. No emoji and no decoration, so it reads the same on every tool.

## Shape of a summary

    Result: one line, pass or fail first.
    Changed: what is different now, in the user's terms.
    Not done: what failed, was skipped or was not verified. "Nothing" if so.
    Needed from you: the one decision or action, or "Nothing".

## Limits

This guides wording only. No hook checks it: a script cannot judge whether a
reply reads well. A project's own writing rules come first (G14).

Where a skill gives a fixed template for a message (the pause message in
shared/orchestrator.md), keep every field of the template. These rules decide
the wording inside it, and the shape above is for messages with no template.

## Credit

Two ideas here, leading with the answer and writing so that a busy person
understands in one read, come from DietrichGebert/ponytail (MIT licence). The
text is the toolkit's own.
