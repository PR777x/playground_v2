"""Exception types and process exit codes."""

from __future__ import annotations

EXIT_OK = 0
EXIT_MISMATCH = 1  # files changed / missing / receipt invalid
EXIT_CORRUPT = 2  # ledger failed integrity audit
EXIT_USAGE = 64  # bad invocation (mirrors sysexits EX_USAGE)
EXIT_NOT_INITIALISED = 65


class StampError(Exception):
    exit_code = EXIT_USAGE


class NotInitialisedError(StampError):
    exit_code = EXIT_NOT_INITIALISED


class LedgerCorruptError(StampError):
    exit_code = EXIT_CORRUPT
