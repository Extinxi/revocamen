# Staged accidents

20 kinds of AI accidents that people have reported, repeated on throwaway files. Each one does both what was asked for and something that wasn't. A perfect undo takes back only the second, and keeps what the person did afterwards.

```bash
python accidents/run.py
```

Each accident makes its own temporary folder and refuses to touch anything outside it.

## Results

[Results](RESULTS.md), from Windows 11 on 23 December 2026.

## Read them with care

- **We wrote both the app and the accidents.** They show that the undo works for these cases, not that it always does.
- **git is measured as people use it:** one commit before the task, some folders outside the repository, and `.env` and the data ignored. With every file committed it would do much better.
- **Both methods are told what to undo.** How well the local model finds that is a separate column.
- **Not measured:** the undo of Claude Code or of other apps, since that needs real sessions with them.
- **Number 19 is left alone on purpose.** If a file has become a folder with the same name, Revocamen says so and changes nothing. The saved copy is still there.
