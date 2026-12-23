"""The automatic checks, and what closing, quitting and coming back do."""

import ctypes
import threading
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from conftest import windows
from revocamen import app as app_module
from revocamen.app import Running
from revocamen.jobs import Busy
from revocamen.vault import Vault
from revocamen.watch import MOST_TRIES, Watch
from test_bridge import App


class Fake:
    """Stands in for the bridge."""

    def __init__(self) -> None:
        self.on = True
        self.files = False
        self.ready = True
        self.asked = 0
        self.ended: list[tuple[int, str]] = []
        self.jobs: list[str] = []
        self.begun: list[int] = []
        self.flags: dict[int, int] = {}
        self.empty: set[int] = set()
        self.errors: dict[int, Exception] = {}

    def _choice(self, name: str) -> bool:
        assert name == "check_by_itself"
        return self.on

    def _lanes(self) -> set[str]:
        return {"files"} if self.files else {"check"} if "running" in self.jobs else set()

    def _ended_since(self, since_ns: int) -> list[tuple[int, str]]:
        return list(self.ended)

    def _model_is_ready(self) -> bool:
        self.asked += 1
        return self.ready

    def _begin_check(self, task_id: int) -> tuple[int, str] | None:
        if task_id in self.errors:
            raise self.errors[task_id]
        if task_id in self.empty:
            return None
        self.begun.append(task_id)
        self.jobs.append("running")
        return len(self.jobs) - 1, "1/2"

    def _job_state(self, job_id: int) -> str:
        return self.jobs[job_id]

    def _to_tell(self, task_id: int, version: str) -> tuple[int, int]:
        return self.flags.get(task_id, 0), 0

    def _stop_job(self, job_id: int) -> None:
        self.jobs[job_id] = "stopped"

    def finish(self, state: str = "done") -> None:
        self.jobs[-1] = state
        if state == "done":
            self.ended = [key for key in self.ended if key[0] != self.begun[-1]]


def watching(
    fake: Fake, showing: Callable[[int], bool] = lambda _: False, again_after: float = 0.0
) -> tuple[Watch, list[tuple[int, int, int]]]:
    found: list[tuple[int, int, int]] = []
    watch = Watch(fake, lambda *what: found.append(what), showing, 0.01, again_after)
    return watch, found


def until(true: Callable[[], object]) -> None:
    limit = time.monotonic() + 30
    while not true():
        assert time.monotonic() < limit
        time.sleep(0.01)


def test_one_at_a_time_and_the_next_one_after_it() -> None:
    fake = Fake()
    watch, found = watching(fake)
    fake.ended = [(1, "1/2")]
    fake.flags = {1: 2, 2: 1}
    watch._round()
    fake.ended.append((2, "1/2"))  # ends while the first is checked
    watch._round()
    assert fake.begun == [1] and found == []
    fake.finish()
    watch._round()
    assert fake.begun == [1, 2] and found == [(1, 2, 0)]
    fake.finish()
    watch._round()
    watch._round()
    assert fake.begun == [1, 2] and found == [(1, 2, 0), (2, 1, 0)]


def test_the_model_is_missing_and_then_there() -> None:
    fake = Fake()
    watch, _ = watching(fake)
    fake.ended, fake.ready = [(1, "1/2")], False
    watch._round()
    assert fake.begun == []
    fake.ready = True
    watch._round()
    assert fake.begun == [1]


def test_a_missing_model_is_asked_for_three_times_a_minute_apart() -> None:
    fake = Fake()
    fake.ended, fake.ready = [(1, "1/2")], False
    soon, _ = watching(fake)
    for _ in range(6):
        soon._round()
    assert fake.asked == MOST_TRIES == 3

    fake.asked = 0
    later, _ = watching(fake, again_after=60)
    later._round()
    later._round()
    assert fake.asked == 1
    fake.ended.append((2, "1/2"))  # another task has tries of its own
    later._round()
    assert fake.asked == 2


@pytest.mark.parametrize("state", ["failed", "stopped"])
def test_a_check_that_did_not_work_is_not_tried_again(state: str) -> None:
    fake = Fake()
    watch, found = watching(fake)
    fake.ended, fake.flags = [(1, "1/2")], {1: 3}
    watch._round()
    fake.finish(state)
    watch._round()
    watch._round()
    assert fake.begun == [1] and found == []
    fake.ended = [(1, "1/3")]  # but the task went on, so there is something new
    watch._round()
    assert fake.begun == [1, 1]


def test_turned_off_and_busy() -> None:
    fake = Fake()
    watch, found = watching(fake)
    fake.ended, fake.flags = [(1, "1/2"), (2, "1/2")], {1: 1}
    fake.files = True
    watch._round()
    assert fake.begun == []
    fake.files = False
    watch._round()
    assert fake.begun == [1]
    fake.on = False  # stops nothing that runs
    watch._round()
    assert fake.jobs == ["running"]
    fake.finish()
    watch._round()
    assert fake.begun == [1] and found == [(1, 1, 0)]


def test_a_person_who_is_faster_goes_first() -> None:
    fake = Fake()
    watch, _ = watching(fake)
    fake.ended, fake.errors = [(1, "1/2")], {1: Busy("busy")}
    for _ in range(MOST_TRIES + 2):
        watch._round()
    fake.errors = {}
    watch._round()
    assert fake.begun == [1]  # waiting used up no tries


def test_tasks_without_changes_and_bad_ones_do_not_block_the_rest() -> None:
    fake = Fake()
    watch, _ = watching(fake)
    fake.ended = [(1, "1/2"), (2, "1/2"), (3, "1/2")]
    fake.empty, fake.errors = {1}, {2: RuntimeError("bad")}
    watch._round()
    assert fake.begun == [3]


def test_nothing_is_said_when_there_is_nothing_new_to_say() -> None:
    fake = Fake()
    watch, found = watching(fake, showing=lambda task: task == 1)
    fake.ended, fake.flags = [(1, "1/2"), (2, "1/2")], {1: 5}
    for _ in range(2):
        watch._round()
        fake.finish()
    watch._round()
    # The first is open in front of the person. The second has no unasked change.
    assert fake.begun == [1, 2] and found == []


def test_an_error_in_one_round_does_not_end_the_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake()
    watch, _ = watching(fake)
    real, calls = fake._ended_since, []

    def once(since_ns: int) -> list[tuple[int, str]]:
        calls.append(since_ns)
        if len(calls) == 1:
            raise RuntimeError("broken")
        return real(since_ns)

    monkeypatch.setattr(fake, "_ended_since", once)
    fake.ended = [(1, "1/2")]
    watch.start()
    until(lambda: fake.begun)
    watch.stop()
    watch._thread.join(10)
    assert not watch._thread.is_alive() and fake.jobs == ["stopped"]


# --- With the real bridge


@pytest.fixture
def app(tmp_path: Path) -> App:
    return App(tmp_path)


class FakeScreen:
    """A window that only remembers what was done to it."""

    def __init__(self) -> None:
        self.has_icon = True
        self.shown = True
        self.closed = False
        self.held = ""
        self.told: list[str] = []
        self.opened: list[int] = []
        self.notes: list[tuple[str, str, Callable[[], object]]] = []
        self.running: Running | None = None

    def show(self) -> None:
        self.shown = True

    def hide(self) -> None:
        self.shown = False

    def visible(self) -> bool:
        return self.shown

    def close(self) -> None:
        assert self.running is not None
        self.closed = self.running.closing("person")

    def open_task(self, task_id: int) -> None:
        self.opened.append(task_id)

    def notify(self, title: str, text: str, on_click: Callable[[], object]) -> None:
        self.notes.append((title, text, on_click))

    def tell(self, text: str) -> None:
        self.told.append(text)

    def hold_up(self, reason: str) -> None:
        self.held = reason

    def remove_icon(self) -> None:
        self.has_icon = False


def run(app: App) -> tuple[Running, FakeScreen]:
    screen = FakeScreen()
    screen.running = Running(app.bridge, screen, every=0.01)
    return screen.running, screen


def test_only_tasks_that_end_from_now_on(app: App) -> None:
    app.usual_task()
    going_on = app.tasks.start("claude-code", "change a.txt", "another", "1")
    watch, found = watching(app.bridge)  # type: ignore[arg-type]
    watch._round()
    assert app.bridge._lanes() == set()
    (app.root / "a.txt").write_bytes(b"three")
    watch._round()
    assert app.bridge._lanes() == set()  # it hasn't ended yet

    app.tasks.end(going_on, "done")
    watch._round()
    until(lambda: not app.bridge._lanes())
    watch._round()
    now, before = app.get("tasks")
    assert (now["id"], now["not_asked"]) == (going_on, 0) and before["not_asked"] is None
    assert found == []


def test_a_task_whose_end_was_not_seen_is_left_alone(app: App) -> None:
    app.protect()
    task = app.tasks.start("claude-code", "change a.txt", "session", "1")
    watch, _ = watching(app.bridge)  # type: ignore[arg-type]
    (app.root / "extra.txt").write_bytes(b"new")
    app.tasks.end(task, "not seen")
    app.tasks.protect(app.root)  # takes the next copy
    assert len(app.get("task", task)["changes"]) == 1
    watch._round()
    assert app.bridge._lanes() == set()


def test_a_notification_has_no_names_and_opens_the_task(app: App) -> None:
    running, screen = run(app)
    running.begin()
    task = app.usual_task("change a.txt")
    until(lambda: screen.notes)
    running._watch.stop()
    ((title, text, click),) = screen.notes
    assert title == "A change you didn't ask for"
    assert text == "1 change in the last task. Click to look at it."
    screen.hide()
    click()
    assert screen.shown and screen.opened == [task]
    assert app_module.found_words(2, 0) == (
        "Changes you didn't ask for",
        "2 changes in the last task. Click to look at them.",
    )


@pytest.mark.parametrize(
    ("deleted", "emptied", "others", "title"),
    [
        (["doubt.txt"], [], [], "1 change to look at"),
        ([], ["doubt.txt"], [], "1 change to look at"),
        ([".env"], [], [], "1 change to look at"),  # its reason speaks of keys instead
        (["doubt.txt"], [], ["extra.txt"], "A change you didn't ask for"),
        ([], [], ["doubt.txt", "doubt-new.txt"], None),
        (["a.txt"], [], [], None),  # the check says it was asked for
    ],
)
def test_an_unsure_deletion_is_told_but_no_other_doubt(
    app: App,
    deleted: list[str],
    emptied: list[str],
    others: list[str],
    title: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if ".env" in deleted:
        ask = app.model.ask
        monkeypatch.setattr(
            app.model, "ask", lambda s, user, *rest: ask(s, user.replace(".env", "doubt"), *rest)
        )
    running, screen = run(app)
    for name in {*deleted, *emptied, "doubt.txt", "a.txt"}:
        (app.root / name).write_bytes(b"old")
    app.protect()

    def work() -> None:
        for name in deleted:
            (app.root / name).unlink()
        for name in emptied:
            (app.root / name).write_bytes(b"")
        for name in others:
            (app.root / name).write_bytes(b"new text")

    task = app.run_task(work, "change a.txt")
    job = running._watch._checks._begin_check(task)
    assert job is not None
    running._watch._job = (job[0], task, job[1])
    until(lambda: not app.bridge._lanes())
    running._watch._round()
    assert app.get("task", task)["checked"]
    assert [note[0] for note in screen.notes] == ([title] if title else [])
    for note in screen.notes:
        assert "doubt" not in note[1] and ".env" not in note[1]
        assert "ask" not in note[1] or others


def test_words_of_a_notification() -> None:
    words = app_module.found_words
    assert words(0, 1)[1].startswith("A file was deleted or emptied, and the check is unsure")
    assert words(0, 3) == (
        "3 changes to look at",
        "3 files were deleted or emptied, and the check is unsure about them. "
        "Click to look at them.",
    )
    assert words(1, 1) == (
        "A change you didn't ask for",
        "1 change in the last task, and 1 more to look at. Click to look at them.",
    )
    assert words(2, 3)[1] == "2 changes in the last task, and 3 more to look at. Click to look at them."


def test_what_the_person_has_open(app: App) -> None:
    running, screen = run(app)
    task = app.usual_task()
    app.get("visible_task", task)
    assert running.is_showing(task) and not running.is_showing(task + 1)
    screen.hide()
    assert not running.is_showing(task)
    screen.show()
    app.get("visible_task", None)
    assert not running.is_showing(task)


def test_closing_and_opening_again(app: App) -> None:
    running, screen = run(app)
    assert not running.closing("person") and not screen.shown
    assert [note[:2] for note in screen.notes] == [app_module.STAYS]
    running.open()
    assert screen.shown and screen.opened == []
    assert not running.closing("person") and len(screen.notes) == 1  # said once

    app.get("choose", "stay_open", False)
    assert running.closing("person") and not screen.has_icon


def test_without_an_icon_it_never_hides(app: App) -> None:
    running, screen = run(app)
    screen.has_icon = False
    assert running.closing("person") and screen.shown


def test_quit_during_a_check(app: App) -> None:
    running, screen = run(app)
    app.model.wait.clear()
    running.begin()
    app.usual_task()
    assert app.model.asked.wait(20)
    running.quit()
    assert screen.closed and app.model.cancelled and not screen.has_icon
    until(lambda: not app.bridge._lanes())
    running._watch._thread.join(10)
    assert not running._watch._thread.is_alive()
    assert app.get("tasks")[0]["not_asked"] is None and screen.notes == []


def test_work_on_files_is_never_cut_off(app: App) -> None:
    running, screen = run(app)
    go_on = threading.Event()
    app.bridge._jobs.start("undo", "files", lambda job: go_on.wait(20), can_stop=False)
    try:
        running.quit()
        assert not screen.closed and screen.told == [app_module.STILL_WORKING]
        running.quit_if_free()
        assert not screen.closed and len(screen.told) == 1  # the installer says it itself
        assert not running.closing("windows") and screen.held == app_module.STILL_WORKING
        assert not running.closing("person") and not screen.shown  # hiding is no problem
    finally:
        go_on.set()
    until(lambda: not app.bridge._lanes())
    assert running.closing("windows") and screen.held == ""
    running.quit_if_free()
    assert screen.closed


def test_windows_shutting_down_is_not_held_up(app: App) -> None:
    running, screen = run(app)
    assert running.closing("windows") and screen.shown and screen.notes == []
    assert not running._watch._stopping.is_set()  # Windows may change its mind


# --- Two copies of the program


@windows
def test_a_second_start_brings_the_first_window_back(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault")
    came_back = threading.Event()
    app_module._on(app_module._Signal(app_module._come_back_name(vault)), came_back.set)
    with app_module._only_one(vault) as first:
        assert first
        assert app_module.main(["--background", str(vault.folder)]) == 0
        assert not came_back.wait(0.1)  # Windows started it, not the person
        assert app_module.main([str(vault.folder)]) == 0
        assert came_back.wait(20)


@windows
def test_quit_asks_the_running_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    # Names of the test's own, so that it never ends a Revocamen that somebody is using.
    monkeypatch.setattr(app_module, "RUNNING", f"RevocamenTest-{uuid4().hex}")
    monkeypatch.setattr(app_module, "QUIT", f"RevocamenTestQuit-{uuid4().hex}")
    monkeypatch.setattr(app_module, "LET_GO_SECONDS", 0)
    assert app_module.main(["--quit"]) == 0  # nothing runs

    kernel32 = app_module._kernel32()
    mutexes = [kernel32.CreateMutexW(None, False, app_module.RUNNING)]
    assert app_module._quit_running_copy(0.05) == 1  # it doesn't listen

    def end() -> None:
        if mutexes:  # only once: Windows may use the number again for something else
            kernel32.CloseHandle(ctypes.c_void_p(mutexes.pop()))

    app_module._on(app_module._Signal(app_module.QUIT), end)
    assert app_module.main(["--quit"]) == 0
    assert not app_module._is_running()


def test_notifications_can_be_turned_off(app: App) -> None:
    running, screen = run(app)
    app.get("choose", "notify", False)
    running.found(1, 2, 0)
    assert screen.notes == []
    app.get("choose", "notify", True)
    running.found(1, 2, 0)
    assert len(screen.notes) == 1
