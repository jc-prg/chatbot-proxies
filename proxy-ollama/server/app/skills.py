"""Skill discovery: folders with a SKILL.md in <key folder>/.skills/ and <data root>/.shared/.skills/.

Search order = precedence ("most specific wins"): 1. <key folder>/.skills   2. .shared/.skills (all keys).
The first skill with a name wins; later ones are reported as conflicts.

SKILL.md starts with YAML frontmatter (name, description, allowed-tools); the rest is the instructions. All file
access goes through paths.Resolver.for_container, so excludes and symlink rules apply inside skill folders too.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional

import yaml

from .folders import SHARED_DIR, SKILLS_DIR
from .keys import SKILL_NAME_RE, KeyContext
from .paths import Denied, NotFound, Resolver, ToolError

SKILL_FILE = "SKILL.md"
MAX_SKILL_FILE_BYTES = 256 * 1024
MAX_DESCRIPTION = 1024
MAX_SKILLS = 200
MAX_SKILL_FILES = 500


@dataclass
class Skill:
    name: str
    description: str
    allowed_tools: Optional[list[str]]
    origin: str            # "key" (the key's folder) or "shared" (.shared, all keys)
    base: str              # the folder the skill container is in (key folder or ".shared"), relative to the data root
    container: str         # ".skills"
    folder: str            # folder name inside the container

    @property
    def location(self) -> str:
        """Where the skill lives, relative to the workspace root (for warnings and the admin UI)."""
        return "/".join(p for p in (self.base, self.container, self.folder) if p)

    def public(self) -> dict:
        out = {"name": self.name, "description": self.description, "origin": self.origin}
        if self.allowed_tools:
            out["allowed_tools"] = self.allowed_tools
        return out


@dataclass
class SkillIndex:
    skills: dict[str, Skill] = field(default_factory=dict)
    conflicts: list[dict] = field(default_factory=list)   # {name, used, shadowed: [locations]}
    invalid: list[dict] = field(default_factory=list)     # {location, error}


class FrontmatterError(ValueError):
    pass


def split_frontmatter(text: str) -> tuple[dict, str]:
    """Return (frontmatter dict, body). A file without frontmatter has an empty dict."""
    text = text.lstrip("\ufeff")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            try:
                meta = yaml.safe_load("".join(lines[1:i])) or {}
            except yaml.YAMLError as e:
                raise FrontmatterError(f"invalid YAML frontmatter: {getattr(e, 'problem', None) or e}")
            if not isinstance(meta, dict):
                raise FrontmatterError("frontmatter must be a YAML mapping")
            return meta, "".join(lines[i + 1:]).lstrip("\r\n")
    raise FrontmatterError("frontmatter is not closed with '---'")


def _allowed_tools(value: Any) -> Optional[list[str]]:
    if value in (None, "", []):
        return None
    if isinstance(value, str):
        sep = "," if "," in value else None
        value = value.split(sep)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise FrontmatterError("'allowed-tools' must be a list or a comma-separated string")
    out = [v.strip() for v in value if v.strip()]
    return list(dict.fromkeys(out)) or None


def _roots(kc: KeyContext) -> list[tuple[str, str]]:
    return ([("key", kc.folder)] if kc.folder else []) + [("shared", SHARED_DIR)]


def skill_resolver(kc: KeyContext, skill: Skill) -> Resolver:
    """Resolver whose root is the skill folder."""
    s = kc.settings
    return Resolver.for_container(s.workspace, skill.base, skill.container, kc.excludes, s.follow_symlinks,
                                  item=skill.folder, trust_base=skill.origin == "shared")


def read_skill_md(kc: KeyContext, skill: Skill) -> str:
    res = skill_resolver(kc, skill)
    p = res.resolve(SKILL_FILE)
    if not p.is_file():
        raise NotFound(f"{SKILL_FILE} not found")
    if p.stat().st_size > MAX_SKILL_FILE_BYTES:
        raise ToolError(f"{SKILL_FILE} is larger than {MAX_SKILL_FILE_BYTES} bytes")
    return p.read_bytes().decode("utf-8")


def _parse(kc: KeyContext, origin: str, base: str, container: str, folder: str) -> Skill:
    skill = Skill(name=folder, description="", allowed_tools=None, origin=origin, base=base, container=container,
                  folder=folder)
    try:
        text = read_skill_md(kc, skill)
    except UnicodeDecodeError:
        raise FrontmatterError(f"{SKILL_FILE} is not valid UTF-8")
    meta, _ = split_frontmatter(text)
    name = meta.get("name", folder)
    if not isinstance(name, str) or not SKILL_NAME_RE.fullmatch(name.strip()):
        raise FrontmatterError("name must be 1-64 lowercase letters, digits, '-' or '_'")
    desc = meta.get("description")
    if not isinstance(desc, str) or not desc.strip():
        raise FrontmatterError("'description' is missing in the frontmatter")
    desc = " ".join(desc.split())
    if len(desc) > MAX_DESCRIPTION:
        raise FrontmatterError(f"'description' is longer than {MAX_DESCRIPTION} characters")
    skill.name, skill.description = name.strip(), desc
    skill.allowed_tools = _allowed_tools(meta.get("allowed-tools", meta.get("allowed_tools")))
    return skill


def discover(kc: KeyContext) -> SkillIndex:
    """All skills in the key's roots, regardless of the key's skills right (see available())."""
    s = kc.settings
    idx = SkillIndex()
    found: dict[str, list[str]] = {}
    for origin, base in _roots(kc):
        for container in (SKILLS_DIR,):
            try:
                res = Resolver.for_container(s.workspace, base, container, kc.excludes, s.follow_symlinks,
                                             trust_base=origin == "shared")
            except ToolError:
                continue      # missing, symlinked or excluded container
            try:
                folders = sorted(os.listdir(res.root))
            except OSError:
                continue
            for folder in folders:
                if not res.visible(folder):
                    continue
                try:
                    if not res.resolve(folder).is_dir() or not res.resolve(f"{folder}/{SKILL_FILE}").is_file():
                        continue
                except (Denied, NotFound):
                    continue
                location = "/".join(p for p in (base, container, folder) if p)
                try:
                    skill = _parse(kc, origin, base, container, folder)
                except (FrontmatterError, ToolError) as e:
                    idx.invalid.append({"location": location, "error": str(e)})
                    continue
                if skill.name in idx.skills:
                    found[skill.name].append(location)
                    continue
                if len(idx.skills) >= MAX_SKILLS:
                    idx.invalid.append({"location": location, "error": f"more than {MAX_SKILLS} skills"})
                    continue
                idx.skills[skill.name] = skill
                found[skill.name] = []
    for name, shadowed in found.items():
        if shadowed:
            idx.conflicts.append({"name": name, "used": idx.skills[name].location, "shadowed": shadowed})
    return idx


def available(kc: KeyContext) -> SkillIndex:
    """The skills the key may use (its skills right applied); conflicts only for those names."""
    full = discover(kc)
    if not kc.skills_enabled:
        return SkillIndex()
    out = SkillIndex(skills={n: sk for n, sk in full.skills.items() if kc.skill_allowed(n)})
    out.conflicts = [c for c in full.conflicts if c["name"] in out.skills]
    if kc.rights.get("skills") is True:      # a name list hides other skills, including broken ones
        out.invalid = full.invalid
    return out


def get(kc: KeyContext, name: str) -> Skill:
    skill = available(kc).skills.get(name) if isinstance(name, str) else None
    if skill is None:
        raise NotFound(f"unknown skill: {name}")
    return skill


def warnings(idx: SkillIndex) -> list[str]:
    out = [f"skill '{c['name']}' exists more than once: using {c['used']}, ignoring {', '.join(c['shadowed'])}"
           for c in idx.conflicts]
    out += [f"skill at {i['location']} ignored: {i['error']}" for i in idx.invalid]
    return out


def list_files(kc: KeyContext, skill: Skill) -> list[str]:
    res = skill_resolver(kc, skill)
    out: list[str] = []

    def walk(rel: str) -> None:
        d = res.resolve(rel)
        for name in sorted(os.listdir(d)):
            if len(out) >= MAX_SKILL_FILES or not res.visible(name):
                continue
            child = f"{rel}/{name}" if rel else name
            try:
                p = res.resolve(child)
            except (Denied, NotFound):
                continue
            if p.is_dir():
                walk(child)
            elif p.is_file():
                out.append(child)

    walk("")
    return out
