"""The raven in the notification area by the clock, with its menu and notifications.

It must never show the text of a request, or the name of a file or folder: a notification
can be read over somebody's shoulder and stays in Windows' own list. Whoever calls `notify`
gives it nothing of the kind.

Windows only. pywebview has loaded Windows Forms by the time a `Tray` is made, and nothing
of it is imported before that, so that tests can import this file anywhere.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

NAME = "Revocamen"
SECONDS = 10  # Windows uses its own time for this since Windows Vista


def icon_file() -> Path:
    """Our raven: beside this file in the package, or in `docs` when run from the source."""
    packed = Path(__file__).with_name("raven.ico")
    if packed.is_file():
        return packed
    return Path(__file__).resolve().parents[2] / "docs" / "assets" / "raven.ico"


class Tray:
    """The icon. Make it and use it on the window's own thread only."""

    def __init__(
        self, form: Any, on_open: Callable[[], object], on_quit: Callable[[], object]
    ) -> None:
        """Show the icon. `form` is pywebview's native window. `on_open` and `on_quit` are
        called on its thread, and must not close anything before they return: the menu
        that called them is still in use."""
        import clr

        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        import System.Windows.Forms as WinForms
        from System.Drawing import Font, FontStyle

        self._forms = WinForms
        self._on_click: Callable[[], object] = on_open

        self._menu = WinForms.ContextMenuStrip()
        open_it = WinForms.ToolStripMenuItem("Open Revocamen")
        open_it.Font = Font(open_it.Font, FontStyle.Bold)
        open_it.Click += lambda sender, args: on_open()
        quit_it = WinForms.ToolStripMenuItem("Quit")
        quit_it.Click += lambda sender, args: on_quit()
        self._menu.Items.Add(open_it)
        self._menu.Items.Add(quit_it)

        def clicked(sender: Any, args: Any) -> None:
            # The first half of a double-click is a click too, so this covers both.
            if args.Button == WinForms.MouseButtons.Left:
                on_open()

        self._icon = WinForms.NotifyIcon()
        self._icon.Icon = self._picture(form)
        self._icon.Text = NAME
        self._icon.ContextMenuStrip = self._menu
        self._icon.MouseClick += clicked
        self._icon.BalloonTipClicked += lambda sender, args: self._on_click()
        self._icon.Visible = True

    def notify(self, title: str, text: str, on_click: Callable[[], object]) -> None:
        """Show one notification. A click on it calls `on_click` of the newest one."""
        self._on_click = on_click
        no_picture = getattr(self._forms.ToolTipIcon, "None")
        self._icon.ShowBalloonTip(SECONDS * 1000, title, text, no_picture)

    def remove(self) -> None:
        """Take the icon away. Without this, Windows shows a dead one until the mouse
        passes over it. May be called again."""
        self._icon.Visible = False
        self._icon.Dispose()

    def _picture(self, form: Any) -> Any:
        from System.Drawing import Icon

        try:
            return Icon(str(icon_file()), self._forms.SystemInformation.SmallIconSize)
        except Exception:  # noqa: BLE001 - an icon without our picture is better than none
            return form.Icon
