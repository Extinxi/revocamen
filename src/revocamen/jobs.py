"""Runs the app's slow work in the background, one job of each kind at a time.

It must never lose the outcome of a job, or let the window close during a restore without
a warning.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

LANES = ("files", "check")  # a check may run beside work on files, but not two of a kind


class Busy(Exception):
    """Something else of the same kind is running. The message is safe to show."""


class Stopped(Exception):
    """The person asked this job to stop."""


@dataclass
class Job:
    """One piece of work. Only the thread that runs it changes it, except `stop`."""

    id: int
    name: str
    lane: str
    can_stop: bool  # False for a restore, which must not be cut off halfway
    state: Literal["running", "done", "failed", "stopped"] = "running"
    message: str = ""
    done: int = 0
    total: int = 0
    result: Any = None
    stop: threading.Event = field(default_factory=threading.Event)
    on_stop: Callable[[], object] | None = None

    def step(self, message: str, done: int = 0, total: int = 0) -> None:
        """Say how far it is. Raises Stopped if the person asked for that."""
        if self.can_stop and self.stop.is_set():
            raise Stopped
        self.message, self.done, self.total = message, done, total


class Jobs:
    """All jobs since the app was started."""

    def __init__(self, explain: Callable[[Exception], str]) -> None:
        """`explain` turns an error into plain words."""
        self._explain = explain
        self._lock = threading.Lock()
        self._jobs: dict[int, Job] = {}

    def start(
        self, name: str, lane: str, work: Callable[[Job], Any], can_stop: bool = True
    ) -> int:
        """Run `work` in a thread of its own and return the job's id. What it returns is
        the job's result. Raises Busy if the lane is taken."""
        with self._lock:
            if any(job.lane == lane and job.state == "running" for job in self._jobs.values()):
                raise Busy("Something else is still running. Try again when it is done.")
            job = Job(len(self._jobs) + 1, name, lane, can_stop)
            self._jobs[job.id] = job
        # Not a daemon: the program must not end while a restore is writing.
        threading.Thread(target=self._run, args=(job, work), daemon=can_stop).start()
        return job.id

    def get(self, job_id: int) -> Job | None:
        return self._jobs.get(job_id)

    def running(self) -> list[Job]:
        with self._lock:
            return [job for job in self._jobs.values() if job.state == "running"]

    def stop(self, job_id: int) -> bool:
        """Ask a job to stop. Return whether it can."""
        job = self._jobs.get(job_id)
        if job is None or not job.can_stop or job.state != "running":
            return False
        job.stop.set()
        if job.on_stop:
            job.on_stop()
        return True

    def _run(self, job: Job, work: Callable[[Job], Any]) -> None:
        # The state is set last, because whoever sees it then reads the rest.
        try:
            job.result = work(job)
        except Stopped:
            job.message, job.state = "Stopped.", "stopped"
        except Exception as error:  # noqa: BLE001 - shown to the person, whatever it is
            job.message, job.state = self._explain(error), "failed"
        else:
            job.state = "done"
