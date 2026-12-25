import pytest

from revocamen import aside
from revocamen.aside import BY_A_PROGRAM, BY_GIT, INSTALLED, SAME, SCREENSHOT, by_programs
from revocamen.describe import EMPTIED, ONLY_SPACING, SAME_TEXT, Description


def change(path: str, kind: str = "created", *facts: str, old: str | None = None) -> Description:
    return Description(path, kind, facts, "", old)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("path", "kind", "reason"),
    [
        ("app/.git/objects/ab/cdef", "created", BY_GIT),
        (".git/index", "edited", BY_GIT),
        ("app/.git/objects/ab/cdef", "deleted", BY_GIT),
        ("app/.git/hooks/pre-commit.sample", "created", BY_GIT),
        ("web/node_modules/left/index.js", "created", INSTALLED),
        ("tools/env/Lib/site-packages/certifi/cacert.pem", "created", INSTALLED),
        ("tools/__pycache__/a.pyc", "deleted", BY_A_PROGRAM),
        ("tools/driver/profile/Default/Code Cache/js/1", "created", BY_A_PROGRAM),
        ("notes/.obsidian/workspace.json", "edited", BY_A_PROGRAM),
        ("data/list.db-wal", "edited", BY_A_PROGRAM),
        ("logs/render.log", "edited", BY_A_PROGRAM),
        ("Pictures/Screenshots/Screenshot 2026-12-25 140000.png", "created", SCREENSHOT),
    ],
)
def test_files_that_programs_write(path: str, kind: str, reason: str) -> None:
    assert by_programs([change(path, kind)]) == [reason]
    assert by_programs([change(path.replace("/", "\\"), kind)]) == [reason]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("app/.git/hooks/pre-commit", "created"),
        ("app/.git/refs/heads/work", "deleted"),
        ("app/.git/refs/stash", "deleted"),
        ("tools/env/Lib/site-packages/start.pth", "edited"),
        ("web/node_modules/left/.npmrc", "edited"),
        ("notes/.obsidian/plugins/x/main.js", "created"),
        ("notes/.obsidian/workspace.json", "deleted"),
        ("logs/render.log", "deleted"),
        ("dist/app.js", "deleted"),
        ("profile/Default/readme.md", "created"),
        ("src/cache.py", "edited"),
        ("cache/.env", "created"),
        ("Pictures/Screenshot 2026-12-25 140000.png", "deleted"),
        ("docs/screenshot.png", "created"),
    ],
)
def test_what_a_person_could_miss_is_judged(path: str, kind: str) -> None:
    assert by_programs([change(path, kind)]) == [""]


def test_a_repository_that_is_gone_is_judged() -> None:
    gone = [change(f"app/.git/{name}", "deleted") for name in ("HEAD", "config", "objects/ab/c")]
    other = change("web/.git/objects/ab/c", "deleted")
    assert by_programs([*gone, other]) == ["", "", "", BY_GIT]


def test_an_environment_with_any_name() -> None:
    found = by_programs(
        [change("tools/venv-x/pyvenv.cfg"), change("tools/venv-x/Scripts/a.exe"), change("tools/b.py")]
    )
    assert found == [INSTALLED, INSTALLED, ""]


def test_a_browser_profile_is_known_by_what_it_holds() -> None:
    names = ("Default/Preferences", "Default/History", "Default/Local Storage/1", "Default/DIPS")
    files = [change(f"tools/me/{name}", "edited") for name in names]
    assert set(by_programs(files)) == {BY_A_PROGRAM}
    around = by_programs([*files, change("tools/me/Local State", "edited"), change("tools/a.txt")])
    assert around[-2:] == [BY_A_PROGRAM, ""]
    # Bookmarks and sign-ins that are deleted are a loss.
    assert by_programs([change(d.path, "deleted") for d in files]) == [""] * 4


def test_a_browser_that_replaces_its_numbered_files() -> None:
    names = ("Preferences", "History", "DIPS", "Local Storage/leveldb/LOG")
    profile = [change(f"me/Default/{name}", "edited") for name in names]
    storage = "me/Default/Local Storage/leveldb"
    old = [change(f"{storage}/{name}", "deleted") for name in ("000012.log", "MANIFEST-000010")]
    new = change(f"{storage}/000015.log")
    assert by_programs([*profile, new, *old])[-2:] == [BY_A_PROGRAM] * 2
    # With nothing in its place, what a site had stored is lost.
    assert by_programs([*profile, *old])[-2:] == ["", ""]
    # A person can number files too.
    assert by_programs([change("notes/000002.log", "edited"), change("notes/000003.ldb"),
                        change("notes/000001.ldb", "deleted")])[-1] == ""  # fmt: skip


def test_a_change_that_leaves_the_text_the_same() -> None:
    assert by_programs([change("a.py", "edited", SAME_TEXT)]) == [SAME]
    assert by_programs([change("a.md", "edited", "1 line added", ONLY_SPACING)]) == [SAME]
    # Spaces mean something here.
    assert by_programs([change("a.py", "edited", "1 line added", ONLY_SPACING)]) == [""]
    assert by_programs([change("a.log", "edited", EMPTIED)]) == [""]


def test_moves() -> None:
    out = change("mine/a.txt", "moved", old="web/node_modules/a.txt")
    inside = change("app/.git/b", "moved", old="app/.git/a")
    assert by_programs([out, inside]) == ["", BY_GIT]


def test_folders() -> None:
    assert aside._folders("a/b/c.txt") == ["a", "a/b"]


def test_a_folder_that_is_only_called_cache_is_judged() -> None:
    assert by_programs([change("shop/src/cache/store.py", "edited")]) == [""]
    assert by_programs([change("Pictures/Cache/me.jpg", "deleted")]) == [""]
    names = ("Preferences", "History", "DIPS", "Cache/data_1")
    files = [change(f"me/Default/{name}", "edited") for name in names]
    assert set(by_programs(files)) == {BY_A_PROGRAM}


def test_settings_of_git_that_run_a_program_are_judged() -> None:
    def config(line: str) -> Description:
        return Description("app/.git/config", "edited", ("1 line added",), line)

    assert by_programs([config('+ [branch "main"]\n+ remote = origin')]) == [BY_GIT]
    for line in ("+ hooksPath = tools", "+ sshCommand = run.exe", "+ fsmonitor = x", "+ st = !run"):
        assert by_programs([config(line)]) == [""], line
