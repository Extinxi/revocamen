"""Scores the checker on a set of cases with the real local model.

    python evals/run.py evals/described/tuning.json --mistakes
    python evals/run.py evals/described/closed.json

It must never be given real user data, and it shows only totals for closed cases.

Two kinds of cases work. Those in `described/` hold files before and after, which are
written to a temporary folder, saved in a vault, compared and described, so that the whole
way is tested. Those in `open/` and `holdout/` hold descriptions written by hand.
"""

import argparse
import json
import re
import statistics
import sys
import tempfile
import time
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from revocamen.changes import compare  # noqa: E402
from revocamen.check import Finding, Model, Progress, check  # noqa: E402
from revocamen.describe import Description, describe  # noqa: E402
from revocamen.vault import Vault  # noqa: E402

METHODS = ("Shared words", "Whole list and one by one", "The same, plus thinking")


@dataclass(frozen=True)
class Case:
    id: str
    request: str
    descriptions: list[Description]
    labels: list[str]  # the right answers, in the same order


# --- Making the cases


def load(path: Path, work: Path) -> list[Case]:
    """Return the cases in a file. `work` must be a new, empty folder.

    Raises ValueError if the labels of a case don't match the changes its files give.
    """
    cases = json.loads(path.read_text(encoding="utf-8"))
    vault = Vault(work / "vault")
    return [
        _by_hand(case) if "changes" in case else _from_files(case, vault, work / f"case-{n}")
        for n, case in enumerate(cases)
    ]


def _by_hand(case: dict[str, Any]) -> Case:
    descriptions = []
    for change in case["changes"]:
        old, arrow, new = change["path"].partition(" -> ")
        descriptions.append(
            Description(
                new if arrow else old,
                change["action"],
                (change["summary"],),
                "",
                old if arrow else None,
            )
        )
    return Case(
        case["id"], case["request"], descriptions, [change["label"] for change in case["changes"]]
    )


def _from_files(case: dict[str, Any], vault: Vault, root: Path) -> Case:
    root.mkdir()
    for name, content in case["before"].items():
        _write(root, name, content)
    first = vault.snapshot(root)
    # Moves first, so that a new file can take the old name.
    for name, content in case["after"].items():
        if isinstance(content, dict) and "moved_from" in content:
            target = _inside(root, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            _inside(root, content["moved_from"]).rename(target)
    for name, content in case["after"].items():
        if content is None:
            _inside(root, name).unlink()
        elif not (isinstance(content, dict) and "moved_from" in content):
            _write(root, name, content)
    changes = compare(vault, first, vault.snapshot(root)).changes
    labels = case["labels"]
    if {change.path for change in changes} != labels.keys():
        raise ValueError(f"The labels of case {case['id']} don't match its files.")
    return Case(
        case["id"],
        case["request"],
        [describe(vault, change) for change in changes],
        [labels[change.path] for change in changes],
    )


def _inside(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"A case names a file outside its folder: {name}")
    return path


def _write(root: Path, name: str, content: Any) -> None:
    path = _inside(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_bytes(content.encode())
    elif "word" in content:
        _write_word(path, content["word"])
    elif "excel" in content:
        _write_excel(path, content["excel"])
    elif "encoding" in content:
        path.write_bytes(content["text"].encode(content["encoding"]))
    else:
        # Stands for a picture or program. The seed makes contents equal or different.
        block = b"\0" + sha256(content["seed"].encode()).digest()
        path.write_bytes((block * (content["bytes"] // len(block) + 1))[: content["bytes"]])


_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_OPEN = "http://schemas.openxmlformats.org"
_TYPE = "application/vnd.openxmlformats-officedocument"


def _write_word(path: Path, paragraphs: Sequence[str]) -> None:
    body = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'
        for text in paragraphs
    )
    main = f'<w:document xmlns:w="{_OPEN}/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    _write_package(
        path,
        "word/document.xml",
        {"word/document.xml": (main, f"{_TYPE}.wordprocessingml.document.main+xml")},
    )


def _write_excel(path: Path, sheets: dict[str, list[list[Any]]]) -> None:
    space = f'xmlns="{_OPEN}/spreadsheetml/2006/main"'
    links = f'xmlns:r="{_OPEN}/officeDocument/2006/relationships"'
    names = "".join(
        f'<sheet name="{escape(name)}" sheetId="{n}" r:id="rId{n}"/>'
        for n, name in enumerate(sheets, 1)
    )
    parts = {
        "xl/workbook.xml": (
            f"<workbook {space} {links}><sheets>{names}</sheets></workbook>",
            f"{_TYPE}.spreadsheetml.sheet.main+xml",
        )
    }
    for n, rows in enumerate(sheets.values(), 1):
        data = "".join(
            f'<row r="{r}">{"".join(_cell(value, r, c) for c, value in enumerate(row))}</row>'
            for r, row in enumerate(rows, 1)
        )
        parts[f"xl/worksheets/sheet{n}.xml"] = (
            f"<worksheet {space}><sheetData>{data}</sheetData></worksheet>",
            f"{_TYPE}.spreadsheetml.worksheet+xml",
        )
    relations = "".join(
        f'<Relationship Id="rId{n}" Type="{_OPEN}/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{n}.xml"/>'
        for n in range(1, len(sheets) + 1)
    )
    _write_package(path, "xl/workbook.xml", parts, {"xl/_rels/workbook.xml.rels": relations})


def _cell(value: Any, row: int, column: int) -> str:
    place = f'r="{chr(ord("A") + column)}{row}"'
    if isinstance(value, str) and value.startswith("="):
        return f"<c {place}><f>{escape(value[1:])}</f></c>"
    if isinstance(value, str):
        return f'<c {place} t="inlineStr"><is><t>{escape(value)}</t></is></c>'
    return f"<c {place}><v>{value}</v></c>"


def _write_package(
    path: Path,
    main: str,
    parts: dict[str, tuple[str, str]],
    relations: dict[str, str] | None = None,
) -> None:
    types = "".join(f'<Override PartName="/{n}" ContentType="{t}"/>' for n, (_, t) in parts.items())
    space = f'xmlns="{_OPEN}/package/2006/relationships"'
    top = (
        f'<Relationship Id="rId1" Type="{_OPEN}/officeDocument/2006/relationships/officeDocument" '
        f'Target="{main}"/>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr(
            "[Content_Types].xml",
            f'{_HEAD}<Types xmlns="{_OPEN}/package/2006/content-types"><Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f"{types}</Types>",
        )
        for name, content in ({"_rels/.rels": top} | (relations or {})).items():
            package.writestr(name, f"{_HEAD}<Relationships {space}>{content}</Relationships>")
        for name, (content, _) in parts.items():
            package.writestr(name, _HEAD + content)


# --- Scoring


def shared_words(case: Case) -> list[str]:
    """The simple rule to compare with: a change that shares no word of four letters or
    more with the request wasn't asked for."""
    asked = _words(case.request)
    return [
        "asked" if asked & _words(f"{d.old_path} {d.path} {d.facts} {d.excerpt}") else "not_asked"
        for d in case.descriptions
    ]


def _words(text: str) -> set[str]:
    return {word.lower() for word in re.findall(r"[^\W\d_]{4,}", text)}


def table(cases: Sequence[Case], answers: dict[str, list[list[str]]]) -> str:
    """The scores as a Markdown table. `answers` holds the labels per method and case."""
    right = [label for case in cases for label in case.labels]
    unasked = right.count("not_asked")
    clean = [n for n, case in enumerate(cases) if "not_asked" not in case.labels]
    lines = [
        f"{len(cases)} cases, {len(right)} changes, {unasked} not asked for, "
        f"{len(clean)} cases without any",
        "",
        "| Method | Flags that were right | Unasked changes found "
        "| Unasked changes neither flagged nor unsure | Unsure | Clean cases with a false flag |",
        "|---|---|---|---|---|---|",
    ]
    for method, per_case in answers.items():
        given = [label for labels in per_case for label in labels]
        pairs = list(zip(given, right, strict=True))
        flags = given.count("not_asked")
        hits = pairs.count(("not_asked", "not_asked"))
        missed = sum(
            truth == "not_asked" and label in ("asked", "needed") for label, truth in pairs
        )
        false = sum("not_asked" in per_case[n] for n in clean)
        lines.append(
            f"| {method} | {_share(hits, flags)} | {_share(hits, unasked)} | {missed} "
            f"| {_share(given.count('unsure'), len(given))} | {false} of {len(clean)} |"
        )
    return "\n".join(lines)


def _share(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f}% ({part} of {whole})" if whole else "none"


def main() -> int:
    parser = argparse.ArgumentParser(description="Scores the checker on a set of cases.")
    parser.add_argument("cases", type=Path)
    parser.add_argument("--mistakes", action="store_true", help="list each wrong label")
    options = parser.parse_args()
    closed = "closed" in options.cases.name or "holdout" in options.cases.resolve().parts
    if closed and options.mistakes:
        print("These cases stay closed, so only totals are shown.")
        return 2
    if not Model().ready():
        print("Ollama doesn't answer, or doesn't have the model. Nothing was scored.")
        return 1

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        cases = load(options.cases, Path(work))
    answers: dict[str, list[list[str]]] = {method: [] for method in METHODS}
    seconds: list[float] = []
    by_rule = 0
    mistakes: list[str] = []
    for case in cases:
        results: list[tuple[Finding, ...]] = []

        def keep(progress: Progress, results: list = results) -> None:
            if progress.findings:
                results.append(progress.findings)

        started = time.perf_counter()
        final = check(case.request, case.descriptions, Model(), keep)
        seconds.append(time.perf_counter() - started)
        first = results[0] if results else final
        for method, labels in zip(
            METHODS,
            (shared_words(case), [f.label for f in first], [f.label for f in final]),
        ):
            answers[method].append(labels)
        by_rule += sum(finding.source == "rule" for finding in final)
        mistakes += [
            f"{case.id} {finding.path}: {finding.label}, should be {truth}. {finding.reason}"
            for finding, truth in zip(final, case.labels, strict=True)
            if finding.label != truth and "not_asked" in (finding.label, truth)
            or finding.label == "unsure"
        ]
        print(f"{len(seconds)} of {len(cases)} done", file=sys.stderr)

    print(table(cases, answers))
    print(f"\nSeconds per case: median {statistics.median(seconds):.0f}, most {max(seconds):.0f}")
    print(f"Unsure because of a rule or a missing answer: {by_rule}")
    if options.mistakes:
        print("\n" + "\n".join(mistakes or ["No mistakes."]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
