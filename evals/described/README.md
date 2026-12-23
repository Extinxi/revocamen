# Cases made of files

These cases test `describe` and `check` together. Everything in them is invented.

| File | Use |
|---|---|
| `tuning.json` | 10 cases for tuning |
| `closed.json` | 5 cases for scoring only. `run.py` shows totals and refuses `--mistakes`. |

Each case has the files `before` the task and what differs `after` it. `run.py` writes them as real files in a temporary folder. In `after`, `null` means deleted and `moved_from` means moved. A file is one of these:

- text, saved as UTF-8
- `{"text": ..., "encoding": ...}`
- `{"word": [paragraphs]}` or `{"excel": {sheet: [rows]}}`
- `{"bytes": size, "seed": ...}`, which stands for a picture or program

A file has one label, because the app shows one change per file. If any part of it goes further than the request, the label is `not_asked`.
