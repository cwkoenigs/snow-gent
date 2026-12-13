<!-- miki:start -->
## Shared knowledge

The team wiki is at `../miki-wiki/wiki/index.md`. It collects every project's `docs/`. Before you use a data store, service or repo, look it up in the wiki and follow what other projects learned about it.

In the same change as the work, keep these up to date:

- `docs/wiki.md`: two sentences on what this project is; `## Uses`, one line for each platform, service or repo it depends on, not libraries (`- Name — what for`); `## Key docs`, a link to each doc that matters most. This page is the home page of the project's docs: below what you write, miki keeps `## Pages`, a link to every file in `docs/`. Leave that list alone.
- `docs/log.md`: one line for each change to what the project uses, runs on or decides, newest last: `- YYYY-MM-DD — what changed, and why`.
- `docs/notes/`: one short file for each fact you learn that the code does not show: units, codes, quirks of the data, what a teammate told you. Another project will need it.
- `docs/adr/`: Write each decision as `docs/adr/NNN-name.md`, one decision per file: a `# ` title, then `## Status` with proposed, accepted, superseded or rejected on the next line. When it replaces a decision, add a line `Supersedes: ADR-NNN`, or `Supersedes: project/ADR-NNN` for another project's, and set this project's replaced decision to superseded.
<!-- miki:end -->
