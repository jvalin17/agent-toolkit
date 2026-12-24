Tell the user what this slab built, from the facts above and the code you just wrote. No research, no second agent. At most 14 lines, plain words, technical words explained.

1. **What it does now**, in one sentence.
2. **What it is built with:** only the parts this slab uses (database, library, service). For each: its name, what it does here, the file and line where we connect to it, and the setting it needs. Give a setting's name, never its value.
3. **How the data moves:** what comes in, what happens to it, where it goes.
4. **One piece of syntax or one idea** worth learning, with its line and why it was chosen over the obvious way. Skip it when nothing is new.
5. **The pattern**, when the facts have a "Pattern used" line: its name, the problem it solves here, and the line where it shows. Name a book only when the facts give the book notes for it, and say how the code follows them. No such line: name no pattern and no book.
6. **Check it yourself:** one command or click, and what the user should see. Run it first, or say you could not.

Explain a thing once:

- It is in the list below: use its name and say only what is new in this slab.
- It is not: explain it in one or two sentences, and save those sentences with `atk.py pilot-assist learn idea --name "<name>" --text "<the sentences>"`.
- The user asks about it again: show what `learn idea --name "<name>"` prints. Add to it only if they want more.
- What was saved is no longer true: save it again with `--replace`.

Never quote the source of an exam. Then stop: the user asks, or says go on.
