"""Admin REST API and static admin frontend (separate port). Auth: Authorization: Bearer <ADMIN_TOKEN>."""

from __future__ import annotations

import asyncio
import errno
import hmac
import logging
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import mimetypes
from urllib.parse import quote

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__, folders, sessions, skills, test_sessions, tools_fs, tools_temp, upstream
from .catalog import TOOLS
from .config import FILE_MODE_SESSION, SESSION_TTL_MAX, SESSION_TTL_MIN, Settings
from .db import Database
from .keys import (RightsError, context_for, default_rights, display_prefix, generate_key, hash_key,
                   normalize_rights)
from .paths import Resolver, ToolError, is_excluded, split_rel

log = logging.getLogger("mcp.admin")
STARTED_AT = time.time()   # process start, shown with the uptime on the overview
# folder names the admin may create: no leading dot (hidden), no separators or control/special characters
DIR_NAME_RE = re.compile(r'^[^\x00-\x1f/\\:*?"<>|.][^\x00-\x1f/\\:*?"<>|]{0,99}$')
MAX_NEW_DIR_DEPTH = 2   # new folders only on the first level of the data root and one level below
CONTEXT_MAX_EDIT = 256 * 1024   # size limit of a context file written through the admin API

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

    def check_folder(rights: dict, key_id: Optional[int] = None) -> None:
        try:
            folders.check_custom(db, settings, rights, key_id)
        except folders.FolderError as e:
            raise ApiError(409 if "overlaps" in str(e) else 400, str(e))

    def prepare_folder(row: dict) -> None:
        """Create the key's default folder (and workspace/ in workspace mode) if the key uses it."""
        try:
            folders.prepare_key(settings, context_for(row, settings), row)
        except (OSError, ToolError) as e:
            raise ApiError(500, f"could not create the key's folder: {e}")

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
        return JSONResponse({"status": "ok", "version": __version__})

    async def runner_status() -> dict:
        if not settings.runner_enabled:
            return {"configured": False}
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                resp = await client.get(f"{settings.runner_url}/health")
            data = resp.json()
            return {"configured": True, "ok": resp.status_code == 200, "running": data.get("running"),
                    "network": data.get("network")}
        except (httpx.HTTPError, ValueError) as e:
            return {"configured": True, "ok": False, "message": f"not reachable ({type(e).__name__})"}

    async def proxy_status() -> dict:
        if not settings.proxy_url:
            return {"configured": False}
        if not settings.proxy_api_key:
            return {"configured": True, "ok": False, "url": settings.proxy_url,
                    "message": "PROXY_API_KEY is not set for the MCP server"}
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.get(f"{settings.proxy_url}/status", headers={"X-API-Key": settings.proxy_api_key})
        except httpx.HTTPError as e:
            return {"configured": True, "ok": False, "url": settings.proxy_url,
                    "message": f"not reachable ({type(e).__name__})"}
        if resp.status_code != 200:
            msg = "the proxy rejected OLLAMA_PROXY_API_KEY" if resp.status_code == 401 else f"HTTP {resp.status_code}"
            return {"configured": True, "ok": False, "url": settings.proxy_url, "message": msg}
        try:
            return {"configured": True, "ok": True, "url": settings.proxy_url, **resp.json()}
        except ValueError:
            return {"configured": True, "ok": False, "url": settings.proxy_url, "message": "invalid response"}

    async def set_image_model(request: Request) -> Response:
        """Choose the image model: the proxy checks that the image Ollama has it and remembers it."""
        data = await body(request)
        model = str(data.get("model") or "").strip()
        if not model:
            raise ApiError(400, "model is required")
        if not settings.proxy_url or not settings.proxy_api_key:
            raise ApiError(400, "the proxy is not configured (MCP_OLLAMA_PROXY_URL / OLLAMA_PROXY_API_KEY)")
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.put(f"{settings.proxy_url}/image-model", json={"model": model},
                                        headers={"X-API-Key": settings.proxy_api_key})
        except httpx.HTTPError as e:
            raise ApiError(502, f"the proxy is not reachable ({type(e).__name__})")
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if resp.status_code != 200:
            raise ApiError(resp.status_code if resp.status_code in (400, 404) else 502,
                           payload.get("error") or f"the proxy answered HTTP {resp.status_code}")
        return JSONResponse(payload)

    def imagegen_autostart() -> Optional[bool]:
        """Whether the image Ollama starts at login on the host: scripts/ollama-imagegen.sh autostart on|off leaves
        its state in <data dir>/imagegen-autostart (a container cannot ask launchd). None = never set."""
        try:
            return (settings.db_path.parent / "imagegen-autostart").read_text().strip() == "on"
        except OSError:
            return None

    async def overview(request: Request) -> Response:
        """Start page of the admin frontend: this server, the code runner, the proxy and its Ollama servers."""
        now = time.time()
        keys = db.list_keys()
        servers = db.list_mcp_servers()
        runner, proxy = await asyncio.gather(runner_status(), proxy_status())
        active = [k for k in keys if k["enabled"] and not (k.get("expires_at") and k["expires_at"] < now)]
        return JSONResponse({
            "checked_at": now,
            # summaries for the area tiles (access keys, MCP servers, sessions, logs)
            "areas": {
                "keys": {"total": len(keys), "active": len(active),
                         "disabled": sum(1 for k in keys if not k["enabled"]),
                         "expired": sum(1 for k in keys if k["enabled"] and k.get("expires_at")
                                        and k["expires_at"] < now),
                         "read_write": sum(1 for k in active if k["rights"].get("mode") == "read_write"),
                         "sessions": sum(1 for k in active if k["rights"].get("file_mode") == FILE_MODE_SESSION),
                         "run_code": sum(1 for k in active if k["rights"].get("run_code")),
                         "last_used": max((k["last_used_at"] or 0 for k in keys), default=0) or None},
                "servers": {"total": len(servers), "enabled": sum(1 for s in servers if s.get("enabled")),
                            "keys_using": sum(1 for k in active if k["rights"].get("mcp_servers"))},
                "sessions": {**db.session_stats(now), "ttl_days": settings.session_ttl_days},
                "logs": {**db.log_stats(now - 86400), "retention_days": settings.log_retention_days},
            },
            "mcp": {"version": __version__, "started_at": STARTED_AT, "workspace": str(settings.workspace), "server_mode": settings.server_mode,
                    "keys": len(keys), "keys_active": sum(1 for k in keys if k["enabled"]
                                                          and not (k.get("expires_at") and k["expires_at"] < now)),
                    "calls_24h": sum(k.get("calls_24h") or 0 for k in keys),
                    "failures_24h": sum(k.get("failures_24h") or 0 for k in keys),
                    "mcp_servers": len(servers), "mcp_servers_enabled": sum(1 for s in servers if s.get("enabled")),
                    "test_sessions": bool(settings.test_session_secret)},
            "runner": runner,
            "proxy": proxy,
            "image_autostart": imagegen_autostart(),
        })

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
        source = None
        if data.get("copy_of") is not None:     # a copy of another key: its context files come along
            if isinstance(data["copy_of"], bool) or not isinstance(data["copy_of"], int):
                raise ApiError(400, "'copy_of' must be a key id")
            source = key_or_404(data["copy_of"])
        rights = normalize_rights(data.get("rights"))
        check_folder(rights)
        check_servers(rights)
        try:        # the default folder (= prefix) must be unique, also ignoring case
            key, prefix = folders.new_key_with_folder(db, settings, generate_key, display_prefix)
        except folders.FolderError as e:
            raise ApiError(500, str(e))
        key_id = db.insert_key(name=name, description=str(data.get("description") or ""),
                               prefix=prefix, key_hash=hash_key(key), rights=rights,
                               expires_at=_parse_expiry(data.get("expires_at")),
                               enabled=bool(data.get("enabled", True)), folder=prefix)
        prepare_folder(db.get_key(key_id))
        out: dict[str, Any] = {"key": db.get_key(key_id), "secret": key}
        if source:
            out["copied_context"] = copy_context(source, db.get_key(key_id))
            out["copied_skills"] = await asyncio.to_thread(copy_skills, source, db.get_key(key_id))
        return JSONResponse(out, status_code=201)

    def copy_context(source: dict, row: dict) -> list[str]:
        """The source key's CLAUDE.md / WORKSPACE.md into the new key's default folder (a custom folder keeps
        its own). Returns the names copied."""
        kc = context_for(row, settings)
        if kc.custom_folder:
            return []
        dest = folders.key_dir(settings, kc.folder)
        copied = []
        for name, path in folders.context_files(context_for(source, settings)):
            if name in folders.CONTEXT_FILES and not (dest / name).exists():
                try:
                    shutil.copyfile(path, dest / name)
                    copied.append(name)
                except OSError as e:
                    log.warning("copy of key %s: could not copy %s: %s", source["id"], name, e)
        return copied

    def copy_skills(source: dict, row: dict) -> list[str]:
        """The source key's skill folders (<key folder>/.skills/<name>/) into the new key's .skills/. Symlinks are
        left out (as the skill tools ignore them); a skill folder the new key has already is kept. Returns the
        names copied."""
        try:
            src = folders.key_dir(settings, context_for(source, settings).folder) / folders.SKILLS_DIR
        except ToolError:
            return []
        if not src.is_dir() or src.is_symlink():
            return []
        names = sorted(p.name for p in src.iterdir()
                       if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
        if not names:
            return []
        try:
            dest = folders.ensure_server_dir(settings, context_for(row, settings).folder, folders.SKILLS_DIR)
        except (OSError, ToolError) as e:
            log.warning("copy of key %s: no .skills folder for the copy: %s", source["id"], e)
            return []

        def no_links(d: str, entries: list[str]) -> list[str]:
            return [e for e in entries if os.path.islink(os.path.join(d, e))]

        copied = []
        for name in names:
            if (dest / name).exists():
                continue
            try:
                shutil.copytree(src / name, dest / name, ignore=no_links)
                os.chmod(dest / name, 0o700)
                copied.append(name)
            except OSError as e:
                log.warning("copy of key %s: could not copy skill %s: %s", source["id"], name, e)
        return copied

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
            old = {k: v for k, v in current["rights"].items() if k in default_rights()}
            rights = normalize_rights({**old, **data["rights"]})
            check_folder(rights, key_id)
            if "mcp_servers" in data["rights"]:
                check_servers(rights)
            fields["rights"] = rights
        db.update_key(key_id, **fields)
        row = db.get_key(key_id)
        prepare_folder(row)
        return JSONResponse({"key": row})

    async def rotate_key(request: Request) -> Response:
        key_id = int(request.path_params["id"])
        key_or_404(key_id)
        key = generate_key()
        db.update_key(key_id, key_hash=hash_key(key), prefix=display_prefix(key))
        prepare_folder(db.get_key(key_id))      # the README names the current prefix
        return JSONResponse({"key": db.get_key(key_id), "secret": key})

    async def test_session(request: Request) -> Response:
        """A short-lived token for the proxy's test client that acts with this key's rights (the key itself is
        never revealed). Rotating, disabling or deleting the key ends it."""
        if not settings.test_session_secret:
            raise ApiError(409, "test sessions are off: set TEST_SESSION_SECRET (run scripts/init-env.sh) and "
                                "restart the stack")
        row = db.get_key_with_hash(int(request.path_params["id"]))
        if row is None:
            raise ApiError(404, "key not found")
        if not row["enabled"]:
            raise ApiError(409, "the key is disabled")
        if row["expires_at"] and row["expires_at"] < time.time():
            raise ApiError(409, "the key has expired")
        ttl = settings.test_session_ttl
        if row["expires_at"]:
            ttl = max(1, min(ttl, int(row["expires_at"] - time.time())))
        token, exp = test_sessions.issue(settings.test_session_secret, row["id"], row["key_hash"], ttl)
        return JSONResponse({"token": token, "expires_at": exp, "key": {"id": row["id"], "name": row["name"]},
                             "proxy_url": settings.proxy_public_url or None,
                             "proxy_port": settings.proxy_published_port})

    def trash_key_data(row: dict) -> Optional[str]:
        """Move the key's data to <data root>/.trash/<folder name>-<date>/: the whole default folder, or the server
        folders (.sessions, .skills, .tools) of a custom folder (its user files stay). Returns the trash path."""
        kc = context_for(row, settings)
        root = folders.data_root(settings)
        try:
            base = folders.key_dir(settings, kc.folder)
        except ToolError:
            return None
        trash = root / folders.TRASH_DIR
        trash.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        dest = trash / f"{kc.folder.replace('/', '_')}-{stamp}"
        if kc.custom_folder:
            moved = [n for n in (folders.SESSIONS_DIR, folders.SKILLS_DIR, folders.TOOLS_DIR)
                     if (base / n).is_dir() and not (base / n).is_symlink()]
            readme = base / folders.README_CUSTOM
            if readme.is_file() and not readme.is_symlink():
                moved.append(folders.README_CUSTOM)
            if not moved:
                return None
            dest.mkdir(mode=0o700)
            for n in moved:
                os.rename(base / n, dest / n)
        else:
            os.rename(base, dest)
        for srow in db.list_sessions(key_id=row["id"]):
            db.delete_session(srow["id"])
        for t in db.list_temp_tools(key_id=row["id"]):
            db.delete_temp_tool(row["id"], t["name"])
        return dest.relative_to(root).as_posix()

    async def delete_key(request: Request) -> Response:
        key_id = int(request.path_params["id"])
        row = key_or_404(key_id)
        trashed = None
        if request.query_params.get("delete_data") in ("1", "true"):
            try:
                trashed = await asyncio.to_thread(trash_key_data, row)
            except OSError as e:
                raise ApiError(500, f"could not move the key's data to the trash: {e.strerror or e}")
        if not db.delete_key(key_id):
            raise ApiError(404, "key not found")
        if trashed:
            log.info("admin deleted key %s, data moved to %s", row["name"], trashed)
        return JSONResponse({"deleted": True, "trash": trashed})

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
                                    offset=offset, session_id=request.query_params.get("session_id") or None)
        return JSONResponse({"logs": rows, "total": total, "limit": limit, "offset": offset})

    def picker_hidden(name: str, top: bool) -> bool:
        """Folders the folder picker never shows: dot folders (hidden, server folders), excluded names and the
        default key folders at the top level."""
        return name.startswith(".") or is_excluded(name, settings.exclude_names) \
            or (top and folders.is_default_name(name))

    async def dirs(request: Request) -> Response:
        """Subdirectories of a data root path (for the folder picker). Hidden, excluded and default key folders are
        not shown."""
        rel = request.query_params.get("path", "")
        try:
            parts = split_rel(rel)
        except ToolError as e:
            raise ApiError(400, str(e))
        if any(picker_hidden(p, i == 0) for i, p in enumerate(parts)):
            raise ApiError(404, "not found")
        base = folders.data_root(settings).joinpath(*parts)
        if not base.is_dir() or base.is_symlink():
            raise ApiError(404, "not found")
        names = sorted(n for n in os.listdir(base)
                       if (base / n).is_dir() and not (base / n).is_symlink() and not picker_hidden(n, not parts))

        def empty(name: str) -> bool:   # hidden and excluded entries count too
            try:
                with os.scandir(base / name) as it:
                    return next(it, None) is None
            except OSError:
                return False
        return JSONResponse({"path": "/".join(parts), "dirs": names,
                             "entries": [{"name": n, "empty": empty(n)} for n in names],
                             "can_create": len(parts) < MAX_NEW_DIR_DEPTH})

    def dir_resolver() -> Resolver:
        """Data-root-wide resolver for the folder actions: excluded names and every dot name are refused."""
        return Resolver(settings.workspace, "", folders.admin_excludes(settings) + [folders.HIDE_DOT],
                        follow_symlinks=False)

    def dir_parts(raw: Any) -> list[str]:
        try:
            parts = split_rel(raw if isinstance(raw, str) else "")
        except ToolError as e:
            raise ApiError(400, str(e))
        if not parts:
            raise ApiError(400, "'path' must name a folder below the data root")
        return parts

    async def create_dir(request: Request) -> Response:
        """A new, empty folder on the first or second level of the workspace."""
        parts = dir_parts((await body(request)).get("path"))
        if len(parts) > MAX_NEW_DIR_DEPTH:
            raise ApiError(400, "new folders can only be created on the first level of the data root and one level below")
        name = parts[-1]
        if folders.is_default_name(parts[0]):
            raise ApiError(400, f"folder names starting with '{folders.DEFAULT_PREFIX}' are reserved for key folders")
        if not DIR_NAME_RE.fullmatch(name) or name != name.strip() or name.endswith("."):
            raise ApiError(400, "invalid folder name: no leading dot, no / \\ : * ? \" < > |, at most 100 characters")
        rel = "/".join(parts)
        try:
            target = dir_resolver().resolve(rel)
        except ToolError:
            raise ApiError(400, f"'{rel}' is excluded or not allowed")
        if not target.parent.is_dir():
            raise ApiError(404, "the parent folder does not exist")
        try:
            target.mkdir()
        except FileExistsError:
            raise ApiError(409, f"'{rel}' already exists")
        except OSError as e:
            raise ApiError(400, f"could not create the folder: {e.strerror or type(e).__name__}")
        log.info("admin created folder %s", rel)
        return JSONResponse({"path": rel, "created": True}, status_code=201)

    async def delete_dir(request: Request) -> Response:
        """Deletes an empty folder (hidden or excluded entries count as content). Refused for key roots."""
        parts = dir_parts(request.query_params.get("path"))
        rel = "/".join(parts)
        if folders.is_default_name(parts[0]):
            raise ApiError(409, f"'{rel}' is a key folder")
        users = [k["name"] for k in db.list_keys()
                 if k["rights"].get("folder") and folders.overlaps(rel, k["rights"]["folder"])
                 and (k["rights"]["folder"] + "/").lower().startswith(rel.lower() + "/")]
        if users:
            raise ApiError(409, f"'{rel}' is (or contains) the folder of key(s): {', '.join(users)}")
        try:
            target = dir_resolver().resolve(rel)
        except ToolError:
            raise ApiError(404, "not found")
        if target.is_symlink() or not target.is_dir():
            raise ApiError(404, "not found")
        try:
            target.rmdir()
        except OSError as e:
            if e.errno in (errno.ENOTEMPTY, errno.EEXIST):
                raise ApiError(409, f"'{rel}' is not empty")
            raise ApiError(400, f"could not delete the folder: {e.strerror or type(e).__name__}")
        log.info("admin deleted folder %s", rel)
        return JSONResponse({"path": rel, "deleted": True})

    async def key_skills(request: Request) -> Response:
        """Skills found in the key's roots, whether the key may use them, name conflicts and invalid skills."""
        row = key_or_404(request.path_params["id"])
        kc = context_for(row, settings)
        idx = skills.discover(kc)
        return JSONResponse({
            "enabled": kc.skills_enabled,
            "skills": [{**s.public(), "location": s.location, "allowed": kc.skill_allowed(s.name)}
                       for s in idx.skills.values()],
            "conflicts": idx.conflicts,
            "invalid": idx.invalid,
            "warnings": skills.warnings(idx),
        })

    async def ollama_models(request: Request) -> Response:
        """The installed Ollama chat models (for the key editor's model list), via the proxy's /status."""
        status = await proxy_status()
        ollama = status.get("ollama") or {}
        models = [{"name": m.get("name"), "size": m.get("size"), "family": m.get("family"),
                   "parameter_size": m.get("parameter_size")}
                  for m in ollama.get("models") or [] if m.get("name")]
        message = ollama.get("message") or status.get("message")
        if message is None and not status.get("configured"):
            message = "the proxy is not configured (MCP_OLLAMA_PROXY_URL)"
        return JSONResponse({"ok": bool(ollama.get("ok")),
                             "default_model": (status.get("proxy") or {}).get("default_model"),
                             "models": models, "message": message})

    # ------------------------------------------------------------------ sessions

    def admin_excludes() -> list[str]:
        return folders.admin_excludes(settings)

    # ------------------------------------------------------------------ context files and temporary tools

    def context_target(request: Request) -> tuple[Resolver, str]:
        """(resolver of the folder, file name) for /api/keys/{id}/context/{name} and /api/context/shared."""
        name = request.path_params.get("name", "CLAUDE.md")
        if "id" not in request.path_params:
            folders.ensure_shared(settings)
            return Resolver.for_container(settings.workspace, "", folders.SHARED_DIR, [], False), "CLAUDE.md"
        if name not in folders.CONTEXT_FILES:
            raise ApiError(404, f"context files are: {', '.join(folders.CONTEXT_FILES)}")
        row = key_or_404(int(request.path_params["id"]))
        prepare_folder(row)
        kc = context_for(row, settings)
        try:
            return Resolver(settings.workspace, kc.folder, [], False), name
        except ToolError as e:
            raise ApiError(409, str(e))

    async def get_context(request: Request) -> Response:
        """The context files of a key (CLAUDE.md, WORKSPACE.md; null = missing) or .shared/CLAUDE.md."""
        if "id" in request.path_params:
            row = key_or_404(int(request.path_params["id"]))
            kc = context_for(row, settings)
            out = {}
            for name in folders.CONTEXT_FILES:
                p = None
                try:
                    p = folders.key_dir(settings, kc.folder) / name
                except ToolError:
                    pass
                out[name] = p.read_text(encoding="utf-8", errors="replace") \
                    if p is not None and p.is_file() and not p.is_symlink() else None
            return JSONResponse({"folder": kc.folder, "custom": kc.custom_folder, "files": out,
                                 "max_bytes": settings.context_max_bytes})
        p = folders.data_root(settings) / folders.SHARED_DIR / "CLAUDE.md"
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() and not p.is_symlink() else None
        return JSONResponse({"files": {"CLAUDE.md": text}, "max_bytes": settings.context_max_bytes})

    async def put_context(request: Request) -> Response:
        """Write (text) or delete (text null or empty) a context file."""
        res, name = context_target(request)
        text = (await body(request)).get("text")
        if text is not None and not isinstance(text, str):
            raise ApiError(400, "'text' must be a string or null")
        p = res.resolve(name)
        if not (text or "").strip():
            if p.is_file() and not p.is_symlink():
                p.unlink()
            return JSONResponse({"name": name, "deleted": True})
        data = text.encode("utf-8")
        if len(data) > CONTEXT_MAX_EDIT:
            raise ApiError(400, f"a context file can have at most {CONTEXT_MAX_EDIT} bytes")
        if os.path.lexists(p) and (p.is_symlink() or not p.is_file()):
            raise ApiError(409, f"{name} is not a plain file")
        tools_fs._atomic_write(p, data)
        log.info("admin wrote context file %s (%d bytes)", res.rel(p), len(data))
        return JSONResponse({"name": name, "bytes": len(data)})

    async def key_temp_tools(request: Request) -> Response:
        row = key_or_404(int(request.path_params["id"]))
        kc = context_for(row, settings)
        result = await asyncio.to_thread(tools_temp.list_temp_tools, kc, None, db)
        return JSONResponse(result.data)

    async def delete_key_temp_tool(request: Request) -> Response:
        row = key_or_404(int(request.path_params["id"]))
        kc = context_for(row, settings)
        try:
            await asyncio.to_thread(tools_temp.delete_temp_tool, kc, None, db, request.path_params["name"])
        except ToolError as e:
            raise ApiError(404, str(e))
        return JSONResponse({"deleted": request.path_params["name"]})

    def session_or_404(sid: str) -> dict:
        row = db.get_session(sid) if sessions.valid_id(sid) else None
        if row is None:
            raise ApiError(404, "session not found")
        return row

    async def list_sessions(request: Request) -> Response:
        key_id = _int_param(request, "key_id") if request.query_params.get("key_id") else None
        rows = db.list_sessions(key_id=key_id, query=(request.query_params.get("q") or "").strip()[:100])
        return JSONResponse({"sessions": [sessions.public(r) for r in rows], "ttl_days": settings.session_ttl_days,
                             "ttl_range": [SESSION_TTL_MIN, SESSION_TTL_MAX]})

    async def get_session(request: Request) -> Response:
        row = session_or_404(request.path_params["id"])
        rows = db.list_sessions(query=row["id"])
        row = next((r for r in rows if r["id"] == row["id"]), row)
        data = await asyncio.to_thread(sessions.details, db, settings, admin_excludes(), row)
        return JSONResponse(data)

    async def session_file(request: Request) -> Response:
        """A file of the session as download (through the session resolver: excludes and symlink rules apply)."""
        row = session_or_404(request.path_params["id"])
        try:
            res = sessions.resolver(settings, admin_excludes(), row)
            p = res.resolve(request.query_params.get("path", ""))
        except ToolError:
            raise ApiError(404, "file not found")
        if not p.is_file():
            raise ApiError(404, "file not found")
        name = p.name
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        return FileResponse(p, media_type=ctype, headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    async def update_session(request: Request) -> Response:
        row = session_or_404(request.path_params["id"])
        data = await body(request)
        unknown = set(data) - {"ttl_days", "title"}
        if unknown:
            raise ApiError(400, f"unknown fields: {', '.join(sorted(unknown))}")
        try:
            if "ttl_days" in data:
                sessions.set_expiry(db, row["id"], data["ttl_days"])
            if "title" in data:
                db.update_session(row["id"], title=sessions.clean_title(data["title"]))
        except ToolError as e:
            raise ApiError(400, str(e))
        return JSONResponse(sessions.public(db.get_session(row["id"])))

    async def delete_session(request: Request) -> Response:
        row = session_or_404(request.path_params["id"])
        await asyncio.to_thread(sessions.delete, db, settings, row)
        log.info("admin deleted session %s", row["id"])
        return JSONResponse({"deleted": row["id"]})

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
        data = await body(request)
        source = None
        if isinstance(data, dict) and "copy_of" in data:   # a copy: headers without a value take the source's
            if not isinstance(data["copy_of"], str):
                raise ApiError(400, "'copy_of' must be the name of an MCP server")
            source = server_or_404(data.pop("copy_of"))
        s = upstream.normalize_server(data, copy_of=source)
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

    async def server_tools(request: Request) -> Response:
        """The server's tools from the cache the MCP endpoint uses (fetched if missing or stale)."""
        row = server_or_404(request.path_params["name"])
        lst = await upstreams.listing(row)
        if lst.error:
            return JSONResponse({"ok": False, "error": lst.error})
        exposed = [upstream.Upstreams.exposed(row["name"], t) for t in lst.tools]
        return JSONResponse({"ok": True, "tools": [{**d, "exposed_as": e.name if e else None}
                                                   for d, e in zip(upstream.tool_summary(lst.tools), exposed)]})

    async def index(request: Request) -> Response:
        return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE)

    routes = [
        Route("/health", health),
        Route("/api/config", api(get_config)),
        Route("/api/overview", api(overview)),
        Route("/api/image-model", api(set_image_model), methods=["PUT"]),
        Route("/api/keys", api(list_keys), methods=["GET"]),
        Route("/api/keys", api(create_key), methods=["POST"]),
        Route("/api/keys/{id:int}", api(get_key), methods=["GET"]),
        Route("/api/keys/{id:int}", api(update_key), methods=["PATCH"]),
        Route("/api/keys/{id:int}", api(delete_key), methods=["DELETE"]),
        Route("/api/keys/{id:int}/rotate", api(rotate_key), methods=["POST"]),
        Route("/api/keys/{id:int}/skills", api(key_skills), methods=["GET"]),
        Route("/api/keys/{id:int}/test-session", api(test_session), methods=["POST"]),
        Route("/api/keys/{id:int}/context", api(get_context), methods=["GET"]),
        Route("/api/keys/{id:int}/context/{name}", api(put_context), methods=["PUT"]),
        Route("/api/keys/{id:int}/temp-tools", api(key_temp_tools), methods=["GET"]),
        Route("/api/keys/{id:int}/temp-tools/{name}", api(delete_key_temp_tool), methods=["DELETE"]),
        Route("/api/context/shared", api(get_context), methods=["GET"]),
        Route("/api/context/shared", api(put_context), methods=["PUT"]),
        Route("/api/ollama-models", api(ollama_models), methods=["GET"]),
        Route("/api/mcp-servers", api(list_servers), methods=["GET"]),
        Route("/api/mcp-servers", api(create_server), methods=["POST"]),
        Route("/api/mcp-servers/{name}", api(update_server), methods=["PATCH"]),
        Route("/api/mcp-servers/{name}", api(delete_server), methods=["DELETE"]),
        Route("/api/mcp-servers/{name}/test", api(test_server), methods=["POST"]),
        Route("/api/mcp-servers/{name}/tools", api(server_tools), methods=["GET"]),
        Route("/api/logs", api(logs)),
        Route("/api/sessions", api(list_sessions), methods=["GET"]),
        Route("/api/sessions/{id}", api(get_session), methods=["GET"]),
        Route("/api/sessions/{id}", api(update_session), methods=["PATCH"]),
        Route("/api/sessions/{id}", api(delete_session), methods=["DELETE"]),
        Route("/api/sessions/{id}/file", api(session_file), methods=["GET"]),
        Route("/api/dirs", api(dirs), methods=["GET"]),
        Route("/api/dirs", api(create_dir), methods=["POST"]),
        Route("/api/dirs", api(delete_dir), methods=["DELETE"]),
        Route("/", index),
        Mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static"),
    ]
    return Starlette(routes=routes, lifespan=lifespan)
