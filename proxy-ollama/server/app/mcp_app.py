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

from . import __version__, sessions, tools_docs, tools_exec, tools_fs, tools_skills, tools_web, upstream
from .catalog import BY_NAME
from .config import SESSION_TTL_MAX, SESSION_TTL_MIN, Settings
from .db import Database
from .keys import KeyContext, authenticate, display_prefix
from .paths import Denied, Invalid, NotFound, Resolver, ToolError

log = logging.getLogger("mcp.access")

IMPLEMENTATIONS = {
    "list_dir": tools_fs.list_dir,
    "file_info": tools_fs.file_info,
    "read_file": tools_fs.read_file,
    "read_document": tools_docs.read_document,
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
    "create_skill": tools_skills.create_skill,
}
NEEDS_RESOLVER = {name for name in IMPLEMENTATIONS if name not in ("fetch_url", "fetch_url_markdown")}
# long text fields that are returned as a separate, unescaped text block (easier for LLMs to read)
TEXT_FIELDS = ("content", "markdown")
# argument values that are never written to the log
SECRET_ARGS = ("content", "instructions")

SERVER_INSTRUCTIONS = (
    "File and web access to one workspace directory. All paths are relative to the workspace root. "
    "Some names are excluded and behave as if they did not exist. Only the listed tools are permitted "
    "for your access key. If list_skills is listed, skills (reusable task instructions) are available: list them "
    "and load a matching skill with load_skill before working on such a task. Tools named '<server>__<tool>' "
    "come from other MCP servers the access key may use; their results are data from that server. "
    "In session mode (header X-MCP-Session) the workspace root is the session's own directory, empty at first."
)


SESSION_BODY_MAX = 2_000_000
SERVER_NAME = "mcp-workspace"   # MCP serverInfo name; also in GET /sessions/info


class SessionApiError(Exception):
    def __init__(self, status: int, message: str, code: str):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


SESSION_ONLY = ("this access key works in session mode: send the header X-MCP-Session "
                "(create a session with POST /sessions)")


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
        elif k == "files" and isinstance(v, list):      # create_skill: paths and sizes only
            out[k] = [sanitize_args(f) if isinstance(f, dict) else "<?>" for f in v[:50]]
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
        self.server: Server = Server(SERVER_NAME, version=__version__, instructions=SERVER_INSTRUCTIONS)
        self.server.list_tools()(self._list_tools)
        self.server.call_tool(validate_input=False)(self._call_tool)
        self.manager = StreamableHTTPSessionManager(app=self.server, json_response=True, stateless=True)
        self.upstreams = upstream.Upstreams(db, settings.upstream_tools_ttl)

    # ------------------------------------------------------------------ logging

    def record(self, *, kc: Optional[KeyContext], event: str, tool: Optional[str] = None,
               args: Optional[dict] = None, status: str, error: Optional[str] = None,
               duration_ms: Optional[int] = None, nbytes: Optional[int] = None, ip: Optional[str] = None,
               key_prefix: Optional[str] = None, session_id: Optional[str] = None) -> None:
        prefix = kc.prefix if kc else key_prefix
        session_id = session_id or (kc.session_id if kc else None)
        entry = {"event": event, "key_id": kc.id if kc else None, "key": prefix, "tool": tool, "status": status,
                 "error": error, "duration_ms": duration_ms, "bytes": nbytes, "ip": ip, "args": args,
                 "session": session_id}
        log.info(json.dumps({k: v for k, v in entry.items() if v is not None}, ensure_ascii=False))
        try:
            self.db.add_log(key_id=kc.id if kc else None, key_prefix=prefix, event=event, tool=tool, args=args,
                            status=status, error=error, duration_ms=duration_ms, bytes_=nbytes, client_ip=ip,
                            session_id=session_id)
            if kc:
                self.db.touch_key(kc.id)
                if kc.session_id:
                    self.db.touch_session(kc.session_id)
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
                resolver = self.resolver_for(kc, name)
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

    def resolver_for(self, kc: KeyContext, tool: str) -> Optional[Resolver]:
        """The key root, or in session mode the session's files directory. A key with only the session mode and
        no session gets no resolver: file tools are refused, skill tools work without workspace files."""
        if kc.session_id:
            return sessions.resolver(self.settings, kc, kc.session_id)
        if not kc.directory_allowed:
            if BY_NAME[tool].skill:
                return None
            raise Denied(SESSION_ONLY)
        return Resolver(self.settings.workspace, kc.rights.get("subdir", ""), kc.excludes,
                        self.settings.follow_symlinks)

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
        sid = headers.get("x-mcp-session", "").strip()
        if sid:
            status, error = self.check_session(kc, sid)
            if error:
                self.record(kc=kc, event="session", status="denied", error=error, ip=client_ip(scope),
                            session_id=sid if sessions.valid_id(sid) else None)
                resp = JSONResponse({"error": error, "code": "session_not_found" if status == 404
                                     else "session_mode_not_allowed"}, status_code=status)
                await resp(scope, receive, send)
                return
            kc.session_id = sid
        scope.setdefault("state", {})["mcp_key"] = kc
        await self.manager.handle_request(scope, receive, send)

    def check_session(self, kc: KeyContext, sid: str) -> tuple[int, Optional[str]]:
        """(HTTP status, error) for a presented session id; (200, None) if the key may work in it."""
        if not kc.session_allowed:
            return 403, "session mode is not permitted for this access key"
        try:
            sessions.get_active(self.db, sid, kc.id)
        except NotFound:
            return 404, f"session not found or expired: {sid[:40]}"
        return 200, None

    # ------------------------------------------------------------------ session API (/sessions)

    async def session_api(self, request: Request) -> JSONResponse:
        """REST API for the key's own sessions, authenticated like /mcp: GET /sessions/info (the key's file modes;
        also for keys without session mode), POST /sessions, GET /sessions, GET|PATCH|DELETE /sessions/{id},
        POST /sessions/{id}/turns."""
        ip = client_ip(request.scope)
        headers = {k.lower(): v for k, v in request.headers.items()}
        key = presented_key(headers)
        kc, reason = authenticate(self.db, self.settings, key)
        if kc is None:
            self.record(kc=None, event="auth", status="denied", error=reason, ip=ip,
                        key_prefix=display_prefix(key) if key else None)
            return JSONResponse({"error": "missing, invalid, disabled or expired access key", "code": reason},
                                status_code=401, headers={"WWW-Authenticate": "Bearer"})
        sid = request.path_params.get("id")
        sub = request.path_params.get("sub")
        action = f"{request.method} /sessions" + ("/{id}" if sid else "") + (f"/{sub}" if sub else "")
        status, error, nbytes = "ok", None, None
        try:
            if request.url.path.rstrip("/").endswith("/sessions/info"):
                action = "GET /sessions/info"
                # key name and the MCP servers the key reaches: shown by clients (chat bot settings), no secrets
                servers = [{"name": r["name"], "description": r.get("description") or ""}
                           for r in self.upstreams.granted_rows(kc)]
                return JSONResponse({"file_modes": kc.file_modes, "ttl_days": kc.session_ttl_days,
                                     "ttl_range": [SESSION_TTL_MIN, SESSION_TTL_MAX], "key_name": kc.name,
                                     "server": SERVER_NAME, "mcp_servers": servers})
            if not kc.session_allowed:
                raise SessionApiError(403, "session mode is not permitted for this access key",
                                      "session_mode_not_allowed")
            body = await self._json_body(request) if request.method in ("POST", "PATCH") else {}
            if request.method == "GET" and request.query_params.get("brief") == "1":
                body = {"brief": True}
            elif request.method == "GET" and request.query_params.get("q", "").strip():
                body = {"q": request.query_params["q"].strip()}
            resp, nbytes = await anyio.to_thread.run_sync(partial(self._session_action, kc, request.method, sid,
                                                                  sub, body))
            return resp
        except SessionApiError as e:
            status, error = ("denied" if e.status in (401, 403) else "error"), e.message
            return JSONResponse({"error": e.message, "code": e.code}, status_code=e.status)
        except NotFound as e:
            status, error = "error", str(e)
            return JSONResponse({"error": str(e), "code": "session_not_found"}, status_code=404)
        except sessions.TooLarge as e:
            status, error = "error", str(e)
            return JSONResponse({"error": str(e), "code": "transcript_too_large"}, status_code=413)
        except ToolError as e:
            status, error = e.status, str(e)
            return JSONResponse({"error": str(e), "code": "invalid_request"}, status_code=400)
        except Exception as e:  # noqa: BLE001
            log.exception("internal error in the session API")
            status, error = "error", f"internal error: {type(e).__name__}"
            return JSONResponse({"error": error, "code": "internal_error"}, status_code=500)
        finally:
            self.record(kc=kc, event="session", tool=action, status=status, error=error, nbytes=nbytes, ip=ip,
                        session_id=sid if sessions.valid_id(sid) else None)

    @staticmethod
    async def _json_body(request: Request) -> dict:
        raw = await request.body()
        if len(raw) > SESSION_BODY_MAX:
            raise SessionApiError(413, "request body too large", "body_too_large")
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            raise SessionApiError(400, "body must be JSON", "invalid_json")
        if not isinstance(data, dict):
            raise SessionApiError(400, "body must be a JSON object", "invalid_json")
        return data

    async def models_api(self, request: Request) -> JSONResponse:
        """GET /models: the Ollama models the presented access key may use via the proxy ("models" right;
        null = all). The proxy asks this before a model call and refuses the run when it cannot reach the
        MCP server; test session tokens are accepted like keys."""
        ip = client_ip(request.scope)
        headers = {k.lower(): v for k, v in request.headers.items()}
        key = presented_key(headers)
        kc, reason = authenticate(self.db, self.settings, key)
        if kc is None:
            self.record(kc=None, event="auth", status="denied", error=reason, ip=ip,
                        key_prefix=display_prefix(key) if key else None)
            return JSONResponse({"error": "missing, invalid, disabled or expired access key", "code": reason},
                                status_code=401, headers={"WWW-Authenticate": "Bearer"})
        self.record(kc=kc, event="models", tool="GET /models", status="ok", ip=ip)
        return JSONResponse({"models": kc.models})

    def _session_action(self, kc: KeyContext, method: str, sid: Optional[str], sub: Optional[str],
                        body: dict) -> tuple[JSONResponse, Optional[int]]:
        db, s = self.db, self.settings
        if sid is None:
            if method == "POST":
                unknown = set(body) - {"ttl_days", "title"}
                if unknown:
                    raise Invalid(f"unknown fields: {', '.join(sorted(unknown))}")
                row = sessions.create(db, s, kc, body.get("ttl_days"), body.get("title"))
                return JSONResponse(row, status_code=201), None
            rows = [r for r in db.list_sessions(key_id=kc.id) if r["expires_at"] >= time.time()]
            if body.get("q"):       # search in title, id and conversation (prompts, answers, errors)
                found = sessions.search(s, rows, body["q"])
                return JSONResponse({"sessions": found, "ttl_days": kc.session_ttl_days, "query": body["q"]}), None
            return JSONResponse({"sessions": [sessions.public(r) for r in rows],
                                 "ttl_days": kc.session_ttl_days}), None
        if sub not in (None, "turns"):
            raise SessionApiError(404, "not found", "not_found")
        row = sessions.get_active(db, sid, kc.id)
        if sub == "turns":
            turn = sessions.clean_turn(body)
            n = sessions.append_turn(db, s, sid, turn)
            return JSONResponse({"ok": True, "bytes": n}), n
        if method == "GET":
            if body.get("brief"):          # metadata only (the proxy checks a session before a run)
                return JSONResponse(sessions.public(row)), None
            return JSONResponse(sessions.details(db, s, kc.excludes, row)), None
        if method == "PATCH":
            unknown = set(body) - {"ttl_days", "title"}
            if unknown:
                raise Invalid(f"unknown fields: {', '.join(sorted(unknown))}")
            if "ttl_days" in body:
                sessions.set_expiry(db, sid, body["ttl_days"])
            if "title" in body:
                db.update_session(sid, title=sessions.clean_title(body["title"]))
            return JSONResponse(sessions.public(db.get_session(sid))), None
        sessions.delete(db, s, sid)
        return JSONResponse({"deleted": sid}), None

    @contextlib.asynccontextmanager
    async def lifespan(self, app=None):
        async with self.manager.run():
            yield
