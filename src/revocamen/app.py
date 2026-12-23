"""Opens the app window, and keeps the app going in the background when it is closed.

    python -m revocamen.app [--background] [vault folder]
    python -m revocamen.app --self-test       tries every part on files of its own
    python -m revocamen.app --quit            asks the running copy to end, and waits for it
    python -m revocamen.app --disconnect      takes our hooks out of Claude Code, and our
                                              value out of what starts with Windows
    python -m revocamen.app --remove-copies   deletes every saved copy, without asking

With --background the window starts hidden. The last three are for the installer and the
uninstaller, which ask first.

It must never open a port, load anything from the internet, or run twice on the same
vault: a second start only brings the first window to the front. It must never end while
files are being saved or put back, or be hidden without an icon to bring it back.
"""

import ctypes
import hashlib
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Literal, Protocol

from revocamen import startup
from revocamen.bridge import Bridge
from revocamen.claude_code import SettingsError, remove_hooks
from revocamen.hook import DEFAULT_VAULT
from revocamen.icons import WindowIcons
from revocamen.self_test import self_test
from revocamen.storage import remove_everything
from revocamen.tray import Tray
from revocamen.vault import Vault, VaultError, hold_file
from revocamen.watch import EVERY, Watch

TITLE = "Revocamen"
PAGE = Path(__file__).with_name("ui") / "index.html"
SMALLEST = (900, 600)
STILL_WORKING = "Files are being saved or put back. Wait until that is done, then close."
STAYS = (
    "Revocamen is still running",
    "It checks new tasks in the background. Quit it from the icon by the clock.",
)

RUNNING = "RevocamenIsRunning"  # a mutex, which revocamen.iss looks for too
QUIT = "RevocamenQuit"  # an event that every running copy waits for
QUIT_SECONDS = 15.0
LET_GO_SECONDS = 0.5  # Windows may need a moment to let go of the program's files

# Who closes the window: the person or `quit`, Windows because it shuts down, or something
# else, such as another program that ends this one.
Closer = Literal["person", "windows", "other"]


def main(arguments: list[str]) -> int:
    """Run the app until it is ended. Returns the exit code."""
    try:
        if arguments[:1] == ["--self-test"]:
            return self_test(Path(arguments[1]))
        if arguments == ["--quit"]:
            return _quit_running_copy(QUIT_SECONDS)
        if arguments == ["--disconnect"]:
            return _disconnect()
        if arguments == ["--remove-copies"]:
            return _remove_copies(DEFAULT_VAULT)
        folders = [argument for argument in arguments if argument != "--background"]
        if any(folder.startswith("--") for folder in folders):
            return 2  # never make a vault with the name of an option that we don't know
        hidden = "--background" in arguments
        vault = Vault(Path(folders[0]) if folders else DEFAULT_VAULT)
        with _only_one(vault) as first:
            if not first:
                if not hidden:
                    _bring_to_front(vault)
                return 0
            return _run(vault, hidden)
    except (VaultError, SettingsError, OSError) as error:
        text = "The saved copies can't be opened." if isinstance(error, OSError) else str(error)
        _message(text)
        return 1


class Screen(Protocol):
    """What `Running` needs of the window. Every method but `visible` returns at once, and
    any thread may call it."""

    has_icon: bool

    def show(self) -> None: ...
    def hide(self) -> None: ...
    def visible(self) -> bool: ...
    def close(self) -> None: ...
    def open_task(self, task_id: int) -> None: ...
    def notify(self, title: str, text: str, on_click: Callable[[], object]) -> None: ...
    def tell(self, text: str) -> None: ...
    def hold_up(self, reason: str) -> None: ...
    def remove_icon(self) -> None: ...


class Running:
    """What closing, quitting and coming back mean. Knows nothing about Windows."""

    def __init__(self, bridge: Bridge, screen: Screen, every: float = EVERY) -> None:
        self._bridge = bridge
        self._screen = screen
        self._watch = Watch(
            bridge, self.found, self.is_showing, every, on_caught_up=self.caught_up
        )
        self._quitting = False

    def begin(self) -> None:
        """Start to check new tasks."""
        self._watch.start()

    def open(self, task_id: int | None = None) -> None:
        """Bring the window up, and open a task in it if there is one."""
        self._screen.show()
        if task_id is not None:
            self._screen.open_task(task_id)

    def quit(self) -> None:
        """End the app for real, unless files are being worked on."""
        self._quitting = True
        self._screen.close()  # which asks `closing`

    def quit_if_free(self) -> None:
        """The same for the installer. It asks again by itself, so nothing is said here."""
        if self._bridge._may_close():
            self.quit()

    def closing(self, closer: Closer) -> bool:
        """Whether the window may close now, which ends the app. If not, it was hidden, or
        the person was told why."""
        free = self._bridge._may_close()
        if closer == "windows":
            # Nothing is stopped: another program may still keep Windows from shutting down.
            self._screen.hold_up("" if free else STILL_WORKING)
            return free
        if closer == "person" and not self._quitting and self._stays_open():
            self._screen.hide()
            self._say_that_it_stays()
            return False
        if not free:
            self._quitting = False
            self._screen.tell(STILL_WORKING)
            return False
        self._watch.stop()
        self._bridge._stop_all()
        self._screen.remove_icon()
        return True

    def found(self, task_id: int, not_asked: int, unsure: int) -> None:
        """Tell the person what they should look at, unless they turned that off."""
        try:
            if not self._bridge._choice("notify"):
                return
        except sqlite3.Error:
            pass  # better a notification too many than a deletion that nobody hears of
        title, text = found_words(not_asked, unsure)
        self._screen.notify(title, text, lambda: self.open(task_id))

    def caught_up(self, task_ids: list[int], not_asked: int, unsure: int) -> None:
        """The same, once for all tasks that ended while the app was closed."""
        try:
            if not self._bridge._choice("notify"):
                return
        except sqlite3.Error:
            pass
        title, text = found_words(not_asked, unsure, len(task_ids))
        only = task_ids[0] if len(task_ids) == 1 else None
        self._screen.notify(title, text, lambda: self.open(only))

    def is_showing(self, task_id: int) -> bool:
        """Whether the person has this task in front of them."""
        return self._bridge._on_page == task_id and self._screen.visible()

    def _stays_open(self) -> bool:
        if not self._screen.has_icon:
            return False  # nobody would find it again
        try:
            return self._bridge._choice("stay_open")
        except sqlite3.Error:
            return True

    def _say_that_it_stays(self) -> None:
        try:
            first = self._bridge._first_time("said_background")
        except sqlite3.Error:
            return
        if first:
            self._screen.notify(*STAYS, self.open)


def found_words(not_asked: int, unsure: int, earlier: int = 0) -> tuple[str, str]:
    """Title and text of a notification. Without any name, because others may see it.
    `earlier` is the number of tasks it is about, if they are not from just now.

    `unsure` counts deleted or emptied files that the check is unsure about. The words must
    not claim that nobody asked for those."""
    if not not_asked:
        if unsure == 1:
            return "1 change to look at", (
                "A file was deleted or emptied, and the check is unsure about it. "
                "Click to look at it."
            )
        return f"{unsure} changes to look at", (
            f"{unsure} files were deleted or emptied, and the check is unsure about them. "
            "Click to look at them."
        )
    title = "A change you didn't ask for" if not_asked == 1 else "Changes you didn't ask for"
    where = "the last task" if not earlier else "an earlier task"
    if earlier > 1:
        where = f"{earlier} earlier tasks"
    text = f"{not_asked} change{'s' if not_asked != 1 else ''} in {where}"
    if unsure:
        text += f", and {unsure} more to look at"
    return title, f"{text}. Click to look at {'it' if not_asked + unsure == 1 else 'them'}."


class _Window:
    """The real window, made by pywebview with Windows Forms, and the icon by the clock.

    A form may only be used on its own thread, so all work is put in that thread's queue.
    It is put there from that thread too: a menu must not be removed while it is calling.
    """

    def __init__(self, window: Any) -> None:
        self._window = window
        self._form: Any = None
        self._handle = 0
        self._tray: Tray | None = None
        self._icons: WindowIcons | None = None
        self.has_icon = False

    def attach(self, running: Running) -> None:
        """Take over what closing does, and make the icon. Call it on the form's thread."""
        from System.Windows.Forms import CloseReason

        self._form = self._window.native
        self._handle = self._form.Handle.ToInt64()

        # pywebview's own `closing` event doesn't say why, so this listens to the form.
        def closing(sender: Any, args: Any) -> None:
            closer: Closer = "other"
            if args.CloseReason == CloseReason.UserClosing:
                closer = "person"
            elif args.CloseReason == CloseReason.WindowsShutDown:
                closer = "windows"
            if not running.closing(closer):
                args.Cancel = True

        self._form.FormClosing += closing
        self._form.FormClosed += lambda sender, args: self.remove_icon()
        with suppress(Exception):  # the app works without an icon, but then never hides
            self._tray = Tray(self._form, running.open, running.quit)
            self.has_icon = True
        with suppress(Exception):  # the program's own icon is there without it
            self._icons = WindowIcons(self._form, self._follow_theme)

    def show(self) -> None:
        def work() -> None:
            from System.Windows.Forms import FormWindowState

            self._form.Show()
            if self._form.WindowState == FormWindowState.Minimized:
                # Unlike setting WindowState, this brings a maximised window back as one.
                handle = ctypes.c_void_p(self._form.Handle.ToInt64())
                ctypes.WinDLL("user32").ShowWindow(handle, 9)  # SW_RESTORE
            self._form.Activate()

        self._post(work)

    def hide(self) -> None:
        self._post(lambda: self._form.Hide())

    def visible(self) -> bool:
        # In front of all others. Behind another one, the person may see nothing of it.
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        return user32.GetForegroundWindow() == self._handle

    def close(self) -> None:
        self._post(lambda: self._form.Close())

    def open_task(self, task_id: int) -> None:
        def work() -> None:
            with suppress(Exception):  # the window is going
                self._window.evaluate_js(f"showFound({int(task_id)}); true")

        # It waits for the form's thread, so it must not run there.
        threading.Thread(target=work, daemon=True).start()

    def notify(self, title: str, text: str, on_click: Callable[[], object]) -> None:
        def work() -> None:
            if self._tray is not None:
                self._tray.notify(title, text, on_click)

        self._post(work)

    def tell(self, text: str) -> None:
        _message(text)

    def hold_up(self, reason: str) -> None:
        """Let Windows show why it can't shut down yet, or with "" that it can. Only works
        on the form's thread, where `closing` is called."""
        user32 = ctypes.WinDLL("user32")
        handle = ctypes.c_void_p(self._form.Handle.ToInt64())
        if reason:
            user32.ShutdownBlockReasonCreate(handle, ctypes.c_wchar_p(reason))
        else:
            user32.ShutdownBlockReasonDestroy(handle)

    def remove_icon(self) -> None:
        """At once, because the form's queue may never be read again. `closing` and
        FormClosed both call it on the form's thread."""
        self.has_icon = False
        icons, self._icons = self._icons, None
        if icons is not None:
            with suppress(Exception):
                icons.stop()
        tray, self._tray = self._tray, None
        if tray is not None:
            with suppress(Exception):
                tray.remove()

    def _follow_theme(self) -> None:
        if self._tray is not None:
            self._tray.follow_theme()

    def _post(self, work: Callable[[], object]) -> None:
        from System import Func, Type

        def safely() -> None:
            # An error here would become a .NET error window.
            with suppress(Exception):
                work()

        with suppress(Exception):  # the form is gone
            self._form.BeginInvoke(Func[Type](safely))


def _run(vault: Vault, hidden: bool) -> int:
    _tell_the_installer()
    # Before the slow part, so that a second start in the meantime isn't lost.
    come_back, quit_now = _Signal(_come_back_name(vault)), _Signal(QUIT)
    # Imported here, so that tests of the rest don't need a screen.
    import webview

    window = None

    def pick_folder() -> str | None:
        assert window is not None
        chosen = window.create_file_dialog(webview.FileDialog.FOLDER)
        return chosen[0] if chosen else None

    bridge = Bridge(vault, settings_file(), pick_folder, suggested_folders())
    window = webview.create_window(
        TITLE, PAGE.as_uri(), js_api=bridge, width=1120, height=760, min_size=SMALLEST,
        text_select=True, zoomable=True, hidden=hidden,
    )  # fmt: skip
    screen = _Window(window)
    running = Running(bridge, screen)

    def ready() -> None:
        screen.attach(running)
        if hidden and not screen.has_icon:
            running.open()
        running.begin()
        _on(come_back, running.open)
        _on(quit_now, running.quit_if_free)

    # pywebview calls this on the form's own thread, when the form exists but isn't shown.
    window.events.before_show += ready
    # Private mode keeps nothing of what the page shows on disk.
    webview.start(gui="edgechromium", http_server=False, private_mode=True, debug=False)
    return 0


def _disconnect() -> int:
    if startup.available():
        # If this fails, Windows only finds no program to start. The hooks matter more.
        with suppress(OSError):
            startup.turn_off()
    remove_hooks(settings_file())
    return 0


def _remove_copies(folder: Path) -> int:
    # Opening a vault that isn't there would make one.
    if (folder / "vault.db").exists():
        vault = Vault(folder)
        remove_everything(vault)
        for path in (folder / "locks" / "all", folder / "locks", folder):
            with suppress(OSError):  # something in it isn't ours
                path.rmdir() if path.is_dir() else path.unlink()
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


# --- Two copies of the program


@contextmanager
def _only_one(vault: Vault) -> Iterator[bool]:
    with hold_file(vault.folder / "locks" / "app") as first:
        yield first


class _Signal:
    """A named event of Windows, which one copy of the program sets and another waits for.
    It is there for as long as one of them has it, and only for this user's session."""

    def __init__(self, name: str) -> None:
        self._kernel32 = _kernel32()
        # Resets itself when a waiting thread has seen it.
        handle = self._kernel32.CreateEventW(None, False, False, f"Local\\{name}")
        if not handle:
            raise OSError(ctypes.get_last_error(), "No event")
        self._handle = ctypes.c_void_p(handle)

    def set(self) -> None:
        self._kernel32.SetEvent(self._handle)

    def reset(self) -> None:
        self._kernel32.ResetEvent(self._handle)

    def wait(self) -> bool:
        """Wait for as long as it takes. False if that isn't possible any more."""
        return self._kernel32.WaitForSingleObject(self._handle, 0xFFFFFFFF) == 0


def _on(signal: _Signal, action: Callable[[], object]) -> None:
    """Do something each time a signal is set, in a thread of its own."""

    def work() -> None:
        while signal.wait():
            with suppress(Exception):  # the next one may go well
                action()

    threading.Thread(target=work, daemon=True).start()


def _come_back_name(vault: Vault) -> str:
    """Each vault has a window of its own."""
    folder = os.path.normcase(vault.folder)
    return f"RevocamenComeBack-{hashlib.sha256(os.fsencode(folder)).hexdigest()[:16]}"


def _bring_to_front(vault: Vault) -> None:
    """Ask the first copy to show its window. Showing it from here wouldn't tell pywebview
    and Windows Forms, which would go on as if it were hidden."""
    if os.name == "nt":
        # Windows lets only the program that the person just used hand over the front.
        ctypes.WinDLL("user32").AllowSetForegroundWindow(ctypes.c_uint32(0xFFFFFFFF))
        _Signal(_come_back_name(vault)).set()


def _tell_the_installer() -> None:
    """Hold a name that the installer looks for, so that it asks to close the app first."""
    if os.name == "nt":
        _kernel32().CreateMutexW(None, False, RUNNING)


def _is_running() -> bool:
    kernel32 = _kernel32()
    handle = kernel32.OpenMutexW(0x00100000, False, RUNNING)  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(ctypes.c_void_p(handle))  # or it would be there because of us
    return bool(handle)


def _quit_running_copy(seconds: float) -> int:
    """Ask until no copy runs any more. Returns 1 if one still does after `seconds`, for
    example because it is saving files."""
    if os.name != "nt" or not _is_running():
        return 0
    signal = _Signal(QUIT)
    until = time.monotonic() + seconds
    while _is_running():
        if time.monotonic() >= until:
            signal.reset()  # it must not end later, when nobody expects it
            return 1
        signal.set()
        time.sleep(0.05)
    signal.reset()
    time.sleep(LET_GO_SECONDS)
    return 0


def _kernel32() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for name in ("CreateEventW", "CreateMutexW", "OpenMutexW"):
        getattr(kernel32, name).restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    return kernel32


def _message(text: str) -> None:
    if os.name == "nt":
        # MB_ICONINFORMATION and MB_SETFOREGROUND, because our window may be hidden.
        ctypes.WinDLL("user32").MessageBoxW(None, text, TITLE, 0x40 | 0x10000)
    else:
        print(text, file=sys.stderr)


def start() -> None:
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    start()
