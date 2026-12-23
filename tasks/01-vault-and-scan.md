# 01: Vault and scan

**Goal:** Store safe copies of a protected folder and list what is in it, so that any file can later be read back exactly. Everything else builds on this.

**Read first:** `docs/DESIGN.md`, `CONTRIBUTING.md`, `CLAUDE.md`

**Interface**

```python
# src/revocamen/scan.py
@dataclass(frozen=True)
class Entry:
    path: str        # relative to the root, with forward slashes
    size: int
    mtime_ns: int
    sha256: str | None

@dataclass(frozen=True)
class ScanResult:
    entries: dict[str, Entry]
    skipped: dict[str, str]   # path -> plain reason

def scan(root: Path, previous: Mapping[str, Entry] | None = None,
         excluded: Collection[str] = (), max_file_bytes: int | None = None) -> ScanResult: ...

# src/revocamen/vault.py
class Vault:
    def __init__(self, folder: Path) -> None: ...
    def snapshot(self, root: Path, note: str = "") -> int: ...      # returns snapshot id
    def entries(self, snapshot_id: int) -> dict[str, Entry]: ...
    def skipped(self, snapshot_id: int) -> dict[str, str]: ...
    def read(self, sha256: str) -> bytes: ...                       # verifies the hash
    def copy_to(self, sha256: str, target: Path) -> None: ...       # streams, verifies, then replaces
```

**Limits**

- `scan` never enters a junction, symlink or other reparse point that leads elsewhere; it lists it under `skipped`. OneDrive files stored on disk are also reparse points, so test for the link itself instead of skipping every reparse point. Files that exist only in the cloud are skipped, never downloaded.
- A file that changes while it is copied is retried, then skipped with a reason. The stored hash always describes the stored bytes.
- A crash leaves either a complete snapshot or none. A half-written content file is never used.
- A vault inside the protected folder, or a protected folder inside the vault, is refused.
- Standard library only.

**Done when** `tests/test_scan.py` and `tests/test_vault.py` cover: unchanged files are not hashed again; empty files; 300-character paths; names with æøå and emoji; read-only files; a file another process has locked; a junction and a symlink to a folder outside the root (whose files must be untouched and unlisted); a file edited in place after the snapshot still reads back as before; damaged vault content raises a clear error; 10,000 small files. Tests that need Windows are marked and skipped elsewhere.
