"""Tries the installed program on files of its own: hook, checker without a model, undo and
the window. It shows that an installation is whole.

It must never touch the person's vault, settings or files.
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from revocamen import claude_code
from revocamen.bridge import Bridge
from revocamen.tasks import Tasks
from revocamen.vault import Vault

SECONDS = 60


def self_test(report: Path) -> int:
    """Write what worked to `report`, and return 0 if all of it did."""
    lines: list[str] = []
    # Resolved, because the app shows full names, and TEMP can hold a short one (RUNNER~1).
    base = Path(tempfile.mkdtemp(prefix="revocamen-self-test-")).resolve()
    try:
        _hook_and_undo(base, lines)
        _window(base, lines)
        lines.append("All parts work.")
        return 0
    except Exception as error:  # noqa: BLE001 - whatever it is, it belongs in the report
        lines.append(f"FAILED: {type(error).__name__}: {error}")
        return 1
    finally:
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        shutil.rmtree(base, ignore_errors=True)


def _hook_and_undo(base: Path, lines: list[str]) -> None:
    root = base / "project"
    root.mkdir()
    (root / "a.txt").write_bytes(b"one")
    vault = Vault(base / "vault")
    tasks = Tasks(vault)
    tasks.protect(root)
    lines.append("Vault made and folder saved")

    command = claude_code.hook_command(vault.folder)
    settings = base / "settings.json"
    assert claude_code.add_hooks(settings, command) and claude_code.connected(settings, command)
    assert claude_code.remove_hooks(settings) and not settings.exists()
    event = {"session_id": "test", "prompt_id": "1", "prompt": "change a.txt", "cwd": str(root)}
    _hook(command, event | {"hook_event_name": "UserPromptSubmit"})
    (root / "a.txt").write_bytes(b"two")
    (root / "b.txt").write_bytes(b"new")
    _hook(command, event | {"hook_event_name": "Stop"})
    (task,) = tasks.list()
    assert task.requests == ("change a.txt",) and task.ending == "done" and not task.problems
    lines.append("Claude Code's hook writes down a task")

    bridge = Bridge(vault, settings, lambda: None)
    page = bridge.task(task.id)["data"]
    assert sorted(change["path"] for change in page["changes"]) == ["a.txt", "b.txt"]
    ids = [change["id"] for change in page["changes"]]
    plan = bridge.plan_undo(task.id, page["version"], ids)["data"]
    job = bridge.undo(plan["token"], [])["data"]
    until = time.monotonic() + SECONDS
    while bridge.job(job)["data"]["state"] == "running" and time.monotonic() < until:
        time.sleep(0.05)
    assert bridge.job(job)["data"]["state"] == "done"
    assert {p.name: p.read_bytes() for p in root.iterdir()} == {"a.txt": b"one"}
    lines.append("Undo puts the files back")


def _hook(command: list[str], event: dict) -> None:
    done = subprocess.run(
        command,
        input=json.dumps(event).encode(),
        capture_output=True,
        timeout=SECONDS,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert done.stdout == done.stderr == b""


def _window(base: Path, lines: list[str]) -> None:
    """Open the real page in a hidden window, and wait until it shows what Python said."""
    import webview

    from revocamen.app import PAGE

    vault = Vault(base / "vault")
    window = webview.create_window(
        "Revocamen self-test", PAGE.as_uri(), hidden=True,
        js_api=Bridge(vault, base / "settings.json", lambda: None),
    )  # fmt: skip
    seen = []
    shown = ""

    def look() -> None:
        nonlocal shown
        until = time.monotonic() + SECONDS
        while not seen and time.monotonic() < until:
            shown = str(window.evaluate_js("document.getElementById('page').innerText"))
            if str(base / "project").casefold() in shown.casefold():
                seen.append(True)
            time.sleep(0.2)
        window.destroy()

    # If the window never gets ready, this ends the program instead of waiting for ever.
    guard = threading.Timer(SECONDS * 2, os._exit, (3,))
    guard.daemon = True
    guard.start()
    webview.start(look, gui="edgechromium", http_server=False, private_mode=True)
    guard.cancel()
    assert seen, f"the window showed only: {shown[:300]}"
    lines.append("The window opens and talks to Python")
