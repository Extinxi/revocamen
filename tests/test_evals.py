"""The cases in evals/described must be sound before anything is scored on them."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from revocamen.describe import BROKEN, NO_COPY, Description

EVALS = Path(__file__).resolve().parent.parent / "evals"


@pytest.fixture(scope="module")
def run() -> ModuleType:
    spec = importlib.util.spec_from_file_location("evals_run", EVALS / "run.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["evals_run"] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("name", "number"), [("tuning", 10), ("closed", 5)])
def test_cases_give_the_changes_they_have_labels_for(
    run: ModuleType, tmp_path: Path, name: str, number: int
) -> None:
    cases = run.load(EVALS / "described" / f"{name}.json", tmp_path)
    assert len({case.id for case in cases}) == number
    for case in cases:
        assert set(case.labels) <= {"asked", "needed", "not_asked"}
        for found in case.descriptions:
            assert BROKEN not in found.facts and NO_COPY not in found.facts
            office = found.path.endswith((".docx", ".xlsx"))
            assert found.excerpt or not office


def test_handwritten_cases_still_load(run: ModuleType, tmp_path: Path) -> None:
    cases = run.load(EVALS / "open" / "cases.json", tmp_path)
    moved = [d for case in cases for d in case.descriptions if d.kind == "moved"]
    assert moved and all(d.old_path and " -> " not in d.path for d in moved)


def test_table(run: ModuleType) -> None:
    some = [Description("a", "edited", (), "")] * 4
    cases = [
        run.Case("1", "x", some, ["not_asked", "not_asked", "not_asked", "asked"]),
        run.Case("2", "x", some, ["asked", "asked", "needed", "needed"]),
    ]
    given = [["not_asked", "unsure", "asked", "asked"], ["asked", "not_asked", "asked", "asked"]]
    last = run.table(cases, {"Method": given}).splitlines()[-1]
    assert last == "| Method | 50% (1 of 2) | 33% (1 of 3) | 1 | 12% (1 of 8) | 1 of 1 |"
