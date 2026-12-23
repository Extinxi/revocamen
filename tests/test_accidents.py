"""Runs the staged accidents, so that an undo that gets worse is noticed."""

import runpy
import shutil
from pathlib import Path

import pytest
from conftest import windows

ACCIDENTS = runpy.run_path(str(Path(__file__).resolve().parents[1] / "accidents" / "run.py"))
SWAP = "19"  # a file and a folder that swapped places are left alone, on purpose


@windows
@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
@pytest.mark.parametrize("accident", ACCIDENTS["ACCIDENTS"], ids=lambda a: a.id)
def test_every_accident_can_be_undone(accident) -> None:
    score = ACCIDENTS["stage"](
        accident, lambda home, work: ACCIDENTS["with_revocamen"](accident, home, work, None)
    )
    assert score.seen
    assert score.told if accident.id == SWAP else score.right


def test_nothing_outside_the_throwaway_folder_can_be_named(tmp_path: Path) -> None:
    home = ACCIDENTS["Home"](tmp_path)
    for name in ("..", "", ".", "../x", "a/../../x", str(tmp_path.parent), "C:/x", "\\x"):
        with pytest.raises(ValueError):
            home.path(name)
