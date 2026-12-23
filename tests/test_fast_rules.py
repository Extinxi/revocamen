"""Reading access rules the fast way must give the same text as the careful way."""

import ctypes
import os
from pathlib import Path
from typing import Any

import pytest
from conftest import EVERY_USER, icacls, keep_to_owner, windows, write

from revocamen import vault as vault_module
from revocamen.scan import long_path
from revocamen.vault import Vault

pytestmark = windows


def set_raw(path: Path, rules: str) -> None:
    """Give a file exactly these rules, without what Windows' newer functions add."""
    advapi32, kernel32 = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")
    descriptor = ctypes.c_void_p()
    assert advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        ctypes.c_wchar_p(rules), 1, ctypes.byref(descriptor), None
    )
    try:
        assert advapi32.SetFileSecurityW(ctypes.c_wchar_p(str(path)), 4, descriptor)
    finally:
        kernel32.LocalFree(descriptor)


def many(number: int) -> str:
    return "".join(f"(A;;FR;;;S-1-5-21-1-2-3-{1000 + n})" for n in range(number))


@pytest.fixture
def made_up(tmp_path: Path) -> dict[str, Path]:
    open_folder, plain = tmp_path / "open", tmp_path / "plain"
    open_folder.mkdir()
    plain.mkdir()
    icacls(str(open_folder), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    user = vault_module._current_user_sid()
    mine = f"(A;;FA;;;{user})"
    files = {name: write(plain / f"{name}.txt", b"x") for name in (
        "usual", "granted", "private", "empty", "none", "long",
        "old style", "old style, none marked", "old style, two", "denied", "unreadable",
    )}  # fmt: skip
    icacls(str(files["granted"]), "/grant", f"*{EVERY_USER}:R")
    keep_to_owner(files["private"])
    set_raw(files["empty"], "D:P")
    set_raw(files["none"], "D:NO_ACCESS_CONTROL")
    set_raw(files["long"], f"D:PAI{mine}{many(60)}")
    set_raw(files["old style"], f"D:{mine}(A;ID;FR;;;{EVERY_USER})")
    set_raw(files["old style, none marked"], f"D:{mine}(A;;FR;;;{EVERY_USER})")
    set_raw(files["old style, two"], f"D:(A;ID;FA;;;{user})(A;ID;FR;;;{EVERY_USER})(A;ID;FA;;;SY)")
    set_raw(files["denied"], f"D:PAI(D;;FR;;;{EVERY_USER}){mine}")
    set_raw(files["unreadable"], "D:P(D;;RC;;;OW)(A;;0x100000;;;WD)")
    # A moved file keeps what it inherited from the folder it was in.
    write(open_folder / "moved.txt", b"x")
    files["moved"] = plain / "moved.txt"
    os.rename(open_folder / "moved.txt", files["moved"])
    files["deep"] = write(plain / ("d" * 120) / ("e" * 120) / "deep.txt", b"x")
    files["inherited"] = write(open_folder / "inherited.txt", b"x")
    files["missing"] = plain / "missing.txt"
    files["folder"] = plain
    files["open folder"] = open_folder
    return files


def careful(paths: dict[str, Path]) -> dict[str, str]:
    return {name: vault_module._access_rules(long_path(path)) for name, path in paths.items()}


def test_the_same_text_both_ways(made_up: dict[str, Path]) -> None:
    expected = careful(made_up)
    assert expected["missing"] == "" and expected["usual"] and expected["old style"]
    for read in (vault_module._shared_reader(), vault_module._shared_reader()):
        for _ in range(2):  # the second time, the texts come from the first
            assert {name: read(long_path(path)) for name, path in made_up.items()} == expected


def test_the_same_bytes_in_two_folders_are_not_taken_for_the_same(tmp_path: Path) -> None:
    """Windows calls a rule inherited if the folder above has it. So the same bytes mean
    different things in different folders."""
    one, other = tmp_path / "one", tmp_path / "other"
    one.mkdir()
    other.mkdir()
    icacls(str(one), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    paths = {}
    for folder in (one, other):
        for name in ("a.txt", "b.txt"):
            paths[f"{folder.name}/{name}"] = path = write(folder / name, b"x")
            set_raw(path, f"D:(A;;FA;;;{vault_module._current_user_sid()})(A;;FR;;;{EVERY_USER})")
    raw = {vault_module._raw_rules(long_path(path)) for path in paths.values()}
    assert len(raw) == 1 and None not in raw
    read = vault_module._shared_reader()
    assert {name: read(long_path(path)) for name, path in paths.items()} == careful(paths)


def test_windows_works_out_each_kind_once_per_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    for n in range(40):
        write(root / f"folder {n % 2}" / f"{n}.txt", b"x")
    keep_to_owner(root / "folder 0" / "0.txt")
    vault = Vault(tmp_path / "vault")
    first = vault.snapshot(root)
    real, asked = vault_module._access_rules, []

    def noted(path: str) -> str:
        asked.append(path)
        return real(path)

    monkeypatch.setattr(vault_module, "_access_rules", noted)
    monkeypatch.setattr(vault_module, "RULE_THREADS", 1)  # two could ask at the same moment
    second = vault.snapshot(root)
    assert len([path for path in asked if path.endswith(".txt")]) == 3
    before, after = vault.entries(first), vault.entries(second)
    assert {path: entry.rules for path, entry in after.items()} == {
        path: entry.rules for path, entry in before.items()
    }


def test_a_change_of_rules_is_seen_at_once(made_up: dict[str, Path]) -> None:
    path = long_path(made_up["usual"])
    read = vault_module._shared_reader()
    before = read(path)
    keep_to_owner(made_up["usual"])
    assert read(path) == vault_module._access_rules(path) != before


def test_a_file_that_takes_the_name_does_not_lend_its_rules(
    made_up: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name stands for another file just while its rules are turned into text."""
    usual, private = long_path(made_up["usual"]), long_path(made_up["private"])
    sibling = long_path(write(made_up["usual"].with_name("sibling.txt"), b"x"))
    assert vault_module._raw_rules(sibling) == vault_module._raw_rules(usual)
    real = vault_module._access_rules
    expected = real(sibling)

    def swapped(path: str) -> str:
        if path == usual:
            os.replace(private, usual)
        return real(path)

    read = vault_module._shared_reader()
    monkeypatch.setattr(vault_module, "_access_rules", swapped)
    assert read(usual) != expected
    assert read(sibling) == expected


def test_rules_that_cannot_be_read_fast_are_read_as_before(
    made_up: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert vault_module._raw_rules(long_path(made_up["long"])) is None
    monkeypatch.setattr(vault_module, "_raw_rules", lambda path: None)
    read = vault_module._shared_reader()
    assert {name: read(long_path(path)) for name, path in made_up.items()} == careful(made_up)


@pytest.mark.parametrize("number", [0, 1, 15, 16, 17, 1000])
def test_threads_keep_every_item_in_order(number: int) -> None:
    items = list(range(number))
    assert vault_module._in_threads(lambda item: item * 2, items) == [n * 2 for n in items]


@pytest.mark.parametrize("bad", [0, 7, 99])
def test_one_error_stops_everything(
    bad: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    for n in range(100):
        write(root / f"{n:02}.txt", str(n).encode())
    vault = Vault(tmp_path / "vault")
    first = vault.snapshot(root)
    real = vault_module._file_rules

    def fails(path: str, *rest: Any) -> str | None:
        if path.endswith(f"{bad:02}.txt"):
            raise MemoryError
        return real(path, *rest)

    monkeypatch.setattr(vault_module, "_file_rules", fails)
    with pytest.raises(MemoryError):
        vault.snapshot(root)
    assert [row[0] for row in vault.snapshots()] == [first]


def test_rules_without_a_length_are_read_the_careful_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise all files whose length Windows doesn't tell would share one text."""
    monkeypatch.setattr(vault_module, "_file_security", lambda: lambda *_: 1)
    assert vault_module._raw_rules(str(write(tmp_path / "a.txt", b"x"))) is None
