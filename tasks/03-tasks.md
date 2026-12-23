# 03: Link changes to AI tasks

**Goal:** For each request a person gives an AI tool, know which files changed while the AI worked on it. Claude Code is captured automatically. Any other tool works with a request the user pastes.

**Read first:** `docs/DESIGN.md`, `CONTRIBUTING.md`, `src/revocamen/vault.py`, `src/revocamen/changes.py`

**How it works**

Claude Code starts `python -m revocamen.hook` at the start and end of each turn. That program takes the snapshots itself, so tasks are covered even when the app is closed. There is no server and no folder watcher in this milestone.

Facts about Claude Code's hooks (2.1.356, from its documentation):

- The event arrives as JSON on stdin with `session_id`, `prompt_id`, `cwd` and `hook_event_name`. `UserPromptSubmit` adds `prompt`. `Stop` adds `background_tasks`, a list that is empty when nothing is still running.
- `UserPromptSubmit` holds Claude back until the hook ends. Its default timeout is 30 seconds. It adds whatever the hook prints to Claude's context, and exit code 2 blocks the prompt.
- `UserPromptSubmit` also fires when a background subagent reports back, a scheduled task runs or another session sends a message. The input doesn't say which.
- A turn ends with exactly one of `Stop`, `StopFailure` (an API error) or `Interrupt` (the user pressed Esc). None of them fires if Claude Code is killed or closed. `SessionEnd` has 1.5 seconds unless the hook sets its own timeout.
- With `args`, the program is started directly without a shell.

**Interface**

```python
# src/revocamen/tasks.py
@dataclass(frozen=True)
class Folder:
    path: Path
    excluded: tuple[str, ...]
    max_file_bytes: int | None

@dataclass(frozen=True)
class Task:
    id: int
    tool: str                      # "claude-code" or "pasted"
    requests: tuple[str, ...]      # the first request, then any that came before it had ended
    started_ns: int
    ended_ns: int | None
    ending: Literal["open", "background", "done", "failed", "interrupted", "not seen"]
    overlaps: tuple[int, ...]      # other tasks that were open at the same time
    problems: tuple[str, ...]      # plain words, such as a folder that could not be saved

class Tasks:
    def __init__(self, vault: Vault) -> None: ...
    def protect(self, path: Path, excluded=(), max_file_bytes=None) -> Folder: ...  # takes the first snapshot
    def unprotect(self, path: Path) -> None: ...   # keeps earlier snapshots
    def folders(self) -> list[Folder]: ...
    def start(self, tool: str, request: str, session: str = "", key: str = "") -> int: ...
    def end(self, task_id: int, ending: str) -> None: ...
    def list(self, limit: int = 100) -> list[Task]: ...
    def changes(self, task_id: int) -> dict[Path, ChangeSet]: ...   # per protected folder

# src/revocamen/hook.py         reads one event and calls Tasks; run as a module
# src/revocamen/claude_code.py  add_hooks(settings: Path, command: list[str]) and remove_hooks(settings: Path)
```

**Limits**

- The hook never disturbs Claude: it prints nothing on stdout, always exits 0, and gives up after a time limit of its own that is shorter than the timeout registered for it. Whatever went wrong becomes one of the task's `problems`, or a line in a log without request text, file names or contents.
- The list of tasks lives in the vault's folder, because requests are private.
- A prompt that arrives while the session's task is open, or still has background work, joins that task as a further request. Otherwise it starts a new one. The same event twice changes nothing.
- Every protected folder gets a snapshot at the start and at the end, whatever `cwd` is, because the worst accidents happen outside the project. If one folder fails, the others still count, and the task says so.
- If nothing in a folder changed, use its last snapshot again instead of storing the whole list once more. A person may send a hundred requests a day.
- A task that is never ended is closed as "not seen" when the same session starts again, or after a time you choose. Its changes run up to the next snapshot, and `problems` says that the end is uncertain.
- Tasks that overlap each list the same changes, and `overlaps` shows it. Never guess which one made a change.
- Two hooks may run at the same moment. Neither may lose an event or wait more than a few seconds for the other.
- `add_hooks` changes only our own entries in a settings file, keeps everything else including its order, keeps a copy of the old file, and replaces the file in one step. If the file isn't valid JSON, refuse and leave it alone. Adding twice changes nothing. `remove_hooks` gives back what was there. Tests use invented settings files in `tmp_path`, never the real `~/.claude`.
- Standard library only.

**Done when** the tests cover: a file changed only by a command, one changed by a subagent and one outside `cwd`, each linked to the right task; an edit between two tasks that belongs to neither; a follow-up that joins an open task; background work that finishes later; an interrupted, a failed and a never-ended task; two sessions at once; the hook run as a real process with good, broken and empty input, with the vault missing, and with a folder that can't be read, each time silent and with exit code 0; the hook's time on a folder of 5,000 unchanged files; both functions for the settings file on empty, missing, rich and broken files.

The reviewer then runs it against a real Claude Code session with a separate settings file.
