"""Temporary tools: save_temp_tool, list_temp_tools, run_temp_tool, promote_temp_tool, delete_temp_tool.

A temporary tool is a script the model wrote for a task and wants to reuse, but that is not (yet) a skill:
<key folder>/.tools/<name>/TOOL.md (frontmatter name, description, entry; body = usage notes) plus the script and
its files. Usage is tracked in the table 'temp_tools' (not in the folder, so a script cannot change it): saving and
running count as use. purge_expired() deletes tools unused for TEMP_TOOL_TTL_DAYS; a folder without a row gets one
when it is found, so it expires as well. promote_temp_tool turns one into a skill of the key (create_skill).
All file access goes through paths.Resolver.for_container; tool contents are never logged.
"""

from __future__ import annotations

import base64
import os
import shutil
import time
from pathlib import Path

import yaml

from . import folders, skills, tools_exec, tools_fs, tools_skills
from .db import Database
from .keys import SKILL_NAME_RE, KeyContext
from .paths import Denied, Invalid, NotFound, Resolver, ToolError
from .tools_fs import Result

TOOL_FILE = "TOOL.md"
MAX_TOOL_FILE_BYTES = 64 * 1024
MAX_FILES = 50
TEMP_TOOL_NAMES = ("save_temp_tool", "list_temp_tools", "run_temp_tool", "promote_temp_tool", "delete_temp_tool")


def _container(kc: KeyContext, create: bool = False) -> Resolver:
    s = kc.settings
    if create and not kc.custom_folder:
        folders.ensure_default(s, kc.folder, with_workspace=kc.directory_allowed)
    return Resolver.for_container(s.workspace, kc.folder, folders.TOOLS_DIR, kc.excludes, s.follow_symlinks,
                                  create=create)


def _tool_resolver(kc: KeyContext, name: str, create: bool = False) -> Resolver:
    s = kc.settings
    return Resolver.for_container(s.workspace, kc.folder, folders.TOOLS_DIR, kc.excludes, s.follow_symlinks,
                                  item=name, create=create)


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not SKILL_NAME_RE.fullmatch(name):
        raise Invalid("name must be 1-64 lowercase letters, digits, '-' or '_'")
    return name


def _read_meta(res: Resolver) -> tuple[dict, str]:
    p = res.resolve(TOOL_FILE)
    if not p.is_file() or p.stat().st_size > MAX_TOOL_FILE_BYTES:
        raise NotFound(f"{TOOL_FILE} is missing or too large")
    return skills.split_frontmatter(p.read_bytes().decode("utf-8", errors="replace"))


def _get(kc: KeyContext, name: str) -> tuple[Resolver, dict, str]:
    _check_name(name)
    try:
        res = _tool_resolver(kc, name)
        meta, body = _read_meta(res)
    except (ToolError, skills.FrontmatterError):
        raise NotFound(f"unknown temporary tool: {name}")
    return res, meta, body


def _tool_md(name: str, description: str, entry: str, usage: str) -> str:
    meta = {"name": name, "description": description, "entry": entry, "runtime": tools_exec.language(entry)}
    head = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1_000_000)
    return f"---\n{head}---\n\n{usage.strip()}\n"


def _sync(db: Database, kc: KeyContext) -> list[dict]:
    """Rows of the key's temporary tools, matched with the folders: a folder without a row gets one (its use
    starts now), a row without a folder is removed."""
    rows = {r["name"]: r for r in db.list_temp_tools(key_id=kc.id) if r["folder"] == kc.folder}
    try:
        cont = _container(kc)
        names = [n for n in sorted(os.listdir(cont.root)) if cont.visible(n) and SKILL_NAME_RE.fullmatch(n)
                 and (cont.root / n).is_dir() and not (cont.root / n).is_symlink()]
    except (ToolError, OSError):
        names = []
    for n in names:
        if n not in rows:
            try:
                res, meta, _ = _get(kc, n)
            except ToolError:
                continue
            db.upsert_temp_tool({"key_id": kc.id, "name": n, "folder": kc.folder,
                                 "description": str(meta.get("description") or ""),
                                 "runtime": str(meta.get("runtime") or ""), "bytes": _size(res.root)})
    for n in set(rows) - set(names):
        db.delete_temp_tool(kc.id, n)
    return [r for r in db.list_temp_tools(key_id=kc.id) if r["folder"] == kc.folder]


def _size(root: Path) -> int:
    total = 0
    for d, _, files in os.walk(root, followlinks=False):
        total += sum(os.lstat(os.path.join(d, f)).st_size for f in files)
    return total


def _public(kc: KeyContext, row: dict) -> dict:
    ttl = kc.settings.temp_tool_ttl_days * 86400
    return {"name": row["name"], "description": row["description"], "runtime": row["runtime"],
            "uses": row["uses"], "created_at": row["created_at"], "last_used_at": row["last_used_at"],
            "expires_at": row["last_used_at"] + ttl, "bytes": row["bytes"]}


# ---------------------------------------------------------------------------- tools

def save_temp_tool(kc: KeyContext, res: Resolver, db: Database, name: str, description: str, entry: str,
                   files: list[dict], usage: str = "", overwrite: bool = False) -> Result:
    _check_name(name)
    desc = " ".join((description or "").split())
    if not desc:
        raise Invalid("'description' must not be empty")
    if len(desc) > skills.MAX_DESCRIPTION:
        raise Invalid(f"'description' is longer than {skills.MAX_DESCRIPTION} characters")
    s = kc.settings
    data = tools_skills._supporting_files(kc, files, kc.limit("max_write_bytes"), reserved=TOOL_FILE)
    if not data:
        raise Invalid("'files' must contain at least the entry script")
    if len(data) > MAX_FILES:
        raise Invalid(f"a temporary tool has at most {MAX_FILES} files")
    entry_norm = "/".join(p for p in entry.replace("\\", "/").split("/") if p not in ("", "."))
    if entry_norm not in {rel for rel, _ in data}:
        raise Invalid("'entry' must be one of the paths in 'files'")
    tools_exec.language(entry_norm)          # .js/.cjs/.mjs or .py
    md = _tool_md(name, desc, entry_norm, usage or "").encode("utf-8")
    total = len(md) + sum(len(d) for _, d in data)
    if total > s.temp_tool_max_bytes:
        raise Denied(f"the temporary tool would be larger than {s.temp_tool_max_bytes} bytes")
    if name in skills.discover(kc).skills:
        raise Invalid(f"a skill named '{name}' exists already; choose another name")
    existing = {r["name"] for r in _sync(db, kc)}
    if name in existing and not overwrite:
        raise Invalid(f"temporary tool '{name}' already exists; set overwrite=true to replace it")
    if name not in existing and len(existing) >= s.temp_tool_max:
        raise Denied(f"this access key has the maximum of {s.temp_tool_max} temporary tools; delete or promote one")
    cont = _container(kc, create=True)
    target = cont.root / name
    if os.path.lexists(target):
        if target.is_symlink() or not target.is_dir():
            raise Denied("the temporary tool's folder is not a plain directory")
        shutil.rmtree(target)                 # overwrite = replace the whole tool
    tres = _tool_resolver(kc, name, create=True)
    for rel, blob in data + [(TOOL_FILE, md)]:         # TOOL.md last: a half-written tool has no TOOL.md
        tools_fs._atomic_write(tools_fs._new_target(tres, rel, overwrite=True, make_parents=True), blob)
    db.upsert_temp_tool({"key_id": kc.id, "name": name, "folder": kc.folder, "description": desc,
                         "runtime": tools_exec.language(entry_norm), "bytes": total,
                         "last_used_at": time.time()})
    return Result({"temp_tool": name, "replaced": name in existing, "entry": entry_norm, "size": total,
                   "expires_in_days": s.temp_tool_ttl_days,
                   "note": f"run it with run_temp_tool('{name}'); it is deleted after {s.temp_tool_ttl_days} days "
                           "without use unless it is promoted to a skill"}, total)


def list_temp_tools(kc: KeyContext, res: Resolver, db: Database) -> Result:
    rows = _sync(db, kc)
    return Result({"temp_tools": [_public(kc, r) for r in rows], "ttl_days": kc.settings.temp_tool_ttl_days})


def run_temp_tool(kc: KeyContext, res: Resolver, db: Database, name: str, args: list[str] | None = None,
                  workspace_root: str | None = None, timeout: int | None = None) -> Result:
    tres, meta, _ = _get(kc, name)
    entry = str(meta.get("entry") or "")
    script = tres.resolve(entry)
    if not entry or not script.is_file():
        raise NotFound(f"the entry script of temporary tool '{name}' is missing")
    lang = tools_exec.language(script)
    live = tools_exec.workspace_grant(kc) is not None
    ws = None
    if workspace_root not in (None, "") and not live:
        if res is None:
            raise Denied("'workspace_root' needs a workspace: this access key works in session mode")
        ws = res.resolve(workspace_root)
        if not ws.is_dir():
            raise NotFound(f"workspace_root is not a directory: {workspace_root}")
    secs = tools_exec.timeout_seconds(kc, timeout)

    def prepare(run_dir: Path) -> int:
        (run_dir / "tool").mkdir()
        n = tools_exec.copy_tree(kc, tres, tres.root, run_dir / "tool")[0]
        if ws is not None:
            (run_dir / "workspace").mkdir()
            n += tools_exec.copy_tree(kc, res, ws, run_dir / "workspace")[0]
        return n

    db.use_temp_tool(kc.id, name)
    data, files = tools_exec.execute(kc, prepare, f"tool/{tres.rel(script)}", args, secs, lang)
    head = {"temp_tool": name, "entry": tres.rel(script), "files_copied": files}
    if live:
        head["workspace"] = "/workspace"
    elif ws is not None:
        head["workspace_root"] = res.rel(ws)
    return tools_exec.run_result(data, secs, **head)


def promote_temp_tool(kc: KeyContext, res: Resolver, db: Database, name: str, instructions: str | None = None,
                      description: str | None = None) -> Result:
    tres, meta, body = _get(kc, name)
    entry = str(meta.get("entry") or "")
    files = []
    for rel in skills_files(tres):
        if rel == TOOL_FILE:
            continue
        blob = tres.resolve(rel).read_bytes()
        try:
            files.append({"path": rel, "content": blob.decode("utf-8"), "encoding": "utf-8"})
        except UnicodeDecodeError:
            files.append({"path": rel, "content": base64.b64encode(blob).decode("ascii"), "encoding": "base64"})
    text = (instructions or "").strip() or (
        (body.strip() + "\n\n" if body.strip() else "")
        + f"Run the script with run_skill_script(name='{name}', path='{entry}'), passing the arguments it needs.")
    out = tools_skills.create_skill(kc, res, name, description or str(meta.get("description") or name), text,
                                    files=files)
    shutil.rmtree(tres.root, ignore_errors=True)
    db.delete_temp_tool(kc.id, name)
    out.data = {**out.data, "promoted_from": f"temporary tool '{name}' (deleted)"}
    return out


def delete_temp_tool(kc: KeyContext, res: Resolver, db: Database, name: str) -> Result:
    tres, _, _ = _get(kc, name)
    shutil.rmtree(tres.root)
    db.delete_temp_tool(kc.id, name)
    return Result({"temp_tool": name, "deleted": True})


def skills_files(res: Resolver) -> list[str]:
    """The visible files below a resolver's root (relative paths)."""
    out: list[str] = []

    def walk(rel: str) -> None:
        for n in sorted(os.listdir(res.resolve(rel))):
            if not res.visible(n):
                continue
            child = f"{rel}/{n}" if rel else n
            try:
                p = res.resolve(child)
            except ToolError:
                continue
            if p.is_dir():
                walk(child)
            elif p.is_file() and len(out) < MAX_FILES + 1:
                out.append(child)

    walk("")
    return out


# ---------------------------------------------------------------------------- cleanup

def purge_expired(db: Database, settings) -> int:
    """Delete temporary tools unused for TEMP_TOOL_TTL_DAYS (folder and row); give folders without a row one."""
    from .keys import context_for
    for row in db.list_keys():                 # folders copied in by hand start their lifetime now
        try:
            _sync(db, context_for(row, settings))
        except Exception:  # noqa: BLE001 - one broken key folder must not stop the cleanup
            continue
    n = 0
    root = folders.data_root(settings)
    for row in db.expired_temp_tools(time.time() - settings.temp_tool_ttl_days * 86400):
        d = root.joinpath(*row["folder"].split("/"), folders.TOOLS_DIR, row["name"]) if row["folder"] else None
        if d is not None and d.is_dir() and not d.is_symlink() and not d.parent.is_symlink():
            shutil.rmtree(d, ignore_errors=True)
        db.delete_temp_tool(row["key_id"], row["name"])
        n += 1
    return n
