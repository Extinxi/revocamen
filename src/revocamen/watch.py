"""Checks new tasks by itself, one at a time, while the app is open or in the background.
Then it catches up on tasks that ended while the app was closed.

It must never check tasks from before the app was first started, run beside another check,
try the same task for ever, or end because of an error. It knows nothing about windows: it
says what it found to whoever started it.
"""

import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from revocamen.jobs import Busy

EVERY = 3.0  # seconds between two looks at the tasks
AGAIN_AFTER = 60.0  # seconds until a task is tried again when the model wasn't ready
MOST_TRIES = 3  # the first, and two more

MOST_MISSED = 20  # tasks that are caught up on after one start
OLDEST_MISSED_NS = 7 * 24 * 3600 * 1_000_000_000
NOTE_EVERY = 60.0  # seconds between two notes of how far it has come
MOST_NOTED = 200  # tasks whose tries are remembered

# What is remembered between two starts.
DONE_UNTIL = "watched_until"  # every task that ended before this moment was dealt with
TRIED = "watch_tries"  # how often a check of a task was begun, by its key as text
UNTOLD = "watch_untold"  # what was found while catching up, and not said yet

Key = tuple[int, str]  # a task and its version


class Checks(Protocol):
    """The part of `Bridge` that is used here. None of it can be called by the page."""

    def _choice(self, name: str) -> bool: ...
    def _lanes(self) -> set[str]: ...
    def _ended_since(self, since_ns: int) -> list[Key]: ...
    def _model_is_ready(self) -> bool: ...
    def _begin_check(self, task_id: int) -> tuple[int, str] | None: ...
    def _job_state(self, job_id: int) -> str: ...
    def _to_tell(self, task_id: int, version: str) -> tuple[int, int]: ...
    def _stop_job(self, job_id: int) -> None: ...
    def _missed(self, since_ns: int, until_ns: int) -> list[Key]: ...
    def _copies_are_done(self) -> bool: ...
    def _recall(self, name: str, default: Any) -> Any: ...
    def _remember(self, name: str, value: Any) -> None: ...


class Watch:
    """Looks for tasks that have ended, in a thread of its own."""

    def __init__(
        self,
        checks: Checks,
        on_found: Callable[[int, int, int], object],
        is_showing: Callable[[int], bool],
        every: float = EVERY,
        again_after: float = AGAIN_AFTER,
        on_caught_up: Callable[[list[int], int, int], object] = lambda *_: None,
    ) -> None:
        """`on_found` gets a task, its number of changes that nobody asked for, and its number
        of deleted or emptied files that the check is unsure about. Never 0 for both. It
        isn't called for a task that the person is looking at, which `is_showing` says.
        `on_caught_up` gets the same once for all tasks that were missed, with a list of
        those that have something to look at. All are called in the watch's own thread."""
        self._checks = checks
        self._on_found = on_found
        self._is_showing = is_showing
        self._every = every
        self._again_after = again_after
        self._on_caught_up = on_caught_up
        self._since = time.time_ns()
        self._stopping = threading.Event()
        self._job: tuple[int, int, str] | None = None  # its own check: job, task, version
        self._tries: dict[Key, tuple[int, float]] = {}  # how many, and when the next may be
        self._missed_since: int | None = None  # None until it has been read
        self._catching_up = True
        self._job_was_missed = False
        self._missed_begun = 0
        self._gave_up = False  # whether a task is left for the next start
        self._noted = 0.0
        self._tried: dict[str, int] = {}
        self._untold: list[list[int]] = []  # task, not asked, unsure
        self._thread = threading.Thread(target=self._run, name="watch", daemon=True)

    def start(self) -> None:
        """Begin. Tasks that end after this moment count as new, and go before those that
        were missed."""
        self._since = time.time_ns()
        self._thread.start()

    def stop(self) -> None:
        """End the thread and the check that it started. Doesn't wait for them, because the
        window's thread calls this. Never touches a check that a person started."""
        self._stopping.set()
        # `_begin` sets the job before it looks at `_stopping`, so one of the two sees it.
        job = self._job
        if job is not None:
            self._checks._stop_job(job[0])

    def _run(self) -> None:
        while not self._stopping.wait(self._every):
            try:
                self._round()
            except Exception:  # noqa: BLE001 - the next round may go well
                pass

    def _round(self) -> None:
        now = time.time_ns()  # before the tasks are listed, so none can end in between
        if self._missed_since is None:
            self._read_notes(now)
        if self._job is not None and not self._finish():
            return
        if not self._checks._choice("check_by_itself"):
            self._note_done_until(now)  # the person doesn't want these checked later either
            return
        # Work on files in our own app goes first, and so does a check by the person.
        if self._checks._lanes():
            return
        keys = [key for key in self._checks._ended_since(self._since) if self._may_try(key)]
        missed = not keys and self._catching_up
        if missed:
            keys = self._still_missed()
        if not keys:
            if self._checks._copies_are_done():
                if missed:
                    self._catching_up = False
                    self._tell_what_was_missed()
                if not self._gave_up:
                    self._note_done_until(now)
            return
        due = [key for key in keys if self._is_due(key)]
        if not due:
            return
        if not self._checks._model_is_ready():
            for key in due:
                self._try_later(key)
                self._gave_up |= not self._may_try(key)
            return
        for key in due:
            if self._begin(key, missed):
                return

    def _read_notes(self, now: int) -> None:
        since = self._checks._recall(DONE_UNTIL, None)
        self._tried = self._checks._recall(TRIED, {})
        self._untold = self._checks._recall(UNTOLD, [])
        if since is None:  # the first start ever, or the first with a version that does this
            since = self._since
            self._checks._remember(DONE_UNTIL, since)
        self._missed_since = max(since, now - OLDEST_MISSED_NS)

    def _still_missed(self) -> list[Key]:
        assert self._missed_since is not None
        if self._missed_begun >= MOST_MISSED:
            return []
        return [
            key
            for key in self._checks._missed(self._missed_since, self._since)
            if self._may_try(key) and self._tried.get(_as_text(key), 0) < MOST_TRIES
        ]

    def _note_done_until(self, now: int) -> None:
        """Remember that nothing from before `now` is left. Not in every round, because a
        task that is listed again after a crash does no harm."""
        if time.monotonic() - self._noted >= NOTE_EVERY or not self._noted:
            self._checks._remember(DONE_UNTIL, now)
            self._noted = time.monotonic()

    def _note_try(self, key: Key, tries: int | None = None) -> None:
        """Remember that a check was begun, so that one which ends the program isn't begun
        again at every start."""
        name = _as_text(key)
        self._tried[name] = self._tried.pop(name, 0) + 1 if tries is None else tries
        while len(self._tried) > MOST_NOTED:
            del self._tried[next(iter(self._tried))]
        self._checks._remember(TRIED, self._tried)

    def _tell_what_was_missed(self) -> None:
        if not self._untold:
            return
        tasks, not_asked, unsure = zip(*self._untold)
        self._untold = []
        self._checks._remember(UNTOLD, [])
        self._on_caught_up(list(tasks), sum(not_asked), sum(unsure))

    def _finish(self) -> bool:
        """Whether its own check has ended. If so, say what it found."""
        assert self._job is not None
        job_id, task_id, version = self._job
        state = self._checks._job_state(job_id)
        if state == "running":
            return False
        self._job = None
        if self._stopping.is_set():
            return True
        if state == "stopped":  # by the person, who doesn't want it at the next start either
            self._note_try((task_id, version), MOST_TRIES)
        if state == "done":
            not_asked, unsure = self._checks._to_tell(task_id, version)
            if not_asked + unsure > 0 and not self._is_showing(task_id):
                if self._job_was_missed:
                    self._untold.append([task_id, not_asked, unsure])
                    self._checks._remember(UNTOLD, self._untold)
                else:
                    self._on_found(task_id, not_asked, unsure)
        return True

    def _begin(self, key: Key, missed: bool) -> bool:
        """Start to check a task. Return whether this round is over."""
        try:
            started = self._checks._begin_check(key[0])
        except Busy:
            return True  # the person was a moment faster, and this task keeps its turn
        except Exception:  # noqa: BLE001 - one bad task must not keep the others waiting
            self._try_later(key)
            return False
        self._never_again(key)
        if started is None:
            return False  # nothing changed in it
        job_id, version = started
        self._never_again((key[0], version))  # it may have changed since it was listed
        self._job_was_missed = missed
        self._missed_begun += missed
        self._job = (job_id, key[0], version)
        self._note_try((key[0], version))
        if self._stopping.is_set():
            self._checks._stop_job(job_id)
        return True

    def _may_try(self, key: Key) -> bool:
        return self._tries.get(key, (0, 0.0))[0] < MOST_TRIES

    def _is_due(self, key: Key) -> bool:
        return time.monotonic() >= self._tries.get(key, (0, 0.0))[1]

    def _try_later(self, key: Key) -> None:
        tries, _ = self._tries.get(key, (0, 0.0))
        self._tries[key] = (tries + 1, time.monotonic() + self._again_after)

    def _never_again(self, key: Key) -> None:
        self._tries[key] = (MOST_TRIES, 0.0)


def _as_text(key: Key) -> str:
    return f"{key[0]}:{key[1]}"
