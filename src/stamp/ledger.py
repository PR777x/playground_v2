"""The append-only, hash-chained ledger stored in ``.stamp/ledger.jsonl``.

Each line of the ledger is one *batch*::

    {
      "header": {
        "v": 1, "seq": 3, "time": "2026-12-14T18:40:00Z",
        "prev": "<hash of batch 2>", "root": "<merkle root of files>",
        "count": 2, "note": "release 1.2", "git": {"commit": "...", "dirty": false},
        "tool": "stamp/0.1.0"
      },
      "hash": "<sha256(canonical_json(header))>",
      "files": [{"path": "a.txt", "sha256": "...", "size": 12}, ...]
    }

* ``hash`` commits to the header, the header commits to the previous batch
  (``prev``) and to every file in the batch (``root``). Altering any byte of
  history therefore changes every later hash, including the chain *head*.
* ``files`` is sorted by path and is reproducible from the header's ``root``.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time as _time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__, merkle
from .errors import LedgerCorruptError, NotInitialisedError, StampError
from .hashing import ZERO_HASH, canonical_json, is_hex_digest, sha256_hex

STAMP_DIR = ".stamp"
LEDGER_FILE = "ledger.jsonl"
CONFIG_FILE = "config.json"
FORMAT_VERSION = 1

try:  # POSIX advisory locking; on other platforms appends are unlocked.
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows only
    fcntl = None  # type: ignore[assignment]


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class FileEntry:
    path: str
    sha256: str
    size: int

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size}

    def leaf(self) -> bytes:
        return merkle.leaf_hash(canonical_json(self.to_dict()))


@dataclass
class Batch:
    header: dict[str, Any]
    hash: str
    files: list[FileEntry] = field(default_factory=list)

    @property
    def seq(self) -> int:
        return int(self.header["seq"])

    @property
    def time(self) -> str:
        return str(self.header["time"])

    @property
    def root(self) -> str:
        return str(self.header["root"])

    @property
    def note(self) -> str | None:
        return self.header.get("note")

    def to_line(self) -> str:
        return json.dumps(
            {
                "header": self.header,
                "hash": self.hash,
                "files": [f.to_dict() for f in self.files],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    def leaves(self) -> list[bytes]:
        return [f.leaf() for f in self.files]

    def index_of(self, path: str) -> int:
        for i, f in enumerate(self.files):
            if f.path == path:
                return i
        raise KeyError(path)


def header_hash(header: dict[str, Any]) -> str:
    return sha256_hex(canonical_json(header))


def merkle_root_hex(files: list[FileEntry]) -> str:
    return merkle.root([f.leaf() for f in files]).hex()


def utc_now() -> str:
    """Current UTC time; honours ``SOURCE_DATE_EPOCH`` for reproducible builds."""
    sde = os.environ.get("SOURCE_DATE_EPOCH")
    if sde:
        try:
            dt = datetime.fromtimestamp(int(sde), tz=timezone.utc)
        except ValueError as exc:
            raise StampError(f"invalid SOURCE_DATE_EPOCH: {sde!r}") from exc
    else:
        dt = datetime.now(timezone.utc)
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_info(root: Path) -> dict[str, Any] | None:
    """Best-effort git context. Never raises; returns ``None`` outside a repo."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=no"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout.strip()
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if not is_hex_digest(commit, 40) and not is_hex_digest(commit, 64):
        return None
    return {"commit": commit, "dirty": dirty}


# --------------------------------------------------------------------------- #
# Project discovery
# --------------------------------------------------------------------------- #


def find_root(start: Path | None = None) -> Path | None:
    """Walk upwards from ``start`` looking for a ``.stamp`` directory."""
    env = os.environ.get("STAMP_ROOT")
    if env:
        p = Path(env).resolve()
        return p if (p / STAMP_DIR).is_dir() else None
    cur = (start or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / STAMP_DIR / LEDGER_FILE).is_file():
            return candidate
    return None


def require_root(start: Path | None = None) -> Path:
    root = find_root(start)
    if root is None:
        raise NotInitialisedError("not a stamp project (or any parent directory); run `stamp init` first")
    return root


def init_project(root: Path) -> tuple[Path, bool]:
    """Create ``.stamp/`` in ``root``. Returns ``(stamp_dir, created)``."""
    root = root.resolve()
    sdir = root / STAMP_DIR
    ledger = sdir / LEDGER_FILE
    if ledger.exists():
        return sdir, False
    sdir.mkdir(parents=True, exist_ok=True)
    ledger.touch()
    (sdir / CONFIG_FILE).write_text(
        json.dumps(
            {"format": FORMAT_VERSION, "algorithm": "sha256", "created": utc_now()},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (sdir / ".gitignore").write_text("lock\n*.tmp\n", encoding="utf-8")
    (sdir / "README.md").write_text(
        "This directory is managed by Stamp (https://github.com/pr777x/playground_v2).\n"
        "`ledger.jsonl` is an append-only, hash-chained record of file fingerprints.\n"
        "Commit it to version control. Never edit it by hand; run `stamp audit`.\n",
        encoding="utf-8",
    )
    return sdir, True


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #


@dataclass
class AuditIssue:
    line: int
    seq: int | None
    message: str
    severity: str = "error"  # "error" | "warning"

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "seq": self.seq,
            "severity": self.severity,
            "message": self.message,
        }


class Ledger:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.dir = root / STAMP_DIR
        self.path = self.dir / LEDGER_FILE
        if not self.path.is_file():
            raise NotInitialisedError(f"no ledger at {self.path}")

    # -- reading ---------------------------------------------------------- #

    def _raw_lines(self) -> Iterator[tuple[int, str]]:
        with open(self.path, encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, start=1):
                if line.strip():
                    yield lineno, line

    @staticmethod
    def _parse(lineno: int, line: str) -> Batch:
        try:
            obj = json.loads(line)
            header = obj["header"]
            files = [FileEntry(str(f["path"]), str(f["sha256"]), int(f["size"])) for f in obj["files"]]
            return Batch(header=header, hash=str(obj["hash"]), files=files)
        except (ValueError, KeyError, TypeError) as exc:
            raise LedgerCorruptError(f"ledger line {lineno} is not a valid batch record ({exc})") from exc

    def batches(self) -> list[Batch]:
        return [self._parse(n, line) for n, line in self._raw_lines()]

    def head(self) -> str:
        last: Batch | None = None
        for n, line in self._raw_lines():
            last = self._parse(n, line)
        return last.hash if last else ZERO_HASH

    def get(self, seq: int) -> Batch:
        for b in self.batches():
            if b.seq == seq:
                return b
        raise StampError(f"no batch with seq {seq}")

    def latest_index(self) -> dict[str, tuple[FileEntry, Batch]]:
        """Most recent stamp for every path ever recorded."""
        index: dict[str, tuple[FileEntry, Batch]] = {}
        for b in self.batches():
            for f in b.files:
                index[f.path] = (f, b)
        return index

    def history(self, path: str) -> list[tuple[FileEntry, Batch]]:
        return [(f, b) for b in self.batches() for f in b.files if f.path == path]

    # -- writing ---------------------------------------------------------- #

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        lock_path = self.dir / "lock"
        with open(lock_path, "a+") as lock:
            if fcntl is not None:
                deadline = _time.monotonic() + 30
                while True:
                    try:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if _time.monotonic() > deadline:
                            raise StampError("timed out waiting for the ledger lock") from None
                        _time.sleep(0.05)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def append(
        self,
        files: list[FileEntry],
        note: str | None = None,
        git: dict[str, Any] | None = None,
    ) -> Batch:
        if not files:
            raise StampError("refusing to write an empty batch")
        files = sorted(files, key=lambda f: f.path)
        paths = [f.path for f in files]
        if len(set(paths)) != len(paths):
            raise StampError("duplicate paths in batch")
        with self._locked():
            existing = self.batches()
            prev = existing[-1].hash if existing else ZERO_HASH
            seq = existing[-1].seq + 1 if existing else 0
            header: dict[str, Any] = {
                "v": FORMAT_VERSION,
                "seq": seq,
                "time": utc_now(),
                "prev": prev,
                "root": merkle_root_hex(files),
                "count": len(files),
                "note": note,
                "git": git,
                "tool": f"stamp/{__version__}",
            }
            batch = Batch(header=header, hash=header_hash(header), files=files)
            data = (batch.to_line() + "\n").encode("utf-8")
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND)
            try:
                # Repair a missing trailing newline left by an interrupted write
                # so the new record never fuses with a partial line.
                if self.path.stat().st_size > 0:
                    with open(self.path, "rb") as rf:
                        rf.seek(-1, os.SEEK_END)
                        if rf.read(1) != b"\n":
                            data = b"\n" + data
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
        return batch

    # -- integrity -------------------------------------------------------- #

    def audit(self) -> tuple[list[AuditIssue], int]:
        """Full integrity check. Returns ``(issues, batch_count)``."""
        issues: list[AuditIssue] = []
        prev_hash = ZERO_HASH
        prev_time: str | None = None
        expected_seq = 0
        count = 0
        for lineno, line in self._raw_lines():
            try:
                b = self._parse(lineno, line)
            except LedgerCorruptError as exc:
                issues.append(AuditIssue(lineno, None, str(exc)))
                # Without a parsable record we cannot continue the chain.
                prev_hash = "?"
                continue
            count += 1
            h = b.header
            seq = h.get("seq")

            def err(msg: str, sev: str = "error", _ln: int = lineno, _seq: Any = seq) -> None:
                issues.append(AuditIssue(_ln, _seq, msg, sev))

            if h.get("v") != FORMAT_VERSION:
                err(f"unsupported format version {h.get('v')!r}")
            if seq != expected_seq:
                err(f"sequence gap: expected seq {expected_seq}, found {seq}")
            if isinstance(seq, int):
                expected_seq = seq + 1
            if header_hash(h) != b.hash:
                err("header hash mismatch (batch header was modified)")
            if prev_hash != "?" and h.get("prev") != prev_hash:
                err("chain broken: 'prev' does not match the previous batch hash")
            if h.get("count") != len(b.files):
                err(f"file count mismatch: header says {h.get('count')}, found {len(b.files)}")
            for f in b.files:
                if not is_hex_digest(f.sha256):
                    err(f"invalid sha256 for {f.path!r}")
                if f.size < 0:
                    err(f"negative size for {f.path!r}")
            if [f.path for f in b.files] != sorted(f.path for f in b.files):
                err("file list is not sorted by path")
            if merkle_root_hex(b.files) != h.get("root"):
                err("merkle root mismatch (file list was modified)")
            t = h.get("time")
            if prev_time is not None and isinstance(t, str) and t < prev_time:
                err(f"timestamp goes backwards ({t} < {prev_time})", "warning")
            if isinstance(t, str):
                prev_time = t
            prev_hash = b.hash
        if self.path.stat().st_size and not self.path.read_bytes().endswith(b"\n"):
            issues.append(
                AuditIssue(0, None, "ledger does not end with a newline (interrupted write?)", "warning")
            )
        return issues, count
