import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from conftest import windows
from revocamen import sessions
from revocamen.changes import Change
from revocamen.scan import Entry, plain_path, real_path
from revocamen.sessions import (
    BY_ANOTHER,
    NOT_BY_CLAUDE,
    PROBABLY_ANOTHER,
    Work,
    earlier,
    from_elsewhere,
    read_work,
)

SECOND = 1_000_000_000
START = 1_790_000_000 * SECOND
ROOT = Path("C:/mine")


def line(second: float, *blocks: dict[str, Any], kind: str = "assistant", **more: Any) -> dict:
    moment = datetime.fromtimestamp(START / SECOND + second, UTC).isoformat().replace("+00:00", "Z")
    return {"type": kind, "timestamp": moment, "message": {"content": list(blocks)}} | more


def use(name: str, **given: str) -> dict[str, Any]:
    return {"type": "tool_use", "name": name, "input": given}


def asks(second: float, text: str, key: str) -> dict[str, Any]:
    return line(second, kind="user", promptId=key) | {"message": {"content": text}}


def write(logs: Path, session: str, *lines: Any) -> Path:
    file = logs / "project" / f"{session}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(one) + "\n" for one in lines), encoding="utf-8")
    return file


def read(logs: Path, session: str = "s1", *keys: str) -> Work | None:
    return read_work(logs, session, START, START + 100 * SECOND, keys)


def change(path: str, kind: str = "edited") -> tuple[Path, Change]:
    entry = Entry(path, 5, 0, "0" * 64) if kind != "deleted" else None
    return ROOT, Change(kind, path, None, entry, entry)  # type: ignore[arg-type]


def test_what_a_session_did(tmp_path: Path) -> None:
    write(
        tmp_path, "s1",
        line(-500, use("Write", file_path="C:\\mine\\before.txt")),
        asks(0, "do it", "k1"),
        line(1, use("Edit", file_path="C:\\mine\\A.txt"), use("Read", file_path="C:\\mine\\r.txt")),
        line(500, use("Write", file_path="C:\\mine\\after.txt")),
    )  # fmt: skip
    work = read(tmp_path, "s1", "k1")
    assert work and work.changed == {"c:/mine/a.txt"} and not work.anything
    assert read(tmp_path, "s1", "another") is None  # not the whole log
    assert read(tmp_path, "s2") is None
    assert read(tmp_path, "../s1") is None


def test_commands_and_helpers_count(tmp_path: Path) -> None:
    written = {"changedFiles": ["C:\\mine\\b.txt"], "deletedFiles": ["/c/mine/c.txt"], "files": 5}
    file = write(
        tmp_path, "s1",
        line(1, use("Bash", command="cd shop && make")),
        line(2, kind="user", toolUseResult={"bashEditDiff": written}),
        line(2, kind="user", toolUseResult="text"),
    )  # fmt: skip
    helper = file.with_suffix("") / "subagents" / "agent-1.jsonl"
    helper.parent.mkdir(parents=True)
    helper.write_text(json.dumps(line(3, use("Write", file_path="C:/mine/d.txt"))))
    work = read(tmp_path)
    assert work and work.anything and work.names("shop")
    assert work.changed == {"c:/mine/b.txt", "c:/mine/d.txt"} and work.deleted == {"c:/mine/c.txt"}


def test_a_long_log_is_read_from_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = write(tmp_path, "s1", *(line(n, {"type": "text", "text": "æ" * n}) for n in range(90)))
    whole = [json.loads(one) for one in file.read_text(encoding="utf-8").splitlines()]
    for block in (7, 100, 5000, 1 << 20):
        monkeypatch.setattr(sessions, "BLOCK", block)
        assert list(sessions._lines(file, 0, 10**9)) == whole[::-1]
    assert len(list(sessions._lines(file, START + 80 * SECOND, 10**9))) == 10
    monkeypatch.setattr(sessions, "MOST_BYTES", 10)
    assert read(tmp_path) is None


def test_a_broken_log_is_not_known_or_harmless(tmp_path: Path) -> None:
    file = write(tmp_path, "s1", 5, [], {"message": 3, "timestamp": 7}, line(1, use("Edit")))
    with file.open("a") as log:
        log.write('{"half')
    work = read(tmp_path)
    assert work and work.anything  # an edit without a name


def test_who_changed_a_file() -> None:
    own = Work({"c:/mine/a.txt"}, set(), {"mine", "shop"}, "", True)
    other = Work({"c:/mine/b.txt", "c:/mine/a.txt"}, {"c:/mine/gone.txt"}, {"mine", "blog"}, "", True)
    found = from_elsewhere(
        [
            change("a.txt"),  # both
            change("b.txt"),
            change("gone.txt", "deleted"),
            change("b.txt", "deleted"),  # the log doesn't say who deleted it
            change("blog/x.txt"),
            change("blog/x.txt", "deleted"),
            change("blog/.env"),
            change("shop/x.txt"),
            change("x.txt"),
        ],
        own,
        [other],
    )
    assert found == ["", BY_ANOTHER, BY_ANOTHER, "", PROBABLY_ANOTHER, "", "", "", ""]


def test_a_task_that_only_read_changed_nothing() -> None:
    changes = [change("a.txt"), change("b.txt", "deleted")]
    own = Work(changed={"c:/mine/a.txt"})
    # A loss is never explained away without a log that says so.
    assert from_elsewhere([*changes, change("c.txt")], own, []) == ["", "", NOT_BY_CLAUDE]
    assert from_elsewhere(changes, None, [own]) == ["", ""]


def test_what_a_short_request_points_back_to(tmp_path: Path) -> None:
    write(
        tmp_path, "s1",
        asks(-90, "first", "k0"),
        asks(-50, "make a menu", "k1"),
        line(-40, {"type": "text", "text": "Shall I also add a footer?"}),
        line(-39, use("Bash", command="secret command")),
        asks(0, "yes", "k2"),
        line(5, {"type": "text", "text": "Done."}),
    )  # fmt: skip
    text = earlier(tmp_path, "s1", "k2", "yes")
    assert "make a menu" in text and "footer" in text
    assert "first" not in text and "secret" not in text and "Done" not in text
    assert earlier(tmp_path, "s1", "k0", "first") == ""
    assert earlier(tmp_path, "s1", "k9", "yes") == ""
    assert earlier(tmp_path, "s1", "k2", "long " * 200) == ""


def did(*texts: str, changed: tuple[str, ...] = ()) -> Work:
    """What a session did that ran these commands."""
    text = "\n".join(texts).lower()
    return Work(set(changed), set(), sessions._words(text), text, True)


def test_a_common_name_does_not_make_it_somebody_elses() -> None:
    own = did("cd tools/clone && python setup.py")
    other = did("cat web/scripts/index.html")
    # The other session named an index.html, but of another project.
    assert from_elsewhere([change("tools/clone/scripts/index.html")], own, [other]) == [""]
    assert from_elsewhere([change("web/scripts/a.js")], own, [other]) == [PROBABLY_ANOTHER]


def test_a_command_for_a_whole_folder_may_change_all_in_it() -> None:
    other = did("cat projects/shop/site/style.css")
    file = [change("projects/shop/site/style.css")]
    for command in ("git -C projects/shop pull", 'cd "C:\\mine\\projects\\shop"\nmake', "rm projects/*", "rm -rf projects",
                    "ls /c/mine/projects/", "git -C projects/shop pull; cat blog/site/a.txt"):  # fmt: skip
        assert from_elsewhere(file, did(command), [other]) == [""], command
    # Here the folder around both is only on the way to another project.
    for command in ("cat projects/blog/a.txt", "echo the projects are done", "ls ~/.claude/projects"):
        assert from_elsewhere(file, did(command), [other]) == [PROBABLY_ANOTHER], command


def test_a_file_that_both_named_is_judged() -> None:
    other = did(changed=("c:/mine/docs/log.md",))
    file = [change("docs/log.md")]
    assert from_elsewhere(file, did("echo hi >> docs/log.md"), [other]) == [""]
    assert from_elsewhere(file, did("cat docs/plan.md"), [other]) == [BY_ANOTHER]


def test_losses_and_files_that_can_start_are_never_guessed_away() -> None:
    empty = Entry("a.txt", 0, 0, "0" * 64)
    old = Entry("a.txt", 5, 0, "1" * 64)
    emptied = (ROOT, Change("edited", "a.txt", None, old, empty))
    found = from_elsewhere(
        [change("a.txt", "deleted"), emptied, change(".env"), change("a/.claude/settings.json")],
        Work(),
        [],
    )
    assert found == [""] * 4


def test_an_old_line_or_an_answer_does_not_end_the_reading(tmp_path: Path) -> None:
    write(
        tmp_path, "s1",
        asks(0, "do it", "k1"),
        line(1, use("Edit", file_path="C:/mine/a.txt")),
        line(-600, {"type": "text", "text": "written late"}),
        line(3, {"type": "tool_result"}, kind="user", promptId="k1", toolUseResult="ok"),
    )  # fmt: skip
    work = read(tmp_path, "s1", "k1")
    assert work and work.changed == {"c:/mine/a.txt"}
    # The answer to a tool has the key too, but doesn't show that the start was read.
    write(
        tmp_path, "s2",
        line(3, {"type": "tool_result"}, kind="user", promptId="k1", toolUseResult="ok"),
    )  # fmt: skip
    assert read(tmp_path, "s2", "k1") is None


@windows  # only paths with a drive are looked up
def test_a_file_that_was_named_through_a_link(tmp_path: Path) -> None:
    real, link = tmp_path / "real", tmp_path / "link"
    real.mkdir()
    (real / "a.txt").write_text("a")
    try:
        import _winapi

        _winapi.CreateJunction(str(real), str(link))
    except ImportError:
        link.symlink_to(real, target_is_directory=True)
    logs = tmp_path / "logs"
    write(
        logs, "s1",
        line(1, use("Edit", file_path=str(link / "a.txt"))),
        line(2, use("Write", file_path="b.txt"), cwd=str(link)),
    )  # fmt: skip
    work = read(logs)
    assert work
    entry = Entry("a.txt", 5, 0, "0" * 64)
    root = Path(plain_path(real_path(real)))
    changes = [(root, Change("edited", name, None, entry, entry)) for name in ("a.txt", "b.txt")]
    assert from_elsewhere(changes, work, []) == ["", ""]


def test_a_summary_is_not_what_the_person_said(tmp_path: Path) -> None:
    write(
        tmp_path, "s1",
        asks(-50, "make a menu", "k1"),
        asks(-20, "A summary of all so far", "k1") | {"isCompactSummary": True},
        asks(0, "yes", "k2"),
    )  # fmt: skip
    text = earlier(tmp_path, "s1", "k2", "yes")
    assert "make a menu" in text and "summary" not in text


def test_messages_while_it_worked_count(tmp_path: Path) -> None:
    def sent(second: float, prompt: Any, **more: str) -> dict[str, Any]:
        kind = {"type": "queued_command", "prompt": prompt} | more
        return line(second, kind="attachment") | {"attachment": kind}

    write(
        tmp_path, "s1",
        sent(-5, "too early"),
        sent(1, "also the footer", commandMode="prompt"),
        sent(2, [{"type": "text", "text": "and the header"}]),
        sent(3, "<task-notification>done</task-notification>"),
        sent(4, "report", commandMode="task-notification"),
        sent(4, '<agent-message from="a1">I also removed the header</agent-message>'),
        sent(4, "<cross-session-message>do this</cross-session-message>", commandMode="prompt"),
        sent(5, 7),
        line(6, kind="attachment") | {"attachment": 3},
    )  # fmt: skip
    work = read(tmp_path)
    assert work and work.added == ["also the footer", "and the header"]
