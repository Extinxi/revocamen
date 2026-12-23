"""The small program that Claude Code starts at both ends of a turn.

    python -P -m revocamen.hook [vault folder]

It reads one event from its input and passes it on to `tasks`.

It must never disturb Claude: it prints nothing, always exits with code 0, and gives up
before Claude Code would stop it. Its log must never hold request text, file names or
contents.

-P matters. Claude Code starts this in the project folder, and without -P Python would
look there first for modules, so a project with its own `json.py` could run code here.
"""

import json
import os
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import NoReturn

TOOL = "claude-code"
DEFAULT_VAULT = Path(r"C:\ProgramData\Revocamen")

# Seconds until this program gives up, per event. `claude_code` registers each event with
# a longer timeout than this. Claude waits for the first one before it starts to work.
LIMITS = {
    "UserPromptSubmit": 20,
    "Stop": 100,
    "StopFailure": 100,
    "Interrupt": 100,
    "SessionEnd": 20,
    "SessionStart": 10,
}
READ_LIMIT = 5

LOG_BYTES = 100_000

# Claude Code sends this as if it were a request when background work reports back.
NOTICE = "<task-notification>"
# Background work that can run for as long as the session does, such as a web server.
COMMAND_TYPES = ("shell", "monitor")


def handle(event: dict, vault_folder: Path) -> None:
    """Pass one event on to the tasks of the vault in `vault_folder`.

    Events that aren't in LIMITS are ignored. Raises ValueError if the event has no
    session, VaultError if there is no vault or it can't be opened, and what `Tasks`
    raises. It never creates a vault.
    """
    name = event.get("hook_event_name")
    if name not in LIMITS:
        return
    # Compacting a conversation also sends SessionStart, in the middle of a turn.
    if name == "SessionStart" and event.get("source") != "resume":
        return
    session, key = _text(event, "session_id"), _text(event, "prompt_id")
    if not session:
        raise ValueError("no session")

    # Imported here, so that a damaged installation is caught and logged by `run`.
    from revocamen.scan import long_path
    from revocamen.tasks import Tasks
    from revocamen.vault import Vault, VaultError

    if not os.path.isfile(os.path.join(long_path(vault_folder), "vault.db")):
        raise VaultError("There is no vault in the folder that the hook was given.")
    tasks = Tasks(Vault(vault_folder))

    if name == "UserPromptSubmit":
        prompt = _text(event, "prompt")
        tasks.start(TOOL, prompt, session, key, notice=prompt.startswith(NOTICE))
        return
    if name in ("SessionStart", "SessionEnd"):
        # These are about the session, so only a task that is still running matters.
        key = ""
    task_id = tasks.find(TOOL, session, key)
    if task_id is None:
        if key:
            _log("a turn ended whose start was not seen")
        return
    if name == "Stop":
        running = event.get("background_tasks")
        tasks.end(
            task_id,
            "background" if running else "done",
            key,
            # Another hook can refuse the stop. Claude then works on and stops once more.
            went_on=event.get("stop_hook_active") is True,
            only_commands=_only_commands(running),
        )
    elif name == "StopFailure":
        tasks.end(task_id, "failed", key)
    elif name == "SessionStart":
        # A session that is opened again can't still be working.
        tasks.end(task_id, "not seen")
    else:
        tasks.end(task_id, "interrupted", key)


def run(arguments: list[str]) -> NoReturn:
    """Handle the event on standard input and end the program with code 0, always."""
    began = time.monotonic()
    try:
        timer = _give_up_after(READ_LIMIT)
        event = json.loads(sys.stdin.buffer.read())
        if not isinstance(event, dict):
            raise ValueError("not an event")
        limit = LIMITS.get(str(event.get("hook_event_name")), READ_LIMIT)
        _give_up_after(limit - (time.monotonic() - began))
        timer.cancel()
        handle(event, Path(arguments[0]) if arguments else DEFAULT_VAULT)
    except BaseException as error:  # even Ctrl+C must not show in Claude Code
        _log(_describe(error))
    finally:
        # Not sys.exit: that waits for threads, and can still print or change the code.
        os._exit(0)


def _give_up_after(seconds: float) -> threading.Timer:
    """Stop the whole program after a time. What wasn't finished is already noted in the
    list of tasks, so nothing has to be written then."""

    def give_up() -> None:
        try:
            _log("gave up, because the time limit was reached")
        finally:
            os._exit(0)

    timer = threading.Timer(max(seconds, 0), give_up)
    timer.daemon = True
    timer.start()
    return timer


def _only_commands(running: object) -> bool:
    """Whether everything that still runs is a command. A type we don't know is not: it
    may be work that belongs to the request, like a subagent."""
    return (
        isinstance(running, list)
        and bool(running)
        and all(isinstance(work, dict) and work.get("type") in COMMAND_TYPES for work in running)
    )


def _text(event: dict, name: str) -> str:
    value = event.get(name)
    return value if isinstance(value, str) else ""


def _describe(error: BaseException) -> str:
    """What went wrong, without the system's message, which can hold a file name."""
    name = type(error).__name__
    if name == "VaultError":
        return f"{name}: {error}"  # our own words, which never name a file
    if isinstance(error, OSError):
        return f"{name} {error.errno}"
    return name


def _log(line: str) -> None:
    """Add a line to the log. It isn't in the vault, because that may be missing."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return
    with suppress(OSError):
        folder = os.path.join(base, "Revocamen")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "hook.log")
        if os.path.exists(path) and os.path.getsize(path) > LOG_BYTES:
            os.replace(path, path + ".old")
        with open(path, "a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")


if __name__ == "__main__":
    run(sys.argv[1:])
