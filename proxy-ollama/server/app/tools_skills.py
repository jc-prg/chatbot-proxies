"""Skill tools: list_skills, load_skill, read_skill_file, run_skill_script, create_skill.

Skills are found by skills.py and read through a Resolver rooted at the skill folder (Resolver.for_container).
The regular file tools cannot see skill folders (.skills is outside the tool root or always excluded), so skills
are read-only for them; only create_skill (key right create_skills) writes, and only into <key folder>/.skills.
Skill contents are returned to the caller but never logged.
"""

from __future__ import annotations

from pathlib import Path

import base64
import os

import yaml

from . import folders, skills, tools_exec, tools_fs
from .folders import SKILLS_DIR
from .keys import KeyContext
from .paths import TMP_PREFIX, Denied, Invalid, NotFound, Resolver, ToolError, is_excluded, split_rel
from .tools_fs import Result


def list_skills(kc: KeyContext, res: Resolver) -> Result:
    idx = skills.available(kc)
    out = {"skills": [s.public() for s in idx.skills.values()]}
    warns = skills.warnings(idx)
    if warns:
        out["warnings"] = warns
    return Result(out)


def load_skill(kc: KeyContext, res: Resolver, name: str) -> Result:
    skill = skills.get(kc, name)
    try:
        text = skills.read_skill_md(kc, skill)
    except UnicodeDecodeError:
        raise Invalid(f"{skills.SKILL_FILE} is not valid UTF-8")
    _, body = skills.split_frontmatter(text)
    cap = kc.limit("max_read_bytes")
    raw = body.encode("utf-8")
    out = {**skill.public(), "files": [f for f in skills.list_files(kc, skill) if f != skills.SKILL_FILE]}
    if len(raw) > cap:
        body = raw[:cap].decode("utf-8", errors="ignore")
        out["truncated"] = True
        out["note"] = f"instructions cut after {cap} bytes; read the rest with read_skill_file('{skills.SKILL_FILE}')"
    out["content"] = body
    return Result(out, len(body.encode("utf-8")))


def read_skill_file(kc: KeyContext, res: Resolver, name: str, path: str, encoding: str = "utf-8",
                    offset: int = 0, max_bytes: int | None = None) -> Result:
    skill = skills.get(kc, name)
    result = tools_fs.read_file(kc, skills.skill_resolver(kc, skill), path, encoding, offset, max_bytes)
    result.data = {"skill": skill.name, **result.data}
    return result


def run_skill_script(kc: KeyContext, res: Resolver, name: str, path: str, args: list[str] | None = None,
                     workspace_root: str | None = None, timeout: int | None = None) -> Result:
    skill = skills.get(kc, name)
    sres = skills.skill_resolver(kc, skill)
    script = sres.resolve(path)
    if not script.is_file():
        raise NotFound(f"not found in skill '{skill.name}': {path}")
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
        (run_dir / "skill").mkdir()
        files = tools_exec.copy_tree(kc, sres, sres.root, run_dir / "skill")[0]
        if ws is not None:
            (run_dir / "workspace").mkdir()
            files += tools_exec.copy_tree(kc, res, ws, run_dir / "workspace")[0]
        return files

    data, files = tools_exec.execute(kc, prepare, f"skill/{sres.rel(script)}", args, secs, lang)
    head = {"skill": skill.name, "path": sres.rel(script), "files_copied": files}
    if live:
        head["workspace"] = "/workspace"
        if workspace_root not in (None, ""):
            head["note_workspace_root"] = "'workspace_root' is ignored: the whole key root is mounted at /workspace"
    elif ws is not None:
        head["workspace_root"] = res.rel(ws)
    return tools_exec.run_result(data, secs, **head)


# ---------------------------------------------------------------------------- create_skill

CREATE_CONTAINER = SKILLS_DIR      # <key folder>/.skills: the highest precedence


def _skill_md(name: str, description: str, instructions: str, allowed_tools: list[str] | None) -> str:
    desc = " ".join(description.split())
    if not desc:
        raise Invalid("'description' must not be empty")
    if len(desc) > skills.MAX_DESCRIPTION:
        raise Invalid(f"'description' is longer than {skills.MAX_DESCRIPTION} characters")
    body = instructions.strip("\r\n")
    if not body.strip():
        raise Invalid("'instructions' must not be empty")
    meta: dict = {"name": name, "description": desc}
    tools = skills._allowed_tools(allowed_tools)
    if tools:
        meta["allowed-tools"] = tools
    head = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1_000_000)
    return f"---\n{head}---\n\n{body}\n"


def _supporting_files(kc: KeyContext, files: list[dict] | None, cap: int,
                      reserved: str = skills.SKILL_FILE) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for f in files or []:
        rel = f.get("path")
        parts = split_rel(rel)
        if not parts:
            raise Invalid("a file path must name a file inside the skill folder")
        if any(is_excluded(p, kc.excludes) or p.startswith(TMP_PREFIX) for p in parts):
            raise Invalid(f"file name not allowed (excluded): {rel}")
        norm = "/".join(parts)
        if norm.lower() == reserved.lower():
            raise Invalid(f"{reserved} is written by the server; do not pass it in 'files'")
        if norm.lower() in seen:
            raise Invalid(f"file given twice: {norm}")
        seen.add(norm.lower())
        content, enc = f.get("content"), f.get("encoding", "utf-8")
        if enc == "base64":
            try:
                data = base64.b64decode(content, validate=True)
            except ValueError:
                raise Invalid(f"content is not valid base64: {norm}")
        else:
            data = content.encode("utf-8")
        if len(data) > cap:
            raise Denied(f"{norm} is larger than the write limit of {cap} bytes")
        out.append((norm, data))
    return out


def _folder_exists(kc: KeyContext, base: str, name: str) -> bool:
    s = kc.settings
    try:
        res = Resolver.for_container(s.workspace, base, CREATE_CONTAINER, kc.excludes, s.follow_symlinks)
    except ToolError:
        return False
    return os.path.lexists(res.root / name)


def create_skill(kc: KeyContext, res: Resolver, name: str, description: str, instructions: str,
                 allowed_tools: list[str] | None = None, files: list[dict] | None = None,
                 overwrite: bool = False) -> Result:
    if not kc.skill_allowed(name):
        raise Denied(f"skill name '{name}' is not permitted for this access key (its skills right lists other names)")
    cap = kc.limit("max_write_bytes")
    md = _skill_md(name, description, instructions, allowed_tools).encode("utf-8")
    limit = min(cap, skills.MAX_SKILL_FILE_BYTES)
    if len(md) > limit:
        raise Denied(f"{skills.SKILL_FILE} would be larger than {limit} bytes")
    extra = _supporting_files(kc, files, cap)

    s = kc.settings
    base = kc.folder
    location = "/".join(p for p in (base, CREATE_CONTAINER, name) if p)
    existing = skills.discover(kc).skills.get(name)
    exists_here = _folder_exists(kc, base, name)
    if (existing or exists_here) and not overwrite:
        where = existing.location if existing else location
        raise Invalid(f"skill '{name}' already exists ({where}); set overwrite=true to replace it")

    if not kc.custom_folder:
        folders.ensure_default(s, base, with_workspace=kc.directory_allowed)
    sres = Resolver.for_container(s.workspace, base, CREATE_CONTAINER, kc.excludes, s.follow_symlinks,
                                  item=name, create=True)
    written = []
    # supporting files first, SKILL.md last: a half-written skill is not discovered
    for rel, data in extra + [(skills.SKILL_FILE, md)]:
        target = tools_fs._new_target(sres, rel, overwrite=True, make_parents=True)
        tools_fs._atomic_write(target, data)
        written.append(rel)
    total = len(md) + sum(len(d) for _, d in extra)
    out = {"skill": name, "created": not exists_here, "files": written, "size": total,
           "note": f"load it with load_skill('{name}')"}
    if existing and existing.location != location:
        out["shadows"] = existing.location
        out["note"] += f"; it takes precedence over the skill of the same name at {existing.location}"
    return Result(out, total)
