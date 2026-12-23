"""All settings here are invented, and every file is in `tmp_path`."""

import json
import os
from pathlib import Path

import pytest
from conftest import access_rules, keep_to_owner, windows

from revocamen import claude_code
from revocamen.claude_code import (
    COPY_ENDING,
    MARK,
    SettingsError,
    add_hooks,
    connected,
    hook_command,
    remove_hooks,
)
from revocamen.hook import LIMITS

COMMAND = ["C:\\Program Files\\Invented\\python.exe", "-P", "-m", MARK, "C:\\invented vault"]

RICH = """{
    "zebra": 1.0,
    "model": "invented",
    "env": {"TOKEN": "not-a-real-one", "NAME": "blåbær \\u00e5"},
    "hooks": {
        "Stop": [
            {"hooks": [{"type": "command", "command": "invented-beep"}]}
        ],
        "Notification": [],
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "invented-check"}]}
        ]
    },
    "alpha": [3, 1, 2]
}
"""


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    return tmp_path / "invented" / "settings.json"


def put(settings: Path, content: bytes) -> bytes:
    settings.parent.mkdir(exist_ok=True)
    settings.write_bytes(content)
    return content


def names(settings: Path) -> list[str]:
    return sorted(os.listdir(settings.parent))


def without_ours(data: dict) -> dict:
    """The settings without our entries, worked out apart from the code it checks."""
    hooks = {
        event: [g for g in groups if MARK not in json.dumps(g)]
        for event, groups in data["hooks"].items()
    }
    known = {"Stop", "Notification", "PreToolUse"}
    return data | {"hooks": {e: g for e, g in hooks.items() if g or e in known}}


def test_missing_file(settings: Path) -> None:
    assert remove_hooks(settings) is False
    assert not settings.parent.exists()
    assert add_hooks(settings, COMMAND) is True
    data = json.loads(settings.read_bytes())
    assert list(data) == ["hooks"]
    assert set(data["hooks"]) == set(LIMITS)
    for event, groups in data["hooks"].items():
        ((entry,),) = [group["hooks"] for group in groups]
        assert [entry["command"], *entry["args"]] == COMMAND
        assert entry["timeout"] > LIMITS[event]
    assert data["hooks"]["SessionStart"][0]["matcher"] == "resume"
    assert names(settings) == ["settings.json"]
    assert remove_hooks(settings) is True
    assert names(settings) == []


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\n",
        b"{}",
        b'{"model": "invented"}',
        b'{"hooks": {}}',
        b'{\n\t"hooks": {\n\t\t"Stop": []\n\t}\n}',
        RICH.encode(),
        RICH.replace("\n", "\r\n").encode(),
        b"\xef\xbb\xbf" + RICH.encode(),
    ],
    ids=["empty", "blank", "braces", "one line", "no hooks", "tabs", "rich", "CRLF", "BOM"],
)
def test_adding_twice_and_removing_gives_back_the_same_bytes(
    settings: Path, content: bytes
) -> None:
    put(settings, content)
    assert remove_hooks(settings) is False
    assert add_hooks(settings, COMMAND) is True
    added = settings.read_bytes()
    assert set(json.loads(added.decode("utf-8-sig"))["hooks"]) >= set(LIMITS)
    assert (settings.parent / ("settings.json" + COPY_ENDING)).read_bytes() == content
    assert add_hooks(settings, COMMAND) is False
    assert settings.read_bytes() == added
    assert remove_hooks(settings) is True
    assert settings.read_bytes() == content
    assert names(settings) == ["settings.json"]


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_everything_else_keeps_its_place(settings: Path, line_end: str) -> None:
    put(settings, RICH.replace("\n", line_end).encode())
    add_hooks(settings, COMMAND)
    raw = settings.read_bytes()
    assert raw.count(b"\n") == raw.count(line_end.encode())
    assert b'\n    "zebra": 1.0' in raw.replace(b"\r", b"")
    # As text, so that the order counts.
    assert json.dumps(without_ours(json.loads(raw))) == json.dumps(json.loads(RICH))


def test_later_changes_by_the_user_are_kept(settings: Path) -> None:
    put(settings, RICH.encode())
    add_hooks(settings, COMMAND)
    data = json.loads(settings.read_bytes())
    data["model"] = "another"
    data["hooks"]["Stop"][1]["hooks"].append({"type": "command", "command": "invented-song"})
    put(settings, json.dumps(data, indent=4).encode())
    assert remove_hooks(settings) is True

    expected = json.loads(RICH)
    expected["model"] = "another"
    expected["hooks"]["Stop"].append(
        {"hooks": [{"type": "command", "command": "invented-song"}]}
    )
    assert json.dumps(json.loads(settings.read_bytes())) == json.dumps(expected)


def test_new_command_replaces_the_old_one(settings: Path) -> None:
    put(settings, RICH.encode())
    add_hooks(settings, COMMAND)
    assert add_hooks(settings, ["C:\\new\\python.exe", *COMMAND[1:]]) is True
    text = settings.read_text(encoding="utf-8")
    assert text.count(MARK) == len(LIMITS)
    assert "Program Files" not in text
    remove_hooks(settings)
    left = json.loads(settings.read_bytes())
    assert json.dumps(left) == json.dumps(json.loads(RICH))


@pytest.mark.parametrize(
    "content",
    [
        b"{",
        b'{"a": 1,}',
        b'{"a": NaN}',
        b'// a comment\n{"a": 1}',
        b'{"a": 1, "a": 2}',
        b"[]",
        b"null",
        b'{"hooks": []}',
        b'{"hooks": {"Stop": {}}}',
        b'{"a": "\xff"}',
        b"[" * 200_000,
    ],
    ids=[
        "half", "comma", "NaN", "comment", "twice", "list", "null", "hooks list",
        "event object", "not text", "deep",
    ],
)  # fmt: skip
def test_broken_file_is_refused_and_left_alone(settings: Path, content: bytes) -> None:
    put(settings, content)
    for use in (lambda: add_hooks(settings, COMMAND), lambda: remove_hooks(settings)):
        with pytest.raises(SettingsError, match="left alone"):
            use()
        assert settings.read_bytes() == content
        assert names(settings) == ["settings.json"]


def test_change_by_another_program_is_not_overwritten(
    settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(settings, RICH.encode())
    real = claude_code._format

    def format_and_edit(data: dict, like: bytes) -> bytes:
        put(settings, b'{"model": "changed just now"}')
        return real(data, like)

    monkeypatch.setattr(claude_code, "_format", format_and_edit)
    with pytest.raises(SettingsError, match="just now"):
        add_hooks(settings, COMMAND)
    assert settings.read_bytes() == b'{"model": "changed just now"}'
    assert not any(name.endswith(".tmp") for name in names(settings))


def test_failed_replacement_leaves_the_old_file(
    settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = put(settings, RICH.encode())
    real = os.replace

    def refuse(source: str, target: str) -> None:
        if target.endswith("settings.json"):
            raise OSError(28, "No space left on device")
        real(source, target)

    monkeypatch.setattr(claude_code.os, "replace", refuse)
    with pytest.raises(OSError):
        add_hooks(settings, COMMAND)
    assert settings.read_bytes() == content
    assert not any(name.endswith(".tmp") for name in names(settings))


@windows
def test_private_settings_stay_private(settings: Path, tmp_path: Path) -> None:
    put(settings, RICH.encode())
    keep_to_owner(settings)
    rules = access_rules(settings, tmp_path)
    add_hooks(settings, COMMAND)
    assert access_rules(settings, tmp_path) == rules
    assert access_rules(settings.parent / ("settings.json" + COPY_ENDING), tmp_path) == rules
    remove_hooks(settings)
    assert access_rules(settings, tmp_path) == rules


def test_link_to_the_settings_stays_a_link(settings: Path, tmp_path: Path, symlink) -> None:
    put(settings, RICH.encode())
    symlink(tmp_path / "link.json", settings)
    add_hooks(tmp_path / "link.json", COMMAND)
    assert (tmp_path / "link.json").is_symlink()
    assert MARK in settings.read_text(encoding="utf-8")


def test_command_that_could_not_be_found_again_is_refused(settings: Path) -> None:
    with pytest.raises(ValueError):
        add_hooks(settings, ["invented.exe", "something else"])
    assert not settings.parent.exists()


def test_command_for_the_hook(tmp_path: Path) -> None:
    command = hook_command(tmp_path / "my vault")
    assert command[1:4] == ["-P", "-m", MARK]
    assert command[-1] == str(tmp_path / "my vault")


def test_the_installed_program_starts_its_own_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(tmp_path / "Revocamen.exe"))
    command = hook_command(tmp_path / "my vault")
    assert command == [
        str(tmp_path / "revocamen-hook.exe"), "revocamen.hook", str(tmp_path / "my vault")
    ]  # fmt: skip
    settings = tmp_path / "settings.json"
    assert add_hooks(settings, command) and connected(settings, command)
    monkeypatch.undo()
    assert not connected(settings, hook_command(tmp_path / "my vault"))
    assert remove_hooks(settings) and not settings.exists()
