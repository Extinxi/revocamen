# Contributing

## Set up

You need Windows 10 or 11 for the full test suite, and Python 3.13 or newer. Tests that need Windows are skipped on other systems.

```bash
git clone https://github.com/Extinxi/revocamen
cd revocamen
python -m pip install pytest
python -m pytest
```

## Before you change code

Read [the design](docs/DESIGN.md). It lists the job of each module and the facts behind the choices.

`vault`, `scan` and `restore` hold people's files, so changes there need a test that shows the failure they prevent. A test that deletes or overwrites anything works only inside a temp folder it created, and checks the resolved path first.

## How the code is documented

- Every module starts with what it is for and what it must never do.
- Every public function says what it returns, what it raises and what happens on failure.
- Comments explain why, not what. Windows behaviour that surprised us gets a comment and a test.
- A decision that changes the design goes into `docs/DESIGN.md` and the [build log](docs/BUILD_LOG.md) in the same change.

Never add real user files, request texts or vault contents, including in bug reports.
