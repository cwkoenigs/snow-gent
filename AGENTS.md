<!-- miki:start -->
## Shared knowledge

The team wiki is at `../miki-wiki/wiki/index.md`. It collects every project's `docs/`. Before you use a data store, service or repo, look it up in the wiki and follow what other projects learned about it.

In the same change as the work, keep these up to date:

- `docs/wiki.md`: two sentences on what this project is; `## Uses`, one line for each platform, service or repo it depends on, not libraries (`- Name — what for`); `## Key docs`, a link to each doc that matters most. When the thing is another project in the wiki, say what of it this project runs, reads or must agree with, in brackets right after the name and in code font: `- ds-next (`ds-next mcp`, `ds-next decide`) — what for`. miki looks for each in that project. This page is the home page of the project's docs: below what you write, miki keeps `## Pages`, a link to every file in `docs/`. Leave that list alone: miki brings it up to date by itself, so a file it does not show yet is not an open thing.
- `docs/log.md`: one line for each change to what the project uses, runs on or decides, newest last: `- YYYY-MM-DD — what changed, and why`.
- `docs/notes/`: one short file for each fact you learn that the code does not show: units, codes, quirks of the data, what a teammate told you. Another project will need it.
- `docs/adr/`: Write each decision as `docs/adr/NNN-name.md`, one decision per file: a `# ` title, then `## Status` with proposed, accepted, superseded or rejected on the next line. When it replaces a decision, add a line `Supersedes: ADR-NNN`, or `Supersedes: project/ADR-NNN` for another project's, and set this project's replaced decision to superseded.

A fact of this project is kept in one doc here. `docs/wiki.md` and the team wiki only repeat it, and the wiki copies it at its next ingest, so right after a change here both can be a step behind. What this repo has now is right, whatever changed: a title, an id, a number, a date, or a doc that was dropped. Bring `docs/wiki.md` in line with it, and let the wiki catch up. That the wiki still says the old thing, or still cites a doc that is gone, is not an open thing: write no line for it on the status page, and ask nobody which is right.

`docs/status.md` holds what is open right now, so that the next session, yours or anyone's, picks up where this one stopped. Read it before you start. It is the only place for this: write no handoff note, and keep no status in your own memory.

- One line for each open thing, under `## Waiting on <name>` (one section for each person an answer or an action has to come from, the person you work for first), `## Known wrong` (found and not fixed) or `## Next` (what can be done without an answer). A section with nothing in it is taken out.
- A line says what is open, the date it came up, and where the detail already is: a pull request, a file, an email by its date. Do not repeat the detail. For someone outside the team, add how they were last reached: email, call or visit, and the date. When you are told of a call or a visit, put it on the line in that turn.
- Add the line in the turn a thing is left open: before you ask a question in chat, and before you end with something found and not fixed. Take the line out in the change that closes it. Change only the lines that changed, since another session may be writing the file too.
- A line can stop being true with no change here: the wiki was corrected, a file was dropped, someone else did the work. So when you read the file at the start, check each line against what it points to in this repo and in the wiki, as they are now. Take out a line that is no longer true, and bring a line up to date when its details have changed. A line that waits on a person stays until that person answers.
- Commit it with the work, or alone, the way this repo takes a change to its docs, when no work carries it.
- When asked what is next or where things stand, bring the file up to date first, then answer from it.
- Text written to or by someone outside the team, such as a draft reply or an email, stays out of git. Keep it in a folder git ignores and put its path on the line.
<!-- miki:end -->
