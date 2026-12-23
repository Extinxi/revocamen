# Revocamen

A Windows app that checks whether an AI agent did what the user asked and restores files when it didn't. Read `docs/DESIGN.md` before changing behaviour, and `docs/MILESTONES.md` for what counts as done.

## How work happens

One account plans and reviews; a second account writes most of the code from task files in `tasks/`. That second account can't run code, so nothing it writes counts as working until the reviewer has run it on Windows.

Code in `vault`, `scan` and `restore` gets a line-by-line review, because a mistake there destroys someone's files.

## Limits

- Destructive tests only touch a temp folder the test created, and check the resolved path first. A cleanup that followed a junction has deleted real files in the wild.
- Never put real user files, request texts or vault contents in the repository or in logs.
- Hidden test cases in `evals/holdout/` are for scoring only. Don't read them while tuning the checker, or the score stops meaning anything.
- The repository is private. Publishing, paid services and new model downloads need the owner's yes.

## Style

Python 3.13 with type hints, tested with pytest. User-facing text is short, plain English for people who don't code.

Add an entry to `docs/BUILD_LOG.md` when something is decided or learned. The owner may later ask how the project was made.
