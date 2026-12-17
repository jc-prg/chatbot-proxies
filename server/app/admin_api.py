"""Admin REST API and static admin frontend (separate port). Auth: Authorization: Bearer <ADMIN_TOKEN>."""

from __future__ import annotations

import hmac
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import skills, upstream
from .catalog import TOOLS
from .config import Settings
from .db import Database
from .keys import (KeyContext, RightsError, default_rights, display_prefix, generate_key, hash_key, normalize_rights)
from .paths import Resolver, ToolError, is_excluded, split_rel

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
# the browser revalidates (ETag) on every load, so a new version of the frontend is used right after an update
NO_CACHE = {"Cache-Control": "no-cache"}


class RevalidatedStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers.update(NO_CACHE)
        return resp


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _parse_expiry(value: Any) -> Optional[float]:
    """Accepts null/"" (never), a unix timestamp or an ISO date/datetime string."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    raise ApiError(400, "'expires_at' must be empty, a unix timestamp or an ISO date")


def _int_param(request: Request, name: str, default: Optional[int] = None) -> Optional[int]:
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError:
        raise ApiError(400, f"'{name}' must be an integer")


def build_admin_app(settings: Settings, db: Database, lifespan=None,
                    upstreams: Optional[upstream.Upstreams] = None) -> Starlette:
    # shared with the MCP service, so changes here reset its cached tool lists
    upstreams = upstreams or upstream.Upstreams(db, settings.upstream_tools_ttl)

    def check_servers(rights: dict) -> None:
        known = {s["name"] for s in db.list_mcp_servers()}
        missing = [n for n in rights.get("mcp_servers") or [] if n not in known]
        if missing:
            raise ApiError(400, f"unknown MCP servers: {', '.join(missing)}")

    def check_subdir(subdir: str, extra_excludes: list[str]) -> None:
        try:
            Resolver(settings.workspace, subdir, list(settings.exclude_names) + extra_excludes,
                     settings.follow_symlinks)
        except ToolError as e:
            raise ApiError(400, f"subdir: {e}")

    def authorized(request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        return bool(settings.admin_token) and hmac.compare_digest(token.encode(), settings.admin_token.encode())

    def api(handler):
        async def wrapped(request: Request) -> Response:
            if not authorized(request):
                return JSONResponse({"error": "missing or invalid admin token"}, status_code=401)
            try:
                return await handler(request)
            except ApiError as e:
                return JSONResponse({"error": e.message}, status_code=e.status)
            except (RightsError, upstream.ServerError) as e:
                return JSONResponse({"error": str(e)}, status_code=400)
        return wrapped

    async def body(request: Request) -> dict:
        try:
            data = await request.json()
        except ValueError:
            raise ApiError(400, "body must be JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "body must be a JSON object")
        return data

    def key_or_404(key_id: int) -> dict:
        row = db.get_key(key_id)
        if row is None:
            raise ApiError(404, "key not found")
        return row

    # ------------------------------------------------------------------ handlers

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def get_config(request: Request) -> Response:
        return JSONResponse({
            "config": settings.public_dict(),
            "tools": [{"name": t.name, "category": t.category, "writes": t.writes, "skill": t.skill,
                       "description": t.description} for t in TOOLS],
            "default_rights": default_rights(),
        })

    async def list_keys(request: Request) -> Response:
        return JSONResponse({"keys": db.list_keys()})

    async def create_key(request: Request) -> Response:
        data = await body(request)
        name = str(data.get("name") or "").strip()
        if not name:
            raise ApiError(400, "'name' is required")
        rights = normalize_rights(data.get("rights"))
        check_subdir(rights["subdir"], rights["extra_excludes"])
        check_servers(rights)
        key = generate_key()
        key_id = db.insert_key(name=name, description=str(data.get("description") or ""),
                               prefix=display_prefix(key), key_hash=hash_key(key), rights=rights,
                               expires_at=_parse_expiry(data.get("expires_at")),
                               enabled=bool(data.get("enabled", True)))
        return JSONResponse({"key": db.get_key(key_id), "secret": key}, status_code=201)

    async def get_key(request: Request) -> Response:
        return JSONResponse({"key": key_or_404(int(request.path_params["id"]))})

    async def update_key(request: Request) -> Response:
        key_id = int(request.path_params["id"])
        current = key_or_404(key_id)
        data = await body(request)
        fields: dict[str, Any] = {}
        if "name" in data:
            name = str(data["name"] or "").strip()
            if not name:
                raise ApiError(400, "'name' must not be empty")
            fields["name"] = name
        if "description" in data:
            fields["description"] = str(data["description"] or "")
        if "enabled" in data:
            if not isinstance(data["enabled"], bool):
                raise ApiError(400, "'enabled' must be true or false")
            fields["enabled"] = data["enabled"]
        if "expires_at" in data:
            fields["expires_at"] = _parse_expiry(data["expires_at"])
        if "rights" in data:
            if not isinstance(data["rights"], dict):
                raise ApiError(400, "'rights' must be an object")
            rights = normalize_rights({**current["rights"], **data["rights"]})
            check_subdir(rights["subdir"], rights["extra_excludes"])
            if "mcp_servers" in data["rights"]:
                check_servers(rights)
            fields["rights"] = rights
        db.update_key(key_id, **fields)
        return JSONResponse({"key": db.get_key(key_id)})

    async def rotate_key(request: Request) -> Response:
        key_id = int(request.path_params["id"])
        key_or_404(key_id)
        key = generate_key()
        db.update_key(key_id, key_hash=hash_key(key), prefix=display_prefix(key))
        return JSONResponse({"key": db.get_key(key_id), "secret": key})

    async def delete_key(request: Request) -> Response:
        key_id = int(request.path_params["id"])
        if not db.delete_key(key_id):
            raise ApiError(404, "key not found")
        return JSONResponse({"deleted": True})

    async def logs(request: Request) -> Response:
        key_param = request.query_params.get("key_id", "")
        no_key = key_param == "none"
        key_id = None if no_key or key_param == "" else _int_param(request, "key_id")
        since = None
        if request.query_params.get("since"):
            since = _parse_expiry(request.query_params["since"])
        limit = max(1, min(500, _int_param(request, "limit", 100)))
        offset = max(0, _int_param(request, "offset", 0))
        rows, total = db.query_logs(key_id=key_id, no_key=no_key, status=request.query_params.get("status") or None,
                                    tool=request.query_params.get("tool") or None, since=since, limit=limit,
                                    offset=offset)
        return JSONResponse({"logs": rows, "total": total, "limit": limit, "offset": offset})

    async def dirs(request: Request) -> Response:
        """Subdirectories of a workspace path (for the subdir picker). Excluded names are hidden."""
        rel = request.query_params.get("path", "")
        try:
            parts = split_rel(rel)
        except ToolError as e:
            raise ApiError(400, str(e))
        if any(is_excluded(p, settings.exclude_names) for p in parts):
            raise ApiError(404, "not found")
        base = Path(os.path.realpath(settings.workspace)).joinpath(*parts)
        if not base.is_dir() or base.is_symlink():
            raise ApiError(404, "not found")
        names = sorted(n for n in os.listdir(base)
                       if (base / n).is_dir() and not (base / n).is_symlink()
                       and not is_excluded(n, settings.exclude_names))
        return JSONResponse({"path": "/".join(parts), "dirs": names})

    async def key_skills(request: Request) -> Response:
        """Skills found in the key's roots, whether the key may use them, name conflicts and invalid skills."""
        row = key_or_404(request.path_params["id"])
        kc = KeyContext(id=row["id"], name=row["name"], prefix=row["prefix"], rights=row["rights"],
                        settings=settings)
        idx = skills.discover(kc)
        return JSONResponse({
            "enabled": kc.skills_enabled,
            "skills": [{**s.public(), "location": s.location, "allowed": kc.skill_allowed(s.name)}
                       for s in idx.skills.values()],
            "conflicts": idx.conflicts,
            "invalid": idx.invalid,
            "warnings": skills.warnings(idx),
        })

    # ------------------------------------------------------------------ upstream MCP servers

    def server_or_404(name: str) -> dict:
        row = db.get_mcp_server(name)
        if row is None:
            raise ApiError(404, "MCP server not found")
        return row

    def server_out(row: dict) -> dict:
        keys = [{"id": k["id"], "name": k["name"]} for k in db.list_keys()
                if row["name"] in (k["rights"].get("mcp_servers") or [])]
        return {**upstream.public_server(row), "keys": keys}

    async def list_servers(request: Request) -> Response:
        return JSONResponse({"servers": [server_out(r) for r in db.list_mcp_servers()]})

    async def create_server(request: Request) -> Response:
        s = upstream.normalize_server(await body(request))
        if db.get_mcp_server(s["name"]):
            raise ApiError(409, f"an MCP server named '{s['name']}' already exists")
        db.insert_mcp_server(s)
        upstreams.invalidate(s["name"])
        return JSONResponse({"server": server_out(server_or_404(s["name"]))}, status_code=201)

    async def update_server(request: Request) -> Response:
        current = server_or_404(request.path_params["name"])
        s = upstream.normalize_server(await body(request), current)
        db.update_mcp_server(s)
        upstreams.invalidate(s["name"])
        return JSONResponse({"server": server_out(server_or_404(s["name"]))})

    async def delete_server(request: Request) -> Response:
        name = request.path_params["name"]
        if not db.delete_mcp_server(name):
            raise ApiError(404, "MCP server not found")
        upstreams.invalidate(name)
        return JSONResponse({"deleted": True})

    async def test_server(request: Request) -> Response:
        """Connect now and list the tools (also refreshes the cache the MCP endpoint uses)."""
        row = server_or_404(request.path_params["name"])
        t0 = time.monotonic()
        lst = await upstreams.listing(row, fresh=True)
        ms = round((time.monotonic() - t0) * 1000)
        if lst.error:
            return JSONResponse({"ok": False, "error": lst.error, "duration_ms": ms})
        exposed = [upstream.Upstreams.exposed(row["name"], t) for t in lst.tools]
        return JSONResponse({"ok": True, "server_info": lst.server_info, "duration_ms": ms,
                             "tools": [{**d, "exposed_as": e.name if e else None}
                                       for d, e in zip(upstream.tool_summary(lst.tools), exposed)]})

    async def index(request: Request) -> Response:
        return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE)

    routes = [
        Route("/health", health),
        Route("/api/config", api(get_config)),
        Route("/api/keys", api(list_keys), methods=["GET"]),
        Route("/api/keys", api(create_key), methods=["POST"]),
        Route("/api/keys/{id:int}", api(get_key), methods=["GET"]),
        Route("/api/keys/{id:int}", api(update_key), methods=["PATCH"]),
        Route("/api/keys/{id:int}", api(delete_key), methods=["DELETE"]),
        Route("/api/keys/{id:int}/rotate", api(rotate_key), methods=["POST"]),
        Route("/api/keys/{id:int}/skills", api(key_skills), methods=["GET"]),
        Route("/api/mcp-servers", api(list_servers), methods=["GET"]),
        Route("/api/mcp-servers", api(create_server), methods=["POST"]),
        Route("/api/mcp-servers/{name}", api(update_server), methods=["PATCH"]),
        Route("/api/mcp-servers/{name}", api(delete_server), methods=["DELETE"]),
        Route("/api/mcp-servers/{name}/test", api(test_server), methods=["POST"]),
        Route("/api/logs", api(logs)),
        Route("/api/dirs", api(dirs)),
        Route("/", index),
        Mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static"),
    ]
    return Starlette(routes=routes, lifespan=lifespan)
