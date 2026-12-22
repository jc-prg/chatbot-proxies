"""Skill tools: list_skills, load_skill, read_skill_file, run_skill_script.

Skills are read-only: they are found by skills.py and read through a Resolver rooted at the skill folder
(paths.Resolver.for_skills). The regular file tools cannot see skill folders (.claude and .skills are always
excluded for them). Skill contents are returned to the caller but never logged.
"""

from __future__ import annotations

from pathlib import Path

from . import skills, tools_exec, tools_fs
from .keys import KeyContext
from .paths import Denied, Invalid, NotFound, Resolver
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
