# Task 05: the app window

**Goal:** Someone who has never seen Revocamen can open it, see what an AI task did beyond the request, and undo it without help.

**Read first:** `docs/DESIGN.md`, `CONTRIBUTING.md`, and the public functions of `vault`, `changes`, `restore`, `tasks`, `check` and `claude_code`

**A change to the design: no web server**

The window is pywebview with plain HTML, CSS and JavaScript. The page calls Python through pywebview's `js_api`, so there is no port, no token and no web framework, and no other program can reach it. Pages load from files in the package. Nothing is loaded from the internet, and a Content-Security-Policy says so.

**Parts**

- `app.py`: starts the window, one copy at a time. A second start brings the first to the front.
- `bridge.py`: the class the page may call. Every method takes and returns plain JSON, checks its input and never raises: it returns `{"ok": false, "message": "..."}` in plain words. The page sends ids and never paths to act on, except from the folder picker, which Python opens itself.
- `jobs.py`: long work (check, restore, first snapshot) in the background, with progress and cancel. A restore can't be cancelled halfway, and the window asks before it closes during one.
- `storage.py`: how much the vault uses, and clean-up. See below.
- `ui/`: `index.html`, `style.css`, `app.js`, without a build step.

**Pages**

1. **First start:** three steps. Choose folders (Documents, Desktop and a project folder are suggested, none is preselected), connect Claude Code (shows what will be added to which file, and does it only on a click), and check for the local model (says how to get it, never downloads).
2. **Tasks:** newest first. Each line has the request, the time, how many changes, and how many were not asked for. Problems from `Task.problems` are visible here, in words. A task that couldn't be compared never looks like one without changes.
3. **One task:** the request on top. Then the changes in groups: not asked for, unsure, needed, asked for. Deletions that weren't clearly asked for come first, whatever the model says. Each has a reason, a compare view and a tick box. One button: "Undo the ones I ticked". Unasked changes are ticked from the start, unsure ones aren't.
4. **Before an undo:** what will be written, removed and left alone, and each conflict with its own yes or no. Afterwards: a result for every file, and "Undo this undo".
5. **Paste a request:** for other AI tools. Start, work, stop.
6. **Settings:** folders, what to leave out, size limit, Claude Code on or off, model, storage, and bringing back a deleted folder.

**Look and words**

- The logo from `docs/assets`, black on light and white on dark. Black, white and greys, with one colour for "not asked for" and one for "unsure". **No gold.** Follows the Windows theme.
- Never colour alone: each label has a word and a sign.
- Works with only the keyboard, with a visible focus, and at 200% zoom. Smallest window 900 x 600.
- Short everyday words. "Put back" and "undo", not "restore point" or "snapshot".

**Safety**

- Requests, paths, reasons and file contents are untrusted text. They reach the page only through `textContent`, never as HTML. A test sends `<img src=x onerror=...>` through every field.
- Links in such text are not clickable.
- Clean-up deletes copies, so it is the most dangerous part:
  - It never runs by itself in this version. It shows what would go and how much space comes free, and asks.
  - It only removes whole snapshots older than a date the person chooses, never the newest two of a folder, one that an open task needs, or a restore point younger than 30 days.
  - A stored content goes only when no snapshot left uses it. A snapshot that is running at that moment must be safe, across programs. Prove it with a test that runs both at once.
  - The list is changed first and the files afterwards, so being stopped leaves files too many and never too few.

**Tests:** the bridge with a real vault in a temp folder, every error path, hostile text, clean-up as above. The page itself is tested in a browser against a fake bridge with invented tasks, `ui/demo.js`, which also makes the pictures for the guide.
