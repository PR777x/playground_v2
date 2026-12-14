# Changelog

## 0.1.0 (2026-12-14)

First release.

- Hash-chained, append-only ledger (`.stamp/ledger.jsonl`) with RFC 6962 Merkle roots per batch.
- Commands: `init`, `add`, `status`, `verify`, `log`, `show`, `history`, `audit`, `head`,
  `receipt`, `verify-receipt`, `manifest`.
- Portable, offline-verifiable receipts with Merkle inclusion proofs.
- `.stampignore` (gitignore-style), `--json` output everywhere, stable exit codes.
- Advisory file locking for concurrent appends; recovery from interrupted writes.
- GitHub Action (`action.yml`) and pre-commit hooks.
