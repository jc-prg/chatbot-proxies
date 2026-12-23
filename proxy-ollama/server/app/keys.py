"""Access keys: generation, hashing, rights validation and lookup."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional

from .catalog import BY_NAME, TOOL_NAMES
from .config import (FILE_MODE_SESSION, FILE_MODE_WORKSPACE, FILE_MODE_WORKSPACE_WIRE, FILE_MODES, MODES,
                     READ_ONLY, READ_WRITE, SESSION_TTL_MAX, SESSION_TTL_MIN, Settings)
from .db import Database
from .folders import FolderError, normalize_custom
from .paths import ALWAYS_EXCLUDED
from . import test_sessions

KEY_PREFIX = "mcpk_"
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MCP_SERVER_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,29}$")   # same as upstream.NAME_RE
MODEL_NAME_RE = re.compile(r"[A-Za-z0-9._:/\-]{1,100}")      # same as the proxy's model names
DISPLAY_PREFIX_LEN = len(KEY_PREFIX) + 6


class RightsError(ValueError):
    pass


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def display_prefix(key: str) -> str:
    return key[:DISPLAY_PREFIX_LEN]


def default_rights() -> dict:
    return {
        "mode": READ_ONLY,
        # custom key folder relative to the data root ("" = the key's default folder mcpk_…, see folders.py)
        "folder": "",
        "tools": None,              # None = all tools (subject to mode)
        "extra_excludes": [],
        "url_allow": [],
        "url_deny": [],
        "max_read_bytes": None,     # None = server limit
        "max_write_bytes": None,
        "max_download_bytes": None,
        "run_code": False,          # code tools (run_js) – never included by "all tools"
        "skills": False,            # False | True (all skills) | [skill names] – never included by "all tools"
        "create_skills": False,     # create_skill (needs skills and read_write) – never included by "all tools"
        # grants for scripts of the code tools (only with run_code)
        "run_workspace": False,     # key root mounted live at /workspace (read-write only in read_write mode)
        "run_local_network": False, # private address ranges (LAN, Docker host) – never the MCP stack itself
        "run_internet": False,      # public addresses
        # upstream MCP servers (names, see upstream.py) whose tools the key may use – never included in "all
        # tools"; the server's own credentials decide what is allowed there (mode, tools, folder do not apply)
        "mcp_servers": [],
        # where the file tools work (exactly one): the key's workspace ("workspace") or a directory per session
        # ("session", <key folder>/.sessions/<id>/files, chosen per request with the X-MCP-Session header)
        "file_mode": FILE_MODE_WORKSPACE,
        # default lifetime of the key's new sessions in days (1–30); None = the server's SESSION_TTL_DAYS. A request
        # may still choose its own (ttl_days)
        "session_ttl_days": None,
        # Ollama models the key may use via the proxy (n8n, test client): None = all models, or a list of model
        # names (empty = none). The proxy enforces them before a model call; the MCP server never calls a model
        "models": None,
    }


def _str_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [v for v in value.replace("\n", ",").split(",")]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RightsError(f"'{field}' must be a list of strings")
    return [v.strip() for v in value if v.strip()]


def _limit(value: Any, field: str) -> Optional[int]:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RightsError(f"'{field}' must be a positive integer or empty")
    return value


def normalize_rights(raw: Any) -> dict:
    """Validate rights from the admin API and fill in defaults. Raises RightsError."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise RightsError("'rights' must be an object")
    unknown = set(raw) - set(default_rights())
    if unknown:
        raise RightsError(f"unknown rights fields: {', '.join(sorted(unknown))}")
    r = {**default_rights(), **raw}
    if r["mode"] not in MODES:
        raise RightsError(f"'mode' must be one of {', '.join(MODES)}")
    try:
        r["folder"] = normalize_custom(r["folder"], [])
    except FolderError as e:
        raise RightsError(str(e))
    if r["tools"] is not None:
        tools = _str_list(r["tools"], "tools")
        bad = [t for t in tools if t not in BY_NAME]
        if bad:
            raise RightsError(f"unknown tools: {', '.join(bad)}")
        r["tools"] = [t for t in TOOL_NAMES if t in tools]
    for f in ("extra_excludes", "url_allow", "url_deny"):
        r[f] = _str_list(r[f], f)
    for f in ("max_read_bytes", "max_write_bytes", "max_download_bytes"):
        r[f] = _limit(r[f], f)
    for f in ("run_code", "run_workspace", "run_local_network", "run_internet", "create_skills"):
        if not isinstance(r[f], bool):
            raise RightsError(f"'{f}' must be true or false")
    r["skills"] = _skills_right(r["skills"])
    servers = _str_list(r["mcp_servers"], "mcp_servers")
    bad = [n for n in servers if not MCP_SERVER_NAME_RE.fullmatch(n)]
    if bad:
        raise RightsError(f"invalid MCP server names: {', '.join(bad)}")
    r["mcp_servers"] = sorted(set(servers))
    if r["file_mode"] not in FILE_MODES:
        raise RightsError(f"'file_mode' must be one of: {', '.join(FILE_MODES)}")
    ttl = r["session_ttl_days"]
    if ttl in (None, ""):
        r["session_ttl_days"] = None
    elif isinstance(ttl, bool) or not isinstance(ttl, int) or not SESSION_TTL_MIN <= ttl <= SESSION_TTL_MAX:
        raise RightsError(f"'session_ttl_days' must be empty or an integer from {SESSION_TTL_MIN} to {SESSION_TTL_MAX}")
    if r["models"] is not None:
        models = _str_list(r["models"], "models")
        bad = [m for m in models if not MODEL_NAME_RE.fullmatch(m)]
        if bad:
            raise RightsError(f"invalid model names (letters, digits, '.', '-', '_', ':', '/'): {', '.join(bad)}")
        r["models"] = list(dict.fromkeys(models))
    return r


def _skills_right(value: Any) -> bool | list[str]:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    names = _str_list(value, "skills")
    bad = [n for n in names if not SKILL_NAME_RE.fullmatch(n)]
    if bad:
        raise RightsError(f"invalid skill names (lowercase letters, digits, '-', '_'): {', '.join(bad)}")
    out = list(dict.fromkeys(names))
    return out if out else False


@dataclass
class KeyContext:
    """The authenticated key as seen by the tools."""
    id: int
    name: str
    prefix: str
    rights: dict
    settings: Settings
    home: str = ""                       # the key's default folder (keys.folder column, fixed at creation)
    session_id: Optional[str] = None     # set per request from the X-MCP-Session header (sessions.py); in
                                         # workspace mode it only names the conversation (transcript, log)
    session_folder: Optional[str] = None  # the key folder the session lives in (stored with the session)

    @property
    def folder(self) -> str:
        """The key folder relative to the data root: the custom folder (right 'folder') or the default one."""
        return self.rights.get("folder") or self.home

    @property
    def custom_folder(self) -> bool:
        return bool(self.rights.get("folder"))

    @property
    def file_mode(self) -> str:
        mode = self.rights.get("file_mode")
        return mode if mode in FILE_MODES else FILE_MODE_WORKSPACE

    @property
    def file_modes(self) -> list[str]:
        """The file mode as clients have always named it (/sessions/info): 'directory' or 'session'."""
        return [FILE_MODE_SESSION if self.session_allowed else FILE_MODE_WORKSPACE_WIRE]

    @property
    def directory_allowed(self) -> bool:
        return self.file_mode == FILE_MODE_WORKSPACE

    @property
    def session_allowed(self) -> bool:
        return self.file_mode == FILE_MODE_SESSION

    @property
    def in_session_folder(self) -> bool:
        """The file tools work in the session's files directory (session mode with a session header)."""
        return bool(self.session_id) and self.session_allowed

    @property
    def session_ttl_days(self) -> int:
        """Default lifetime of the key's new sessions: its own setting, else the server's."""
        return self.rights.get("session_ttl_days") or self.settings.session_ttl_days

    @property
    def models(self) -> Optional[list[str]]:
        """Ollama models this key may use via the proxy: None = all models, a list = only those."""
        return self.rights.get("models")

    @property
    def mode(self) -> str:
        if self.settings.server_mode == READ_ONLY:
            return READ_ONLY
        return self.rights.get("mode", READ_ONLY)

    @property
    def can_write(self) -> bool:
        return self.mode == READ_WRITE

    def allowed_tools(self) -> list[str]:
        listed = self.rights.get("tools")
        out = []
        for name in TOOL_NAMES:
            if listed is not None and name not in listed:
                continue
            if BY_NAME[name].writes and not self.can_write:
                continue
            if BY_NAME[name].category == "code" and not (self.rights.get("run_code") and self.settings.runner_enabled):
                continue
            if BY_NAME[name].skill and not self.skills_enabled:
                continue
            if BY_NAME[name].right and not self.rights.get(BY_NAME[name].right):
                continue
            out.append(name)
        return out

    @property
    def skills_enabled(self) -> bool:
        return bool(self.rights.get("skills"))

    def skill_allowed(self, name: str) -> bool:
        right = self.rights.get("skills")
        return right is True or (isinstance(right, list) and name in right)

    def is_allowed(self, tool: str) -> bool:
        return tool in self.allowed_tools()

    def limit(self, name: str) -> int:
        """Effective byte limit: the smaller of the server and key limit."""
        server = getattr(self.settings, name)
        own = self.rights.get(name)
        return min(server, own) if own else server

    @property
    def excludes(self) -> list[str]:
        own = list(self.settings.exclude_names) + list(self.rights.get("extra_excludes") or [])
        return own + [n for n in ALWAYS_EXCLUDED if n not in own]


def authenticate(db: Database, settings: Settings, presented: str) -> tuple[Optional[KeyContext], str]:
    """Look up a presented key or test session token. Returns (context or None, reason)."""
    if presented.startswith(test_sessions.TOKEN_PREFIX):
        payload, reason = test_sessions.verify(settings.test_session_secret, presented)
        if payload is None:
            return None, reason
        row = db.get_key_with_hash(payload["k"])
        if row is None:
            return None, "unknown_key"
        if not hmac.compare_digest(payload["f"], test_sessions.fingerprint(row["key_hash"])):
            return None, "test_session_revoked"   # the key was rotated
        test = True
    else:
        if not presented or not presented.startswith(KEY_PREFIX):
            return None, "missing_or_malformed_key"
        digest = hash_key(presented)
        row = db.get_key_by_hash(digest)
        if row is None or not hmac.compare_digest(row["key_hash"], digest):
            return None, "unknown_key"
        test = False
    if not row["enabled"]:
        return None, "key_disabled"
    if row["expires_at"] and row["expires_at"] < time.time():
        return None, "key_expired"
    # calls of a test session are logged under the key, marked in the key column
    prefix = row["prefix"] + (" (test session)" if test else "")
    return context_for(row, settings, prefix), "ok"


def context_for(row: dict, settings: Settings, prefix: Optional[str] = None) -> KeyContext:
    """KeyContext of a key row (admin API, authentication)."""
    return KeyContext(id=row["id"], name=row["name"], prefix=prefix or row["prefix"], rights=row["rights"],
                      settings=settings, home=row.get("folder") or row["prefix"])
