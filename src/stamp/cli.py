"""Command-line interface: ``stamp <command> [options]``."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__, ops
from .errors import (
    EXIT_CORRUPT,
    EXIT_MISMATCH,
    EXIT_OK,
    EXIT_USAGE,
    StampError,
)
from .ledger import Ledger, find_root, init_project, require_root

# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #


class Out:
    def __init__(self, stream=None, color: bool | None = None) -> None:
        self.stream = stream or sys.stdout
        if color is None:
            color = (
                hasattr(self.stream, "isatty")
                and self.stream.isatty()
                and "NO_COLOR" not in os.environ
                and os.environ.get("TERM") != "dumb"
            )
        self.color = bool(color)
        enc = (getattr(self.stream, "encoding", None) or "").lower().replace("-", "")
        self.unicode = enc.startswith("utf")

    def c(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def green(self, t: str) -> str:
        return self.c(t, "32")

    def red(self, t: str) -> str:
        return self.c(t, "31")

    def yellow(self, t: str) -> str:
        return self.c(t, "33")

    def dim(self, t: str) -> str:
        return self.c(t, "2")

    def bold(self, t: str) -> str:
        return self.c(t, "1")

    def print(self, *parts: Any) -> None:
        print(*parts, file=self.stream)

    def json(self, obj: Any) -> None:
        print(json.dumps(obj, indent=2, ensure_ascii=False), file=self.stream)


def _short(h: str | None, n: int = 12) -> str:
    return h[:n] if h else "-"


STATE_STYLE = {
    ops.OK: ("ok", "green"),
    ops.MODIFIED: ("modified", "red"),
    ops.MISSING: ("missing", "red"),
    ops.UNTRACKED: ("untracked", "yellow"),
}

# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def cmd_init(args: argparse.Namespace, out: Out) -> int:
    target = Path(args.path)
    if not target.is_dir():
        raise StampError(f"not a directory: {target}")
    sdir, created = init_project(target)
    if args.json:
        out.json({"stamp_dir": str(sdir), "created": created})
    elif created:
        out.print(f"Initialised empty stamp ledger in {sdir}")
    else:
        out.print(f"Stamp ledger already exists in {sdir}")
    return EXIT_OK


def cmd_add(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    res = ops.add(
        root,
        args.paths,
        note=args.message,
        force=args.force,
        dry_run=args.dry_run,
        use_git=not args.no_git,
    )
    if args.json:
        out.json(
            {
                "dry_run": args.dry_run,
                "batch": None
                if res.batch is None
                else {
                    "seq": res.batch.seq,
                    "hash": res.batch.hash,
                    "root": res.batch.root,
                    "time": res.batch.time,
                },
                "stamped": [f.to_dict() for f in res.stamped],
                "unchanged": res.unchanged,
            }
        )
        return EXIT_OK
    for f in res.stamped:
        out.print(f"  {out.green('+')} {f.path} {out.dim(_short(f.sha256))}")
    if args.verbose:
        for p in res.unchanged:
            out.print(f"  {out.dim('=')} {p} {out.dim('(unchanged)')}")
    if not res.stamped:
        out.print(f"Nothing to stamp: {len(res.unchanged)} file(s) unchanged since their last stamp.")
    elif args.dry_run:
        out.print(f"Dry run: would stamp {len(res.stamped)} file(s), {len(res.unchanged)} unchanged.")
    else:
        b = res.batch
        assert b is not None
        out.print(
            f"Stamped {len(res.stamped)} file(s) as batch {out.bold('#' + str(b.seq))} "
            f"{out.dim(_short(b.hash))} ({len(res.unchanged)} unchanged)"
        )
    return EXIT_OK


def _print_status(entries: list[ops.StatusEntry], out: Out, show_ok: bool) -> None:
    for e in entries:
        if e.state == ops.OK and not show_ok:
            continue
        label, color = STATE_STYLE[e.state]
        styled = getattr(out, color)(f"{label:>9}")
        extra = f"  {out.dim('#' + str(e.seq))}" if e.seq is not None else ""
        out.print(f"  {styled}  {e.path}{extra}")


def _summary(entries: list[ops.StatusEntry]) -> dict[str, int]:
    counts = {k: 0 for k in STATE_STYLE}
    for e in entries:
        counts[e.state] += 1
    return counts


def cmd_status(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    entries = ops.status(root, args.paths or None, include_untracked=not args.tracked_only)
    counts = _summary(entries)
    if args.json:
        out.json({"root": str(root), "summary": counts, "files": [e.to_dict() for e in entries]})
    else:
        _print_status(entries, out, args.all)
        parts = [f"{counts[k]} {k}" for k in STATE_STYLE if counts[k] or k == ops.OK]
        out.print(", ".join(parts))
    return EXIT_OK


def cmd_verify(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    entries = ops.status(root, args.paths or None, include_untracked=False)
    if args.ignore_missing:
        entries = [e for e in entries if e.state != ops.MISSING]
    counts = _summary(entries)
    bad = counts[ops.MODIFIED] + counts[ops.MISSING]
    if args.json:
        out.json({"ok": bad == 0, "summary": counts, "files": [e.to_dict() for e in entries]})
    else:
        _print_status(entries, out, args.verbose)
        if bad:
            out.print(out.red(f"FAIL: {bad} of {len(entries)} stamped file(s) do not match."))
        else:
            out.print(out.green(f"OK: all {len(entries)} stamped file(s) match their fingerprints."))
    return EXIT_MISMATCH if bad else EXIT_OK


def cmd_log(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    batches = Ledger(root).batches()
    if args.path:
        rel = ops.to_rel(root, args.path)
        batches = [b for b in batches if any(f.path == rel for f in b.files)]
    batches = list(reversed(batches))
    if args.limit:
        batches = batches[: args.limit]
    if args.json:
        out.json([{"hash": b.hash, **b.header} for b in batches])
        return EXIT_OK
    if not batches:
        out.print("No batches yet. Run `stamp add <paths>`.")
    for b in batches:
        out.print(f"{out.yellow('batch #' + str(b.seq))} {out.dim(b.hash)}")
        out.print(f"  time:  {b.time}")
        out.print(f"  files: {b.header.get('count')}   root: {_short(b.root, 16)}")
        git = b.header.get("git")
        if git:
            out.print(f"  git:   {git['commit'][:12]}{' (dirty)' if git.get('dirty') else ''}")
        if b.note:
            out.print(f"  note:  {b.note}")
        out.print("")
    return EXIT_OK


def cmd_show(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    ledger = Ledger(root)
    batches = ledger.batches()
    if not batches:
        raise StampError("ledger is empty")
    b = batches[-1] if args.seq is None else ledger.get(args.seq)
    if args.json:
        out.json({"header": b.header, "hash": b.hash, "files": [f.to_dict() for f in b.files]})
        return EXIT_OK
    out.print(f"{out.yellow('batch #' + str(b.seq))} {b.hash}")
    for k in ("time", "prev", "root", "count", "note", "git", "tool"):
        v = b.header.get(k)
        if v is not None:
            out.print(f"  {k + ':':7}{json.dumps(v) if isinstance(v, dict) else v}")
    out.print("")
    for f in b.files:
        out.print(f"  {f.sha256}  {f.size:>10}  {f.path}")
    return EXIT_OK


def cmd_audit(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    issues, count = Ledger(root).audit()
    errors = [i for i in issues if i.severity == "error"]
    if args.json:
        out.json(
            {
                "ok": not errors,
                "batches": count,
                "head": Ledger(root).head() if not errors else None,
                "issues": [i.to_dict() for i in issues],
            }
        )
    else:
        for i in issues:
            tag = out.red("error") if i.severity == "error" else out.yellow("warning")
            where = f"line {i.line}" + (f", batch #{i.seq}" if i.seq is not None else "")
            out.print(f"  {tag}: {where}: {i.message}")
        if errors:
            out.print(out.red(f"Ledger FAILED audit: {len(errors)} error(s) in {count} batch(es)."))
        else:
            out.print(out.green(f"Ledger OK: {count} batch(es), chain intact."))
            out.print(f"head: {Ledger(root).head()}")
    return EXIT_CORRUPT if errors else EXIT_OK


def cmd_head(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    ledger = Ledger(root)
    head = ledger.head()
    if args.json:
        out.json({"head": head, "batches": len(ledger.batches())})
    else:
        out.print(head)
    return EXIT_OK


def cmd_receipt(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    rel = ops.to_rel(root, args.path)
    receipt = ops.build_receipt(root, rel, args.seq)
    text = json.dumps(receipt, indent=2, ensure_ascii=False) + "\n"
    if args.output and args.output != "-":
        Path(args.output).write_text(text, encoding="utf-8")
        print(
            f"Wrote receipt for {rel} (batch #{receipt['batch']['header']['seq']}) to {args.output}",
            file=sys.stderr,
        )
    else:
        out.stream.write(text)
    return EXIT_OK


def cmd_verify_receipt(args: argparse.Namespace, out: Out) -> int:
    try:
        raw = sys.stdin.read() if args.receipt == "-" else Path(args.receipt).read_text(encoding="utf-8")
        receipt = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise StampError(f"cannot read receipt: {exc}") from exc
    if not isinstance(receipt, dict):
        raise StampError("receipt must be a JSON object")
    root = find_root() if args.ledger else None
    if args.ledger and root is None:
        raise StampError("--ledger given but no stamp project found")
    checks = ops.verify_receipt(receipt, args.file, root)
    ok = all(c.ok for c in checks)
    if args.json:
        out.json({"ok": ok, "checks": [c.to_dict() for c in checks]})
    else:
        f = receipt.get("file", {}) if isinstance(receipt.get("file"), dict) else {}
        hdr = receipt.get("batch", {}).get("header", {}) if isinstance(receipt.get("batch"), dict) else {}
        out.print(
            f"Receipt for {out.bold(str(f.get('path')))} stamped {hdr.get('time')} in batch #{hdr.get('seq')}"
        )
        for c in checks:
            yes, no = ("✓", "✗") if out.unicode else ("+", "x")
            mark = out.green(yes) if c.ok else out.red(no)
            out.print(f"  {mark} {c.name:<13} {c.detail}")
        out.print(out.green("VALID") if ok else out.red("INVALID"))
    return EXIT_OK if ok else EXIT_MISMATCH


def cmd_manifest(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    entries = ops.manifest(root)
    if args.format == "json":
        out.json([e.to_dict() for e in entries])
    else:  # sha256sum-compatible: `sha256sum -c` can check it
        for e in entries:
            out.print(f"{e.sha256}  {e.path}")
    return EXIT_OK


def cmd_history(args: argparse.Namespace, out: Out) -> int:
    root = require_root()
    rel = ops.to_rel(root, args.path)
    hist = Ledger(root).history(rel)
    if args.json:
        out.json([{"seq": b.seq, "time": b.time, "batch": b.hash, **f.to_dict()} for f, b in hist])
        return EXIT_OK
    if not hist:
        out.print(f"{rel} has never been stamped.")
        return EXIT_OK
    for f, b in hist:
        out.print(f"  #{b.seq:<5} {b.time}  {f.sha256[:16]}  {f.size:>10}  {out.dim(b.note or '')}")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")
    common.add_argument("--no-color", action="store_true", help="disable ANSI colours")

    p = argparse.ArgumentParser(
        prog="stamp",
        description="Tamper-evident fingerprints for your files: a hash-chained, "
        "Merkle-proofed ledger you can commit next to your code.",
        epilog="Exit codes: 0 ok, 1 mismatch, 2 ledger corrupt, 64 usage error, 65 not initialised.",
    )
    p.add_argument("--version", action="version", version=f"stamp {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>")
    sub.required = True

    s = sub.add_parser("init", parents=[common], help="create a .stamp ledger in a directory")
    s.add_argument("path", nargs="?", default=".")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("add", parents=[common], help="fingerprint files and append a batch")
    s.add_argument("paths", nargs="+", help="files or directories")
    s.add_argument("-m", "--message", help="note to attach to the batch")
    s.add_argument("-f", "--force", action="store_true", help="re-stamp unchanged files")
    s.add_argument("-n", "--dry-run", action="store_true", help="show what would be stamped")
    s.add_argument("-v", "--verbose", action="store_true", help="also list unchanged files")
    s.add_argument("--no-git", action="store_true", help="do not record git commit info")
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("status", parents=[common], help="show changed, missing and untracked files")
    s.add_argument("paths", nargs="*")
    s.add_argument("-a", "--all", action="store_true", help="also list unchanged files")
    s.add_argument("--tracked-only", action="store_true", help="hide untracked files")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("verify", parents=[common], help="check stamped files; exit 1 on mismatch")
    s.add_argument("paths", nargs="*")
    s.add_argument("-v", "--verbose", action="store_true", help="also list matching files")
    s.add_argument("--ignore-missing", action="store_true", help="do not fail on deleted files")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("log", parents=[common], help="list batches, newest first")
    s.add_argument("path", nargs="?", help="only batches containing this file")
    s.add_argument("-n", "--limit", type=int, default=0)
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("show", parents=[common], help="show one batch (default: latest)")
    s.add_argument("seq", nargs="?", type=int)
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("history", parents=[common], help="every stamp recorded for one file")
    s.add_argument("path")
    s.set_defaults(func=cmd_history)

    s = sub.add_parser("audit", parents=[common], help="verify the ledger's hash chain and Merkle roots")
    s.set_defaults(func=cmd_audit)

    s = sub.add_parser(
        "head", parents=[common], help="print the chain head hash (publish it to anchor history)"
    )
    s.set_defaults(func=cmd_head)

    s = sub.add_parser("receipt", parents=[common], help="export a portable proof for one file")
    s.add_argument("path")
    s.add_argument("--seq", type=int, help="use this batch instead of the latest stamp")
    s.add_argument("-o", "--output", help="write to a file instead of stdout")
    s.set_defaults(func=cmd_receipt)

    s = sub.add_parser("verify-receipt", parents=[common], help="check a receipt offline")
    s.add_argument("receipt", help="receipt JSON file, or - for stdin")
    s.add_argument("--file", help="also check this file's content against the receipt")
    s.add_argument("--ledger", action="store_true", help="also confirm the batch is in the local ledger")
    s.set_defaults(func=cmd_verify_receipt)

    s = sub.add_parser("manifest", parents=[common], help="print latest fingerprints (sha256sum format)")
    s.add_argument("--format", choices=["sha256sum", "json"], default="sha256sum")
    s.set_defaults(func=cmd_manifest)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    # Never crash on consoles that cannot encode a path or symbol (e.g. cp1252).
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits 2 on usage errors; normalise
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
        return EXIT_USAGE if code == 2 else code
    out = Out(color=False if args.no_color else None)
    try:
        return int(args.func(args, out))
    except StampError as exc:
        print(f"stamp: error: {exc}", file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:  # e.g. `stamp log | head`
        with contextlib.suppress(OSError):
            sys.stdout = open(os.devnull, "w")  # noqa: SIM115
        return EXIT_OK
    except PermissionError as exc:
        print(f"stamp: error: permission denied: {exc.filename or exc}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as exc:
        print(f"stamp: error: {exc.strerror or exc}: {exc.filename or ''}".rstrip(": "), file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("stamp: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
