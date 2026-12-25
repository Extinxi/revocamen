import json
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from conftest import windows, write
from revocamen import bridge as module
from revocamen.bridge import METHOD_USED, Bridge
from revocamen.check import LOST, ModelGone
from revocamen.sessions import BY_ANOTHER, NOT_BY_CLAUDE
from revocamen.tasks import AT_END, UNFINISHED, Tasks
from revocamen.vault import Vault, VaultError
from revocamen.watch import DONE_UNTIL

HOSTILE = '<img src=x onerror=alert(1)>"\'&\u202e\n</script>'

# Everything the page can call. A new name here is a decision, not an accident.
OFFERED = {
    "overview", "finish_welcome", "model_ready", "pick", "protect", "unprotect", "bring_back",
    "claude_preview", "connect_claude", "disconnect_claude", "tasks", "count", "task", "facts",
    "check", "leave_out", "plan_undo", "plan_undo_restore", "undo", "restores",
    "storage_used", "plan_clean_up", "clean_up", "job", "stop",
    "choices", "choose", "look", "choose_look", "version", "open_guide", "open_project", "visible_task",
}  # fmt: skip


class FakeModel:
    """Flags every change whose path holds "extra". Isn't sure about those with "doubt"."""

    def __init__(self) -> None:
        self.wait = threading.Event()
        self.wait.set()
        self.asked = threading.Event()
        self.cancelled = False
        self.there = True
        self.lost = False
        self.questions: list[str] = []

    def ready(self) -> bool:
        return self.there

    def cancel(self) -> None:
        self.cancelled = True
        self.wait.set()

    def ask(self, system: str, user: str, schema: dict[str, Any], think: bool) -> Any:
        self.questions.append(user)
        self.asked.set()
        self.wait.wait(20)
        if self.cancelled:
            raise ModelGone("stopped")
        if self.lost:
            raise ModelGone(LOST)
        verdict = lambda text: "not_asked" if "extra" in text else "asked"  # noqa: E731
        if "changes" in schema["properties"]:
            user = user.replace("doubt", "extra")  # but alone, it says something else
            lines = [x for x in user.partition("CHANGES:\n")[2].splitlines() if x[:1].isdigit()]
            return {
                "changes": [
                    {"n": n, "why": "Because.", "verdict": verdict(line)}
                    for n, line in enumerate(lines, 1)
                ]
            }
        one = verdict(user.partition("CHANGE TO JUDGE:")[2].splitlines()[1])
        return {"what": "", "why": "Because.", "verdict": "extra" if one == "not_asked" else one}


class App:
    """A bridge with real parts behind it, and short ways to use it."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "my project"
        self.root.mkdir()
        self.settings = tmp_path / "claude" / "settings.json"
        self.vault = Vault(tmp_path / "vault")
        self.tasks = Tasks(self.vault)
        self.model = FakeModel()
        self.picks: list[str | None] = [str(self.root)]
        self.bridge = Bridge(
            self.vault,
            self.settings,
            lambda: self.picks.pop(0),
            [self.root, tmp_path / "missing"],
            lambda: self.model,  # type: ignore[arg-type,return-value]
        )

    def get(self, name: str, *arguments: Any) -> Any:
        answer = getattr(self.bridge, name)(*arguments)
        json.dumps(answer)  # what pywebview does with it
        assert answer["ok"], answer
        return answer["data"]

    def no(self, name: str, *arguments: Any) -> str:
        answer = getattr(self.bridge, name)(*arguments)
        assert not answer["ok"], answer
        return answer["message"]

    def wait(self, job_id: int) -> dict[str, Any]:
        until = time.monotonic() + 30
        while (job := self.get("job", job_id))["state"] == "running":
            assert time.monotonic() < until
            time.sleep(0.01)
        return job

    def do(self, name: str, *arguments: Any) -> Any:
        job = self.wait(self.get(name, *arguments))
        assert job["state"] == "done", job
        return job["result"]

    def protect(self) -> None:
        self.do("protect", self.get("pick")["pick"], [])

    def run_task(self, work: Callable[[], object], request: str = "change a.txt") -> int:
        task = self.tasks.start("claude-code", request, "session", str(time.time_ns()))
        work()
        self.tasks.end(task, "done")
        return task

    def usual_task(self, request: str = "change a.txt") -> int:
        write(self.root / "a.txt", b"one")
        write(self.root / "old.txt", b"old")
        self.protect()

        def work() -> None:
            (self.root / "a.txt").write_bytes(b"two")
            (self.root / "extra.txt").write_bytes(b"nobody asked")
            (self.root / "old.txt").unlink()

        return self.run_task(work, request)


@pytest.fixture
def app(tmp_path: Path) -> App:
    return App(tmp_path)


def test_only_these_functions_are_offered_to_the_page(app: App) -> None:
    names = {name for name in dir(app.bridge) if not name.startswith("_")}
    assert names == OFFERED


@pytest.mark.parametrize("wrong", [None, "../..", {"a": 1}, [1], -1, 1.5, True, "x" * 10_000])
def test_wrong_input_never_gets_an_error_through(app: App, wrong: Any) -> None:
    app.usual_task()
    before = sorted((p.name, p.read_bytes()) for p in app.root.iterdir())
    needs = {
        "protect": 2, "leave_out": 2, "unprotect": 1, "bring_back": 1, "count": 1, "task": 1, "facts": 3,
        "check": 1, "plan_undo": 3, "plan_undo_restore": 1, "undo": 2,
        "clean_up": 1, "job": 1, "choose": 2,
    }  # fmt: skip
    for name, number in needs.items():
        assert app.no(name, *[wrong] * number)
        assert app.no(name, *[wrong] * (number + 1)) == module.WRONG_INPUT
    assert sorted((p.name, p.read_bytes()) for p in app.root.iterdir()) == before


def test_first_start(app: App) -> None:
    first = app.get("overview")
    assert first["folders"] == [] and not first["welcome_done"]
    assert [item["path"] for item in first["suggested"]] == [str(app.root)]

    result = app.do("protect", first["suggested"][0]["pick"], ["node_modules/", "sub\\data"])
    assert result["left_out"] == ["node_modules", "sub/data"]
    app.get("finish_welcome")
    second = app.get("overview")
    assert second["folders"] == [result] and second["welcome_done"]
    assert second["suggested"] == []

    changed = app.do("leave_out", result["id"], ["videos"])
    assert changed["left_out"] == ["videos"] and changed["largest"] == module.DEFAULT_LIMIT
    assert "inside" in app.no("leave_out", result["id"], ["../x"])

    app.get("unprotect", result["id"])
    assert app.get("overview")["folders"] == []
    assert app.vault.snapshots()  # its copies stay


@pytest.mark.parametrize("name", ["", "..", "a/../..", "C:/Windows", "/", "a//b"])
def test_only_paths_inside_the_folder_can_be_left_out(app: App, name: str) -> None:
    pick = app.get("pick")["pick"]
    if name == "/":
        name = "//"
    assert "inside" in app.no("protect", pick, [name])
    assert app.get("overview")["folders"] == []


def test_nothing_is_picked(app: App) -> None:
    app.picks = [None]
    assert app.get("pick") is None


def test_a_task_and_its_check(app: App) -> None:
    task = app.usual_task()
    assert app.get("tasks")[0]["changes"] is None  # nobody has looked yet
    page = app.get("task", task)
    assert not page["checked"] and page["folders"] == [{"path": str(app.root), "unknown": []}]
    assert {(c["kind"], c["path"], c["label"]) for c in page["changes"]} == {
        ("edited", "a.txt", "unsure"),
        ("created", "extra.txt", "unsure"),
        ("deleted", "old.txt", "unsure"),
    }
    (first,) = [c for c in page["changes"] if c["on_top"]]
    assert first["path"] == "old.txt" and "model" not in first["reason"]

    assert app.do("check", task) == {"task": task}
    page = app.get("task", task)
    assert page["checked"]
    labels = {c["path"]: c["label"] for c in page["changes"]}
    assert labels == {"a.txt": "asked", "extra.txt": "not_asked", "old.txt": "asked"}
    (line,) = app.get("tasks")
    assert (line["changes"], line["not_asked"], line["unsure"]) == (3, 1, 0)

    ids = {c["path"]: c["id"] for c in page["changes"]}
    facts = app.get("facts", task, page["version"], [ids["a.txt"]])
    assert facts[ids["a.txt"]]["excerpt"] == "- one\n+ two"


def test_undo_what_was_not_asked_and_take_the_undo_back(app: App) -> None:
    task = app.usual_task()
    page = app.get("task", task)
    ids = {c["path"]: c["id"] for c in page["changes"]}
    todo = app.get("plan_undo", task, page["version"], [ids["extra.txt"], ids["old.txt"]])
    assert {(s["path"], s["action"], s["state"]) for s in todo["steps"]} == {
        ("old.txt", "write", "ready"),
        ("extra.txt", "remove", "ready"),
    }
    assert (app.root / "extra.txt").exists()  # nothing has happened yet

    done = app.do("undo", todo["token"], [])
    assert {(f["path"], f["status"]) for f in done["files"]} == {
        ("old.txt", "restored"),
        ("extra.txt", "removed"),
    }
    assert done["problems"] == [] and {f["folder"] for f in done["files"]} == {str(app.root)}
    assert todo["folders"] == [str(app.root)]
    assert not (app.root / "extra.txt").exists()
    assert (app.root / "old.txt").read_bytes() == b"old"
    assert (app.root / "a.txt").read_bytes() == b"two"
    assert "used" in app.no("undo", todo["token"], [])

    (restore,) = app.get("restores")
    assert restore["id"] == done["restores"][0] and restore["folder"] == str(app.root)
    back = app.get("plan_undo_restore", restore["id"])
    app.do("undo", back["token"], [])
    assert (app.root / "extra.txt").read_bytes() == b"nobody asked"
    assert not (app.root / "old.txt").exists()


def test_a_conflict_needs_its_own_yes(app: App) -> None:
    task = app.usual_task()
    (app.root / "a.txt").write_bytes(b"my own work since")
    page = app.get("task", task)
    todo = app.get("plan_undo", task, page["version"], [c["id"] for c in page["changes"]])
    state = {s["path"]: (s["id"], s["state"]) for s in todo["steps"]}
    assert state["a.txt"][1] == "conflict"
    # A yes to something that isn't a conflict is a mistake, and nothing is done.
    assert app.no("undo", todo["token"], [state["old.txt"][0]]) == module.WRONG_INPUT
    app.do("undo", todo["token"], [])
    assert (app.root / "a.txt").read_bytes() == b"my own work since"

    todo = app.get("plan_undo", task, page["version"], [c["id"] for c in page["changes"]])
    (conflict,) = [s["id"] for s in todo["steps"] if s["state"] == "conflict"]
    app.do("undo", todo["token"], [conflict])
    assert (app.root / "a.txt").read_bytes() == b"one"


def test_undo_in_two_folders(app: App, tmp_path: Path) -> None:
    other = tmp_path / "other"
    write(other / "a.txt", b"one")
    app.picks.append(str(other))
    write(app.root / "a.txt", b"one")
    app.protect()
    app.protect()

    def work() -> None:
        (app.root / "a.txt").write_bytes(b"two")
        (other / "a.txt").write_bytes(b"two")

    task = app.run_task(work)
    page = app.get("task", task)
    assert len(page["changes"]) == 2
    (only,) = [c["id"] for c in page["changes"] if page["folders"][c["folder"]]["path"] == str(other)]
    app.do("undo", app.get("plan_undo", task, page["version"], [only])["token"], [])
    assert (other / "a.txt").read_bytes() == b"one"
    assert (app.root / "a.txt").read_bytes() == b"two"


def test_one_folder_that_fails_does_not_hide_the_other(
    app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_undo_in_two_folders(app, tmp_path)
    task = app.get("tasks")[0]["id"]
    (tmp_path / "other" / "a.txt").write_bytes(b"two")
    page = app.get("task", task)
    real = module.apply

    def fail_first(vault: Vault, plan: Any, *arguments: Any, **named: Any) -> Any:
        if plan.root.samefile(app.root):
            raise VaultError("The disk is full.")
        return real(vault, plan, *arguments, **named)

    monkeypatch.setattr(module, "apply", fail_first)
    todo = app.get("plan_undo", task, page["version"], [c["id"] for c in page["changes"]])
    done = app.do("undo", todo["token"], [])
    assert done["problems"] == [f"{app.root}: The disk is full."]
    assert [f["status"] for f in done["files"]] == ["restored"]


@windows
def test_the_result_names_the_folders_that_went(app: App) -> None:
    write(app.root / "a.txt", b"one")
    app.protect()
    time.sleep(0.05)
    task = app.bridge._tasks.start("claude-code", "one", "s", "1")
    time.sleep(0.05)
    (app.root / "made").mkdir()
    (app.root / "made" / "new.txt").write_bytes(b"new")
    app.bridge._tasks.end(task, "done", "1")
    page = app.get("task", task)
    todo = app.get("plan_undo", task, page["version"], [c["id"] for c in page["changes"]])
    assert app.do("undo", todo["token"], [])["folders"] == ["made"]
    assert not (app.root / "made").exists()


def test_a_folder_stays_if_the_end_of_the_task_was_not_seen(app: App) -> None:
    write(app.root / "a.txt", b"one")
    app.protect()
    task = app.bridge._tasks.start("claude-code", "one", "s", "1")
    (app.root / "made").mkdir()
    (app.root / "made" / "new.txt").write_bytes(b"new")
    app.bridge._tasks.end(task, "not seen")
    other = app.bridge._tasks.start("claude-code", "two", "t", "1")
    app.bridge._tasks.end(other, "done", "1")
    page = app.get("task", task)
    todo = app.get("plan_undo", task, page["version"], [c["id"] for c in page["changes"]])
    assert app.do("undo", todo["token"], [])["folders"] == []
    assert list((app.root / "made").iterdir()) == []


def test_automatic_messages_are_labelled(app: App) -> None:
    write(app.root / "a.txt", b"one")
    app.protect()
    for text, expected in [
        ("<agent-message from='x'>done</agent-message>", True),
        ("  <system-reminder>\nnote", True),
        ("Fix <relay> in the file", False),
        ("<div> is not closed, fix it", False),
        ("<relayed> is a tag of mine", False),
    ]:
        task = app.bridge._tasks.start("claude-code", text)
        assert app.get("task", task)["automatic"] is expected
        app.bridge._tasks.end(task, "done")


def keep_log(app: App, session: str, *lines: dict[str, Any]) -> None:
    """Write a log as Claude Code does."""
    file = app.settings.parent / "projects" / "p" / f"{session}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).isoformat()
    file.write_text("".join(json.dumps({"timestamp": now} | line) + "\n" for line in lines))


def test_changes_from_another_task_are_set_aside(app: App) -> None:
    write(app.root / "a.txt", b"one")
    app.protect()
    mine = app.tasks.start("claude-code", "change a.txt", "s1", "k1")
    other = app.tasks.start("claude-code", "write extra.txt", "s2", "k2")

    def used(path: Path) -> dict[str, Any]:
        call = {"type": "tool_use", "name": "Write", "input": {"file_path": str(path)}}
        return {"type": "assistant", "message": {"content": [call]}}

    asked = {"type": "user", "message": {"content": "go"}}
    keep_log(app, "s1", asked | {"promptId": "k1"}, used(app.root / "a.txt"))
    keep_log(app, "s2", asked | {"promptId": "k2"}, used(app.root / "extra.txt"))
    (app.root / "a.txt").write_bytes(b"two")
    (app.root / "extra.txt").write_bytes(b"from the other")
    (app.root / "third.txt").write_bytes(b"from the person")
    app.tasks.end(mine, "done")
    app.tasks.end(other, "done")
    app.do("check", mine)
    shown = {c["path"]: (c["label"], c["reason"]) for c in app.get("task", mine)["changes"]}
    assert shown["a.txt"][0] == "asked"
    assert shown["extra.txt"] == ("aside", BY_ANOTHER)
    assert shown["third.txt"] == ("aside", NOT_BY_CLAUDE)
    assert app.bridge._to_tell(mine, app.get("task", mine)["version"]) == (0, 0)
    assert app.get("tasks")[1]["aside"] == 2


def test_a_message_sent_while_claude_works_is_part_of_the_request(app: App) -> None:
    write(app.root / "a.txt", b"one")
    app.protect()
    task = app.tasks.start("claude-code", "change a.txt", "s1", "k1")
    asked = {"type": "user", "promptId": "k1", "message": {"content": "change a.txt"}}
    sent = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "and b"}}
    command = {"type": "tool_use", "name": "Bash", "input": {"command": "make"}}
    keep_log(app, "s1", asked, sent, {"type": "assistant", "message": {"content": [command]}})
    (app.root / "b.txt").write_bytes(b"new")
    app.tasks.end(task, "done")
    app.do("check", task)
    assert any("change a.txt\n\nand b" in user for user in app.model.questions)


def test_without_a_log_every_change_is_judged(app: App) -> None:
    task = app.usual_task()
    app.do("check", task)
    assert "aside" not in {change["label"] for change in app.get("task", task)["changes"]}


def test_answers_of_an_older_checker_are_dropped_once(app: App) -> None:
    task = app.usual_task()
    app.do("check", task)
    app.bridge._forget_old_answers()
    assert app.get("task", task)["checked"]
    app.bridge._remember(METHOD_USED, 1)
    app.bridge._forget_old_answers()
    assert not app.get("task", task)["checked"]
    ended = app.tasks.list()[0].ended_ns
    assert ended and app.bridge._recall(DONE_UNTIL, None) < ended
    assert [key[0] for key in app.bridge._missed(app.bridge._recall(DONE_UNTIL, 0), ended)] == [task]


def test_an_old_page_can_not_undo_a_task_that_went_on(app: App) -> None:
    task = app.usual_task()
    page = app.get("task", task)
    ids = [c["id"] for c in page["changes"]]
    assert app.no("plan_undo", task, "7/9", ids) == module.OLD_PAGE
    assert app.no("facts", task, "7/9", ids) == module.OLD_PAGE
    assert app.no("plan_undo", task, page["version"], ["0:99"]) == module.WRONG_INPUT
    assert "Tick" in app.no("plan_undo", task, page["version"], [])


def test_an_open_task_is_neither_checked_nor_undone(app: App) -> None:
    app.protect()
    task = app.tasks.start("claude-code", "do it", "session", "key")
    page = app.get("task", task)
    assert page["ending"] == "open" and page["folders"][0]["unknown"][0]["path"] == ""
    assert "not ended" in app.no("check", task)
    assert "not ended" in app.no("plan_undo", task, page["version"], [])


def test_a_folder_that_could_not_be_compared_never_looks_unchanged(app: App) -> None:
    app.protect()
    task = app.tasks.start("claude-code", "do it", "session", "key")
    shutil.rmtree(app.root)
    app.tasks.end(task, "done")
    page = app.get("task", task)
    assert page["changes"] == [] and page["problems"]
    assert page["folders"][0]["unknown"][0]["path"] == ""
    assert app.get("count", task) is None and app.get("tasks")[0]["changes"] is None


def test_bring_back_a_folder_that_is_gone(app: App) -> None:
    app.usual_task()
    folder = app.get("overview")["folders"][0]
    assert "still there" in app.no("bring_back", folder["id"])
    shutil.rmtree(app.root)
    assert not app.get("overview")["folders"][0]["there"]
    done = app.do("bring_back", folder["id"])
    assert {f["status"] for f in done["files"]} == {"restored"}
    assert (app.root / "a.txt").read_bytes() == b"two"


def test_old_pasted_requests(app: App) -> None:
    """Version 1.0 had a page for them. What it saved must still work."""
    app.protect()
    write(app.root / "poem.txt", b"roses")
    ended = app.tasks.start("pasted", "change the poem")
    (app.root / "poem.txt").write_bytes(b"violets")
    app.tasks.end(ended, "done")
    left_open = app.tasks.start("pasted", "write a story")
    (app.root / "story.txt").write_bytes(b"once")
    working = app.tasks.start("claude-code", "still at work", "session", "1")

    def start_again() -> Bridge:
        return Bridge(app.vault, app.settings, lambda: None, (), lambda: app.model)  # type: ignore[arg-type,return-value]

    app.bridge = start_again()
    assert [task["tool"] for task in app.get("tasks")] == ["claude-code", "pasted", "pasted"]
    assert app.get("visible_task", left_open)["settled"]
    assert not app.get("visible_task", working)["settled"]
    app.tasks.end(working, "done")  # which makes the next copy
    page = app.get("task", left_open)
    assert page["ending"] == "not seen"
    assert [change["path"] for change in page["changes"]] == ["story.txt"]
    before = app.tasks.list()
    app.bridge = start_again()
    assert app.tasks.list() == before

    app.do("check", ended)
    page = app.get("task", ended)
    assert page["checked"] and page["requests"] == ["change the poem"]
    plan = app.get("plan_undo", ended, page["version"], [page["changes"][0]["id"]])
    app.do("undo", plan["token"], [])
    assert (app.root / "poem.txt").read_bytes() == b"roses"


def test_the_app_opens_when_the_list_of_tasks_is_busy(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(module.Tasks, "list", busy)
    Bridge(app.vault, app.settings, lambda: None)


def test_connect_claude_code_and_take_it_out_again(app: App) -> None:
    before = b'{\n  "theme": "dark"\n}\n'
    write(app.settings, before)
    assert app.get("overview")["claude"] == {"connected": False, "problem": ""}
    shown = app.get("claude_preview")
    assert shown["file"] == str(app.settings) and app.settings.read_bytes() == before
    assert app.get("connect_claude")["connected"]
    assert json.loads(app.settings.read_bytes())["theme"] == "dark"
    assert not app.get("disconnect_claude")["connected"]
    assert app.settings.read_bytes() == before

    write(app.settings, b"{broken")
    assert app.get("overview")["claude"]["problem"]
    app.no("connect_claude")
    assert app.settings.read_bytes() == b"{broken"


def test_check_without_a_model_keeps_no_answers(app: App) -> None:
    task = app.usual_task()
    app.model.there = False
    assert app.get("model_ready") is False
    job = app.wait(app.get("check", task))
    assert job["state"] == "failed" and "Ollama" in job["message"]
    assert not app.get("task", task)["checked"]


def test_a_check_can_be_stopped_while_files_are_put_back(app: App) -> None:
    task = app.usual_task()
    app.model.wait.clear()
    checking = app.get("check", task)
    assert app.model.asked.wait(20)
    assert "Another task" in app.no("check", task)
    page = app.get("task", task)
    todo = app.get("plan_undo", task, page["version"], [page["changes"][0]["id"]])
    app.do("undo", todo["token"], [])  # another lane
    assert app.get("stop", checking)
    assert app.wait(checking)["state"] == "stopped"
    assert not app.get("task", task)["checked"]


def test_a_restore_can_not_be_cut_off(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    task = app.usual_task()
    page = app.get("task", task)
    todo = app.get("plan_undo", task, page["version"], [page["changes"][0]["id"]])
    second = app.get("plan_undo", task, page["version"], [page["changes"][1]["id"]])
    go_on, started, real = threading.Event(), threading.Event(), module.apply

    def slow(*arguments: Any, **named: Any) -> Any:
        started.set()
        go_on.wait(20)
        return real(*arguments, **named)

    monkeypatch.setattr(module, "apply", slow)
    job = app.get("undo", todo["token"], [])
    assert started.wait(20)
    assert not app.get("stop", job) and not app.bridge._may_close()
    assert [j["name"] for j in app.get("overview")["running"]] == ["undo"]
    assert "still running" in app.no("undo", second["token"], [])
    go_on.set()
    assert app.wait(job)["state"] == "done" and app.bridge._may_close()
    app.do("undo", second["token"], [])  # the refusal didn't use up the plan


def test_storage(app: App) -> None:
    app.usual_task()
    used = app.get("storage_used")
    assert used["bytes"] > 0 and used["copies"] == 2 and used["place"] == str(app.vault.folder)
    now = time.time_ns() // 1_000_000
    assert "24 hours" in app.no("plan_clean_up", now)
    with sqlite3.connect(app.vault.folder / "vault.db") as db:
        db.execute("UPDATE snapshots SET started_ns = 1")
        db.execute("INSERT INTO snapshots SELECT 90 + id, root, root_key, 1, '' FROM snapshots")
    with sqlite3.connect(app.vault.folder / "tasks.db") as db:
        db.execute("DELETE FROM sides")
    todo = app.get("plan_clean_up", now - 3 * 86_400_000)
    assert todo["copies"] == 2 and todo["kept"] == 2
    assert todo["newest_ms"] < time.time() * 1000
    assert app.do("clean_up", todo["token"])["freed"] > 0
    assert app.get("storage_used")["copies"] == 2
    assert "used" in app.no("clean_up", todo["token"])


def test_hostile_text_comes_through_as_text(app: App) -> None:
    task = app.usual_task(HOSTILE)
    assert app.get("task", task)["requests"] == [HOSTILE]


def test_answers_belong_to_one_version_of_a_task(app: App) -> None:
    task = app.usual_task()
    app.do("check", task)
    page = app.get("task", task)
    assert page["checked"]
    # Another snapshot takes the place of the task's end, as after background work.
    (app.root / "later.txt").write_bytes(b"later")
    new = app.vault.snapshot(app.root)
    with sqlite3.connect(app.vault.folder / "tasks.db") as db:
        db.execute("UPDATE sides SET snapshot_id = ? WHERE side = 'end'", (new,))
    now = app.get("task", task)
    assert not now["checked"] and len(now["changes"]) == 4
    assert app.get("tasks")[0]["not_asked"] is None


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("C:\\secret"), OSError(5, "C:\\secret"), RuntimeError("C:\\secret")]
)
def test_errors_never_quote_the_system(
    app: App, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise error

    monkeypatch.setattr(app.bridge._tasks, "list", fail)
    message = app.no("tasks")
    assert message and "secret" not in message


def test_choices(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module.startup, "available", lambda: False)
    first = {"check_by_itself": True, "notify": True, "stay_open": True, "start_with_windows": None}
    assert app.get("choices") == first
    app.get("choose", "stay_open", False)
    assert app.get("choices") == first | {"stay_open": False}
    assert "installed" in app.no("choose", "start_with_windows", True)
    for name, value in (("welcome_done", True), ("said_background", True), ("stay_open", 1)):
        assert app.no("choose", name, value) == module.WRONG_INPUT
    assert not app.get("overview")["welcome_done"]


def test_only_folders_that_can_be_protected_are_offered(app: App) -> None:
    inside, beside = app.root / "Desktop", app.root.with_name("beside")
    inside.mkdir()
    beside.mkdir()
    app.bridge._suggested = [app.root.parent, app.root, inside, beside]
    app.protect()
    assert [item["path"] for item in app.get("overview")["suggested"]] == [str(beside)]


def test_the_look(app: App) -> None:
    assert app.get("look") == "windows"
    app.get("choose_look", "dark")
    assert app.get("look") == "dark"
    for wrong in ("", "Dark", 1, None, True):
        assert app.no("choose_look", wrong) == module.WRONG_INPUT
    app.bridge._memory.choose("look", "gold")  # from a version that this one doesn't know
    assert app.get("look") == "windows"


def test_the_project_page(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(module.webbrowser, "open", opened.append)
    app.get("open_project")
    assert app.no("open_project", "https://example.com") == module.WRONG_INPUT
    assert opened == [module.PROJECT]


def test_start_with_windows(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"on": False}  # the real one is in the registry, which this must not touch
    monkeypatch.setattr(module.startup, "available", lambda: True)
    monkeypatch.setattr(module.startup, "is_on", lambda: state["on"])
    monkeypatch.setattr(module.startup, "turn_on", lambda: state.update(on=True))
    monkeypatch.setattr(module.startup, "turn_off", lambda: state.update(on=False))
    assert app.get("choices")["start_with_windows"] is False
    app.get("choose", "start_with_windows", True)
    assert app.get("choices")["start_with_windows"] is True
    app.get("choose", "start_with_windows", False)
    assert app.get("choices")["start_with_windows"] is False


def test_the_guide(app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    guide = tmp_path / "guide.html"
    monkeypatch.setattr(module, "GUIDE", guide)
    monkeypatch.setattr(module.os, "startfile", opened.append, raising=False)
    assert not app.get("version")["guide"]
    app.no("open_guide")
    guide.write_text("guide")
    assert app.get("version")["guide"]
    assert app.no("open_guide", "C:\\Windows\\notepad.exe") == module.WRONG_INPUT
    assert opened == []
    app.get("open_guide")
    assert opened == [guide]


def test_what_the_page_shows(app: App) -> None:
    task = app.usual_task()
    seen = app.get("visible_task", task)
    assert seen == {
        "version": app.get("task", task)["version"],
        "settled": True,
        "checked": False,
        "checking": None,
    }
    app.model.wait.clear()
    job = app.get("check", task)
    assert app.get("visible_task", task)["checking"] == job
    app.model.wait.set()
    app.wait(job)
    seen = app.get("visible_task", task)
    assert seen["checked"] and seen["checking"] is None
    assert app.bridge._on_page == task
    assert app.get("visible_task", None) is None and app.bridge._on_page is None
    for wrong in ("1", True, [1], 1.5, 99):
        app.no("visible_task", wrong)


def test_a_task_is_settled_when_its_copies_are_made(app: App) -> None:
    since = time.time_ns()
    app.protect()
    task = app.tasks.start("claude-code", "do it", "session", "key")
    assert not app.get("tasks")[0]["settled"] and app.bridge._ended_since(since) == []
    (app.root / "extra.txt").write_bytes(b"new")
    app.tasks.end(task, "done")
    assert app.get("tasks")[0]["settled"]
    version = app.get("task", task)["version"]
    assert app.bridge._ended_since(since) == [(task, version)]
    assert app.bridge._ended_since(time.time_ns()) == []

    # As it looks while the hook is still copying.
    with sqlite3.connect(app.vault.folder / "tasks.db") as db:
        db.execute(
            "UPDATE sides SET snapshot_id = NULL, problem = ? WHERE side = 'end'",
            (f"{AT_END} {UNFINISHED}",),
        )
    assert not app.get("tasks")[0]["settled"] and not app.get("visible_task", task)["settled"]
    assert app.bridge._ended_since(since) == []
    # The hook was killed, so that copy won't come.
    with sqlite3.connect(app.vault.folder / "tasks.db") as db:
        db.execute("UPDATE tasks SET ended_ns = ended_ns - ?", (module.COPYING_NS + 10**9,))
    assert app.get("tasks")[0]["settled"]


def test_a_check_without_any_answer_is_not_kept(app: App) -> None:
    task = app.usual_task()
    app.wait(app.get("check", task))
    before = app.get("task", task)
    assert before["checked"]
    app.model.lost = True
    job = app.get("check", task)
    while (state := app.get("job", job))["state"] == "running":
        time.sleep(0.02)
    assert state["state"] == "failed" and "no answer" in state["message"]
    assert app.get("task", task) == before


def test_a_person_who_had_to_wait_goes_before_automatic_checks(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = app.usual_task()
    app.model.wait.clear()
    started = app.bridge._begin_check(task)
    assert started is not None
    assert "Another task" in app.no("check", task)
    app.model.wait.set()
    app.wait(started[0])
    assert app.bridge._lanes() == {"check"}  # so the watch starts nothing
    monkeypatch.setattr(module, "TURN_SECONDS", 0.0)
    app.wait(app.get("check", task))
    assert app.bridge._lanes() == set()
