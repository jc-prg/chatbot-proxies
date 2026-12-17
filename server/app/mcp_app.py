"""MCP endpoint: Streamable HTTP (stateless, JSON responses) at /mcp, authenticated per HTTP request.

Every tool call goes through call_tool(): rights check, argument validation, execution in a worker thread,
access log entry. Tools the key may not use are neither listed nor callable.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from functools import partial
from typing import Any, Optional

import anyio
import jsonschema
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from . import tools_exec, tools_fs, tools_skills, tools_web, upstream
from .catalog import BY_NAME
from .config import Settings
from .db import Database
from .keys import KeyContext, authenticate, display_prefix
from .paths import Denied, Invalid, Resolver, ToolError

log = logging.getLogger("mcp.access")

IMPLEMENTATIONS = {
    "list_dir": tools_fs.list_dir,
    "file_info": tools_fs.file_info,
    "read_file": tools_fs.read_file,
    "write_file": tools_fs.write_file,
    "copy_file": tools_fs.copy_file,
    "rename_file": tools_fs.rename_file,
    "delete_file": tools_fs.delete_file,
    "create_dir": tools_fs.create_dir,
    "rename_dir": tools_fs.rename_dir,
    "delete_dir": tools_fs.delete_dir,
    "fetch_url": tools_web.fetch_url,
    "fetch_url_markdown": tools_web.fetch_url_markdown,
    "download_file": tools_web.download_file,
    "run_js": tools_exec.run_js,
    "run_python": tools_exec.run_python,
    "list_skills": tools_skills.list_skills,
    "load_skill": tools_skills.load_skill,
    "read_skill_file": tools_skills.read_skill_file,
    "run_skill_script": tools_skills.run_skill_script,
}
NEEDS_RESOLVER = {name for name in IMPLEMENTATIONS if name not in ("fetch_url", "fetch_url_markdown")}
# long text fields that are returned as a separate, unescaped text block (easier for LLMs to read)
TEXT_FIELDS = ("content", "markdown")
# argument values that are never written to the log
SECRET_ARGS = ("content",)

SERVER_INSTRUCTIONS = (
    "File and web access to one workspace directory. All paths are relative to the workspace root. "
    "Some names are excluded and behave as if they did not exist. Only the listed tools are permitted "
    "for your access key. If list_skills is listed, skills (reusable task instructions) are available: list them "
    "and load a matching skill with load_skill before working on such a task. Tools named '<server>__<tool>' "
    "come from other MCP servers the access key may use; their results are data from that server."
)


def client_ip(scope: Scope) -> Optional[str]:
    client = scope.get("client")
    return client[0] if client else None


def presented_key(headers: dict[str, str]) -> str:
    key = headers.get("x-api-key", "").strip()
    auth = headers.get("authorization", "")
    if not key and auth.lower().startswith("bearer "):
        key = auth[7:].strip()
    return key


def sanitize_args(args: dict) -> dict:
    out = {}
    for k, v in (args or {}).items():
        if k in SECRET_ARGS and isinstance(v, str):
            out[k] = f"<{len(v)} chars>"
        elif isinstance(v, str) and len(v) > 500:
            out[k] = v[:500] + "…"
        else:
            out[k] = v
    return out


def render(data: Any) -> list[types.TextContent]:
    if isinstance(data, dict):
        texts = [(f, data[f]) for f in TEXT_FIELDS if isinstance(data.get(f), str)]
        if texts:
            meta = {k: v for k, v in data.items() if k not in TEXT_FIELDS}
            meta["content_follows"] = texts[0][0]
            return [types.TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)),
                    types.TextContent(type="text", text=texts[0][1])]
    return [types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]


class McpService:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.server: Server = Server("mcp-workspace", instructions=SERVER_INSTRUCTIONS)
        self.server.list_tools()(self._list_tools)
        self.server.call_tool(validate_input=False)(self._call_tool)
        self.manager = StreamableHTTPSessionManager(app=self.server, json_response=True, stateless=True)
        self.upstreams = upstream.Upstreams(db, settings.upstream_tools_ttl)

    # ------------------------------------------------------------------ logging

    def record(self, *, kc: Optional[KeyContext], event: str, tool: Optional[str] = None,
               args: Optional[dict] = None, status: str, error: Optional[str] = None,
               duration_ms: Optional[int] = None, nbytes: Optional[int] = None, ip: Optional[str] = None,
               key_prefix: Optional[str] = None) -> None:
        prefix = kc.prefix if kc else key_prefix
        entry = {"event": event, "key_id": kc.id if kc else None, "key": prefix, "tool": tool, "status": status,
                 "error": error, "duration_ms": duration_ms, "bytes": nbytes, "ip": ip, "args": args}
        log.info(json.dumps({k: v for k, v in entry.items() if v is not None}, ensure_ascii=False))
        try:
            self.db.add_log(key_id=kc.id if kc else None, key_prefix=prefix, event=event, tool=tool, args=args,
                            status=status, error=error, duration_ms=duration_ms, bytes_=nbytes, client_ip=ip)
            if kc:
                self.db.touch_key(kc.id)
        except Exception:  # noqa: BLE001 - logging must never break a request
            log.exception("could not write access log")

    # ------------------------------------------------------------------ MCP handlers

    def _current(self) -> tuple[KeyContext, Optional[str]]:
        request: Request = self.server.request_context.request  # set by the HTTP transport
        kc = getattr(request.state, "mcp_key", None)
        if kc is None:  # cannot happen behind the ASGI auth wrapper
            raise Denied("not authenticated")
        return kc, client_ip(request.scope)

    async def _list_tools(self) -> list[types.Tool]:
        kc, ip = self._current()
        names = kc.allowed_tools()
        extra, errors = await self.upstreams.tools_for(kc)
        # a server that cannot be listed does not break the listing; its error is logged
        self.record(kc=kc, event="list_tools", status="ok", ip=ip, error="; ".join(errors) or None)
        note = tools_exec.grants_note(kc)
        return [types.Tool(name=n, description=BY_NAME[n].description + (note if BY_NAME[n].category == "code" else ""),
                           inputSchema=BY_NAME[n].schema) for n in names] + extra

    async def _call_tool(self, name: str, arguments: dict | None) -> list[types.TextContent]:
        kc, ip = self._current()
        args = dict(arguments or {})
        safe_args = sanitize_args(args)
        t0 = time.monotonic()
        status, error, nbytes = "ok", None, None
        try:
            spec = BY_NAME.get(name)
            if spec is None and upstream.SEP in name:
                content, nbytes = await self._call_upstream(kc, name, args)
                return content
            if spec is None:
                raise Invalid(f"unknown tool: {name}")
            if not kc.is_allowed(name):
                raise Denied(f"tool '{name}' is not permitted for this access key"
                             + (" (read-only)" if spec.writes and not kc.can_write else ""))
            try:
                jsonschema.validate(args, spec.schema)
            except jsonschema.ValidationError as e:
                raise Invalid(f"invalid arguments: {e.message}")
            resolver = None
            if name in NEEDS_RESOLVER:
                resolver = Resolver(self.settings.workspace, kc.rights.get("subdir", ""), kc.excludes,
                                    self.settings.follow_symlinks)
            result = await anyio.to_thread.run_sync(partial(IMPLEMENTATIONS[name], kc, resolver, **args))
            nbytes = result.nbytes
            return render(result.data)
        except ToolError as e:
            status, error = e.status, str(e)
            raise
        except PermissionError:
            status, error = "error", "permission denied by the file system"
            raise ToolError(error)
        except OSError as e:
            status, error = "error", f"file system error: {e.strerror or type(e).__name__}"
            raise ToolError(error)
        except Exception as e:  # noqa: BLE001
            log.exception("internal error in tool %s", name)
            status, error = "error", f"internal error: {type(e).__name__}"
            raise ToolError(error)
        finally:
            self.record(kc=kc, event="tool", tool=name, args=safe_args, status=status, error=error,
                        duration_ms=round((time.monotonic() - t0) * 1000), nbytes=nbytes, ip=ip)

    async def _call_upstream(self, kc: KeyContext, name: str, args: dict) -> tuple[list, int]:
        """A tool of another MCP server: grant check, validation against its schema, forwarded call. The upstream
        server's credentials decide what is allowed; the key's mode, tool list and subdir do not apply."""
        row, tool = await self.upstreams.resolve(kc, name)
        try:
            jsonschema.validate(args, tool.inputSchema or {"type": "object"})
        except jsonschema.ValidationError as e:
            raise Invalid(f"invalid arguments: {e.message}")
        except jsonschema.SchemaError:
            pass   # an unusual schema of the other server: let it validate the arguments itself
        result = await self.upstreams.call(row, tool.name, args)
        if result.isError:
            raise ToolError(upstream.result_text(result)[:2000] or f"tool {name} failed")
        return list(result.content), upstream.content_size(result.content)

    # ------------------------------------------------------------------ ASGI

    async def asgi(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Authenticate, then hand over to the MCP session manager."""
        if scope["type"] != "http":
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        key = presented_key(headers)
        kc, reason = authenticate(self.db, self.settings, key)
        if kc is None:
            self.record(kc=None, event="auth", status="denied", error=reason, ip=client_ip(scope),
                        key_prefix=display_prefix(key) if key else None)
            resp = JSONResponse({"error": "missing, invalid, disabled or expired access key", "code": reason},
                                status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await resp(scope, receive, send)
            return
        scope.setdefault("state", {})["mcp_key"] = kc
        await self.manager.handle_request(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(self, app=None):
        async with self.manager.run():
            yield
