"""Opens the app window.

    python -m revocamen.app [vault folder]

It must never open a port, load anything from the internet, or run twice on the same
vault: a second start only brings the first window to the front.
"""

import ctypes
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from revocamen.bridge import Bridge
from revocamen.hook import DEFAULT_VAULT
from revocamen.vault import Vault, VaultError, hold_file

TITLE = "Revocamen"
PAGE = Path(__file__).with_name("ui") / "index.html"
SMALLEST = (900, 600)
STILL_WORKING = "Files are being saved or put back. Wait until that is done, then close."


def main(arguments: list[str]) -> int:
    """Run the app until its window is closed. Returns the exit code."""
    # Imported here, so that tests of the rest don't need a screen.
    import webview

    try:
        vault = Vault(Path(arguments[0]) if arguments else DEFAULT_VAULT)
        with _only_one(vault) as first:
            if not first:
                _bring_to_front()
                return 0
            return _run(webview, vault)
    except (VaultError, OSError) as error:
        text = str(error) if isinstance(error, VaultError) else "The saved copies can't be opened."
        _message(text)
        return 1


def _run(webview, vault: Vault) -> int:
    window = None

    def pick_folder() -> str | None:
        assert window is not None
        chosen = window.create_file_dialog(webview.FileDialog.FOLDER)
        return chosen[0] if chosen else None

    bridge = Bridge(vault, settings_file(), pick_folder, suggested_folders())
    window = webview.create_window(
        TITLE, PAGE.as_uri(), js_api=bridge, width=1120, height=760, min_size=SMALLEST,
        text_select=True, zoomable=True,
    )  # fmt: skip

    def closing() -> bool:
        if not bridge._may_close():
            _message(STILL_WORKING)
            return False
        bridge._stop_all()
        return True

    window.events.closing += closing
    # Private mode keeps nothing of what the page shows on disk.
    webview.start(http_server=False, private_mode=True, debug=False)
    return 0


def settings_file() -> Path:
    """Claude Code's own settings file for this user."""
    folder = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(folder) if folder else Path.home() / ".claude") / "settings.json"


def suggested_folders() -> list[Path]:
    """Documents and Desktop, wherever Windows has them now. OneDrive may have moved them."""
    if os.name != "nt":
        return [Path.home() / "Documents", Path.home() / "Desktop"]
    found = []
    for number in (5, 0):  # CSIDL_PERSONAL and CSIDL_DESKTOP
        text = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, number, None, 0, text) == 0:
            found.append(Path(text.value))
    return found


@contextmanager
def _only_one(vault: Vault) -> Iterator[bool]:
    with hold_file(vault.folder / "locks" / "app") as first:
        yield first


def _bring_to_front() -> None:
    if os.name == "nt":
        user32 = ctypes.WinDLL("user32")
        user32.FindWindowW.restype = ctypes.c_void_p
        window = ctypes.c_void_p(user32.FindWindowW(None, TITLE))
        if window:
            user32.ShowWindow(window, 9)  # SW_RESTORE, in case it was minimised
            user32.SetForegroundWindow(window)


def _message(text: str) -> None:
    if os.name == "nt":
        ctypes.WinDLL("user32").MessageBoxW(None, text, TITLE, 0x40)
    else:
        print(text, file=sys.stderr)


def start() -> None:
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    start()
