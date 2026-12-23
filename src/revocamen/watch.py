"""Checks new tasks by itself, one at a time, while the app is open or in the background.

It must never check tasks from before it was started, run beside another check, try the
same task for ever, or end because of an error. It knows nothing about windows: it says
what it found to whoever started it.
"""

import threading
import time
from collections.abc import Callable
from typing import Protocol

from revocamen.jobs import Busy

EVERY = 3.0  # seconds between two looks at the tasks
AGAIN_AFTER = 60.0  # seconds until a task is tried again when the model wasn't ready
MOST_TRIES = 3  # the first, and two more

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


class Watch:
    """Looks for tasks that have ended, in a thread of its own."""

    def __init__(
        self,
        checks: Checks,
        on_found: Callable[[int, int, int], object],
        is_showing: Callable[[int], bool],
        every: float = EVERY,
        again_after: float = AGAIN_AFTER,
    ) -> None:
        """`on_found` gets a task, its number of changes that nobody asked for, and its number
        of deleted or emptied files that the check is unsure about. Never 0 for both. It
        isn't called for a task that the person is looking at, which `is_showing` says.
        Both are called in the watch's own thread."""
        self._checks = checks
        self._on_found = on_found
        self._is_showing = is_showing
        self._every = every
        self._again_after = again_after
        self._since = time.time_ns()
        self._stopping = threading.Event()
        self._job: tuple[int, int, str] | None = None  # its own check: job, task, version
        self._tries: dict[Key, tuple[int, float]] = {}  # how many, and when the next may be
        self._thread = threading.Thread(target=self._run, name="watch", daemon=True)

    def start(self) -> None:
        """Begin. Only tasks that end after this moment count."""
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
        if self._job is not None and not self._finish():
            return
        # Work on files in our own app goes first, and so does a check by the person.
        if not self._checks._choice("check_by_itself") or self._checks._lanes():
            return
        due = [key for key in self._checks._ended_since(self._since) if self._is_due(key)]
        if not due:
            return
        if not self._checks._model_is_ready():
            for key in due:
                self._try_later(key)
            return
        for key in due:
            if self._begin(key):
                return

    def _finish(self) -> bool:
        """Whether its own check has ended. If so, say what it found."""
        assert self._job is not None
        job_id, task_id, version = self._job
        state = self._checks._job_state(job_id)
        if state == "running":
            return False
        self._job = None
        if state == "done" and not self._stopping.is_set():
            not_asked, unsure = self._checks._to_tell(task_id, version)
            if not_asked + unsure > 0 and not self._is_showing(task_id):
                self._on_found(task_id, not_asked, unsure)
        return True

    def _begin(self, key: Key) -> bool:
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
        self._job = (job_id, key[0], version)
        if self._stopping.is_set():
            self._checks._stop_job(job_id)
        return True

    def _is_due(self, key: Key) -> bool:
        tries, when = self._tries.get(key, (0, 0.0))
        return tries < MOST_TRIES and time.monotonic() >= when

    def _try_later(self, key: Key) -> None:
        tries, _ = self._tries.get(key, (0, 0.0))
        self._tries[key] = (tries + 1, time.monotonic() + self._again_after)

    def _never_again(self, key: Key) -> None:
        self._tries[key] = (MOST_TRIES, 0.0)
