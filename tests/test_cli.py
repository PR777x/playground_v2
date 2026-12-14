from __future__ import annotations

import json
from pathlib import Path

import pytest

from stamp.errors import EXIT_CORRUPT, EXIT_MISMATCH, EXIT_NOT_INITIALISED, EXIT_USAGE
from stamp.ledger import Ledger


def test_not_initialised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run) -> None:
    monkeypatch.chdir(tmp_path)
    code, _, err = run("status")
    assert code == EXIT_NOT_INITIALISED
    assert "stamp init" in err


def test_init_is_idempotent(project: Path, run) -> None:
    code, out, _ = run("init")
    assert code == 0 and "already exists" in out


def test_add_status_verify_cycle(project: Path, run) -> None:
    code, out, _ = run("add", ".", "-m", "baseline")
    assert code == 0 and "batch #0" in out
    assert run("verify")[0] == 0

    # Re-adding unchanged files is a no-op.
    code, out, _ = run("add", ".")
    assert code == 0 and "Nothing to stamp" in out
    assert len(Ledger(project).batches()) == 1

    (project / "a.txt").write_text("changed\n")
    (project / "docs" / "b.md").unlink()
    (project / "new.txt").write_text("new\n")

    code, out, _ = run("status", "--json")
    data = json.loads(out)
    states = {f["path"]: f["state"] for f in data["files"]}
    assert states == {
        "a.txt": "modified",
        "docs/b.md": "missing",
        "docs/c.bin": "ok",
        "new.txt": "untracked",
    }

    code, out, _ = run("verify")
    assert code == EXIT_MISMATCH and "FAIL" in out
    assert run("verify", "docs/c.bin")[0] == 0
    assert run("verify", "--ignore-missing", "docs")[0] == 0

    code, out, _ = run("add", "a.txt", "new.txt", "--json")
    payload = json.loads(out)
    assert payload["batch"]["seq"] == 1
    assert {f["path"] for f in payload["stamped"]} == {"a.txt", "new.txt"}


def test_dry_run_and_force(project: Path, run) -> None:
    run("add", "a.txt", "-n")
    assert Ledger(project).batches() == []
    run("add", "a.txt")
    run("add", "a.txt", "--force")
    assert len(Ledger(project).batches()) == 2


def test_stampignore(project: Path, run) -> None:
    (project / ".stampignore").write_text("*.bin\n")
    code, out, _ = run("add", ".", "--json")
    paths = {f["path"] for f in json.loads(out)["stamped"]}
    assert "docs/c.bin" not in paths
    assert ".stampignore" in paths
    # explicitly named files bypass the ignore list
    code, out, _ = run("add", "docs/c.bin", "--json")
    assert [f["path"] for f in json.loads(out)["stamped"]] == ["docs/c.bin"]


def test_never_stamps_its_own_ledger(project: Path, run) -> None:
    run("add", ".")
    for b in Ledger(project).batches():
        assert not any(f.path.startswith(".stamp") for f in b.files)


def test_outside_root_rejected(project: Path, tmp_path_factory, run) -> None:
    other = tmp_path_factory.mktemp("other") / "x.txt"
    other.write_text("x")
    code, _, err = run("add", str(other))
    assert code == EXIT_USAGE and "outside the project" in err


def test_missing_path(project: Path, run) -> None:
    code, _, err = run("add", "nope.txt")
    assert code == EXIT_USAGE and "no such file" in err


def test_subdirectory_discovery(project: Path, monkeypatch: pytest.MonkeyPatch, run) -> None:
    run("add", ".")
    monkeypatch.chdir(project / "docs")
    code, out, _ = run("verify", "--json")
    assert code == 0 and json.loads(out)["summary"]["ok"] == 3
    code, out, _ = run("history", "b.md", "--json")
    assert json.loads(out)[0]["path"] == "docs/b.md"


def test_log_show_head_manifest(project: Path, run) -> None:
    run("add", ".", "-m", "one")
    (project / "a.txt").write_text("v2")
    run("add", "a.txt", "-m", "two")

    code, out, _ = run("log", "--json")
    log = json.loads(out)
    assert [b["seq"] for b in log] == [1, 0]
    assert log[0]["note"] == "two"
    code, out, _ = run("log", "docs/b.md", "--json")
    assert [b["seq"] for b in json.loads(out)] == [0]

    code, out, _ = run("show", "0", "--json")
    assert json.loads(out)["header"]["count"] == 3

    code, out, _ = run("head")
    assert out.strip() == Ledger(project).batches()[-1].hash

    code, out, _ = run("manifest")
    lines = out.strip().splitlines()
    assert len(lines) == 3 and all(len(line.split("  ")[0]) == 64 for line in lines)


def test_audit_detects_tampering(project: Path, run) -> None:
    run("add", ".", "-m", "one")
    (project / "a.txt").write_text("v2")
    run("add", "a.txt", "-m", "two")
    assert run("audit")[0] == 0

    ledger_path = project / ".stamp" / "ledger.jsonl"
    original = ledger_path.read_text()

    # 1. Edit a file digest inside history.
    recs = [json.loads(line) for line in original.splitlines()]
    recs[0]["files"][0]["sha256"] = "0" * 64
    ledger_path.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    code, out, _ = run("audit", "--json")
    assert code == EXIT_CORRUPT
    assert any("merkle root" in i["message"] for i in json.loads(out)["issues"])

    # 2. Rewrite a header and re-hash it: the chain link breaks instead.
    from stamp.ledger import header_hash

    recs = [json.loads(line) for line in original.splitlines()]
    recs[0]["header"]["note"] = "rewritten"
    recs[0]["hash"] = header_hash(recs[0]["header"])
    ledger_path.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    code, out, _ = run("audit", "--json")
    assert code == EXIT_CORRUPT
    assert any("chain broken" in i["message"] for i in json.loads(out)["issues"])

    # 3. Delete a batch.
    ledger_path.write_text(original.splitlines()[1] + "\n")
    code, out, _ = run("audit", "--json")
    assert code == EXIT_CORRUPT

    # 4. Garbage line.
    ledger_path.write_text(original + "{not json\n")
    assert run("audit")[0] == EXIT_CORRUPT


def test_append_after_interrupted_write(project: Path, run) -> None:
    run("add", "a.txt")
    ledger_path = project / ".stamp" / "ledger.jsonl"
    ledger_path.write_bytes(ledger_path.read_bytes().rstrip(b"\n"))
    (project / "a.txt").write_text("v2")
    assert run("add", "a.txt")[0] == 0
    assert run("audit")[0] == 0


def test_receipt_roundtrip(project: Path, run, tmp_path_factory) -> None:
    run("add", ".")
    out_file = tmp_path_factory.mktemp("r") / "r.json"
    assert run("receipt", "docs/b.md", "-o", str(out_file))[0] == 0

    code, out, _ = run("verify-receipt", str(out_file), "--file", "docs/b.md", "--ledger", "--json")
    res = json.loads(out)
    assert code == 0 and res["ok"]
    assert {c["check"] for c in res["checks"]} >= {"batch-hash", "merkle-proof", "file-content", "in-ledger"}

    # Content changed after stamping -> invalid.
    (project / "docs" / "b.md").write_text("tampered")
    code, out, _ = run("verify-receipt", str(out_file), "--file", "docs/b.md", "--json")
    assert code == EXIT_MISMATCH
    failed = [c["check"] for c in json.loads(out)["checks"] if not c["ok"]]
    assert failed == ["file-content"]


def test_receipt_tampering(project: Path, run, tmp_path_factory) -> None:
    run("add", ".")
    _, out, _ = run("receipt", "a.txt")
    receipt = json.loads(out)
    d = tmp_path_factory.mktemp("r")

    def check(r: dict) -> int:
        p = d / "r.json"
        p.write_text(json.dumps(r))
        return run("verify-receipt", str(p))[0]

    assert check(receipt) == 0
    forged = json.loads(json.dumps(receipt))
    forged["file"]["sha256"] = "f" * 64
    assert check(forged) == EXIT_MISMATCH
    forged = json.loads(json.dumps(receipt))
    forged["batch"]["header"]["time"] = "1999-01-01T00:00:00Z"
    assert check(forged) == EXIT_MISMATCH
    forged = json.loads(json.dumps(receipt))
    forged["proof"]["path"] = forged["proof"]["path"][:-1]
    assert check(forged) == EXIT_MISMATCH
    assert check({"stamp_receipt": 99}) == EXIT_MISMATCH


def test_receipt_specific_seq(project: Path, run) -> None:
    run("add", "a.txt")
    (project / "a.txt").write_text("v2")
    run("add", "a.txt")
    _, out, _ = run("receipt", "a.txt", "--seq", "0")
    assert json.loads(out)["batch"]["header"]["seq"] == 0
    code, _, err = run("receipt", "docs/b.md")
    assert code == EXIT_USAGE and "never been stamped" in err


def test_source_date_epoch(project: Path, run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    run("add", "a.txt", "--no-git")
    b = Ledger(project).batches()[0]
    assert b.time == "2023-11-14T22:13:20Z"
    assert b.header["git"] is None


def test_usage_errors(run) -> None:
    assert run()[0] == EXIT_USAGE
    assert run("bogus")[0] == EXIT_USAGE


def test_non_utf8_console(project: Path) -> None:
    import io

    from stamp.cli import Out

    buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    out = Out(stream=buf, color=False)
    assert out.unicode is False
    out.print("plain ascii")


def test_os_errors_are_reported_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run) -> None:
    import stamp.cli as cli

    def boom(_root):
        raise PermissionError(13, "Access is denied", str(tmp_path / ".stamp"))

    monkeypatch.setattr(cli, "init_project", boom)
    code, out, err = run("init", str(tmp_path))
    assert code == EXIT_USAGE
    assert "permission denied" in err and "Traceback" not in err
