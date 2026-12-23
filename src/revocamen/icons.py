"""Which raven to show where: white on dark, black on light, as Windows is set now.

The taskbar and the area by the clock follow one setting of Windows, and the bar at the top
of a window follows another. The program file's own icon can't change, so it isn't here.
"""

import ctypes
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

if os.name == "nt":
    import winreg

THEME = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"  # in HKEY_CURRENT_USER
TASKBAR, WINDOWS = "SystemUsesLightTheme", "AppsUseLightTheme"


def is_light(setting: str, key: str = THEME) -> bool:
    """Whether TASKBAR or WINDOWS is light. If Windows doesn't say, it is what Windows
    does without the setting: a dark taskbar and light windows."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as theme:
            return bool(winreg.QueryValueEx(theme, setting)[0])
    except OSError:
        return setting == WINDOWS


def icon_file(light: bool) -> Path:
    """The raven for a light or a dark place: beside this file in the package, or in `docs`
    when run from the source."""
    name = "raven-black.ico" if light else "raven-white.ico"
    packed = Path(__file__).with_name(name)
    if packed.is_file():
        return packed
    return Path(__file__).resolve().parents[2] / "docs" / "assets" / name


class WindowIcons:
    """Keeps the right raven on a window. Make it and use it on the window's own thread."""

    def __init__(self, form: Any, on_change: Callable[[], object]) -> None:
        """Put the icons on. `form` is pywebview's native window. `on_change` is called on
        its thread after Windows' theme changed."""
        from Microsoft.Win32 import SystemEvents
        from System import Func, Type

        self._form = form
        self._kept: tuple[Any, Any] | None = None  # a window's icons must stay alive

        def work() -> None:
            try:
                self.put_on()
                on_change()
            except Exception:  # noqa: BLE001 - an old icon is no reason for an error window
                pass

        def changed(sender: Any, args: Any) -> None:
            # Comes in a thread of Windows' own, also for things other than the theme.
            try:
                form.BeginInvoke(Func[Type](work))
            except Exception:  # noqa: BLE001 - the window is gone
                pass

        self._events, self._changed = SystemEvents, changed
        self.put_on()
        SystemEvents.UserPreferenceChanged += changed

    def put_on(self) -> None:
        """Set the small icon, for the window's own bar, and the large one, for the taskbar."""
        from System.Drawing import Icon
        from System.Windows.Forms import SystemInformation

        small = Icon(str(icon_file(is_light(WINDOWS))), SystemInformation.SmallIconSize)
        large = Icon(str(icon_file(is_light(TASKBAR))), SystemInformation.IconSize)
        send = ctypes.WinDLL("user32").SendMessageW
        send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
        handle = self._form.Handle.ToInt64()
        for which, icon in ((0, small), (1, large)):  # ICON_SMALL and ICON_BIG
            send(handle, 0x0080, which, icon.Handle.ToInt64())  # WM_SETICON
        self._kept = small, large

    def stop(self) -> None:
        """Listen no more. Windows would otherwise hold on to the window for ever."""
        self._events.UserPreferenceChanged -= self._changed
