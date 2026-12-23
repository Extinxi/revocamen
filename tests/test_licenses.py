import importlib.util
from importlib.metadata import distribution
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "make_licenses", ROOT / "packaging" / "make_licenses.py"
)
assert _spec and _spec.loader
make_licenses = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_licenses)


def test_finds_the_text_that_a_package_brings() -> None:
    assert "MIT" in make_licenses.text_of(distribution("pytest"))


def test_a_part_without_a_text_stops_the_build(tmp_path: Path) -> None:
    info = tmp_path / "bare-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: bare\nVersion: 1\n")
    (info / "RECORD").write_text("bare-1.dist-info/METADATA,,\n")
    with pytest.raises(LookupError, match="bare"):
        make_licenses.text_of(distribution_in(tmp_path))


def distribution_in(folder: Path):
    from importlib.metadata import distributions

    return next(iter(distributions(path=[str(folder)])))
