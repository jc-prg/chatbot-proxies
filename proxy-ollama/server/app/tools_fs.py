"""File and directory tools. All paths go through paths.Resolver."""

from __future__ import annotations

import base64
import os
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .keys import KeyContext
from .paths import TMP_PREFIX, Denied, Invalid, NotFound, Resolver, ToolError


class Result:
    """Tool output plus the number of bytes moved (for the access log)."""

    def __init__(self, data: Any, nbytes: int | None = None):
        self.data = data
        self.nbytes = nbytes


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _entry(res: Resolver, p: Path) -> dict:
    st = p.lstat()
    kind = "directory" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else \
        "symlink" if stat.S_ISLNK(st.st_mode) else "other"
    e = {"path": res.rel(p), "type": kind, "modified": _iso(st.st_mtime)}
    if kind == "file":
        e["size"] = st.st_size
    return e


def _existing(res: Resolver, rel: str) -> Path:
    p = res.resolve(rel)
    if not os.path.lexists(p):
        raise NotFound(f"not found: {rel}")
    return p


def _file(res: Resolver, rel: str) -> Path:
    p = _existing(res, rel)
    if not p.is_file():
        raise Invalid(f"not a file: {rel}")
    return p


def _dir(res: Resolver, rel: str) -> Path:
    p = _existing(res, rel)
    if not p.is_dir():
        raise Invalid(f"not a directory: {rel}")
    return p


def _new_target(res: Resolver, rel: str, overwrite: bool, kind: str = "file", make_parents: bool = False) -> Path:
    """Destination for a write: parent must exist (or is created with make_parents); existing target only if
    overwrite (and same kind)."""
    if kind == "file" and isinstance(rel, str) and rel.strip().endswith(("/", "\\")):
        raise Invalid(f"path ends with '/' and names a directory, not a file: {rel} – give a file name "
                      "(e.g. 'dir/index.html'); missing directories are created by write_file or create_dir")
    p = res.check_write(res.resolve(rel))
    if p == res.root:
        raise Invalid("the workspace root cannot be a target")
    if not p.parent.is_dir():
        parent = res.rel(p.parent) if p.parent != res.root else "."
        if not make_parents:
            raise NotFound(f"parent directory does not exist: {parent}")
        # every component was already checked by resolve() (excludes, no '..', symlinks)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            raise Invalid(f"a component of the parent path is a file, not a directory: {parent}")
    if os.path.lexists(p):
        if kind == "dir" or not overwrite:
            raise Invalid(f"already exists: {rel}" + ("" if kind == "dir" else " (set overwrite=true to replace)"))
        if not p.is_file():
            raise Invalid(f"cannot overwrite a non-file: {rel}")
    return p


def _atomic_write(target: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=TMP_PREFIX)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------- read tools

def list_dir(kc: KeyContext, res: Resolver, path: str = ".", recursive: bool = False) -> Result:
    base = _dir(res, path)
    limit = kc.settings.max_list_entries
    entries: list[dict] = []
    truncated = False

    def walk(d: Path) -> None:
        nonlocal truncated
        try:
            names = sorted(os.listdir(d))
        except OSError as e:
            raise ToolError(f"cannot list {res.rel(d)}: {e.strerror}")
        for name in names:
            if not res.visible(name, d):
                continue
            if len(entries) >= limit:
                truncated = True
                return
            p = d / name
            entries.append(_entry(res, p))
            if recursive and p.is_dir() and not p.is_symlink():
                walk(p)
                if truncated:
                    return

    walk(base)
    return Result({"path": res.rel(base), "entries": entries, "truncated": truncated})


def file_info(kc: KeyContext, res: Resolver, path: str) -> Result:
    return Result(_entry(res, _existing(res, path)))


def read_file(kc: KeyContext, res: Resolver, path: str, encoding: str = "utf-8", offset: int = 0,
              max_bytes: int | None = None) -> Result:
    p = _file(res, path)
    cap = kc.limit("max_read_bytes")
    n = min(max_bytes or cap, cap)
    if offset < 0:
        raise Invalid("offset must be >= 0")
    size = p.stat().st_size
    with open(p, "rb") as f:
        f.seek(offset)
        data = f.read(n)
    out = {"path": res.rel(p), "size": size, "offset": offset, "length": len(data),
           "truncated": offset + len(data) < size, "encoding": encoding}
    if encoding == "base64":
        out["content"] = base64.b64encode(data).decode("ascii")
    elif encoding == "utf-8":
        try:
            out["content"] = data.decode("utf-8")
        except UnicodeDecodeError as e:
            # a cut-off multi-byte sequence at the end is fine; anything else is binary
            if e.start >= len(data) - 3 and out["truncated"]:
                out["content"] = data[:e.start].decode("utf-8")
                out["length"] = e.start
            else:
                raise Invalid("file is not valid UTF-8 text; use encoding 'base64'")
    else:
        raise Invalid("encoding must be 'utf-8' or 'base64'")
    return Result(out, len(data))


# ---------------------------------------------------------------------------- write tools

def write_file(kc: KeyContext, res: Resolver, path: str, content: str, encoding: str = "utf-8",
               overwrite: bool = False) -> Result:
    if not isinstance(content, str):
        raise Invalid("content must be a string")
    if encoding == "base64":
        try:
            data = base64.b64decode(content, validate=True)
        except ValueError:
            raise Invalid("content is not valid base64")
    elif encoding == "utf-8":
        data = content.encode("utf-8")
    else:
        raise Invalid("encoding must be 'utf-8' or 'base64'")
    cap = kc.limit("max_write_bytes")
    if len(data) > cap:
        raise Denied(f"content is larger than the write limit of {cap} bytes")
    target = _new_target(res, path, overwrite, make_parents=True)
    _atomic_write(target, data)
    return Result({"path": res.rel(target), "size": len(data), "written": True}, len(data))


def copy_file(kc: KeyContext, res: Resolver, source: str, destination: str, overwrite: bool = False) -> Result:
    src = _file(res, source)
    size = src.stat().st_size
    cap = kc.limit("max_write_bytes")
    if size > cap:
        raise Denied(f"file is larger than the write limit of {cap} bytes")
    dst = _new_target(res, destination, overwrite)
    if dst == src:
        raise Invalid("source and destination are the same")
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=TMP_PREFIX)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return Result({"source": res.rel(src), "destination": res.rel(dst), "size": size}, size)


def rename_file(kc: KeyContext, res: Resolver, source: str, destination: str, overwrite: bool = False) -> Result:
    src = res.check_write(_file(res, source))
    dst = _new_target(res, destination, overwrite)
    if dst == src:
        raise Invalid("source and destination are the same")
    os.replace(src, dst)
    return Result({"source": res.rel(src), "destination": res.rel(dst)})


def delete_file(kc: KeyContext, res: Resolver, path: str) -> Result:
    p = res.check_write(_file(res, path))
    p.unlink()
    return Result({"path": res.rel(p), "deleted": True})


def create_dir(kc: KeyContext, res: Resolver, path: str, parents: bool = False) -> Result:
    p = res.check_write(res.resolve(path))
    if os.path.lexists(p):
        raise Invalid(f"already exists: {path}")
    if parents:
        # every intermediate component was already checked by resolve() (excludes, no '..')
        p.mkdir(parents=True)
    else:
        if not p.parent.is_dir():
            raise NotFound("parent directory does not exist (set parents=true to create it)")
        p.mkdir()
    return Result({"path": res.rel(p), "created": True})


def rename_dir(kc: KeyContext, res: Resolver, source: str, destination: str) -> Result:
    src = res.check_write(_dir(res, source))
    if src == res.root:
        raise Denied("the workspace root cannot be renamed")
    dst = _new_target(res, destination, overwrite=False, kind="dir")
    if src in dst.parents:
        raise Invalid("cannot move a directory into itself")
    os.rename(src, dst)
    return Result({"source": res.rel(src), "destination": res.rel(dst)})


def delete_dir(kc: KeyContext, res: Resolver, path: str) -> Result:
    p = res.check_write(_dir(res, path))
    if p == res.root:
        raise Denied("the workspace root cannot be deleted")
    try:
        p.rmdir()
    except OSError:
        raise Invalid(f"directory is not empty: {path}")
    return Result({"path": res.rel(p), "deleted": True})
