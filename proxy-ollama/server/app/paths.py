"""Safe path resolution. Every file system access of a tool must go through resolve().

Rules:
- paths are relative to the key root (workspace + the key's subdir); absolute paths, '..' and NUL are refused
- every path component is checked against the exclude patterns (fnmatch, case-insensitive; for skill folders only
  the container names .claude/skills and .skills are exempt, see for_skills); excluded paths
  are reported as "not found" so their existence is not revealed
- symlinks are refused unless FOLLOW_SYMLINKS is on; then the target must stay inside the key root and must
  not be excluded either
- the session directories (<workspace>/sessions, RESERVED_TOP) are hidden like excluded names for every resolver
  whose root is the workspace root, and no key subdir may lie in them; only a session resolver (session=True,
  root <workspace>/sessions/<id>/files, see sessions.py) works inside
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
# skill folders, in precedence order inside one root; only the skill tools may enter them (see skills.py)
SKILL_CONTAINERS = (".claude/skills", ".skills")
# names that are hidden from the regular tools whatever EXCLUDE_NAMES says, so skills cannot be read or changed
# through the file tools
ALWAYS_EXCLUDED = (".claude", ".skills")
# top-level names of the workspace that belong to the server itself (session directories, see sessions.py)
RESERVED_TOP = ("sessions",)


def is_reserved_top(name: str) -> bool:
    return name.lower() in RESERVED_TOP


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

    def __init__(self, workspace: Path, subdir: str, excludes: list[str], follow_symlinks: bool = False,
                 _exempt: tuple[int, int] = (0, 0), session: bool = False):
        self.workspace = Path(os.path.realpath(workspace))
        self.excludes = excludes
        self.follow_symlinks = follow_symlinks
        sub_parts = split_rel(subdir or "")
        if bool(sub_parts and is_reserved_top(sub_parts[0])) != session:
            raise Denied("the key's subdirectory is reserved for session directories" if not session
                         else "a session resolver must be rooted in the session directories")
        for i, p in enumerate(sub_parts):
            if _exempt[0] <= i < _exempt[1]:
                continue        # the skill container components (.claude, skills / .skills), see for_skills()
            if is_excluded(p, excludes):
                raise Denied("the key's subdirectory is excluded")
        root = self.workspace.joinpath(*sub_parts)
        real_root = Path(os.path.realpath(root))
        if real_root != root or not root.is_dir():
            raise Denied("the key's subdirectory does not exist or is not a plain directory")
        self.root = root

    @classmethod
    def for_skills(cls, workspace: Path, base_subdir: str, container: str, excludes: list[str],
                   follow_symlinks: bool = False, skill_dir: str = "", create: bool = False) -> "Resolver":
        """Resolver whose root is a skill container (<base>/.claude/skills or <base>/.skills) or, with
        skill_dir, one skill folder in it. Only the container components are exempt from the exclude check;
        the base, the skill folder and everything below it are checked as usual. Raises Denied if the root
        does not exist or is not a plain directory. With create, missing container and skill folder
        components are created first (the base must exist; no component may be a symlink)."""
        if container not in SKILL_CONTAINERS:
            raise Invalid(f"not a skill container: {container}")
        base = split_rel(base_subdir or "")
        cont = container.split("/")
        extra = split_rel(skill_dir or "")
        if len(extra) > 1:
            raise Invalid("a skill folder is a single directory name")
        if create:
            cur = cls(workspace, "/".join(base), excludes, follow_symlinks).root   # checks the base
            if any(is_excluded(p, excludes) for p in extra):
                raise Denied("the skill folder name is excluded")
            for p in cont + extra:
                cur = cur / p
                if os.path.islink(cur):
                    raise Denied("the skill folder or its container is a symbolic link")
                if not os.path.lexists(cur):
                    cur.mkdir()
        subdir = "/".join(base + cont + extra)
        return cls(workspace, subdir, excludes, follow_symlinks, _exempt=(len(base), len(base) + len(cont)))

    def resolve(self, rel: str) -> Path:
        """Absolute, checked path for a relative tool path. The target need not exist."""
        parts = split_rel(rel)
        for p in parts:
            if is_excluded(p, self.excludes):
                raise NotFound(f"not found: {rel}")
        if parts and self.root == self.workspace and is_reserved_top(parts[0]):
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
            if real_parts and self.root == self.workspace and is_reserved_top(real_parts[0]):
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
        if name.startswith(TMP_PREFIX) or is_excluded(name, self.excludes):
            return False
        return not (is_reserved_top(name) and (parent or self.root) == self.workspace)
