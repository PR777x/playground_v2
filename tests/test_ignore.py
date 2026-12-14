from __future__ import annotations

from stamp.ignore import IgnoreMatcher


def test_basename_and_anchored() -> None:
    m = IgnoreMatcher(["*.log", "build/", "/top.txt", "docs/*.tmp"])
    assert m.is_ignored("x.log")
    assert m.is_ignored("deep/dir/x.log")
    assert m.is_ignored("build", is_dir=True)
    assert m.is_ignored("a/build/out.o")
    assert not m.is_ignored("build")  # dir-only rule vs. a file named build
    assert m.is_ignored("top.txt")
    assert not m.is_ignored("sub/top.txt")
    assert m.is_ignored("docs/a.tmp")
    assert not m.is_ignored("other/docs/a.tmp")


def test_negation_and_comments() -> None:
    m = IgnoreMatcher(["# comment", "", "*.log", "!keep.log"])
    assert m.is_ignored("a.log")
    assert not m.is_ignored("keep.log")


def test_double_star() -> None:
    m = IgnoreMatcher(["**/cache/**", "a/**/z.txt"])
    assert m.is_ignored("x/y/cache/file")
    assert m.is_ignored("a/z.txt")
    assert m.is_ignored("a/b/c/z.txt")
    assert not m.is_ignored("b/z.txt")


def test_character_class() -> None:
    m = IgnoreMatcher(["file[0-9].txt", "x[!a].md"])
    assert m.is_ignored("file3.txt")
    assert not m.is_ignored("fileA.txt")
    assert m.is_ignored("xb.md")
    assert not m.is_ignored("xa.md")
