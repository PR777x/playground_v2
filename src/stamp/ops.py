"""High-level operations shared by the CLI and the Python API."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import merkle
from .errors import StampError
from .hashing import is_hex_digest, sha256_file
from .ignore import IgnoreMatcher
from .ledger import (
    STAMP_DIR,
    Batch,
    FileEntry,
    Ledger,
    git_info,
    header_hash,
    utc_now,
)

RECEIPT_VERSION = 1

# --------------------------------------------------------------------------- #
# Path handling
# --------------------------------------------------------------------------- #


def to_rel(root: Path, path: str | Path) -> str:
    """Project-relative POSIX path, refusing anything outside the project."""
    p = Path(path)
    if not p.is_absolute():
        p = Path.cwd() / p
    # Resolve the parent but not the final component so that symlinked files
    # are recorded under the name the user sees.
    p = p.parent.resolve() / p.name if p.name not in ("", ".", "..") else p.resolve()
    try:
        rel = p.relative_to(root)
    except ValueError:
        raise StampError(f"{path} is outside the project root {root}") from None
    rel_s = rel.as_posix()
    return "" if rel_s == "." else rel_s


def _under_stamp_dir(rel: str) -> bool:
    return rel == STAMP_DIR or rel.startswith(STAMP_DIR + "/")


def iter_files(root: Path, targets: Iterable[str | Path], matcher: IgnoreMatcher) -> list[str]:
    """Expand files/directories into a sorted list of project-relative paths."""
    out: set[str] = set()
    for target in targets:
        rel = to_rel(root, target)
        abs_path = root / rel if rel else root
        if rel and _under_stamp_dir(rel):
            continue
        if abs_path.is_file():
            out.add(rel)  # explicitly named files bypass .stampignore
            continue
        if not abs_path.is_dir():
            raise StampError(f"no such file or directory: {target}")
        for dirpath, dirnames, filenames in os.walk(abs_path):
            base = Path(dirpath).relative_to(root).as_posix()
            base = "" if base == "." else base
            kept = []
            for d in sorted(dirnames):
                drel = f"{base}/{d}" if base else d
                full = Path(dirpath) / d
                if full.is_symlink() or matcher.is_ignored(drel, is_dir=True):
                    continue
                kept.append(d)
            dirnames[:] = kept
            for name in filenames:
                frel = f"{base}/{name}" if base else name
                if _under_stamp_dir(frel) or matcher.is_ignored(frel):
                    continue
                if (Path(dirpath) / name).is_file():
                    out.add(frel)
    return sorted(out)


def fingerprint(root: Path, rel: str) -> FileEntry:
    digest, size = sha256_file(root / rel)
    return FileEntry(rel, digest, size)


# --------------------------------------------------------------------------- #
# Stamping
# --------------------------------------------------------------------------- #


@dataclass
class AddResult:
    batch: Batch | None
    stamped: list[FileEntry]
    unchanged: list[str]


def add(
    root: Path,
    targets: Iterable[str | Path],
    note: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    use_git: bool = True,
) -> AddResult:
    ledger = Ledger(root)
    matcher = IgnoreMatcher.for_root(root)
    paths = iter_files(root, targets, matcher)
    if not paths:
        raise StampError("no files matched")
    latest = ledger.latest_index()
    stamped: list[FileEntry] = []
    unchanged: list[str] = []
    for rel in paths:
        entry = fingerprint(root, rel)
        prior = latest.get(rel)
        if not force and prior and prior[0].sha256 == entry.sha256:
            unchanged.append(rel)
        else:
            stamped.append(entry)
    batch = None
    if stamped and not dry_run:
        batch = ledger.append(stamped, note=note, git=git_info(root) if use_git else None)
    return AddResult(batch, stamped, unchanged)


# --------------------------------------------------------------------------- #
# Status / verify
# --------------------------------------------------------------------------- #

OK, MODIFIED, MISSING, UNTRACKED = "ok", "modified", "missing", "untracked"


@dataclass
class StatusEntry:
    path: str
    state: str
    recorded: FileEntry | None = None
    current: FileEntry | None = None
    seq: int | None = None
    time: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "state": self.state,
            "seq": self.seq,
            "stamped_at": self.time,
            "recorded_sha256": self.recorded.sha256 if self.recorded else None,
            "current_sha256": self.current.sha256 if self.current else None,
            "recorded_size": self.recorded.size if self.recorded else None,
            "current_size": self.current.size if self.current else None,
        }


def _in_scope(rel: str, scopes: list[str]) -> bool:
    if not scopes or "" in scopes:
        return True
    return any(rel == s or rel.startswith(s + "/") for s in scopes)


def status(
    root: Path,
    targets: Iterable[str | Path] | None = None,
    include_untracked: bool = True,
) -> list[StatusEntry]:
    ledger = Ledger(root)
    latest = ledger.latest_index()
    target_list = list(targets) if targets else [root]
    scopes = [to_rel(root, t) for t in target_list]
    results: dict[str, StatusEntry] = {}
    for rel, (rec, batch) in latest.items():
        if not _in_scope(rel, scopes):
            continue
        abs_path = root / rel
        if not abs_path.is_file():
            results[rel] = StatusEntry(rel, MISSING, rec, None, batch.seq, batch.time)
            continue
        cur = fingerprint(root, rel)
        state = OK if (cur.sha256 == rec.sha256 and cur.size == rec.size) else MODIFIED
        results[rel] = StatusEntry(rel, state, rec, cur, batch.seq, batch.time)
    if include_untracked:
        matcher = IgnoreMatcher.for_root(root)
        existing = [t for t in target_list if (root / to_rel(root, t)).exists()]
        for rel in iter_files(root, existing, matcher):
            if rel not in results:
                results[rel] = StatusEntry(rel, UNTRACKED)
    return [results[k] for k in sorted(results)]


# --------------------------------------------------------------------------- #
# Receipts
# --------------------------------------------------------------------------- #


def build_receipt(root: Path, rel: str, seq: int | None = None) -> dict[str, Any]:
    ledger = Ledger(root)
    batches = ledger.batches()
    if not batches:
        raise StampError("ledger is empty")
    candidates = [b for b in batches if (seq is None or b.seq == seq) and any(f.path == rel for f in b.files)]
    if not candidates:
        where = f" in batch {seq}" if seq is not None else ""
        raise StampError(f"{rel} has never been stamped{where}")
    batch = candidates[-1]
    idx = batch.index_of(rel)
    leaves = batch.leaves()
    proof = merkle.inclusion_proof(idx, leaves)
    return {
        "stamp_receipt": RECEIPT_VERSION,
        "issued": utc_now(),
        "file": batch.files[idx].to_dict(),
        "batch": {"header": batch.header, "hash": batch.hash},
        "proof": {"index": idx, "size": len(leaves), "path": [p.hex() for p in proof]},
        "chain": {"head": batches[-1].hash, "length": len(batches)},
    }


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"check": self.name, "ok": self.ok, "detail": self.detail}


def verify_receipt(
    receipt: dict[str, Any],
    file_path: str | Path | None = None,
    root: Path | None = None,
) -> list[Check]:
    """Validate a receipt. Works offline; ``root`` adds a ledger cross-check."""
    checks: list[Check] = []
    try:
        if receipt.get("stamp_receipt") != RECEIPT_VERSION:
            raise ValueError(f"unsupported receipt version {receipt.get('stamp_receipt')!r}")
        f = receipt["file"]
        entry = FileEntry(str(f["path"]), str(f["sha256"]), int(f["size"]))
        header = receipt["batch"]["header"]
        bhash = str(receipt["batch"]["hash"])
        pr = receipt["proof"]
        index, size = int(pr["index"]), int(pr["size"])
        path = [bytes.fromhex(p) for p in pr["path"]]
        root_hex = str(header["root"])
        if not is_hex_digest(entry.sha256) or not is_hex_digest(root_hex):
            raise ValueError("malformed digest")
    except (KeyError, TypeError, ValueError) as exc:
        return [Check("well-formed", False, f"receipt is malformed: {exc}")]
    checks.append(Check("well-formed", True))

    hh = header_hash(header)
    checks.append(
        Check(
            "batch-hash",
            hh == bhash,
            "header hashes to the recorded batch hash" if hh == bhash else f"expected {bhash}, computed {hh}",
        )
    )
    count_ok = header.get("count") == size
    checks.append(
        Check(
            "tree-size",
            count_ok,
            f"tree has {size} leaves"
            if count_ok
            else f"header count {header.get('count')} != proof size {size}",
        )
    )
    incl = merkle.verify_inclusion(index, size, entry.leaf(), path, bytes.fromhex(root_hex))
    checks.append(
        Check(
            "merkle-proof",
            incl,
            f"leaf {index} of {size} is included in root {root_hex[:16]}..."
            if incl
            else "inclusion proof does not reach the batch root",
        )
    )

    if file_path is not None:
        p = Path(file_path)
        if not p.is_file():
            checks.append(Check("file-content", False, f"{file_path} not found"))
        else:
            digest, fsize = sha256_file(p)
            same = digest == entry.sha256 and fsize == entry.size
            checks.append(
                Check(
                    "file-content",
                    same,
                    "file matches the stamped fingerprint"
                    if same
                    else f"file sha256 {digest[:16]}... differs from stamped {entry.sha256[:16]}...",
                )
            )

    if root is not None:
        try:
            ledger = Ledger(root)
            match = next((b for b in ledger.batches() if b.hash == bhash), None)
            checks.append(
                Check(
                    "in-ledger",
                    match is not None,
                    f"batch {header.get('seq')} found in local ledger"
                    if match
                    else "batch not present in local ledger",
                )
            )
        except Exception as exc:  # noqa: BLE001 - report, don't crash
            checks.append(Check("in-ledger", False, str(exc)))
    return checks


# --------------------------------------------------------------------------- #
# Manifests
# --------------------------------------------------------------------------- #


def manifest(root: Path) -> list[FileEntry]:
    """Latest recorded fingerprint of every path that still exists."""
    ledger = Ledger(root)
    return [rec for rel, (rec, _b) in sorted(ledger.latest_index().items()) if (root / rel).is_file()]
