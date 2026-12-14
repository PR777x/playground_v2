# Stamp

**Tamper-evident fingerprints for your files.** Stamp records SHA-256 fingerprints of
your files in an append-only, hash-chained ledger (`.stamp/ledger.jsonl`) that you
commit next to your code. Later you can prove a file existed, byte for byte, at a
given point in history, and you can catch it if anyone edits the files *or* the
ledger.

- **Zero dependencies.** Pure Python standard library, 3.10+.
- **Git-like workflow.** `init`, `add`, `status`, `verify`, `log`, `history`.
- **Tamper-evident history.** Every batch is chained to the previous one; `stamp audit` re-derives every hash.
- **Portable receipts.** Export a small JSON proof for one file (a Merkle inclusion proof) that anyone can verify offline without the rest of the ledger.
- **CI-ready.** `--json` on every command, stable exit codes, a GitHub Action and a pre-commit hook.

```text
$ stamp init
Initialised empty stamp ledger in /work/contracts/.stamp
$ stamp add . -m "signed v1"
  + nda.pdf 5891b5b522d5
  + terms.md e258d248fda9
Stamped 2 file(s) as batch #0 c48cf5a8534e (0 unchanged)
$ echo oops >> terms.md
$ stamp verify
   modified  terms.md  #0
FAIL: 1 of 2 stamped file(s) do not match.
```

## Install

```bash
pip install "git+https://github.com/pr777x/playground_v2"
```

Or run from a checkout without installing anything:

```bash
PYTHONPATH=src python -m stamp --help
```

## Commands

| Command | What it does |
| --- | --- |
| `stamp init [DIR]` | Create `.stamp/` (ledger, config) in `DIR` (default `.`). |
| `stamp add PATH... [-m NOTE]` | Fingerprint files and directories and append one batch. Unchanged files are skipped (`--force` re-stamps them, `--dry-run` previews). |
| `stamp status [PATH...]` | Show `modified`, `missing` and `untracked` files (`-a` also lists `ok`). |
| `stamp verify [PATH...]` | Like `status` for stamped files only, but **exits 1** on any mismatch. For CI. |
| `stamp log [PATH] [-n N]` | List batches, newest first, optionally only those touching `PATH`. |
| `stamp show [SEQ]` | Full detail of one batch (default: latest). |
| `stamp history PATH` | Every fingerprint ever recorded for one file. |
| `stamp audit` | Re-derive every header hash, chain link and Merkle root. **Exits 2** if the ledger was tampered with. |
| `stamp head` | Print the chain head hash. Publish it somewhere to anchor everything before it. |
| `stamp receipt PATH [-o FILE] [--seq N]` | Export a portable proof that `PATH` was stamped. |
| `stamp verify-receipt FILE [--file PATH] [--ledger]` | Check a receipt offline, optionally against a file's content and the local ledger. |
| `stamp manifest [--format sha256sum\|json]` | Latest fingerprints. The default format works with `sha256sum -c`. |

Every command accepts `--json` and `--no-color`. Colour is also disabled by `NO_COLOR`
or when output is not a terminal.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Mismatch: a file changed or is missing, or a receipt is invalid |
| 2 | Ledger failed its integrity audit |
| 64 | Usage error (bad arguments, path outside project, …) |
| 65 | Not inside a stamp project |

### Ignoring files

`stamp add .` honours a `.stampignore` file in the project root. Its syntax is a
practical subset of `.gitignore`: `#` comments, `!` negation, trailing `/` for
directories, leading or inner `/` to anchor to the root, and `*`, `?`, `[...]`, `**`
globs. VCS directories, `.stamp/`, `__pycache__/`, `node_modules/`, virtualenvs and
tool caches are always ignored. Files you name explicitly (`stamp add build/app.bin`)
bypass the ignore list.

### Environment

| Variable | Effect |
| --- | --- |
| `STAMP_ROOT` | Use this project root instead of searching upwards from the current directory. |
| `SOURCE_DATE_EPOCH` | Use this Unix time for new batches (reproducible builds). |
| `NO_COLOR` | Disable ANSI colour. |

## How it works

See [docs/FORMAT.md](docs/FORMAT.md) for the full specification. In short:

```text
          batch #0                       batch #1
 ┌──────────────────────────┐   ┌──────────────────────────┐
 │ prev: 000…000            │◄──│ prev: hash(#0)           │◄── head
 │ root: merkle(files)      │   │ root: merkle(files)      │
 │ time, note, git commit   │   │ time, note, git commit   │
 └──────────────────────────┘   └──────────────────────────┘
   hash = sha256(canonical_json(header))
```

* Each file is fingerprinted as `{"path", "sha256", "size"}`.
* A batch's files form an RFC 6962-style Merkle tree (domain-separated leaves and
  nodes, no duplicate-last-leaf ambiguity). The header records its root.
* The header also records the previous batch's hash, so changing any byte of
  history changes the head.
* A receipt contains one file entry, its batch header and the Merkle audit path:
  enough to prove inclusion without revealing the other files in the batch.

### What Stamp proves, and what it doesn't

Stamp makes tampering **evident**, not impossible. Someone with write access can
rebuild the whole ledger from scratch. You defeat that by **anchoring** the head
outside their control:

* commit `.stamp/ledger.jsonl` to git and push it (the remote's history is the anchor),
* publish `stamp head` in a release note, ticket, chat message or email,
* or feed the head hash to any external timestamping service you trust.

Once the head is published, any rewrite of earlier history no longer matches it.
Timestamps come from the local clock and are only as trustworthy as that clock
and the anchor.

## Use in CI

### GitHub Action

```yaml
- uses: actions/checkout@v4
- uses: pr777x/playground_v2@main   # pin to a tag or SHA in production
  with:
    command: verify      # or: audit
    paths: dist/ docs/   # optional
```

### pre-commit

```yaml
repos:
  - repo: https://github.com/pr777x/playground_v2
    rev: main            # pin to a tag
    hooks:
      - id: stamp-audit
      - id: stamp-verify
```

## Python API

```python
from pathlib import Path
from stamp import ops
from stamp.ledger import Ledger, init_project

root = Path("project")
init_project(root)
result = ops.add(root, [root], note="nightly")
changed = [e for e in ops.status(root) if e.state != ops.OK]
receipt = ops.build_receipt(root, "report.pdf")
assert all(c.ok for c in ops.verify_receipt(receipt))
issues, count = Ledger(root).audit()
```

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check src tests && ruff format --check src tests
```

## License

MIT. See [LICENSE](LICENSE).
