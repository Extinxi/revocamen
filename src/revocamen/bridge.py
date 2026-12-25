"""The only functions that the app window can call.

It must never act on a path that came from the page, show a folder that couldn't be
compared as one without changes, or let an error through. Every public method returns
plain JSON: {"ok": true, "data": ...} or {"ok": false, "message": "..."}.

The page names things by id. Ids of tasks and restores come from the lists. A change is
"folder:number" and is only valid together with the `version` of its task, which names
the snapshots it was worked out from. A plan gets a token, and only what is in a plan
that Python made can be carried out.
"""

import functools
import hashlib
import os
import sqlite3
import threading
import time
import webbrowser
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from revocamen import __version__, claude_code, startup, storage
from revocamen.asked import assignment, looks_automatic
from revocamen.changes import Change, ChangeSet, folders_above, path_key
from revocamen.check import LOST, NO_ANSWER, NO_MODEL, Finding, Model, Progress, check
from revocamen.describe import EMPTIED, Description, describe
from revocamen.hook import TOOL
from revocamen.jobs import Busy, Job, Jobs
from revocamen.memory import Memory
from revocamen.restore import Plan, Step, apply, bring_back, plan
from revocamen.scan import long_path, plain_path, real_path
from revocamen.sessions import Work, earlier, from_elsewhere, read_work
from revocamen.tasks import (
    AT_END,
    COMMAND_FROM_BEFORE,
    PASTED,
    UNFINISHED,
    Folder,
    Task,
    Tasks,
)
from revocamen.vault import Vault, VaultError
from revocamen.watch import DONE_UNTIL, OLDEST_MISSED_NS, TRIED

# Goes up when the checker changes so much that its earlier answers mislead.
METHOD = 2
METHOD_USED = "check_method"

MOST_TASKS = 200
MOST_FACTS = 40  # changes described in one call
DEFAULT_LIMIT = 500 * 1024 * 1024  # larger files are left out unless the person says so

# What the person can choose, and what counts until they do. Kept in `memory`.
CHOICES = {"check_by_itself": True, "notify": True, "stay_open": True}
LOOKS = ("windows", "light", "dark")  # the first follows what Windows is set to
PROJECT = "https://github.com/Extinxi/revocamen"
WITH_WINDOWS = "start_with_windows"  # a choice too, but Windows itself keeps it

GUIDE = Path(__file__).with_name("guide.html")  # only there in the installed program

TURN_SECONDS = 30.0  # for a person who was told that another task is being checked
NOTHING_JUDGED = (NO_MODEL, NO_ANSWER, LOST)
MOST_WATCHED = 50  # the newest tasks, which are looked at every few seconds
MOST_LOOKED_BACK = 500  # the newest tasks, among which missed ones are looked for
# After this long, copies that a task still waits for were cut off and won't come.
COPYING_NS = 10 * 60 * 1_000_000_000

OLD_PAGE = "This task has changed since the page was opened. Open it again."
NOT_FOUND = "That isn't here any more. Open the page again."
WRONG_INPUT = "The window sent something that can't be used."
STILL_RUNNING = "This task has not ended yet, so it can't be undone."
YOUR_OWN_FILES = (
    "Files and folders that you made or changed yourself while the task ran look like the "
    "task's own. "
    "Check the list before you undo."
)


class _Refused(Exception):
    """The page asked for something that can't be done. The message is safe to show."""


@dataclass(frozen=True)
class _Folder:
    """What a task did in one folder."""

    path: Path
    before: int | None
    after: int | None
    found: ChangeSet


@dataclass(frozen=True)
class _Opened:
    task: Task
    version: str
    folders: list[_Folder]

    def changes(self) -> list[tuple[str, _Folder, Change]]:
        return [
            (f"{n}:{m}", folder, change)
            for n, folder in enumerate(self.folders)
            for m, change in enumerate(folder.found.changes)
        ]


@dataclass(frozen=True)
class _Undo:
    """A plan that was shown to the person: one per folder, and where it came from."""

    task_id: int | None
    plans: list[Plan]
    # When the task ended, 0 if nobody saw it, or None for an undo that is taken back.
    ended_ns: int | None = None

    def steps(self) -> list[tuple[str, int, Step]]:
        return [
            (f"{n}:{m}", n, step)
            for n, one in enumerate(self.plans)
            for m, step in enumerate(one.steps)
        ]


def _safe(method: Callable[..., Any]) -> Callable[..., dict[str, Any]]:
    """Turn what a method returns or raises into an answer for the page."""

    @functools.wraps(method)
    def call(self: "Bridge", *arguments: Any) -> dict[str, Any]:
        try:
            return {"ok": True, "data": method(self, *arguments)}
        except Exception as error:  # noqa: BLE001 - the page must always get an answer
            return {"ok": False, "message": explain(error)}

    return call


def explain(error: Exception) -> str:
    """Plain words for an error. Nothing from the system is quoted."""
    if isinstance(error, (_Refused, Busy, VaultError, claude_code.SettingsError)):
        return str(error)
    if isinstance(error, sqlite3.Error):
        return "The app's lists could not be read. Close other copies of Revocamen and try again."
    if isinstance(error, FileNotFoundError):
        return "A file or folder that is needed isn't there any more."
    if isinstance(error, PermissionError):
        return "You don't have permission, or another program is using a file."
    if isinstance(error, OSError):
        return f"The disk or a folder could not be used (error {error.errno})."
    if isinstance(error, (TypeError, ValueError, KeyError)):
        return WRONG_INPUT
    return f"Something went wrong ({type(error).__name__}). Nothing more was done."


class Bridge:
    """pywebview offers every public name here to the page, so all others start with _."""

    def __init__(
        self,
        vault: Vault,
        settings: Path,
        pick_folder: Callable[[], str | None],
        suggested: Sequence[Path] = (),
        model: Callable[[], Model] = Model,
    ) -> None:
        """`settings` is Claude Code's settings file. `pick_folder` lets the person choose
        a folder and returns its path. `suggested` holds folders to offer at first start.
        `model` makes a new connection to the local model."""
        self._vault = vault
        self._tasks = Tasks(vault)
        self._memory = Memory(vault)
        self._settings = settings
        self._logs = settings.parent / "projects"  # where Claude Code keeps its own
        self._pick_folder = pick_folder
        self._suggested = list(suggested)
        self._model = model
        self._jobs = Jobs(explain)
        self._lock = threading.Lock()
        self._picked: dict[str, Path] = {}
        self._undos: dict[str, _Undo] = {}
        self._clean_ups: dict[str, storage.CleanUp] = {}
        self._checking: dict[int, int] = {}  # the task that each check is about, by job
        self._on_page: int | None = None  # the task that the page shows
        self._my_turn: float | None = None  # until then, automatic checks let the person go first
        self._end_pasted()
        self._forget_old_answers()

    def _end_pasted(self) -> None:
        """End what was still open from "Paste a request", which version 1.1.0 removed.

        Nothing else can end such a task now. It is closed like any other whose end was not
        seen: nothing is copied, and its changes run up to the next copy.
        """
        with suppress(VaultError, sqlite3.Error):  # it is tried again at the next start
            for task in self._tasks.list(MOST_TASKS):
                if task.tool == PASTED and task.ending == "open":
                    self._tasks.end(task.id, "not seen")

    def _forget_old_answers(self) -> None:
        """Drop what an older checker said, so that its false alarms don't stay in the list.

        The tasks of the last week are then checked again like ones that were missed.
        """
        with suppress(VaultError, sqlite3.Error):  # it is tried again at the next start
            if self._memory.choice(METHOD_USED, 1) == METHOD:
                return
            if self._memory.forget_answers():
                self._memory.choose(DONE_UNTIL, time.time_ns() - OLDEST_MISSED_NS)
                self._memory.choose(TRIED, {})
            self._memory.choose(METHOD_USED, METHOD)

    # --- Start and settings

    @_safe
    def overview(self) -> dict[str, Any]:
        """What the first page and the settings need. Fast, except for the model."""
        folders = self._tasks.folders()
        return {
            "folders": [self._folder(folder) for folder in folders],
            "suggested": [
                {"pick": self._remember_pick(path), "path": str(path)}
                for path in self._suggested
                if path.is_dir() and not _overlaps(path, folders)
            ],
            "claude": self._claude(),
            "welcome_done": bool(self._memory.choice("welcome_done", False)),
            "running": [self._job(job) for job in self._jobs.running()],
        }

    @_safe
    def finish_welcome(self) -> None:
        self._memory.choose("welcome_done", True)

    @_safe
    def choices(self) -> dict[str, bool | None]:
        """What the person chose about working in the background. None stands for what
        isn't possible in this copy of the program."""
        with_windows = startup.is_on() if startup.available() else None
        return {name: self._choice(name) for name in CHOICES} | {WITH_WINDOWS: with_windows}

    @_safe
    def choose(self, name: str, value: bool) -> None:
        """Turn one of `choices` on or off."""
        name = _text(name)
        if not isinstance(value, bool):
            raise _Refused(WRONG_INPUT)
        if name in CHOICES:
            self._memory.choose(name, value)
        elif name != WITH_WINDOWS:
            raise _Refused(WRONG_INPUT)
        elif not startup.available():
            raise _Refused("Only the installed program can start with Windows.")
        elif value:
            startup.turn_on()
        else:
            startup.turn_off()

    @_safe
    def look(self) -> str:
        """Whether the window is light, dark or follows Windows."""
        look = self._memory.choice("look")
        return look if look in LOOKS else LOOKS[0]

    @_safe
    def choose_look(self, look: str) -> None:
        """Keep one of LOOKS. The page shows it by itself."""
        if _text(look) not in LOOKS:
            raise _Refused(WRONG_INPUT)
        self._memory.choose("look", look)

    @_safe
    def version(self) -> dict[str, Any]:
        """The version, and whether there is a guide to open."""
        return {"version": __version__, "guide": GUIDE.is_file()}

    @_safe
    def open_guide(self) -> None:
        """Open the guide in the person's browser."""
        if not GUIDE.is_file():
            raise _Refused("The guide isn't here. Only the installed program has it.")
        os.startfile(GUIDE)

    @_safe
    def open_project(self) -> None:
        """Open the project's page in the person's browser. The app itself stays offline."""
        webbrowser.open(PROJECT)

    @_safe
    def visible_task(self, task_id: int | None) -> dict[str, Any] | None:
        """Take note of the task that the page shows now, or None for another page.

        Returns how far that task is, without comparing any files, so that the page can
        ask every few seconds. `checking` is the job that checks it right now."""
        # Set first, so that two calls right after each other end in the right order.
        self._on_page = None if task_id is None else _number(task_id)
        if task_id is None:
            return None
        task = self._find_task(task_id)
        version = _version(self._tasks.snapshots(task.id))
        running = [job.id for job in self._jobs.running() if self._checking.get(job.id) == task.id]
        return {
            "version": version,
            "settled": _settled(task),
            "checked": self._memory.answers(task.id, version) is not None,
            "checking": running[0] if running else None,
        }

    @_safe
    def model_ready(self) -> bool:
        """Whether the local model can be used. Can take some seconds."""
        return self._model().ready()

    @_safe
    def pick(self) -> dict[str, str] | None:
        """Let the person choose a folder in Windows' own window."""
        chosen = self._pick_folder()
        if not chosen:
            return None
        return {"pick": self._remember_pick(Path(chosen)), "path": chosen}

    @_safe
    def protect(self, pick: str, leave_out: list[str]) -> int:
        """Start to protect a folder that was picked. `leave_out` holds paths in it."""
        path = self._picked.get(_text(pick))
        if path is None:
            raise _Refused(NOT_FOUND)
        excluded = [_inner_path(name) for name in _list(leave_out)]

        def work(job: Job) -> dict[str, Any]:
            job.step("Making the first copy. This can take some minutes.")
            return self._folder(self._tasks.protect(path, excluded, DEFAULT_LIMIT))

        return self._jobs.start("protect", "files", work, can_stop=False)

    @_safe
    def leave_out(self, folder_id: str, names: list[str]) -> int:
        """Set what is left out of a protected folder, as paths in it, and save it again."""
        folder = self._find_folder(folder_id)
        excluded = [_inner_path(name) for name in _list(names)]

        def work(job: Job) -> dict[str, Any]:
            job.step("Saving the folder with the new choice")
            return self._folder(
                self._tasks.protect(folder.path, excluded, folder.max_file_bytes)
            )

        return self._jobs.start("leave_out", "files", work, can_stop=False)

    @_safe
    def unprotect(self, folder_id: str) -> None:
        """Take no more copies of a folder. The copies that exist stay."""
        self._tasks.unprotect(self._find_folder(folder_id).path)

    @_safe
    def bring_back(self, folder_id: str) -> int:
        """Make a protected folder that is gone again, from its newest copy."""
        folder = self._find_folder(folder_id)
        if os.path.lexists(folder.path):
            raise _Refused("That folder is still there.")
        key = path_key(str(folder.path))
        copies = [n for n, root, *_ in self._vault.snapshots() if path_key(str(root)) == key]
        if not copies:
            raise _Refused("There is no copy of that folder.")

        def work(job: Job) -> dict[str, Any]:
            job.step("Putting the folder back")
            report = bring_back(self._vault, copies[-1])
            return {"files": [_result(folder.path, r) for r in report.results], "undo": None}

        return self._jobs.start("bring_back", "files", work, can_stop=False)

    @_safe
    def claude_preview(self) -> dict[str, Any]:
        """What connecting would add, and to which file."""
        return {
            "file": str(self._settings),
            "command": claude_code.hook_command(self._vault.folder),
        }

    @_safe
    def connect_claude(self) -> dict[str, Any]:
        claude_code.add_hooks(self._settings, claude_code.hook_command(self._vault.folder))
        return self._claude()

    @_safe
    def disconnect_claude(self) -> dict[str, Any]:
        claude_code.remove_hooks(self._settings)
        return self._claude()

    # --- Tasks

    @_safe
    def tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        """The newest tasks. `changes` is None until `count` or `task` has found out."""
        found = []
        for task in self._tasks.list(max(1, min(_number(limit), MOST_TASKS))):
            version = _version(self._tasks.snapshots(task.id))
            answers = self._memory.answers(task.id, version)
            found.append(
                self._task(task)
                | {
                    "version": version,
                    "settled": _settled(task),
                    "changes": self._memory.count(task.id, version),
                    "not_asked": _count(answers, "not_asked"),
                    "unsure": _count(answers, "unsure"),
                    "aside": _count(answers, "aside"),
                }
            )
        return found

    @_safe
    def count(self, task_id: int) -> int | None:
        """The number of changes in a task, or None if a folder couldn't be compared."""
        return self._count_changes(self._open(task_id))

    @_safe
    def task(self, task_id: int) -> dict[str, Any]:
        """Everything about a task but the contents of its files."""
        opened = self._open(task_id)
        self._count_changes(opened)
        answers = self._memory.answers(opened.task.id, opened.version)
        checked = answers is not None
        if answers is None:
            light = [_light(change) for _, _, change in opened.changes()]
            answers = check(_request(opened.task), light, None)
        changes = [
            {
                "id": change_id,
                "folder": opened.folders.index(folder),
                "kind": change.kind,
                "path": change.path,
                "old_path": change.old_path,
                "label": finding.label,
                # Nobody has asked the model yet, so there is nothing to say about it.
                "reason": finding.reason if checked else finding.reason.replace(NO_MODEL, "").strip(),
                "source": finding.source,
                "on_top": finding.on_top,
            }
            for (change_id, folder, change), finding in zip(
                opened.changes(), answers, strict=True
            )
        ]
        return self._task(opened.task) | {
            "version": opened.version,
            "settled": _settled(opened.task),
            "checked": checked,
            "folders": [
                {
                    "path": str(folder.path),
                    "unknown": [
                        {"path": path, "reason": reason}
                        for path, reason in folder.found.unknown.items()
                    ],
                }
                for folder in opened.folders
            ],
            "changes": changes,
        }

    @_safe
    def facts(self, task_id: int, version: str, change_ids: list[str]) -> dict[str, Any]:
        """What is in some changes: short facts, and lines that were removed and added."""
        opened = self._open(task_id, version)
        found: dict[str, Any] = {}
        for change_id, _, change in _chosen(opened.changes(), change_ids)[:MOST_FACTS]:
            description = describe(self._vault, change)
            found[change_id] = {"facts": description.facts, "excerpt": description.excerpt}
        return found

    @_safe
    def check(self, task_id: int) -> int:
        """Start to ask the local model about a task."""
        opened = self._open(task_id)
        try:
            job_id = self._start_check(opened)
        except Busy:
            self._my_turn = time.monotonic() + TURN_SECONDS
            raise _Refused("Another task is being checked. Try again in a moment.") from None
        self._my_turn = None
        return job_id

    def _start_check(self, opened: _Opened) -> int:
        if opened.task.ended_ns is None and opened.task.ending != "not seen":
            raise _Refused("This task has not ended yet. Check it when it is done.")

        def work(job: Job) -> dict[str, Any]:
            changes = [change for _, _, change in opened.changes()]
            descriptions: list[Description] = []
            for number, change in enumerate(changes):
                if number % 20 == 0:
                    job.step("Reading the changes", number, len(changes))
                descriptions.append(describe(self._vault, change))
            model = self._model()
            job.on_stop = model.cancel

            def say(progress: Progress) -> None:
                job.step(progress.message, progress.done, progress.total)

            job.step("Asking the local model")
            if not model.ready():
                raise _Refused("The local model isn't there. Start Ollama and try again.")
            own = self._own_work(opened.task)
            findings = check(
                _request(opened.task, own.added if own else ()),
                descriptions,
                model,
                say,
                earlier=self._earlier(opened.task),
                elsewhere=self._elsewhere(opened, own),
            )
            # Without a single answer, the task must stay unchecked and keep earlier answers.
            judged = [finding for finding in findings if finding.label != "aside"]
            if judged and all(any(t in f.reason for t in NOTHING_JUDGED) for f in judged):
                raise _Refused("The local model gave no answer. Try again later.")
            self._memory.save_answers(opened.task.id, opened.version, findings)
            return {"task": opened.task.id}

        job_id = self._jobs.start("check", "check", work)
        self._checking[job_id] = opened.task.id
        return job_id

    def _own_work(self, task: Task) -> Work | None:
        """What Claude Code's log says about a task, or None if that isn't known."""
        session, keys = self._tasks.session(task.id)
        if task.tool != TOOL or not keys:
            return None
        until = task.ended_ns or time.time_ns()
        own = read_work(self._logs, session, task.started_ns, until, keys)
        if own is not None and (task.ended_ns is None or COMMAND_FROM_BEFORE in task.problems):
            own.anything = True  # its log can't show everything that it did
        return own

    def _elsewhere(self, opened: _Opened, own: Work | None) -> list[str]:
        """For each change, why it isn't from this task, or ""."""
        task = opened.task
        until = task.ended_ns or time.time_ns()
        session, _ = self._tasks.session(task.id)
        others = []
        if own is not None:
            for name in {self._tasks.session(other)[0] for other in task.overlaps} - {session}:
                if work := read_work(self._logs, name, task.started_ns, until):
                    others.append(work)
        changes = [(folder.path, change) for _, folder, change in opened.changes()]
        return from_elsewhere(changes, own, others)

    def _earlier(self, task: Task) -> str:
        session, keys = self._tasks.session(task.id)
        if task.tool != TOOL or not keys:
            return ""
        return earlier(self._logs, session, keys[0], _request(task))

    # --- Undo

    @_safe
    def plan_undo(self, task_id: int, version: str, change_ids: list[str]) -> dict[str, Any]:
        """Work out what undoing these changes would do. Nothing happens yet."""
        opened = self._open(task_id, version)
        if opened.task.ended_ns is None and opened.task.ending != "not seen":
            raise _Refused(STILL_RUNNING)
        chosen = _chosen(opened.changes(), change_ids)
        if not chosen:
            raise _Refused("Tick at least one change first.")
        plans = []
        for folder in opened.folders:
            changes = [change for _, its_folder, change in chosen if its_folder is folder]
            if changes:
                assert folder.before is not None and folder.after is not None
                paths = {p for change in changes for p in (change.path, change.old_path) if p}
                plans.append(plan(self._vault, folder.before, folder.after, paths))
        return self._show(_Undo(opened.task.id, plans, opened.task.ended_ns or 0))

    @_safe
    def plan_undo_restore(self, restore_id: int) -> dict[str, Any]:
        """Work out what taking back an earlier undo would do."""
        for restore in self._memory.restores():
            if restore.id == _number(restore_id):
                one = plan(self._vault, restore.before_id, restore.after_id)
                return self._show(_Undo(restore.task_id, [one]))
        raise _Refused(NOT_FOUND)

    @_safe
    def undo(self, token: str, yes: list[str]) -> int:
        """Carry out a plan that was shown. `yes` holds the conflicts that the person said
        yes to, one by one. A plan can be used once."""
        agreed = {_text(step_id) for step_id in _list(yes)}
        with self._lock:
            undo = self._undos.get(_text(token))
            if undo is None:
                raise _Refused("That plan has been used or is too old. Make a new one.")
            conflicts = {i for i, _, step in undo.steps() if step.state == "conflict"}
            if not agreed <= conflicts:
                raise _Refused(WRONG_INPUT)
            job_id = self._jobs.start(
                "undo", "files", lambda job: self._carry_out(job, undo, agreed), can_stop=False
            )
            del self._undos[token]  # only once the job has really started
            return job_id

    @_safe
    def restores(self) -> list[dict[str, Any]]:
        """Earlier undos that can be taken back, newest first."""
        folders = {n: str(root) for n, root, *_ in self._vault.snapshots()}
        return [
            {
                "id": restore.id,
                "task": restore.task_id,
                "folder": folders[restore.before_id],
                "done_ms": restore.done_ns // 1_000_000,
            }
            for restore in self._memory.restores()
            if restore.before_id in folders and restore.after_id in folders
        ]

    # --- Storage

    @_safe
    def storage_used(self) -> dict[str, Any]:
        snapshots = self._vault.snapshots()
        return {
            "bytes": self._vault.size(),
            "copies": len(snapshots),
            "oldest_ms": min((ns for *_, ns, _ in snapshots), default=0) // 1_000_000,
            "place": str(self._vault.folder),
        }

    @_safe
    def plan_clean_up(self, before_ms: int) -> dict[str, Any]:
        """Work out what removing copies from before a moment would do."""
        found = storage.plan_clean_up(self._vault, self._tasks, _number(before_ms) * 1_000_000)
        token = uuid4().hex
        self._clean_ups = {token: found}
        return {
            "token": token,
            "copies": len(found.snapshots),
            "frees": found.frees,
            "kept": found.kept,
            "newest_ms": None if found.newest_ns is None else found.newest_ns // 1_000_000,
        }

    @_safe
    def clean_up(self, token: str) -> int:
        """Remove for good what the plan showed."""
        found = self._clean_ups.pop(_text(token), None)
        if found is None:
            raise _Refused("That plan has been used or is too old. Make a new one.")

        def work(job: Job) -> dict[str, Any]:
            job.step("Removing old copies")
            freed = storage.clean_up(
                self._vault, self._tasks, found, lambda b: job.step("Removing old copies", b)
            )
            return {"freed": freed}

        return self._jobs.start("clean_up", "files", work)

    # --- Jobs

    @_safe
    def job(self, job_id: int) -> dict[str, Any]:
        job = self._jobs.get(_number(job_id))
        if job is None:
            raise _Refused(NOT_FOUND)
        return self._job(job)

    @_safe
    def stop(self, job_id: int) -> bool:
        """Ask a job to stop. Return whether it can."""
        return self._jobs.stop(_number(job_id))

    # --- Not for the page

    def _may_close(self) -> bool:
        """Whether the window may close now. Not during work that can't be cut off."""
        return all(job.can_stop for job in self._jobs.running())

    def _stop_all(self) -> None:
        for job in self._jobs.running():
            self._jobs.stop(job.id)

    def _choice(self, name: str) -> bool:
        return bool(self._memory.choice(name, CHOICES[name]))

    def _first_time(self, name: str) -> bool:
        """Whether this is asked for the first time ever. Remembers that it was."""
        if self._memory.choice(name, False):
            return False
        self._memory.choose(name, True)
        return True

    def _lanes(self) -> set[str]:
        """The kinds of work that are running, or that the person waits to start."""
        lanes = {job.lane for job in self._jobs.running()}
        if self._my_turn is not None:
            if "check" in lanes:
                self._my_turn = time.monotonic() + TURN_SECONDS
            elif time.monotonic() < self._my_turn:
                lanes.add("check")
        return lanes

    def _job_state(self, job_id: int) -> str:
        job = self._jobs.get(job_id)
        return "failed" if job is None else job.state

    def _stop_job(self, job_id: int) -> None:
        self._jobs.stop(job_id)

    def _model_is_ready(self) -> bool:
        return self._model().ready()

    def _ended_since(self, since_ns: int) -> list[tuple[int, str]]:
        """The tasks that ended after a moment and aren't checked, with their versions. The
        one that ended first comes first. Not those whose end wasn't seen, or whose copies
        are still being made."""
        found = []
        for task in self._tasks.list(MOST_WATCHED):
            if task.ended_ns is None or task.ended_ns <= since_ns or not _settled(task):
                continue
            version = _version(self._tasks.snapshots(task.id))
            if self._memory.answers(task.id, version) is None:
                found.append((task.ended_ns, task.id, version))
        return [(task_id, version) for _, task_id, version in sorted(found)]

    def _missed(self, since_ns: int, until_ns: int) -> list[tuple[int, str]]:
        """The tasks from Claude Code that ended between two moments and aren't checked, with
        their versions, newest first. Not those that look automatic, or whose copies are
        still being made."""
        found = []
        for task in self._tasks.list(MOST_LOOKED_BACK):
            if task.ended_ns is None or not since_ns < task.ended_ns <= until_ns:
                continue
            if task.tool != TOOL or _looks_automatic(task) or not _settled(task):
                continue
            version = _version(self._tasks.snapshots(task.id))
            if self._memory.answers(task.id, version) is None:
                found.append((task.ended_ns, task.id, version))
        return [(task_id, version) for _, task_id, version in sorted(found, reverse=True)]

    def _copies_are_done(self) -> bool:
        """Whether no task has ended whose copies are still being made."""
        return all(
            task.ended_ns is None or _settled(task) for task in self._tasks.list(MOST_WATCHED)
        )

    def _recall(self, name: str, default: Any) -> Any:
        return self._memory.choice(name, default)

    def _remember(self, name: str, value: Any) -> None:
        self._memory.choose(name, value)

    def _begin_check(self, task_id: int) -> tuple[int, str] | None:
        """Start a check that nobody asked for. Returns the job and the version it is about,
        or None if nothing changed. Raises Busy if another check is running."""
        opened = self._open(task_id)
        self._count_changes(opened)
        if not opened.changes():
            return None
        return self._start_check(opened), opened.version

    def _to_tell(self, task_id: int, version: str) -> tuple[int, int]:
        """What a person must hear about after a check: the number of changes nobody asked
        for, and of files that were deleted or emptied where the check is unsure."""
        answers = self._memory.answers(task_id, version)
        if answers is None:
            return 0, 0
        changes = [change for _, _, change in self._open(task_id, version).changes()]
        lost = sum(
            finding.label == "unsure" and (change.kind == "deleted" or _emptied(change))
            for change, finding in zip(changes, answers, strict=True)
        )
        return _count(answers, "not_asked") or 0, lost

    def _job(self, job: Job) -> dict[str, Any]:
        state = job.state  # read first: once it isn't "running", the rest stays as it is
        return {
            "id": job.id,
            "name": job.name,
            "state": state,
            "message": job.message,
            "done": job.done,
            "total": job.total,
            "can_stop": job.can_stop,
            "result": job.result if state == "done" else None,
        }

    def _claude(self) -> dict[str, Any]:
        """Whether Claude Code is connected to this vault, and if the file can be read."""
        wanted = claude_code.hook_command(self._vault.folder)
        try:
            state = claude_code.connected(self._settings, wanted)
        except (claude_code.SettingsError, OSError) as error:
            return {"connected": False, "problem": explain(error)}
        return {"connected": state, "problem": ""}

    def _folder(self, folder: Folder) -> dict[str, Any]:
        return {
            "id": _folder_id(folder.path),
            "path": str(folder.path),
            "left_out": list(folder.excluded),
            "largest": folder.max_file_bytes,
            "there": folder.path.is_dir(),
        }

    def _find_folder(self, folder_id: str) -> Folder:
        for folder in self._tasks.folders():
            if _folder_id(folder.path) == _text(folder_id):
                return folder
        raise _Refused(NOT_FOUND)

    def _remember_pick(self, path: Path) -> str:
        token = uuid4().hex
        self._picked[token] = path
        return token

    def _find_task(self, task_id: int) -> Task:
        found = self._tasks.list(only=_number(task_id))
        if not found:
            raise _Refused(NOT_FOUND)
        return found[0]

    def _open(self, task_id: int, version: str | None = None) -> _Opened:
        task = self._find_task(task_id)
        # Read before and after, so that the changes belong to this version for sure.
        for _ in range(3):
            pairs = self._tasks.snapshots(task.id)
            found = self._tasks.changes(task.id)
            if self._tasks.snapshots(task.id) == pairs:
                break
        else:
            raise _Refused("This task is changing right now. Try again.")
        now = _version(pairs)
        if version is not None and _text(version) != now:
            raise _Refused(OLD_PAGE)
        folders = [_Folder(path, *pairs[path], found[path]) for path in pairs]
        return _Opened(task, now, folders)

    def _count_changes(self, opened: _Opened) -> int | None:
        if any("" in folder.found.unknown for folder in opened.folders):
            return None
        number = len(opened.changes())
        self._memory.save_count(opened.task.id, opened.version, number)
        return number

    def _task(self, task: Task) -> dict[str, Any]:
        return {
            "id": task.id,
            "tool": task.tool,
            "requests": list(task.requests),
            "automatic": _looks_automatic(task),
            "started_ms": task.started_ns // 1_000_000,
            "ended_ms": None if task.ended_ns is None else task.ended_ns // 1_000_000,
            "ending": task.ending,
            "overlaps": list(task.overlaps),
            "problems": list(task.problems),
        }

    def _show(self, undo: _Undo) -> dict[str, Any]:
        token = uuid4().hex
        with self._lock:
            self._undos[token] = undo
            while len(self._undos) > 20:
                del self._undos[next(iter(self._undos))]
        return {
            "token": token,
            "warning": YOUR_OWN_FILES,
            "folders": [_shown(one.root) for one in undo.plans],
            "steps": [
                {
                    "id": step_id,
                    "folder": number,
                    "path": step.path,
                    "action": step.action,
                    "state": step.state,
                    "reason": step.reason,
                }
                for step_id, number, step in undo.steps()
            ],
        }

    def _carry_out(self, job: Job, undo: _Undo, agreed: set[str]) -> dict[str, Any]:
        files: list[dict[str, str]] = []
        folders: list[str] = []
        taken_back: list[int] = []
        problems: list[str] = []
        for number, one in enumerate(undo.plans):
            job.step("Putting files back", number, len(undo.plans))
            overwrite = [step.path for i, n, step in undo.steps() if n == number and i in agreed]
            try:
                report = apply(self._vault, one, overwrite, made_until=undo.ended_ns)
            except (VaultError, OSError, sqlite3.Error) as error:
                # Nothing in this folder was touched. The others must still be reported.
                problems.append(f"{_shown(one.root)}: {explain(error)}")
                continue
            files += [_result(one.root, result) for result in report.results]
            folders += report.folders
            if report.finished is not None:
                try:
                    taken_back.append(
                        self._memory.add_restore(
                            undo.task_id, report.restore_point, report.finished
                        )
                    )
                except sqlite3.Error:
                    problems.append(f"{_shown(one.root)}: this undo can't be taken back from the app.")
            else:
                problems.append(f"{_shown(one.root)}: this undo can't be taken back from the app.")
        return {
            "files": files,
            "folders": folders,
            "problems": problems,
            "restores": taken_back,
        }


def _result(root: Path, result: Any) -> dict[str, str]:
    return {
        "folder": _shown(root),
        "path": result.path,
        "status": result.status,
        "reason": result.reason,
    }


def _shown(path: Path) -> str:
    """A path as people know it, without the prefix that Windows needs for long ones."""
    return plain_path(str(path))


def _version(pairs: dict[Path, tuple[int | None, int | None]]) -> str:
    """Names the snapshots that a task's changes are worked out from."""
    return ",".join(f"{before or '-'}/{after or '-'}" for before, after in pairs.values())


def _looks_automatic(task: Task) -> bool:
    return all(looks_automatic(request) for request in task.requests)


def _settled(task: Task) -> bool:
    """Whether a task has ended and the copies at its end are finished. Until then, its
    changes aren't known, and looking at them would say that something went wrong."""
    if task.ended_ns is None:
        return task.ending == "not seen"
    if time.time_ns() - task.ended_ns > COPYING_NS:
        return True
    return not any(problem.endswith(f"{AT_END} {UNFINISHED}") for problem in task.problems)


def _light(change: Change) -> Description:
    """Enough for the rules, without reading any content."""
    facts = (EMPTIED,) if _emptied(change) else ()
    return Description(change.path, change.kind, facts, "", change.old_path)


def _emptied(change: Change) -> bool:
    return change.kind == "edited" and change.after is not None and change.after.size == 0


def _request(task: Task, added: Sequence[str] = ()) -> str:
    """Everything the person asked for, also in messages while Claude was working."""
    known = "\n".join(task.requests)
    return assignment([*task.requests, *(text for text in added if text not in known)])


def _count(answers: list[Finding] | None, label: str) -> int | None:
    return None if answers is None else sum(finding.label == label for finding in answers)


def _chosen(
    changes: list[tuple[str, _Folder, Change]], change_ids: Any
) -> list[tuple[str, _Folder, Change]]:
    wanted = {_text(change_id) for change_id in _list(change_ids)}
    found = [item for item in changes if item[0] in wanted]
    if len(found) != len(wanted):
        raise _Refused(WRONG_INPUT)
    return found


def _folder_id(path: Path) -> str:
    return hashlib.sha256(os.fsencode(path_key(str(path)))).hexdigest()[:16]


def _overlaps(path: Path, folders: Sequence[Folder]) -> bool:
    """Whether a folder is protected already, or can't be because it lies in or around one
    that is. `Tasks.protect` has the last word: this only decides what is offered."""
    try:
        key = path_key(long_path(plain_path(real_path(path))))
    except OSError:
        return True
    theirs = [path_key(long_path(folder.path)) for folder in folders]
    return any(
        key == other or key in folders_above(other) or other in folders_above(key)
        for other in theirs
    )


def _inner_path(name: Any) -> str:
    """A path to leave out, which must lie inside the folder."""
    parts = _text(name).strip().replace("\\", "/").strip("/").split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise _Refused("What to leave out must be a file or folder inside the folder.")
    return "/".join(parts)


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise _Refused(WRONG_INPUT)
    return value


def _number(value: Any) -> int:
    # JavaScript has one kind of number, so 5 can arrive as 5.0.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise _Refused(WRONG_INPUT)
    return int(value)


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise _Refused(WRONG_INPUT)
    return value
