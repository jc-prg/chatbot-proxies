"""Safe path resolution. Every file system access of a tool must go through resolve().

Rules:
- paths are relative to the resolver's root (a key's tool root, see folders.py: <data root>/<key folder>/workspace,
  a custom key folder, a session's files directory, or a server folder such as <key folder>/.skills/<name>);
  absolute paths, '..' and NUL are refused
- every path component is checked against the exclude patterns (fnmatch, case-insensitive); excluded paths are
  reported as "not found" so their existence is not revealed. A custom key folder adds the pattern '.*', so every
  dot entry is hidden there. The server-built components of a root (e.g. '.sessions', '.skills') are exempt
  (_exempt, see for_container)
- symlinks are refused unless FOLLOW_SYMLINKS is on; then the target must stay inside the root and must not be
  excluded either
- 'protected' names directly in the root (CLAUDE.md / WORKSPACE.md of a custom key folder) can be read but never
  written, replaced, renamed or deleted (check_write)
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
# names that are hidden from the regular tools whatever EXCLUDE_NAMES says (server folders, see folders.py)
ALWAYS_EXCLUDED = (".claude", ".skills", ".sessions", ".tools")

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
    """Resolves tool paths inside one root (<workspace>/<subdir>)."""

    def __init__(self, workspace: Path, subdir: str, excludes: list[str], follow_symlinks: bool = False,
                 _exempt: tuple[int, int] = (0, 0), protected: tuple[str, ...] = (),
                 root_aliases: tuple[str, ...] = ()):
        self.workspace = Path(os.path.realpath(workspace))
        # names that stand for the root itself as a path's first components (session mode: 'workspace/x' and
        # 'files/x' are 'x'); such a folder can never be created below the root
        self.root_aliases = tuple(n.lower() for n in root_aliases)
        self.excludes = excludes
        self.follow_symlinks = follow_symlinks
        self.protected = tuple(n.lower() for n in protected)
        sub_parts = split_rel(subdir or "")
        for i, p in enumerate(sub_parts):
            if _exempt[0] <= i < _exempt[1]:
                continue        # server-built components (.sessions, .skills, …), see for_container()
            if is_excluded(p, excludes):
                raise Denied("the key's folder is excluded")
        root = self.workspace.joinpath(*sub_parts)
        real_root = Path(os.path.realpath(root))
        if real_root != root or not root.is_dir():
            raise Denied("the key's folder does not exist or is not a plain directory")
        self.root = root

    @classmethod
    def for_container(cls, workspace: Path, base: str, container: str, excludes: list[str],
                      follow_symlinks: bool = False, item: str = "", create: bool = False,
                      trust_base: bool = False) -> "Resolver":
        """Resolver whose root is a server folder <base>/<container> (e.g. <key folder>/.skills) or, with item, one
        folder in it (a skill). Only the container component (with trust_base also the base, e.g. '.shared') is
        exempt from the exclude check; the item and everything below it are checked as usual. Raises Denied if the
        root does not exist or is not a plain directory. With create, missing container and item components are
        created first (mode 0700; the base must exist; no component may be a symlink)."""
        base_parts = split_rel(base or "")
        cont = split_rel(container)
        if len(cont) != 1 or not cont[0].startswith("."):
            raise Invalid(f"not a server folder: {container}")
        extra = split_rel(item or "")
        if len(extra) > 1:
            raise Invalid("an item is a single folder name")
        if create:
            cur = Path(os.path.realpath(workspace)).joinpath(*base_parts)
            if Path(os.path.realpath(cur)) != cur or not cur.is_dir():
                raise Denied("the key's folder does not exist or is not a plain directory")
            if any(is_excluded(p, excludes) for p in extra):
                raise Denied("the folder name is excluded")
            for p in cont + extra:
                cur = cur / p
                if os.path.islink(cur):
                    raise Denied("the folder or its container is a symbolic link")
                if not os.path.lexists(cur):
                    cur.mkdir(mode=0o700)
        subdir = "/".join(base_parts + cont + extra)
        start = 0 if trust_base else len(base_parts)
        return cls(workspace, subdir, excludes, follow_symlinks, _exempt=(start, len(base_parts) + 1))

    def resolve(self, rel: str) -> Path:
        """Absolute, checked path for a relative tool path. The target need not exist."""
        parts = split_rel(rel)
        while parts and parts[0].lower() in self.root_aliases:
            parts = parts[1:]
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
            real_parts = real.relative_to(self.root).parts
            for p in real_parts:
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

    def visible(self, name: str, parent: Path | None = None) -> bool:
        """Whether a directory entry is shown. parent = the directory it is in (None = the root)."""
        if self.root_aliases and (parent is None or parent == self.root) and name.lower() in self.root_aliases:
            return False        # unreachable: the name stands for the root (resolve())
        return not (name.startswith(TMP_PREFIX) or is_excluded(name, self.excludes))

    def is_protected(self, p: Path) -> bool:
        return bool(self.protected) and p.parent == self.root and p.name.lower() in self.protected

    def check_write(self, p: Path) -> Path:
        """Refuses a write (create, replace, rename, delete) of a protected name; returns p."""
        if self.is_protected(p):
            raise Denied(f"{p.name} is read-only: it is the context file of this access key")
        return p
