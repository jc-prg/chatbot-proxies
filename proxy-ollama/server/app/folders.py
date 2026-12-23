"""Key folders: where each access key keeps its data inside the data root (docs/dir-structure.md).

<data root>/
  .shared/            for all keys: .shared/.skills/<name>/ (skills), .shared/CLAUDE.md (context)
  .trash/             archived data of deleted keys
  mcpk_XXXXXX/        default key folder (named after the key's display prefix when it was created)
    README.md         for the admin: which key the folder belongs to (written by the server, outside the tool root)
    CLAUDE.md, WORKSPACE.md   context, outside the tool root
    workspace/        tool root in workspace mode
    .sessions/<id>/   session mode: files/ (tool root) + transcript.jsonl
    .skills/<name>/   the key's skills
    .tools/<name>/    the key's temporary tools
  <custom folder>/    custom key folder (right 'folder'): the folder itself is the tool root in workspace mode,
                      every dot entry is hidden ('.*' is added to the excludes), CLAUDE.md / WORKSPACE.md are
                      read-only there; .sessions/, .skills/, .tools/ as above; the admin README is .README.md
                      (hidden; the folder's own README.md belongs to the user)

This module only computes and creates these folders; every file access still goes through paths.Resolver.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from .paths import ALWAYS_EXCLUDED, Denied, Resolver, ToolError, is_excluded, split_rel

DEFAULT_PREFIX = "mcpk_"                  # default folders are named like the key prefix (keys.KEY_PREFIX)
WORKSPACE_DIR = "workspace"
SESSIONS_DIR = ".sessions"
SKILLS_DIR = ".skills"
TOOLS_DIR = ".tools"
SHARED_DIR = ".shared"
TRASH_DIR = ".trash"
CONTEXT_FILES = ("CLAUDE.md", "WORKSPACE.md")
README_DEFAULT = "README.md"              # admin note of a default folder (outside the tool root)
README_CUSTOM = ".README.md"              # admin note of a custom folder (a dot entry: hidden from the tools)
HIDE_DOT = ".*"                           # exclude pattern of custom folders: every dot entry is hidden
SERVER_TOP = (SHARED_DIR, TRASH_DIR)
DEFAULT_RE = re.compile(r"^mcpk_[A-Za-z0-9_-]{1,40}$")


class FolderError(ValueError):
    pass


def data_root(settings) -> Path:
    return Path(os.path.realpath(settings.workspace))


def is_default_name(name: str) -> bool:
    return name.lower().startswith(DEFAULT_PREFIX)


def normalize_custom(raw, exclude_names: list[str]) -> str:
    """Validate a custom key folder (relative to the data root). Returns the normalized path ('' = default folder).
    Rules: no dot component (hidden and server folders), not a default folder name, not excluded."""
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        raise FolderError("'folder' must be a string")
    try:
        parts = split_rel(raw.strip().rstrip("/"))
    except ToolError:
        raise FolderError("'folder' must be a relative path inside the data root")
    if not parts:
        return ""
    if any(p.startswith(".") for p in parts):
        raise FolderError("'folder' must not contain a component starting with '.' (hidden or server folders)")
    if is_default_name(parts[0]):
        raise FolderError(f"'folder' must not start with '{DEFAULT_PREFIX}' (reserved for default key folders)")
    if any(is_excluded(p, exclude_names) for p in parts):
        raise FolderError("'folder' is excluded")
    return "/".join(parts)


def overlaps(a: str, b: str) -> bool:
    """Whether two key folders are the same or one lies inside the other (case-insensitive)."""
    a, b = a.lower().strip("/"), b.lower().strip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def key_dir(settings, folder: str) -> Path:
    """The key folder as an absolute path. Refuses an empty folder, a symlink or a missing directory."""
    if not folder:
        raise Denied("the access key has no folder")
    parts = split_rel(folder)
    p = data_root(settings).joinpath(*parts)
    if Path(os.path.realpath(p)) != p or not p.is_dir():
        raise Denied("the key's folder does not exist or is not a plain directory")
    return p


def ensure_default(settings, folder: str, with_workspace: bool = True) -> Path:
    """Create a default key folder (mode 0700) and, for the workspace mode, its workspace/."""
    if not DEFAULT_RE.fullmatch(folder or ""):
        raise Denied("not a default key folder name")
    p = data_root(settings) / folder
    if p.is_symlink() or (p.exists() and not p.is_dir()):
        raise Denied("the key's folder is not a plain directory")
    p.mkdir(mode=0o700, exist_ok=True)
    if with_workspace:
        w = p / WORKSPACE_DIR
        if w.is_symlink() or (w.exists() and not w.is_dir()):
            raise Denied("the key's workspace is not a plain directory")
        w.mkdir(mode=0o700, exist_ok=True)
    return p


def ensure_server_dir(settings, folder: str, name: str) -> Path:
    """<key folder>/<name> (a dot folder such as .sessions) with mode 0700; refuses a symlink or a file there."""
    base = key_dir(settings, folder)
    d = base / name
    if d.is_symlink() or (d.exists() and not d.is_dir()):
        raise ToolError(f"'{name}' in the key's folder is not a plain directory")
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# ---------------------------------------------------------------------------- per key (KeyContext)

def workspace_subdir(kc) -> str:
    """The tool root of the workspace mode, relative to the data root."""
    return kc.folder if kc.custom_folder else f"{kc.folder}/{WORKSPACE_DIR}"


def workspace_excludes(kc) -> list[str]:
    ex = list(kc.excludes)
    if kc.custom_folder and HIDE_DOT not in ex:
        ex.append(HIDE_DOT)
    return ex


def protected_names(kc) -> tuple[str, ...]:
    return CONTEXT_FILES if kc.custom_folder else ()


def workspace_resolver(kc) -> Resolver:
    s = kc.settings
    if not kc.custom_folder:
        ensure_default(s, kc.folder)
    else:
        key_dir(s, kc.folder)
    return Resolver(s.workspace, workspace_subdir(kc), workspace_excludes(kc), s.follow_symlinks,
                    protected=protected_names(kc))


def context_files(kc) -> list[tuple[str, Path]]:
    """(label, path) of the context files that exist: .shared/CLAUDE.md, then the key's CLAUDE.md, WORKSPACE.md.
    Plain files only (no symlinks)."""
    root = data_root(kc.settings)
    out = []
    cands = [(f"{SHARED_DIR}/CLAUDE.md", root / SHARED_DIR / "CLAUDE.md")]
    try:
        base = key_dir(kc.settings, kc.folder)
        cands += [(name, base / name) for name in CONTEXT_FILES]
    except ToolError:
        pass
    for label, p in cands:
        if p.is_file() and not p.is_symlink() and not p.parent.is_symlink():
            out.append((label, p))
    return out


def ensure_shared(settings) -> None:
    """<data root>/.shared/.skills and <data root>/.trash (plain directories; created if missing)."""
    root = data_root(settings)
    for parts in ((SHARED_DIR,), (SHARED_DIR, SKILLS_DIR), (TRASH_DIR,)):
        d = root.joinpath(*parts)
        if d.is_symlink() or (d.exists() and not d.is_dir()):
            raise ToolError(f"{'/'.join(parts)} in the data root is not a plain directory")
        d.mkdir(mode=0o700 if parts == (TRASH_DIR,) else 0o755, exist_ok=True)


def check_custom(db, settings, rights: dict, key_id=None) -> None:
    """Validate (and normalize in place) the custom folder of a key's rights: allowed name, an existing plain
    directory, no overlap with the folder (custom or default) of another key. Raises FolderError."""
    rights["folder"] = normalize_custom(rights.get("folder"), list(settings.exclude_names)
                                        + list(rights.get("extra_excludes") or []))
    custom = rights["folder"]
    if not custom:
        return
    try:
        key_dir(settings, custom)
    except ToolError as e:
        raise FolderError(f"folder: {e}")
    for k in db.list_keys():
        if k["id"] == key_id:
            continue
        for other in (k["rights"].get("folder"), k.get("folder")):
            if other and overlaps(custom, other):
                raise FolderError(f"folder '{custom}' overlaps the folder '{other}' of key '{k['name']}'")


def new_key_with_folder(db, settings, generate, prefix_of) -> tuple[str, str]:
    """A new key whose display prefix is free as a default folder name (also ignoring case). Returns
    (key, prefix)."""
    names = {n.lower() for n in os.listdir(data_root(settings))}
    for _ in range(20):
        key = generate()
        prefix = prefix_of(key)
        if not db.folder_taken(prefix) and prefix.lower() not in names:
            return key, prefix
    raise FolderError("could not find a free key folder name")


def prepare_key(settings, kc, row: dict | None = None) -> None:
    """Create the key's default folder (with workspace/ in workspace mode) if the key uses it, and write the admin
    README of its key folder."""
    if not kc.custom_folder:
        ensure_default(settings, kc.folder, with_workspace=kc.directory_allowed)
    write_readme(settings, kc, row)


def readme_name(kc) -> str:
    return README_CUSTOM if kc.custom_folder else README_DEFAULT


def readme_text(kc, row: dict | None = None) -> str:
    """The admin note of a key folder: which key it belongs to. No secrets (the prefix is shown in the admin panel
    and the logs anyway)."""
    row = row or {}
    lines = [f"# Access key: {kc.name}", "",
             "This folder belongs to an access key of the MCP server (Ollama proxy). The server writes this file;",
             "it is for the admin only – no tool and no chat client can read it.", "",
             f"- Name: {kc.name}", f"- Key id: {kc.id}", f"- Key prefix: {kc.prefix}…",
             f"- Folder: {kc.folder}/ ({'custom folder' if kc.custom_folder else 'default folder'})",
             f"- File mode: {kc.file_mode}"]
    if row.get("description"):
        lines.append("- Description: " + " ".join(str(row["description"]).split())[:500])
    if row.get("created_at"):
        lines.append("- Created: " + time.strftime("%Y-%m-%d %H:%M", time.localtime(row["created_at"])))
    return "\n".join(lines) + "\n"


def write_readme(settings, kc, row: dict | None = None) -> bool:
    """Write the admin README of the key folder if its content changed (atomic). A missing custom folder is
    skipped. Returns True if written."""
    try:
        base = key_dir(settings, kc.folder)
    except ToolError:
        return False
    path = base / readme_name(kc)
    text = readme_text(kc, row)
    if path.is_symlink() or path.is_dir():
        return False
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    tmp = base / f".{readme_name(kc).lstrip('.')}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return True


def admin_excludes(settings) -> list[str]:
    return list(settings.exclude_names) + [n for n in ALWAYS_EXCLUDED if n not in settings.exclude_names]
