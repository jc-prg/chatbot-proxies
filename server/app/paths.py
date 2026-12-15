"""Safe path resolution. Every file system access of a tool must go through resolve().

Rules:
- paths are relative to the key root (workspace + the key's subdir); absolute paths, '..' and NUL are refused
- every path component is checked against the exclude patterns (fnmatch, case-insensitive); excluded paths
  are reported as "not found" so their existence is not revealed
- symlinks are refused unless FOLLOW_SYMLINKS is on; then the target must stay inside the key root and must
  not be excluded either
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path


class ToolError(Exception):
    """An expected tool failure. status is written to the access log."""
    status = "error"


class Denied(ToolError):
    status = "denied"


class NotFound(ToolError):
    status = "error"


class Invalid(ToolError):
    status = "error"


_DRIVE_RE = re.compile(r"^[A-Za-z]:")
TMP_PREFIX = ".mcp-tmp-"   # temporary files of atomic writes, hidden from listings


def is_excluded(name: str, patterns: list[str]) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, p.lower()) for p in patterns)


def split_rel(rel: str) -> list[str]:
    """Validate a relative path and return its components ([] = the root itself)."""
    if not isinstance(rel, str):
        raise Invalid("path must be a string")
    if "\x00" in rel:
        raise Invalid("path contains a NUL byte")
    rel = rel.replace("\\", "/").strip()
    if rel.startswith("/") or _DRIVE_RE.match(rel) or rel.startswith("~"):
        raise Denied("absolute paths are not allowed; use a path relative to the workspace root")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise Denied("'..' is not allowed in paths")
    return parts


class Resolver:
    """Resolves tool paths inside one key root."""

    def __init__(self, workspace: Path, subdir: str, excludes: list[str], follow_symlinks: bool = False):
        self.workspace = Path(os.path.realpath(workspace))
        self.excludes = excludes
        self.follow_symlinks = follow_symlinks
        sub_parts = split_rel(subdir or "")
        for p in sub_parts:
            if is_excluded(p, excludes):
                raise Denied("the key's subdirectory is excluded")
        root = self.workspace.joinpath(*sub_parts)
        real_root = Path(os.path.realpath(root))
        if real_root != root or not root.is_dir():
            raise Denied("the key's subdirectory does not exist or is not a plain directory")
        self.root = root

    def resolve(self, rel: str) -> Path:
        """Absolute, checked path for a relative tool path. The target need not exist."""
        parts = split_rel(rel)
        for p in parts:
            if is_excluded(p, self.excludes):
                raise NotFound(f"not found: {rel}")
        candidate = self.root.joinpath(*parts)
        real = Path(os.path.realpath(candidate))
        if real != candidate:
            if not self.follow_symlinks:
                raise Denied(f"symbolic links are not allowed: {rel}")
            if not self._inside(real):
                raise Denied(f"path points outside the workspace: {rel}")
            for p in real.relative_to(self.root).parts:
                if is_excluded(p, self.excludes):
                    raise NotFound(f"not found: {rel}")
            return real
        return candidate

    def _inside(self, p: Path) -> bool:
        return p == self.root or self.root in p.parents

    def rel(self, p: Path) -> str:
        """Path as shown to the client (relative to the key root)."""
        r = p.relative_to(self.root).as_posix()
        return r or "."

    def visible(self, name: str) -> bool:
        return not name.startswith(TMP_PREFIX) and not is_excluded(name, self.excludes)
