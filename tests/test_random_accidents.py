"""Random tasks and restores, to find mixtures that nobody thought of writing a test for.

A failure names its number. The same number always gives the same files and changes.
"""

import random
from collections.abc import Collection
from pathlib import Path

import pytest
from conftest import write

from revocamen.restore import Report, apply, plan
from revocamen.vault import Vault

FOLDERS = ("", "a/", "a/b/", "c/", "æ ø/")
MY_EDIT = b"my own newer work"


def files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def remove(root: Path, path: str) -> None:
    full = (root / path).resolve(strict=True)
    assert full.is_relative_to(root.resolve())
    full.unlink()


def random_task(dice: random.Random, root: Path) -> None:
    """Do to the files what an AI tool might do."""
    for number in range(dice.randint(1, 12)):
        now = files(root)
        if not now:
            return
        path, other = dice.choice(sorted(now)), dice.choice(sorted(now))
        new = f"{dice.choice(FOLDERS)}new{number}.txt"
        match dice.choice(["delete", "edit", "move", "create", "copy", "swap", "empty"]):
            case "delete":
                remove(root, path)
            case "edit":
                write(root / path, dice.randbytes(20))
            case "move":
                (root / new).parent.mkdir(parents=True, exist_ok=True)
                (root / path).rename(root / new)
            case "create":
                write(root / new, dice.randbytes(9))
            case "copy":
                write(root / new, now[path])
            case "swap":
                write(root / path, now[other])
                write(root / other, now[path])
            case "empty":
                folder = dice.choice(FOLDERS[1:])
                for inside in [name for name in now if name.startswith(folder)]:
                    remove(root, inside)


def check(
    report: Report, wanted: dict[str, bytes], now: dict[str, bytes], mine: Collection[str]
) -> None:
    """Every file is as wanted, or the report says that it isn't."""
    told = {r.path for r in report.results if r.status in ("skipped", "failed")}
    for path in wanted.keys() | now.keys():
        assert now.get(path) == wanted.get(path) or path in told or path in mine, path
    for result in report.results:
        if result.status in ("restored", "already"):
            assert now.get(result.path) == wanted.get(result.path), result
        if result.status == "removed":
            assert result.path not in now


@pytest.mark.parametrize("number", range(60))
def test_nothing_is_lost_in_silence(tmp_path: Path, number: int) -> None:
    dice = random.Random(number)
    root = tmp_path / "root"
    root.mkdir()
    for name in range(12):
        write(root / f"{dice.choice(FOLDERS)}{name}.txt", dice.randbytes(dice.choice([0, 5, 300])))
    vault = Vault(tmp_path / "vault")
    first, before = vault.snapshot(root), files(root)

    random_task(dice, root)
    second = vault.snapshot(root)
    mine = {dice.choice(sorted(files(root)))} if files(root) and dice.random() < 0.5 else set()
    for path in mine:
        write(root / path, MY_EDIT)
    unrestored = files(root)

    report = apply(vault, plan(vault, first, second))
    restored = files(root)
    check(report, before, restored, mine)
    assert all(restored[path] == MY_EDIT for path in mine)

    # An undo can be undone.
    assert report.finished is not None
    back = apply(vault, plan(vault, report.restore_point, report.finished))
    check(back, unrestored, files(root), ())
