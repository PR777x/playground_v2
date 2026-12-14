"""Minimal gitignore-style matching for ``.stampignore``.

Supported syntax (a pragmatic subset of gitignore):

* blank lines and lines starting with ``#`` are ignored
* ``!pattern`` re-includes a path excluded by an earlier pattern
* a trailing ``/`` matches directories only
* a pattern containing ``/`` (other than a trailing one) is anchored to the
  project root; otherwise it matches the basename at any depth
* ``*``, ``?``, ``[abc]`` and ``**`` globs
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATTERNS = (
    ".git/",
    ".hg/",
    ".svn/",
    ".stamp/",
    "__pycache__/",
    "*.pyc",
    ".DS_Store",
    "node_modules/",
    ".venv/",
    ".tox/",
    ".mypy_cache/",
    ".pytest_cache/",
    ".ruff_cache/",
)


def _glob_to_regex(pattern: str) -> str:
    i, out = 0, []
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 2] == "**":
                i += 2
                if pattern[i : i + 1] == "/":
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1 : j].replace("\\", "\\\\")
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negate: bool
    dir_only: bool
    anchored: bool


class IgnoreMatcher:
    def __init__(self, patterns: Iterable[str] = ()) -> None:
        self.rules: list[_Rule] = []
        for raw in patterns:
            self.add(raw)

    @classmethod
    def for_root(cls, root: Path, use_defaults: bool = True) -> IgnoreMatcher:
        patterns: list[str] = list(DEFAULT_PATTERNS) if use_defaults else []
        ignore_file = root / ".stampignore"
        if ignore_file.is_file():
            patterns.extend(ignore_file.read_text(encoding="utf-8").splitlines())
        return cls(patterns)

    def add(self, raw: str) -> None:
        line = raw.rstrip("\n").rstrip()
        if not line or line.startswith("#"):
            return
        negate = line.startswith("!")
        if negate:
            line = line[1:]
        if line.startswith("\\"):
            line = line[1:]
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        anchored = "/" in line
        line = line.lstrip("/")
        if not line:
            return
        self.rules.append(_Rule(re.compile(_glob_to_regex(line) + r"\Z"), negate, dir_only, anchored))

    def _match_one(self, rel: str, is_dir: bool) -> bool | None:
        result: bool | None = None
        name = rel.rsplit("/", 1)[-1]
        for rule in self.rules:
            if rule.dir_only and not is_dir:
                continue
            target = rel if rule.anchored else name
            if rule.regex.match(target):
                result = not rule.negate
        return result

    def is_ignored(self, rel_path: str, is_dir: bool = False) -> bool:
        """``rel_path`` is POSIX-style and relative to the project root."""
        parts = rel_path.strip("/").split("/")
        # A path is ignored if any parent directory is ignored.
        for depth in range(1, len(parts)):
            if self._match_one("/".join(parts[:depth]), True):
                return True
        return bool(self._match_one("/".join(parts), is_dir))
