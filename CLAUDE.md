# Revocamen

A Windows app that checks whether an AI agent did what the user asked and restores files when it didn't. Read `docs/DESIGN.md` before changing behaviour, and `docs/MILESTONES.md` for what counts as done.

## How work happens

A lead plans and reviews, and a builder writes most of the code from task files in `tasks/`. The builder can't run code, so nothing it writes counts as working until the lead has run it on Windows.

Code in `vault`, `scan` and `restore` gets a line-by-line review, because a mistake there destroys someone's files.

## Limits

- Destructive tests only touch a temp folder the test created, and check the resolved path first. A cleanup that followed a junction has deleted real files in the wild.
- Never put real user files, request texts or vault contents in the repository or in logs.
- Hidden test cases in `evals/holdout/` are for scoring only. Don't read them while tuning the checker, or the score stops meaning anything.
- The repository is public, so everything pushed can be read by anybody. Paid services and new model downloads need the owner's yes. The lead decides on commits, versions and releases.

## Style

Python 3.13 with type hints, tested with pytest. User-facing text is short, plain English for people who don't code.

Strangers should be able to read the code and pick it up. `CONTRIBUTING.md` says how code is documented; follow it.

Add an entry to `docs/BUILD_LOG.md` when something is decided or learned. The owner may later ask how the project was made.
