"""Entry point: runs the MCP endpoint and the admin app on two ports in one process."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import sys

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import __version__, folders, sessions, tools_temp
from .admin_api import build_admin_app
from .config import Settings
from .db import Database
from .keys import context_for
from .mcp_app import McpService
from .paths import ToolError

log = logging.getLogger("mcp.main")


class AsgiEndpoint:
    """Wraps an ASGI callable so Starlette's Route passes scope/receive/send through unchanged."""

    def __init__(self, fn):
        self.fn = fn

    async def __call__(self, scope, receive, send):
        await self.fn(scope, receive, send)


def build_mcp_app(service: McpService) -> Starlette:
    async def health(request: Request):
        return JSONResponse({"status": "ok", "version": __version__})

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with service.lifespan():
            yield

    session_methods = ["GET", "POST", "PATCH", "DELETE"]
    return Starlette(routes=[Route("/health", health), Route("/mcp", AsgiEndpoint(service.asgi), methods=None),
                             Route("/models", service.models_api, methods=["GET"]),
                             Route("/context", service.context_api, methods=["GET"]),
                             Route("/sessions", service.session_api, methods=["GET", "POST"]),
                             Route("/sessions/info", service.session_api, methods=["GET"]),
                             Route("/sessions/{id}", service.session_api, methods=session_methods),
                             Route("/sessions/{id}/{sub:str}", service.session_api, methods=["POST"])],
                     lifespan=lifespan)


async def retention_loop(db: Database, days: int) -> None:
    while True:
        try:
            n = db.purge_logs(days)
            if n:
                log.info("removed %d log entries older than %d days", n, days)
        except Exception:  # noqa: BLE001
            log.exception("log retention failed")
        await asyncio.sleep(24 * 3600)


async def session_cleanup_loop(db: Database, settings: Settings) -> None:
    """Deletes expired sessions (database row and directory) and unused temporary tools once an hour."""
    while True:
        try:
            n = await asyncio.to_thread(sessions.purge_expired, db, settings)
            if n:
                log.info("removed %d expired session(s)", n)
        except Exception:  # noqa: BLE001
            log.exception("session cleanup failed")
        try:
            n = await asyncio.to_thread(tools_temp.purge_expired, db, settings)
            if n:
                log.info("removed %d unused temporary tool(s)", n)
        except Exception:  # noqa: BLE001
            log.exception("temporary tool cleanup failed")
        await asyncio.sleep(3600)


def prepare_key_folders(db: Database, settings: Settings) -> None:
    """At start: every key's default folder and the admin README of every key folder (name, prefix, mode)."""
    for row in db.list_keys():
        try:
            folders.prepare_key(settings, context_for(row, settings), row)
        except (OSError, ToolError) as e:
            log.warning("key %s: cannot prepare its folder: %s", row["id"], e)


async def serve(settings: Settings) -> None:
    db = Database(settings.db_path)
    await asyncio.to_thread(prepare_key_folders, db, settings)
    service = McpService(settings, db)
    mcp_app = build_mcp_app(service)
    admin_app = build_admin_app(settings, db, upstreams=service.upstreams)
    servers = [
        uvicorn.Server(uvicorn.Config(mcp_app, host=settings.mcp_host, port=settings.mcp_port,
                                      log_level="warning", proxy_headers=False)),
        uvicorn.Server(uvicorn.Config(admin_app, host=settings.admin_host, port=settings.admin_port,
                                      log_level="warning", proxy_headers=False)),
    ]
    log.info("MCP endpoint on :%d/mcp, admin on :%d, data root %s, mode %s, excludes %s",
             settings.mcp_port, settings.admin_port, settings.workspace, settings.server_mode,
             ",".join(settings.exclude_names))
    tasks = [asyncio.create_task(retention_loop(db, settings.log_retention_days)),
             asyncio.create_task(session_cleanup_loop(db, settings))]
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        for t in tasks:
            t.cancel()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)
    try:
        settings = Settings.from_env()
    except ValueError as e:
        log.error("configuration error: %s", e)
        sys.exit(1)
    if len(settings.admin_token) < 16:
        log.error("ADMIN_TOKEN (MCP_ADMIN_TOKEN in .env) must be set (at least 16 characters)")
        sys.exit(1)
    if not settings.workspace.is_dir():
        log.error("data root %s does not exist or is not a directory", settings.workspace)
        sys.exit(1)
    try:
        folders.ensure_shared(settings)     # <data root>/.shared/.skills and .trash
    except (OSError, ToolError) as e:
        log.error("cannot prepare the data root: %s", e)
        sys.exit(1)
    if settings.runner_enabled:
        # run directories of run_js; leftovers of an interrupted run are removed
        settings.runs_dir.mkdir(parents=True, exist_ok=True)
        for old in settings.runs_dir.iterdir():
            shutil.rmtree(old, ignore_errors=True)
        log.info("run_js enabled (runner %s, timeout %ss, max %ss)", settings.runner_url, settings.run_timeout,
                 settings.run_max_timeout)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
