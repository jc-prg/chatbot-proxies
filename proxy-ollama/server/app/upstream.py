"""Other MCP servers ("upstream servers") whose tools this server passes on to its access keys.

The admin defines upstream servers (name, Streamable HTTP URL, headers such as Authorization). A key gets access to
a server as a whole (right 'mcp_servers'); what is allowed there is decided by the upstream server and the
credentials stored here – the key's mode, tool list and subdir do not apply. The tools appear as
'<server>__<tool>' and still run only through McpService._call_tool (grant check, schema validation, access log).
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
import mcp.types as types
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .paths import Denied, Invalid, ToolError

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,29}$")       # no '_', so '__' separates server and tool unambiguously
SEP = "__"
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,100}$")
ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
TOOL_NAME_MAX = 64                                     # what most LLM APIs accept for function names
DEFAULT_TIMEOUT = 60
AUTH_SCHEMES = {"bearer", "basic", "token", "digest"}   # typed as header name by mistake
FORBIDDEN_HEADERS = {"host", "content-length", "content-type", "accept", "connection", "transfer-encoding",
                     "mcp-session-id", "mcp-protocol-version"}


class ServerError(ValueError):
    """Invalid upstream server definition (admin API → 400)."""


def normalize_server(raw: Any, current: Optional[dict] = None, copy_of: Optional[dict] = None) -> dict:
    """Validate a server definition from the admin API. With current (update), the name cannot change and a header
    whose value is null/absent keeps its stored value. With copy_of (a new server copied from another), such a
    header takes the source's stored value instead."""
    if not isinstance(raw, dict):
        raise ServerError("body must be a JSON object")
    known = {"name", "description", "url", "headers", "enabled", "timeout"}
    unknown = set(raw) - known
    if unknown:
        raise ServerError(f"unknown fields: {', '.join(sorted(unknown))}")
    base = dict(current or {"name": "", "description": "", "url": "", "headers": {}, "enabled": True,
                            "timeout": DEFAULT_TIMEOUT})
    out = {**base, **{k: v for k, v in raw.items() if k != "headers"}}
    if current is not None and "name" in raw and raw["name"] != current["name"]:
        raise ServerError("the name of an MCP server cannot be changed (delete and recreate it)")
    if not isinstance(out["name"], str) or not NAME_RE.fullmatch(out["name"]):
        raise ServerError("'name' must be 1–30 characters: lowercase letters, digits and '-', starting with a letter")
    if not isinstance(out["description"], str) or len(out["description"]) > 500:
        raise ServerError("'description' must be a string of at most 500 characters")
    url = out["url"]
    if not isinstance(url, str) or len(url) > 1000:
        raise ServerError("'url' must be a string")
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ServerError("'url' must be an absolute http(s) URL, e.g. http://192.168.1.26:3000/api/mcp")
    if parts.username or parts.password:
        raise ServerError("'url' must not contain credentials; use a header instead")
    out["url"] = url.strip()
    if not isinstance(out["enabled"], bool):
        raise ServerError("'enabled' must be true or false")
    t = out["timeout"]
    if isinstance(t, bool) or not isinstance(t, int) or not 1 <= t <= 600:
        raise ServerError("'timeout' must be an integer between 1 and 600 (seconds)")
    if "headers" in raw:
        out["headers"] = _headers(raw["headers"], (current or copy_of or {}).get("headers") or {})
    return out


def _headers(raw: Any, stored: dict) -> dict:
    """[{name, value}] or {name: value}; value null/absent = keep the stored value of that header."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        raw = [{"name": k, "value": v} for k, v in raw.items()]
    if not isinstance(raw, list) or len(raw) > 20:
        raise ServerError("'headers' must be a list of at most 20 {name, value} objects")
    out: dict[str, str] = {}
    for h in raw:
        if not isinstance(h, dict) or not isinstance(h.get("name"), str):
            raise ServerError("each header needs a 'name'")
        name = h["name"].strip()
        if name.lower() in AUTH_SCHEMES:
            raise ServerError(f"'{name}' is an authentication scheme, not a header name: use the header name "
                              f"'Authorization' with the value '{name} <access key>'")
        if not HEADER_NAME_RE.fullmatch(name) or name.lower() in FORBIDDEN_HEADERS:
            raise ServerError(f"invalid or reserved header name: {name!r}")
        if any(n.lower() == name.lower() for n in out):
            raise ServerError(f"header given twice: {name}")
        value = h.get("value")
        if value is None:
            match = next((v for k, v in stored.items() if k.lower() == name.lower()), None)
            if match is None:
                raise ServerError(f"header {name} needs a value")
            value = match
        if not isinstance(value, str) or len(value) > 4000 or any(c in value for c in "\r\n\x00"):
            raise ServerError(f"invalid value for header {name}")
        out[name] = value
    return out


def public_server(row: dict) -> dict:
    """A server for the admin API: header values are never returned (only whether they use ${ENV})."""
    return {**{k: v for k, v in row.items() if k != "headers"},
            "headers": [{"name": k, "set": True, "env": ENV_REF_RE.fullmatch(v.strip()) is not None}
                        for k, v in (row.get("headers") or {}).items()]}


def expand_headers(headers: dict) -> dict:
    """${VAR} in a header value is read from the environment (so secrets need not be stored in the database)."""
    def env(m: re.Match) -> str:
        v = os.environ.get(m.group(1))
        if v is None:
            raise ToolError(f"environment variable {m.group(1)} (used in a header) is not set")
        return v
    return {k: ENV_REF_RE.sub(env, v) for k, v in headers.items()}


def _describe(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(dict.fromkeys(_describe(e) for e in exc.exceptions))
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    return str(exc) or type(exc).__name__


def _first_tool_error(exc: BaseException) -> Optional[ToolError]:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for e in exc.exceptions:
            found = _first_tool_error(e)
            if found:
                return found
    return None


@dataclass
class Listing:
    ts: float
    tools: list[types.Tool]
    server_info: Optional[dict]
    error: Optional[str] = None


class Upstreams:
    """Upstream servers from the database, their tool lists (cached) and tool calls. One MCP session per
    operation (stateless, like this server)."""

    def __init__(self, db, ttl: int = 300):
        self.db = db
        self.ttl = ttl
        self._cache: dict[str, Listing] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def invalidate(self, name: Optional[str] = None) -> None:
        if name is None:
            self._cache.clear()
        else:
            self._cache.pop(name, None)

    async def _session_do(self, row: dict, fn):
        headers = expand_headers(row.get("headers") or {})
        try:
            async with httpx.AsyncClient(headers=headers, timeout=row.get("timeout") or DEFAULT_TIMEOUT) as hc:
                async with streamable_http_client(row["url"], http_client=hc) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        init = await session.initialize()
                        return await fn(session, init)
        except ToolError:
            raise
        except Exception as e:  # noqa: BLE001 - the MCP client wraps errors in exception groups
            found = _first_tool_error(e)
            if found:
                raise found
            text = _describe(e)
            if "HTTP 401" in text or "HTTP 403" in text:
                raise ToolError(f"MCP server '{row['name']}' rejected the stored credentials ({text}) – check the "
                                "headers (usually 'Authorization' = 'Bearer <access key>')")
            if "HTTP 429" in text:
                raise ToolError(f"MCP server '{row['name']}' limits requests ({text}: too many requests, e.g. after "
                                "failed logins) – wait a while and test again")
            if "HTTP " in text:
                raise ToolError(f"MCP server '{row['name']}' answered with an error ({text}) – check the URL")
            raise ToolError(f"MCP server '{row['name']}' is not reachable: {text}")

    async def fetch(self, row: dict) -> Listing:
        """List the server's tools now (no cache)."""
        async def work(session: ClientSession, init) -> Listing:
            tools: list[types.Tool] = []
            cursor = None
            for _ in range(20):                 # pagination, bounded
                res = await session.list_tools(cursor) if cursor else await session.list_tools()
                tools += res.tools
                cursor = res.nextCursor
                if not cursor:
                    break
            info = init.serverInfo.model_dump() if getattr(init, "serverInfo", None) else None
            return Listing(time.time(), tools, info)
        return await self._session_do(row, work)

    async def listing(self, row: dict, fresh: bool = False) -> Listing:
        """Cached tool list; a failed fetch is cached briefly too (so a dead server does not slow every list)."""
        name = row["name"]
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            cur = self._cache.get(name)
            max_age = self.ttl if cur and not cur.error else min(30, self.ttl)
            if fresh or cur is None or time.time() - cur.ts > max_age:
                try:
                    cur = await self.fetch(row)
                except ToolError as e:
                    cur = Listing(time.time(), [], None, str(e))
                self._cache[name] = cur
            return cur

    @staticmethod
    def exposed(server: str, tool: types.Tool) -> Optional[types.Tool]:
        """The tool as this server offers it: prefixed name, description naming the source. None if the
        combined name would be too long or the tool name is unusual."""
        name = f"{server}{SEP}{tool.name}"
        if len(name) > TOOL_NAME_MAX or not re.fullmatch(r"[A-Za-z0-9_-]+", tool.name):
            return None
        desc = f"[MCP server '{server}'] " + (tool.description or "")
        return types.Tool(name=name, description=desc, inputSchema=tool.inputSchema or {"type": "object"},
                          annotations=tool.annotations)

    def granted_rows(self, kc) -> list[dict]:
        names = kc.rights.get("mcp_servers") or []
        if not names:
            return []
        return [r for r in self.db.list_mcp_servers() if r["enabled"] and r["name"] in names]

    async def tools_for(self, kc) -> tuple[list[types.Tool], list[str]]:
        """All upstream tools for a key, plus errors of servers that could not be listed."""
        out, errors = [], []
        rows = self.granted_rows(kc)
        listings = await asyncio.gather(*(self.listing(r) for r in rows))
        for row, lst in zip(rows, listings):
            if lst.error:
                errors.append(lst.error)
            for t in lst.tools:
                ex = self.exposed(row["name"], t)
                if ex:
                    out.append(ex)
        return out, errors

    @staticmethod
    def split(name: str) -> Optional[tuple[str, str]]:
        server, sep, tool = name.partition(SEP)
        if not sep or not NAME_RE.fullmatch(server) or not tool:
            return None
        return server, tool

    async def resolve(self, kc, name: str) -> tuple[dict, types.Tool]:
        """The server row and upstream tool for a prefixed name the key may call. Raises Denied/Invalid."""
        parts = self.split(name)
        if not parts:
            raise Invalid(f"unknown tool: {name}")
        server, tool = parts
        row = self.db.get_mcp_server(server)
        if row is None:
            raise Invalid(f"unknown tool: {name}")
        if server not in (kc.rights.get("mcp_servers") or []):
            raise Denied(f"MCP server '{server}' is not permitted for this access key")
        if not row["enabled"]:
            raise Denied(f"MCP server '{server}' is disabled")
        lst = await self.listing(row)
        found = next((t for t in lst.tools if t.name == tool), None)
        if found is None and not lst.error:
            lst = await self.listing(row, fresh=True)     # the server may have added the tool since
            found = next((t for t in lst.tools if t.name == tool), None)
        if found is None:
            if lst.error:
                raise ToolError(lst.error)
            raise Invalid(f"unknown tool: {name} (MCP server '{server}' has no tool '{tool}')")
        return row, found

    async def call(self, row: dict, tool: str, args: dict) -> types.CallToolResult:
        async def work(session: ClientSession, init):
            return await session.call_tool(tool, args)
        return await self._session_do(row, work)


def result_text(result: types.CallToolResult) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", None) == "text")


def content_size(content: list) -> int:
    n = 0
    for c in content:
        if getattr(c, "type", None) == "text":
            n += len(c.text.encode("utf-8"))
        elif getattr(c, "data", None):
            n += len(c.data) * 3 // 4
    return n


def tool_summary(tools: list[types.Tool]) -> list[dict]:
    return [{"name": t.name, "description": " ".join((t.description or "").split())[:300],
             "read_only": bool(t.annotations and t.annotations.readOnlyHint)} for t in tools]

