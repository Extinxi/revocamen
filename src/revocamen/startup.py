"""Starts the app in the background when the person signs in to Windows, if they chose that.

It must never touch another program's value, or be turned on by itself. Only the installed
program can be started this way: a copy run from the source has no fixed place.
"""

import os
import sys

if os.name == "nt":
    import winreg

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"  # under HKEY_CURRENT_USER
NAME = "Revocamen"


def available() -> bool:
    """Whether this is the installed program."""
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def command() -> str:
    """What Windows is to run."""
    return f'"{sys.executable}" --background'


def is_on(key: str = RUN) -> bool:
    """Whether Windows starts this very program. Raises OSError if that can't be read."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as run:
            return winreg.QueryValueEx(run, NAME)[0] == command()
    except FileNotFoundError:
        return False


def turn_on(key: str = RUN) -> None:
    """Raises RuntimeError if this isn't the installed program, and OSError if Windows
    refuses."""
    if not available():
        raise RuntimeError("Only the installed program can start with Windows.")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as run:
        winreg.SetValueEx(run, NAME, 0, winreg.REG_SZ, command())


def turn_off(key: str = RUN) -> None:
    """Take our value away, whatever it says. Nothing happens if there is none. Raises
    OSError if Windows refuses."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as run:
            winreg.DeleteValue(run, NAME)
    except FileNotFoundError:
        pass
