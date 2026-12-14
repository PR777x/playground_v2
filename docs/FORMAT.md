# Stamp ledger and receipt format (v1)

This document is normative: an independent implementation that follows it will
produce byte-identical hashes.

## Canonical JSON

All hashed structures are encoded as JSON with keys sorted lexicographically, no
insignificant whitespace (`","` and `":"` separators), non-ASCII characters emitted
as UTF-8 (not `\u` escapes), and the result UTF-8 encoded. In Python:
`json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()`.

## Directory layout

```
.stamp/
  ledger.jsonl   append-only, one batch per line (commit this)
  config.json    {"format": 1, "algorithm": "sha256", "created": "..."}
  .gitignore     excludes the lock file
  lock           advisory lock used during appends (not committed)
```

## Batch record

```json
{
  "header": {
    "v": 1,
    "seq": 0,
    "time": "2026-12-14T18:37:59Z",
    "prev": "0000000000000000000000000000000000000000000000000000000000000000",
    "root": "<hex merkle root>",
    "count": 3,
    "note": "optional string or null",
    "git": {"commit": "<sha>", "dirty": false},
    "tool": "stamp/0.1.0"
  },
  "hash": "<hex sha256(canonical_json(header))>",
  "files": [{"path": "a.txt", "sha256": "<hex>", "size": 6}]
}
```

* `seq` starts at 0 and increases by exactly 1.
* `prev` is the previous batch's `hash`, or 64 zeros for the first batch.
* `time` is UTC, second precision, `YYYY-MM-DDTHH:MM:SSZ`.
* `git` is `null` when not in a git repository or when disabled.
* `files` is sorted by `path` (code-point order), paths are POSIX-style and relative
  to the project root, with no duplicates. `count == len(files)`.

## Merkle tree

Follows RFC 6962 §2.1 with SHA-256:

* leaf hash: `SHA256(0x00 || canonical_json({"path", "sha256", "size"}))`
* node hash: `SHA256(0x01 || left || right)`
* for `n > 1` leaves, split at `k`, the largest power of two less than `n`:
  `MTH(D[0:n]) = node(MTH(D[0:k]), MTH(D[k:n]))`
* `MTH` of one leaf is the leaf hash; of zero leaves, `SHA256("")` (never written).

Inclusion proofs are the RFC 6962 audit path, ordered from leaf to root, and are
verified with the algorithm in RFC 9162 §2.1.3.2.

## Receipt

```json
{
  "stamp_receipt": 1,
  "issued": "2026-12-14T18:40:00Z",
  "file":  {"path": "docs/b.md", "sha256": "<hex>", "size": 8},
  "batch": {"header": { ... }, "hash": "<hex>"},
  "proof": {"index": 1, "size": 3, "path": ["<hex>", "<hex>"]},
  "chain": {"head": "<hex>", "length": 2}
}
```

A receipt is valid when:

1. `sha256(canonical_json(batch.header)) == batch.hash`;
2. `batch.header.count == proof.size`;
3. the leaf hash of `file`, with `proof.path`, verifies to `batch.header.root`;
4. optionally, the file's current content hashes to `file.sha256` and has `file.size` bytes;
5. optionally, a ledger contains a batch with hash `batch.hash`.

`chain` is informational: it records the head at the time the receipt was issued.
