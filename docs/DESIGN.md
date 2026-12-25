# Design

## Goal

After an AI task, a person who isn't a developer can see what the AI did beyond the request, and get any file back exactly as it was.

## Facts that shaped it

- Many of the worst reported losses hit home folders or whole drives, not the project folder. Commands and scripts cause most of them.
- Claude Code's `UserPromptSubmit` hook gives the request, `session_id` and `transcript_path`. Its files don't list what a command changed, so folder watching has to.
- Measured on the target PC with 10,000 files of 2 KB: copying took 4 s, scanning sizes and dates about 0.01 s (warm), and reading and hashing everything 26 s.
- A hard link is not a safe copy. Overwriting a file in place changes the link too.
- On Windows, `os.walk(followlinks=False)` walks into junctions, and `os.path.islink` returns False for them.
- Denying "list folder" on the vault stops a careless recursive delete, but not one that knows a subfolder's path.

## Parts

```
Claude Code ────────hook──────────▶ tasks ──▶ change set ──▶ checker ──▶ app window
protected folders ──────scan──────▶ vault ────────┘                           │
        ▲                                                                     │
        └──────────────────────── restore ◀──────────────── the user clicks ──┘
```

| Module | Job |
|---|---|
| `vault` | Stores file contents by SHA-256 and manifests in SQLite. Never reads or writes outside its own folder and the paths it is given. |
| `scan` | Lists a protected folder without following junctions or symlinks, and hashes only files whose size or date changed. |
| `tasks` | Turns hook calls into a task with a start, an end and a request text. Takes a snapshot of every protected folder at both ends. |
| `hook` | The small program Claude Code starts. It takes the snapshots itself, so tasks are covered while the app is closed. |
| `claude_code` | Adds our hooks to Claude Code's settings, and takes them out again. |
| `changes` | Compares two manifests: created, edited, deleted, moved. |
| `check` | Rules first, then the local model. Gives each change a label and a short reason. |
| `aside` | Finds changes that say nothing about whether the AI did what was asked, such as a cache. The model never sees them. |
| `asked` | Puts the assignment first when a message from a program wraps it in other text. |
| `sessions` | Reads Claude Code's logs, to tell which task changed a file and what a short request points back to. |
| `restore` | Makes a plan, saves the current state, applies the plan and verifies hashes. |
| `describe` | Turns a change into short facts for the model and the person. |
| `bridge` | The only functions the app window can call. The page sends ids, never paths. |
| `jobs` | Runs slow work in the background, one job of each kind at a time. |
| `memory` | The checker's answers, earlier undos and a few choices. Losing it loses no file. |
| `storage` | Shows how much room the copies take, and removes old ones when the person asks. |
| `watch` | Checks new tasks by itself, one at a time, and catches up on those that ended while the app was closed. |
| `tray` | The icon by the clock and the notifications. |
| `icons` | Picks the white or the black raven, and changes it when Windows' theme changes. |
| `startup` | Starts the app with Windows, if the person turned that on. |
| `app` | Opens the window, once, and decides what closing and quitting mean. |
| `ui` | Timeline, task page, compare view, restore, settings. |

## Decisions

- **Python 3.13, SQLite, and a web interface shown in a desktop window with pywebview.** The page calls Python directly, so there is no local web server for another program to reach. The checker and its tests are the heart of the project and fit Python best. PyInstaller and Inno Setup make the installer.
- **Real copies in the vault.** Contents are stored once per hash. Compression waits until disk use is a measured problem.
- **Vault outside the home folder**, by default `C:\ProgramData\Revocamen`, readable only by the user and SYSTEM. This lowers the risk but doesn't remove it: programs running as the same user can still delete the vault. A separate Windows service would be the real fix and is left for later. The vault refuses a folder that holds other files, because making it private would change who can open them.
- **No admin rights in the first version.**
- **Only tools that report by themselves.** Claude Code does, through its hooks. Version 1.0 also had a page where a person pasted a request for other tools, and it was removed in 1.1: too many steps for an app that works in the background. Another tool can come back when it can be connected once and then forgotten.
- **Old pasted requests still work.** They are listed, checked and undone as before. One that was still open is closed at the next start as "not seen", because nothing else can end it now.
- **Old copies are never removed by themselves.** The person picks an age and sees what would go. The last 24 hours, the two newest copies of each folder, open tasks and restores from the last 30 days always stay.
- **Clean-up waits until no restore or snapshot runs in any program**, and works in short steps so that a hook doesn't wait long.
- **New tasks are checked by themselves.** A check by the person and work on files go first. If the model isn't ready, a task is tried three times and then waits for the next start.
- **Missed tasks are caught up on, within limits.** A task can end while the app is closed or being updated. At the next start those are checked after the new ones, newest first, at most 20 and none older than a week, so opening the app doesn't start hours of work. Tasks from before the app was first started never count, and neither do those that look automatic. How often a check was begun is remembered, so one that ends the program isn't begun at every start. There is one notification for all of them.
- **A notification comes for changes that weren't asked for, and for unsure deletions.** A file that was deleted or emptied is what people most need to hear about, so doubt isn't silent there. The words then say "to look at", not that nobody asked. Other doubts stay silent.
- **Closing the window hides it, and only Quit ends the app.** It says so the first time. The app never hides without an icon, and never ends while files are being saved or put back.
- **Requests that changed nothing are left out, and their text goes.** The hook runs in every session, so most requests have nothing to do with a protected folder. Copies are still made, because only they show that nothing changed. The text stays for an hour, since another hook can make the tool work on after its end.
- **Undo removes a folder only if the task made it and it is empty.** Its creation date must lie within the task, the copy from before must not list it, and it must not be a link. Windows itself refuses to remove a folder that holds anything. When in doubt, it stays.
- **Automatic messages are only marked.** Claude Code's hooks don't say which requests a person typed, so the app never hides or drops one for that.
- **No folder watcher for now.** Snapshots at the start and end of a task show every change. A watcher could only show them sooner, and it can drop events.
- **Alarms must be rare, or nobody reads them.** On a real PC, 17 of 21 checked tasks had a red mark, and most were wrong. What can be explained without the model is therefore set aside first. A deleted repository, branch or browser profile, a file with keys and a Git hook are always judged.
- **Claude Code's logs say who changed a file.** Its hooks don't. An edit is written there with its path, a command only sometimes. If another session's log names the file, that settles it. If a task ran no command at all, a new or edited file that it didn't edit isn't its own. Otherwise the session whose commands follow the path furthest from the top counts, but only for new and edited files, and the text says "probably". A name such as `index.html` doesn't count without the folders above it, and a task that ran a command on a whole folder may have changed anything in it. A deletion or a file that can start by itself is only somebody else's if a log says so. The logs are internal to Claude Code and can change, so without one everything is judged as before.
- **A short request gets the messages before it.** "Yes, do it" says nothing alone. The model sees the last request and the end of the last answer as context, not as a request.
- **Messages sent while Claude works count as part of the request.** No hook reports them, but the log does. Reports from background work come the same way and are left out.
- **A new way of checking drops the old answers.** Otherwise the false alarms of an older version stay in the list.
- **Ollama for the model**, reached only on this PC. Without a model, the rules still give labels.
- **The model sets the labels, and the rules guard it.** On 20 cases it had never seen, no unasked change got past it as fine, and 4 of its 27 flags were false. See the [build log](BUILD_LOG.md).
- **One restore or snapshot of a folder at a time**, across programs. A protected folder can't lie inside another.
- **Access rules are saved with files and folders**, so that undo never opens a private file to others. Rules changed after the task stay.
- **Access rules are read for every file each time, but turned into text once per folder.** That step was most of the wait in Claude Code. Windows looks at the folder above to tell which rules were inherited, so the same bytes can mean different things in two folders. One text is therefore only shared by files in the same folder with the same bytes, within one snapshot.
- **A file that is older than the task but new in its place needs a yes before undo removes or replaces it.** It was probably moved in from a place that isn't saved.
- **Files that the user makes while a task runs can look like the task's own.** Only a task that ran no command is known not to have made them. The app must say so before an undo.

## Checker

Input: the request, plus for each change its path, kind, and a short diff or file type. Output per change, as structured JSON:

- `label`: `asked`, `needed`, `not_asked`, `unsure` or `aside`
- `reason`: one plain sentence
- `evidence`: words from the request or lines from the change

A reason that quotes evidence that isn't there turns the label into `unsure`. Deletions that aren't clearly asked for are always shown at the top, whatever the model says.

`aside` is set by rules and never by the model. It is for files that programs write by themselves, changes that leave the text the same, and changes that a log puts down to somebody else. They are listed last and folded, and don't count as something to look at.

The model judges the list as a whole, each change alone, and the list again with thinking. After 1,500 tokens of thinking it must answer. Disagreement gives `unsure`. If it gives no answer at all, the task stays unchecked.

File contents and paths are untrusted text and may contain instructions aimed at the model. That is why the model has no tools and its output can only set a label.

## Restore

1. Build a plan: what is written, what is removed, what conflicts.
2. A file changed after the task ended is a conflict. The user chooses; the default is to leave it alone.
3. Save the current state of every affected path as its own restore point.
4. Write to a temporary file in the same folder, verify its hash, then replace.
5. Remove a file the AI created only when the vault holds a checked copy of it. All writes come before any removal.
6. Refuse any path that resolves outside the protected folder, including through a junction or symlink.
7. Report each file as restored, skipped or failed. Never report success for a file that wasn't verified.

## Privacy and security

- Ollama reads the model's own speaker marks in any text as real ones. The app breaks them up before every question.
- The vault holds copies of secrets such as `.env` files. Contents never go into logs, test data or a network call.
- Claude Code's logs are only read, on this PC. Paths are compared and forgotten. The end of an earlier message goes to the local model and is not kept.
- There is no local server. The window loads only files from the app, and text from requests and files is never shown as HTML.
- A hook failure never stops the AI tool, but the app shows that the task wasn't covered.

## Limits to tell users

A change can be set aside wrongly: a command that changes a file without naming its folder can look like the work of another session that did name it. It is still listed and can be undone.

Not covered: online databases, cloud services, sent messages, unprotected folders, files over the size limit, files that exist only in OneDrive's cloud, extra data streams attached to a file, an edit that keeps a file's size and sets its old date back, and anything changed before the first copy finished.

A request that changed nothing can go missing in three rare cases: Esc while the copy at the first end is still being made, a window closed after another hook refused the end, and a folder that was protected and unprotected again during the task. In a task from before version 1.0, undo leaves empty folders where they are. After the undo of a renamed folder, the empty folder with the new name stays, because a rename keeps the creation date. So does a folder that was removed by an undo and made again when that was taken back.

## Open questions

- How does the faster checker do on closed cases? The old ones have been opened.
- How do OneDrive folders behave while OneDrive syncs?
- What storage limit suits normal use?
