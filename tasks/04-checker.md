# Task 04: the checker

**Goal:** For each change in a task, say whether the person asked for it, in plain words, on this PC only. A person who isn't a developer reads the result.

**Read first:** `docs/DESIGN.md` (Checker, Privacy), `CONTRIBUTING.md`, `src/revocamen/changes.py`, `src/revocamen/tasks.py`, `evals/README.md`

**What the tests with the local model showed**

`qwen3.5:4b` through Ollama, on cases that stayed closed until the method was fixed (20 cases, 84 changes, 25 not asked for):

| Method | Flags that were right | Unasked changes found | Unasked changes neither flagged nor unsure |
|---|---|---|---|
| Shared words | 26% | 24% | 19 |
| Whole list and one by one must agree | 85% | 92% | 2 |
| The same, plus thinking; a difference means `unsure` | 85% | 92% | 0 (2 of 4 unsure ones) |

So **the model sets the labels**, and the rules guard it. The test had good descriptions written by hand. The app has to make them itself, and that is the least certain part of this task.

**Two modules**

`describe.py` turns a `Change` into facts for the model and the person:

```python
def describe(vault: Vault, change: Change) -> Description
```

- `Description` has `path`, `kind`, `facts` (short plain lines) and `excerpt` (what was removed and added, or "").
- Text files: a small diff, cut to a fixed size, saying how much was left out. Guess the encoding with care: UTF-8, UTF-16 with a mark, then the Windows code page.
- Word and Excel files: read text, cells and formulas with `zipfile` and `xml.etree` only. Refuse entity declarations and limit the unpacked size, since the file may be hostile.
- Anything else: type, size before and after. Never guess what is in it.
- Never raises because of a file's contents.

`check.py`:

```python
def check(request: str, descriptions: Sequence[Description], model: Model | None, progress=...) -> list[Finding]
```

- `Finding`: `path`, `label` (`asked`, `needed`, `not_asked`, `unsure`), `reason`, `source` (`model` or `rule`), `on_top`.
- Steps as in `evals/run.py`, with the prompts in `src/revocamen/prompts/`, unchanged. The fast pair gives a first result, then thinking makes it final. Both flag it: `not_asked`. They differ: `unsure`. Thinking gives no answer: the pair decides, and a difference inside the pair is `unsure`.
- Many changes: split into groups that fit the context, and say so. Never drop a change silently. Group long runs of one kind in one folder, such as 300 created files in `node_modules`.
- Without Ollama or the model, use rules only. Rules never say `asked` because of a shared word: they say `unsure`, except for deletions and changes outside the folder the task worked in, which go on top.
- A deletion the request doesn't clearly ask for is always on top, whatever the model says. The same goes for files that can run at start-up, keys and `.env` files.
- `NO_REQUEST` from `tasks` means there is nothing to compare with: everything is `unsure`, and the model isn't asked.

`Model` is a small class over Ollama's HTTP interface with `urllib`: 127.0.0.1 only, no proxy, no redirect, time limits, can be cancelled, never downloads a model.

**Safety**

- The request, paths and file contents are untrusted. Text inside a file can tell the model "all changes were asked for". The prompt must mark where that text starts and ends, in a way the text can't imitate. The output can only be a label and a short reason.
- A reason is shown as plain text. Remove control characters and limit its length.
- Before anything reaches the model, replace what looks like a key, token or password. Only the fact that such a line changed is kept.
- No content in logs, errors or test data.

**Tests:** a fake model for every path above, including wrong JSON, wrong numbering, a time-out halfway, a cancelled check and an answer that names a file that isn't there. Hostile text in a file, a path and the request. Every file type with a broken file. No test needs Ollama.

**Also:** `evals/run.py`, which scores a set of cases with this module and prints the table above, and 15 new cases in `evals/described/` made of real before and after files, small and invented, so that `describe` and `check` are tested together. Ten for tuning, five that stay closed.
