"""MCP client side: opens a session to the MCP server with an access key, converts tools for Ollama, runs calls."""

from __future__ import annotations

import contextlib
import json
import time
from typing import AsyncIterator, Optional

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .ollama import ProxyError
from .sessions import SessionClient


def first_proxy_error(exc: BaseException) -> Optional[ProxyError]:
    """ProxyErrors raised inside the MCP client's task group arrive wrapped in exception groups."""
    if isinstance(exc, ProxyError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for e in exc.exceptions:
            found = first_proxy_error(e)
            if found:
                return found
    return None


def _describe(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(_describe(e) for e in exc.exceptions)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return str(exc) or type(exc).__name__


def to_ollama_tool(tool) -> dict:
    return {"type": "function", "function": {"name": tool.name, "description": tool.description or "",
                                             "parameters": tool.inputSchema or {"type": "object", "properties": {}}}}


class McpTools:
    """An open MCP session with the tools it offers."""

    def __init__(self, session: ClientSession, tools: list, max_result_chars: int):
        self.session = session
        self.tools = {t.name: t for t in tools}
        self.max_result_chars = max_result_chars

    def ollama_tools(self, names: Optional[list[str]] = None) -> list[dict]:
        return [to_ollama_tool(t) for n, t in self.tools.items() if names is None or n in names]

    async def call(self, name: str, args: dict, truncate: bool = True) -> tuple[str, bool]:
        """Runs one tool. Returns (text for the model, ok); with truncate=False the full text (for the proxy)."""
        try:
            result = await self.session.call_tool(name, args)
        except Exception as e:  # noqa: BLE001
            raise ProxyError(502, "mcp_error", f"MCP tool call {name} failed: {_describe(e)}")
        parts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
        text = "\n".join(parts) or "(no output)"
        if truncate and len(text) > self.max_result_chars:
            text = text[:self.max_result_chars] + f"\n…[truncated after {self.max_result_chars} characters]"
        return text, not result.isError


class McpBridge:
    def __init__(self, url: str, timeout: int, max_result_chars: int):
        self.url = url
        self.timeout = timeout
        self.max_result_chars = max_result_chars
        self.sessions = SessionClient(url, timeout)     # the MCP server's session API (same server, same key)

    @contextlib.asynccontextmanager
    async def open(self, access_key: str, session_id: Optional[str] = None) -> AsyncIterator[McpTools]:
        """An MCP client session; with session_id the file tools work in that session's directory."""
        if not access_key:
            raise ProxyError(400, "mcp_key_missing", "tools requested but no MCP access key is configured "
                                                     "(MCP_ACCESS_KEY) or given ('mcp_key')")
        entered = False
        try:
            headers = {"X-API-Key": access_key}
            if session_id:
                headers["X-MCP-Session"] = session_id
            async with httpx.AsyncClient(headers=headers, timeout=self.timeout) as hc:
                async with streamable_http_client(self.url, http_client=hc) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = (await session.list_tools()).tools
                        entered = True
                        yield McpTools(session, tools, self.max_result_chars)
        except ProxyError:
            raise
        except Exception as e:  # noqa: BLE001 - includes exception groups from the MCP client's task group
            found = first_proxy_error(e)
            if found:
                raise found
            if entered:  # failure in the caller's code, not in the MCP connection
                raise
            text = _describe(e)
            if "401" in text:
                raise ProxyError(502, "mcp_unauthorized", "MCP server rejected the access key")
            if session_id and "404" in text:
                raise ProxyError(404, "session_not_found", f"session not found or expired: {session_id}")
            if session_id and "403" in text:
                raise ProxyError(403, "file_mode_not_allowed", "session mode is not permitted for the MCP key")
            raise ProxyError(502, "mcp_unreachable", f"MCP server error at {self.url}: {text}")

    async def health(self, access_key: str) -> dict:
        res = {"ok": False, "url": self.url, "key_configured": bool(access_key)}
        if not access_key:
            return {**res, "error": "mcp_key_missing"}
        t0 = time.monotonic()
        try:
            async with self.open(access_key) as tools:
                res.update(ok=True, tools=list(tools.tools))
        except ProxyError as e:
            res.update(error=e.code, message=e.message)
        res["duration_ms"] = round((time.monotonic() - t0) * 1000)
        return res


def parse_arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            return v if isinstance(v, dict) else {}
        except ValueError:
            return {}
    return {}
