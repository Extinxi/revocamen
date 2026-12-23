# Task 07: automatic checks and running in the background

Today a person must open the app and press a button before an unasked change is noticed. In 1.0 the app does it by itself. Read `docs/DESIGN.md`, `src/revocamen/app.py`, `bridge.py`, `jobs.py`, `memory.py`, `tasks.py` (public methods), `check.py` (`Model`, `check`), `ui/app.js`, `ui/style.css` and `tests/test_bridge.py` first. Same code style: small functions, docstrings that say what must never happen, no new dependencies.

## 1. Checking by itself: `src/revocamen/watch.py`

A class `Watch` that the app starts in one daemon thread. No window code in it, so it can be tested with fakes.

- Looks at the tasks every 3 seconds. A task counts if it ended after the watch started, isn't checked yet for its present version, has at least one change, and its end is known ("done", "failed" or "interrupted"). Never the backlog. A task that was "open" when the watch started and ends later counts.
- Checks one at a time, oldest first, through the bridge's existing `check` job and its "check" lane, so a person's own check and an automatic one can't run together. If the lane is busy, it waits for the next round. Tasks that end meanwhile wait their turn.
- If the model isn't ready, the task stays "Not checked", and it tries that task again at most twice, a minute apart. A check that fails isn't tried again.
- Off when the choice `check_by_itself` is false (default true). Turning it off stops nothing that runs.
- "PC is busy": skip the round if files work is running in our own app. Don't measure the processor.
- After a check that it started, it calls `on_found(task_id, not_asked)` if `not_asked` > 0. Nothing for "unsure" alone, and nothing when the person already has that task open in a visible window (`is_showing(task_id)` given by the app).
- `stop()` ends the thread and stops its own running check. An error in one round must never end the thread.

## 2. The notification area: `src/revocamen/tray.py`

Windows only. pywebview already loads pythonnet and Windows Forms (see `webview/platforms/winforms.py` in `.venv/Lib/site-packages`). Use `System.Windows.Forms.NotifyIcon`, made on the window's own thread (`Invoke` on the native form). No new dependency.

- Icon: our raven. The package must hold `docs/assets/raven.ico`, so add it to `packaging/revocamen.spec`, and find it both there and when run from the source.
- Menu: "Open Revocamen" (bold, also on double-click or a single left click) and "Quit".
- `notify(title, text, on_click)`: one Windows notification. Clicking it brings the window up and opens the task. The text never holds request text, file names or folder names: "Changes you didn't ask for" / "2 changes in the last task. Click to look at them." Singular too.
- Removing the icon when the app ends, so that no dead icon stays.

## 3. The app

- Closing the window hides it, and the app goes on, if the choice `stay_open` is true (default true). The first time, a notification says: "Revocamen is still running" / "It checks new tasks in the background. Quit it from the icon by the clock." Remember that it was said (`said_background`).
- "Quit" ends it for real: with the existing rule that work on files can't be cut off (show the same message and stay), running checks are stopped.
- Windows shutting down or signing out must not be held up by hiding: check the form's `CloseReason` (`FormClosing`), or say in NOTES what pywebview allows.
- A second start brings the first window back, also when it is hidden. `FindWindowW` finds hidden windows, but `ShowWindow` from outside leaves WinForms/pywebview believing it is hidden. Find out from pywebview's source which way is right, and pick one that also works if the first copy is minimised.
- `--background` starts with the window hidden. This is what "Start with Windows" uses.

## 4. Start with Windows: `src/revocamen/startup.py`

- `is_on()`, `turn_on()`, `turn_off()`: the value `Revocamen` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, `"...\Revocamen.exe" --background`. Only for the installed program (`sys.frozen`); otherwise it can't be turned on, and `available()` is false. Never touch another value. Off until the person chooses it.
- The registry functions take the key path as an argument, so that tests use a key of their own under `HKCU\Software\Revocamen tests`.
- The uninstaller takes the value away: do it in the app's `--disconnect` (as well as disconnecting Claude Code), and say so in the comment in `revocamen.iss`.
- An update over an old version while the app runs in the background: `AppMutex` in the installer asks the person to close it. In a silent install that stops the installation. Add a way to end the running copy: `Revocamen.exe --quit` asks the running copy to quit (a named event that the running copy waits for) and waits up to 15 seconds. Use it in `PrepareToInstall` and before uninstalling. If it doesn't end, the installer says so as today.

## 5. The window

- Settings gets a section "In the background" with three switches: "Check new tasks by itself", "Keep running when I close the window", "Start with Windows" (shown only when `available()`), each with one plain line below. The first-start step 3 gets the same three.
- Bottom of Settings: "Revocamen 1.0.0" and a link button "Read the guide". The version comes from `revocamen.__version__`. The guide opens from the installed files in the person's browser: `docs/GUIDE.md` is Markdown, so write a small build step `packaging/make_guide.py` (standard library only, just the Markdown that GUIDE.md uses, everything escaped) that makes `guide.html` with a look like the app, put into the package by the spec. From the source, the button is hidden if the file isn't there. Open it with `os.startfile`, on a path that Python knows, never one from the page.
- The list of tasks updates by itself every 3 seconds while it is shown and the window is visible. Rows are updated in place and new ones put on top; the scroll position, the focused row and the text a person has selected stay. No "Refresh" button. An open task that is still going on updates to its result when it ends. A page that shows an unchecked task shows the check that runs by itself, and its result when done, but never throws away ticks a person has made: if there are any, show a line "The check is done. Show it" with a button.
- `showTask(id)` can be called from Python for the notification.

## Bridge

New public methods with `_safe`: `choices()`, `choose(name, value)` (only the known names, only true/false), `version()`, `open_guide()`, `visible_task(id_or_null)` (what the page shows now). `overview()` keeps its form.

## Tests

`tests/test_watch.py`, `tests/test_startup.py`, `tests/test_guide.py`, and additions to `tests/test_bridge.py`. With fakes, no sleeps over 0.1 s (give `Watch` its interval). At least: only tasks that end from now on; one at a time, and a task that ends while another is checked comes next; the model missing, then there; turned off; Quit during a check; closing and opening again; notification only for unasked changes and without names in it; an error in one round; two copies started (`_only_one`); the Run value and nothing else; Markdown escaping.

GitHub's Windows has no pywebview in the test job, so nothing that `tests/` imports may import `webview` or `clr` at the top.
