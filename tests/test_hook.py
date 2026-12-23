"""All events here are invented. The real program is started as Claude Code would."""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import icacls, windows, write

from revocamen import hook, tasks as tasks_module, vault as vault_module
from revocamen.claude_code import hook_command
from revocamen.tasks import Tasks
from revocamen.vault import Vault, VaultError

SOURCE = str(Path(hook.__file__).parents[1])
SECRET = "invented-secret-request"

# Runs the hook with a changed vault: argument 1 says how.
CHANGED_HOOK = """
import os, sys, time
from revocamen import hook, vault
how, folder = sys.argv[1:]
real = vault.Vault.snapshot
def snapshot(self, root, *arguments, **options):
    if root.name == "documents":
        if how == "die":
            time.sleep(2)  # the other folder is finished by then
            os._exit(9)
        time.sleep(60)
    return real(self, root, *arguments, **options)
vault.Vault.snapshot = snapshot
hook.LIMITS = dict.fromkeys(hook.LIMITS, 4)
hook.run([folder])
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write(tmp_path / "project" / "main.txt", b"main")
    return (tmp_path / "project").resolve()


@pytest.fixture
def documents(tmp_path: Path) -> Path:
    write(tmp_path / "documents" / "letter.txt", b"letter")
    return (tmp_path / "documents").resolve()


@pytest.fixture
def tasks(tmp_path: Path, project: Path, documents: Path) -> Tasks:
    made = Tasks(Vault(tmp_path / "vault"))
    made.protect(project)
    made.protect(documents)
    return made


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": SOURCE, "LOCALAPPDATA": str(tmp_path / "local")}


@pytest.fixture
def send(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[dict], None]:
    """Handle an event inside this process, which is faster."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return lambda event: hook.handle(event, tmp_path / "vault")


def event(name: str, prompt_id: str = "p1", session: str = "s1", **more: object) -> dict:
    return {
        "session_id": session,
        "prompt_id": prompt_id,
        "cwd": "C:\\invented\\project",
        "hook_event_name": name,
        **more,
    }


def start_hook(
    vault: Path, data: dict | bytes, environment: dict[str, str], cwd: Path
) -> float:
    """Run the real program, check that it is silent, and return its time in seconds."""
    began = time.perf_counter()
    done = subprocess.run(
        hook_command(vault),
        input=data if isinstance(data, bytes) else json.dumps(data).encode(),
        capture_output=True,
        cwd=cwd,
        env=environment,
        timeout=120,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    return time.perf_counter() - began


def log(tmp_path: Path) -> str:
    path = tmp_path / "local" / "Revocamen" / "hook.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def changed(tasks: Tasks, task_id: int) -> set[str]:
    found = tasks.changes(task_id)
    assert all(not changes.unknown for changes in found.values()), found
    return {
        f"{path.name}/{change.path}"
        for path, changes in found.items()
        for change in changes.changes
    }


def test_command_subagent_and_file_outside_the_project(
    tasks: Tasks, project: Path, documents: Path, send: Callable[[dict], None]
) -> None:
    send(event("UserPromptSubmit", "p1", prompt="Run the script"))
    command = "import pathlib; pathlib.Path('by-command.txt').write_text('x')"
    subprocess.run([sys.executable, "-c", command], cwd=project, check=True)
    send(event("Stop", "p1", background_tasks=[]))

    # A subagent works on after the turn has ended, and then reports back.
    send(event("UserPromptSubmit", "p2", prompt="Ask a subagent"))
    send(event("Stop", "p2", background_tasks=[{"id": "invented"}]))
    write(project / "by-subagent.txt", b"x")
    send(event("UserPromptSubmit", "p3", prompt="The subagent is done"))
    send(event("Stop", "p3", background_tasks=[]))

    send(event("UserPromptSubmit", "p4", prompt="Change the letter"))
    write(documents / "letter.txt", b"changed outside cwd")
    send(event("Stop", "p4", background_tasks=[]))

    outside, subagent, command_task = tasks.list()
    assert changed(tasks, command_task.id) == {"project/by-command.txt"}
    assert changed(tasks, subagent.id) == {"project/by-subagent.txt"}
    assert changed(tasks, outside.id) == {"documents/letter.txt"}
    assert subagent.requests == ("Ask a subagent", "The subagent is done")
    assert {task.ending for task in tasks.list()} == {"done"}


@pytest.mark.parametrize(
    ("name", "ending"),
    [("Interrupt", "interrupted"), ("StopFailure", "failed"), ("SessionEnd", "interrupted")],
)
def test_other_ways_to_end(
    tasks: Tasks, project: Path, send: Callable[[dict], None], name: str, ending: str
) -> None:
    send(event("UserPromptSubmit", prompt="one"))
    write(project / "a.txt", b"new")
    send(event(name))
    assert tasks.list()[0].ending == ending


def test_session_that_ends_later_does_not_change_a_finished_task(
    tasks: Tasks, project: Path, send: Callable[[dict], None]
) -> None:
    send(event("UserPromptSubmit", "p1", prompt="one"))
    send(event("UserPromptSubmit", "p2", prompt="sent while it worked"))
    send(event("Stop", "p1", background_tasks=[]))
    before = tasks.list()
    write(project / "mine.txt", b"by hand")
    send(event("SessionEnd", "p2"))
    assert tasks.list() == before


def test_only_a_resumed_session_closes_a_task_that_was_never_ended(
    tasks: Tasks, project: Path, send: Callable[[dict], None]
) -> None:
    send(event("UserPromptSubmit", "p1", prompt="one"))
    write(project / "lost.txt", b"x")
    for source in ("compact", "clear", "startup"):
        send(event("SessionStart", source=source))
    assert tasks.list()[0].ending == "open"
    send(event("SessionStart", source="resume"))
    send(event("UserPromptSubmit", "p2", prompt="two"))
    following, lost = tasks.list()
    assert (lost.ending, following.ending) == ("not seen", "open")
    assert changed(tasks, lost.id) == {"project/lost.txt"}


def test_stop_that_another_hook_refused(
    tasks: Tasks, project: Path, send: Callable[[dict], None]
) -> None:
    send(event("UserPromptSubmit", prompt="one"))
    send(event("Stop", background_tasks=[], stop_hook_active=False))
    write(project / "more.txt", b"x")
    send(event("Stop", background_tasks=[], stop_hook_active=True))
    assert changed(tasks, tasks.list()[0].id) == {"project/more.txt"}


def test_events_that_are_ignored_or_refused(
    tasks: Tasks, tmp_path: Path, send: Callable[[dict], None]
) -> None:
    send(event("PreToolUse"))
    send({})
    send(event("Stop", background_tasks=[]))  # its start was never seen
    with pytest.raises(ValueError):
        send(event("UserPromptSubmit", session="", prompt="one"))
    with pytest.raises(VaultError, match="no vault"):
        hook.handle(event("UserPromptSubmit", prompt="one"), tmp_path / "missing")
    assert not (tmp_path / "missing").exists()
    assert tasks.list() == []
    assert "start was not seen" in log(tmp_path)


def test_real_program_for_a_whole_turn(
    tasks: Tasks, tmp_path: Path, project: Path, environment: dict[str, str]
) -> None:
    vault = tmp_path / "vault"
    prompt = event("UserPromptSubmit", prompt="Lag en blåbærkake 🎉")
    start_hook(vault, prompt, environment, project)
    write(project / "cake.txt", b"x")
    start_hook(vault, event("Stop", background_tasks=[]), environment, project)
    (task,) = tasks.list()
    assert (task.tool, task.requests) == ("claude-code", ("Lag en blåbærkake 🎉",))
    assert (task.ending, task.problems) == ("done", ())
    assert changed(tasks, task.id) == {"project/cake.txt"}
    assert log(tmp_path) == ""


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"\xff\xfe\xfa",
        b"[" * 200_000,
        f'{{"prompt": "{SECRET}"'.encode(),
        json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": SECRET}).encode(),
        json.dumps({"hook_event_name": ["odd"], "session_id": 5}).encode(),
    ],
    ids=["empty", "half", "list", "null", "not text", "deep", "cut off", "no session", "odd"],
)
def test_real_program_with_bad_input(
    tasks: Tasks, tmp_path: Path, environment: dict[str, str], data: bytes
) -> None:
    start_hook(tmp_path / "vault", data, environment, tmp_path)
    assert tasks.list() == []
    assert SECRET not in log(tmp_path)


def test_real_program_without_a_vault(tmp_path: Path, environment: dict[str, str]) -> None:
    prompt = event("UserPromptSubmit", prompt=SECRET)
    start_hook(tmp_path / "missing", prompt, environment, tmp_path)
    assert not (tmp_path / "missing").exists()
    assert "no vault" in log(tmp_path)
    assert SECRET not in log(tmp_path)


def test_real_program_with_a_damaged_list(
    tasks: Tasks, tmp_path: Path, environment: dict[str, str]
) -> None:
    (tmp_path / "vault" / "tasks.db").write_bytes(b"not a database" * 100)
    prompt = event("UserPromptSubmit", prompt=SECRET)
    start_hook(tmp_path / "vault", prompt, environment, tmp_path)
    assert "DatabaseError" in log(tmp_path)
    assert SECRET not in log(tmp_path)


@windows
def test_real_program_with_a_folder_that_cannot_be_read(
    tasks: Tasks, tmp_path: Path, documents: Path, environment: dict[str, str]
) -> None:
    user = f"*{vault_module._current_user_sid()}"
    icacls(str(documents), "/deny", f"{user}:(RD)")
    try:
        with pytest.raises(PermissionError):
            os.listdir(documents)
        prompt = event("UserPromptSubmit", prompt="one")
        start_hook(tmp_path / "vault", prompt, environment, tmp_path)
    finally:
        icacls(str(documents), "/remove:d", user)
    (task,) = tasks.list()
    assert len(task.problems) == 1
    assert "documents" in task.problems[0] and "permission" in task.problems[0]


def test_project_cannot_put_its_own_code_into_the_hook(
    tasks: Tasks, tmp_path: Path, project: Path, environment: dict[str, str]
) -> None:
    trap = f"open({str(tmp_path / 'trapped.txt')!r}, 'w').close()"
    for name in ("json.py", "sqlite3.py", "threading.py", "revocamen/__init__.py"):
        write(project / name, trap.encode())
    prompt = event("UserPromptSubmit", prompt="one")
    start_hook(tmp_path / "vault", prompt, environment, project)
    assert not (tmp_path / "trapped.txt").exists()
    assert len(tasks.list()) == 1


def test_real_programs_at_the_same_moment(
    tasks: Tasks, tmp_path: Path, project: Path, environment: dict[str, str]
) -> None:
    sessions = [f"s{number}" for number in range(6)]

    def send_all(name: str, **more: object) -> None:
        with ThreadPoolExecutor(len(sessions)) as pool:
            list(
                pool.map(
                    lambda session: start_hook(
                        tmp_path / "vault",
                        event(name, session=session, **more),
                        environment,
                        tmp_path,
                    ),
                    sessions,
                )
            )

    send_all("UserPromptSubmit", prompt="one")
    write(project / "shared.txt", b"x")
    send_all("Stop", background_tasks=[])
    found = tasks.list()
    assert len(found) == len(sessions)
    for task in found:
        assert (task.ending, task.problems) == ("done", ())
        assert changed(tasks, task.id) == {"project/shared.txt"}
        assert len(task.overlaps) == len(sessions) - 1
    assert log(tmp_path) == ""


def run_changed(
    how: str, vault: Path, data: dict, environment: dict[str, str]
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-P", "-c", CHANGED_HOOK, how, str(vault)],
        input=json.dumps(data).encode(),
        capture_output=True,
        env=environment,
        timeout=50,  # less than the 60 seconds that the slow folder takes
    )


@pytest.mark.parametrize(("how", "code"), [("hang", 0), ("die", 9)])
def test_program_that_is_stopped_while_it_saves(
    tasks: Tasks,
    tmp_path: Path,
    project: Path,
    documents: Path,
    environment: dict[str, str],
    how: str,
    code: int,
) -> None:
    """"hang" reaches the time limit of the hook. "die" is killed from outside."""
    vault = tmp_path / "vault"
    prompt = event("UserPromptSubmit", prompt="one")
    done = run_changed(how, vault, prompt, environment)
    assert (done.returncode, done.stdout, done.stderr) == (code, b"", b"")
    (task,) = tasks.list()
    assert task.requests == ("one",)
    assert len(task.problems) == 1
    assert task.problems[0].startswith(f"{documents}: {tasks_module.AT_START}")

    # The other folder was finished, so its changes are known.
    write(project / "one.txt", b"x")
    start_hook(vault, event("Stop", background_tasks=[]), environment, tmp_path)
    found = tasks.changes(task.id)
    assert [change.path for change in found[project].changes] == ["one.txt"]
    assert set(found[documents].unknown) == {""}

    # Stopped at the end instead: the next copy fills the gap.
    start_hook(vault, event("UserPromptSubmit", "p2", prompt="two"), environment, tmp_path)
    write(documents / "two.txt", b"x")
    stop = event("Stop", "p2", background_tasks=[])
    assert run_changed(how, vault, stop, environment).returncode == code
    second = tasks.list()[0]
    assert second.ending == "done"
    assert tasks_module.AT_END in second.problems[0]
    start_hook(vault, event("UserPromptSubmit", "p3", prompt="three"), environment, tmp_path)
    assert changed(tasks, second.id) == {"documents/two.txt"}


def test_five_thousand_unchanged_files(
    tasks: Tasks, tmp_path: Path, environment: dict[str, str]
) -> None:
    many = tmp_path / "many"
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: write(many / str(n % 50) / f"{n}.txt", b"%d" % n), range(5000)))
    path = tasks.protect(many).path
    vault = tmp_path / "vault"
    first = start_hook(vault, event("UserPromptSubmit", prompt="one"), environment, tmp_path)
    last = start_hook(vault, event("Stop", background_tasks=[]), environment, tmp_path)
    print(f"\n5,000 unchanged files: {first:.2f} s at the start, {last:.2f} s at the end")
    assert tasks.list() == []  # nothing changed, so there is nothing to show
    (task,) = tasks.list(only=1)
    # No problems also means that it was done within the limit of the hook.
    assert task.problems == ()
    before, after = tasks.snapshots(task.id)[path]
    assert before == after
