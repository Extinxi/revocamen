import sys
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from conftest import windows
from revocamen import app, startup

if sys.platform == "win32":
    import winreg

PARENT = r"Software\Revocamen tests"
PROGRAM = r"C:\Some place\Revocamen.exe"


@pytest.fixture
def key() -> Iterator[str]:
    """A key of the test's own. The real Run key is never opened here."""
    path = rf"{PARENT}\{uuid4().hex}"
    winreg.CreateKey(winreg.HKEY_CURRENT_USER, path).Close()
    yield path
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, PARENT)
    except OSError:
        pass  # another test run is using it


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", PROGRAM)


def values(key: str) -> dict[str, str]:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
        number = winreg.QueryInfoKey(opened)[1]
        return {name: value for name, value, _ in (winreg.EnumValue(opened, n) for n in range(number))}


@windows
def test_our_value_and_nothing_else(key: str, installed: None) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as opened:
        winreg.SetValueEx(opened, "Other", 0, winreg.REG_SZ, "other.exe")
    assert not startup.is_on(key)
    startup.turn_off(key)  # nothing to take away
    assert values(key) == {"Other": "other.exe"}

    startup.turn_on(key)
    startup.turn_on(key)
    assert startup.is_on(key)
    assert values(key) == {"Other": "other.exe", "Revocamen": f'"{PROGRAM}" --background'}

    startup.turn_off(key)
    assert not startup.is_on(key) and values(key) == {"Other": "other.exe"}


@windows
def test_a_value_for_another_place_does_not_count(
    key: str, installed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    startup.turn_on(key)
    monkeypatch.setattr(sys, "executable", r"D:\Revocamen.exe")
    assert not startup.is_on(key)
    startup.turn_off(key)  # but it is ours, so it goes
    assert values(key) == {}


@windows
def test_a_key_that_is_not_there(installed: None) -> None:
    missing = rf"{PARENT}\{uuid4().hex}"
    assert not startup.is_on(missing)
    startup.turn_off(missing)


@windows
def test_only_the_installed_program(key: str) -> None:
    assert not startup.available()
    with pytest.raises(RuntimeError):
        startup.turn_on(key)
    assert values(key) == {}


@pytest.mark.parametrize("installed_program", [True, False])
def test_disconnect_takes_both_away(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, installed_program: bool
) -> None:
    done: list[object] = []

    def fail() -> None:
        done.append("start")
        raise PermissionError

    monkeypatch.setattr(startup, "available", lambda: installed_program)
    monkeypatch.setattr(startup, "turn_off", fail)
    monkeypatch.setattr(app, "settings_file", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(app, "remove_hooks", done.append)
    assert app.main(["--disconnect"]) == 0
    hooks = tmp_path / "settings.json"
    assert done == (["start", hooks] if installed_program else [hooks])


def test_an_unknown_option_never_becomes_a_vault(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert app.main(["--something"]) == 2
    assert list(tmp_path.iterdir()) == []
