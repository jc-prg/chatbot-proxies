"""Session directories of the MCP server, used by the proxy.

An MCP key works in one file mode. In "session" mode a request works in its own directory on the MCP server
(<key folder>/.sessions/<id>/files); in "directory" (workspace) mode the file tools work in the key's workspace and
the session only records the conversation. In both modes the MCP connection carries the header X-MCP-Session, the
proxy creates the session when the request has no 'session_id', and appends each turn (prompt, answer, tools used)
to the session's transcript, so it can be viewed in the archive later. All of it goes through the MCP server's session API (/sessions on the MCP port, same key);
the proxy keeps no state itself. The same client asks the key's "models" right (GET /models), which the proxy
enforces before a model call, and the key's context files (GET /context: CLAUDE.md / WORKSPACE.md).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

from .ollama import ProxyError

log = logging.getLogger("proxy.sessions")

FILE_MODES = ("directory", "session")
FILE_MODE_ALIASES = {"workspace": "directory"}    # the MCP server's name for the directory mode
SESSION_ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z2-7]{10}$")
TTL_RANGE = (1, 30)
MAX_TITLE = 200
MAX_TURN_CHARS = 1_000_000      # answer and prompt are shortened to this in the transcript


def parse_fields(body: dict) -> dict:
    """The session fields of a /run body: file_mode, session_id, session_ttl_days, session_title."""
    mode = body.get("file_mode")
    mode = FILE_MODE_ALIASES.get(mode, mode) if isinstance(mode, str) else mode
    if mode is not None and mode not in FILE_MODES:
        raise ProxyError(400, "invalid_file_mode", "'file_mode' must be 'directory' (or 'workspace') or 'session'")
    sid = body.get("session_id")
    if sid in ("", None):
        sid = None
    elif not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
        raise ProxyError(400, "invalid_session", "'session_id' is not a valid session id")
    ttl = body.get("session_ttl_days")
    if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int)
                            or not TTL_RANGE[0] <= ttl <= TTL_RANGE[1]):
        raise ProxyError(400, "invalid_session", f"'session_ttl_days' must be an integer from {TTL_RANGE[0]} to "
                                                 f"{TTL_RANGE[1]}")
    title = body.get("session_title")
    if title is not None and not isinstance(title, str):
        raise ProxyError(400, "invalid_session", "'session_title' must be a string")
    return {"file_mode": mode, "session_id": sid, "session_ttl_days": ttl,
            "session_title": " ".join(title.split())[:MAX_TITLE] if title else None}


def base_url(mcp_url: str) -> str:
    """The MCP server's base URL (MCP_URL without the trailing /mcp)."""
    url = mcp_url.rstrip("/")
    return url[:-4] if url.endswith("/mcp") else url


class SessionClient:
    def __init__(self, mcp_url: str, timeout: int):
        self.base = base_url(mcp_url)
        self.timeout = min(timeout, 30)

    async def request(self, access_key: str, method: str, path: str, json: Any = None) -> tuple[int, Any]:
        """(HTTP status, JSON body) of a session API call; transport errors and 401 raise ProxyError."""
        if not access_key:
            raise ProxyError(400, "mcp_key_missing", "sessions need an MCP access key (MCP_ACCESS_KEY or 'mcp_key')")
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as hc:
                r = await hc.request(method, self.base + path, json=json, headers={"X-API-Key": access_key})
        except httpx.HTTPError as e:
            raise ProxyError(502, "mcp_unreachable", f"MCP server error at {self.base}: {type(e).__name__}")
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 401:
            raise ProxyError(502, "mcp_unauthorized", "MCP server rejected the access key")
        return r.status_code, data

    async def call(self, access_key: str, method: str, path: str, json: Any = None) -> Any:
        """Like request(), but MCP server errors become ProxyErrors with the server's code."""
        status, data = await self.request(access_key, method, path, json)
        if status >= 400:
            code = data.get("code") if isinstance(data, dict) else None
            msg = data.get("error") if isinstance(data, dict) else None
            if status == 403:
                raise ProxyError(403, "file_mode_not_allowed", msg or "session mode is not permitted for the MCP key")
            if status == 404:
                raise ProxyError(404, "session_not_found", msg or "session not found or expired")
            if status in (400, 413):
                raise ProxyError(400, code or "invalid_session", msg or "invalid session request")
            raise ProxyError(502, "mcp_error", msg or f"MCP server answered HTTP {status}")
        return data

    async def info(self, access_key: str) -> dict:
        """{file_modes, ttl_days, ttl_range} of the key. An older MCP server without sessions: directory only."""
        try:
            status, data = await self.request(access_key, "GET", "/sessions/info")
        except ProxyError:
            status, data = 0, None
        if status != 200 or not isinstance(data, dict):
            return {"file_modes": ["directory"], "ttl_days": 7, "ttl_range": list(TTL_RANGE), "available": False}
        return {**data, "available": True}

    async def key_models(self, access_key: str) -> Optional[list[str]]:
        """The key's "models" right (None = all models): which Ollama models the proxy may let this key use.
        An older MCP server without the endpoint is treated as unrestricted; a transport error or a rejected
        key raises (the proxy refuses the run when it cannot check)."""
        status, data = await self.request(access_key, "GET", "/models")
        if status == 404:
            return None
        if status != 200 or not isinstance(data, dict):
            raise ProxyError(502, "mcp_error", f"MCP server answered HTTP {status} for GET /models")
        models = data.get("models")
        if models is None:
            return None
        if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
            raise ProxyError(502, "mcp_error", "the MCP server sent an invalid models right")
        return models

    async def context(self, access_key: str) -> Optional[dict]:
        """The key's context files {files: [{name, text, bytes}], truncated} (best effort: None if the MCP server
        has no /context or cannot be asked; the run goes on without context)."""
        if not access_key:
            return None
        try:
            status, data = await self.request(access_key, "GET", "/context")
        except ProxyError as e:
            log.warning("context: %s", e.message)
            return None
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("files"), list):
            if status != 404:
                log.warning("context: MCP server answered HTTP %s", status)
            return None
        files = [f for f in data["files"] if isinstance(f, dict) and isinstance(f.get("name"), str)
                 and isinstance(f.get("text"), str) and f["text"].strip()]
        return {"files": files, "truncated": bool(data.get("truncated"))} if files else None

    async def resolve(self, access_key: str, r: dict) -> Optional[dict]:
        """The request's session ({id, created, expires_at, title, file_mode}) or None, and r['file_mode'].
        The MCP key's file mode decides; a request may name it ('file_mode') but not choose the other one (403).
        Both modes keep the conversation in a session: a request with tools, a 'file_mode' or a 'session_id'
        continues the given session or creates one. An MCP server without the session API: no session."""
        mode = r.get("file_mode")
        if not access_key or (mode is None and not r.get("tools") and not r.get("session_id")):
            return None
        info = await self.info(access_key)
        if info["available"]:
            key_mode = "session" if "session" in info["file_modes"] else "directory"
            if mode is not None and mode != key_mode:
                raise ProxyError(403, "file_mode_not_allowed",
                                 f"the MCP key works in file mode '{key_mode}', not '{mode}'")
        else:
            key_mode = mode or "directory"
            if key_mode == "directory":
                return None
        r["file_mode"] = key_mode
        if r.get("session_id"):
            data = await self.call(access_key, "GET", f"/sessions/{r['session_id']}?brief=1")
            return {"id": data["id"], "created": False, "expires_at": data["expires_at"], "title": data["title"],
                    "file_mode": key_mode}
        body: dict = {"title": r.get("session_title") or " ".join(r["prompt"].split())[:80]}
        if r.get("session_ttl_days"):
            body["ttl_days"] = r["session_ttl_days"]
        data = await self.call(access_key, "POST", "/sessions", body)
        return {"id": data["id"], "created": True, "expires_at": data["expires_at"], "title": data["title"],
                "file_mode": key_mode}

    async def add_turn(self, access_key: str, session_id: str, turn: dict) -> Optional[str]:
        """Append a turn to the transcript (best effort). Returns an error text or None."""
        for k in ("prompt", "answer"):
            if isinstance(turn.get(k), str) and len(turn[k]) > MAX_TURN_CHARS:
                turn[k] = turn[k][:MAX_TURN_CHARS] + "…"
        try:
            status, data = await self.request(access_key, "POST", f"/sessions/{session_id}/turns", turn)
        except ProxyError as e:
            return e.message
        if status != 200:
            return (data.get("error") if isinstance(data, dict) else None) or f"HTTP {status}"
        return None


def turn_record(r: dict, result: Optional[dict] = None, error: Optional[str] = None) -> dict:
    """What the transcript keeps of a /run: the prompt, the answer (without 'information'), the tools used."""
    turn: dict = {"prompt": r.get("prompt_raw") or r["prompt"], "model": r["model"]}
    if r.get("attachments"):
        turn["attachments"] = [{"path": a["path"], "name": a.get("name")} for a in r["attachments"]]
    if error:
        turn["error"] = error
    if result is not None:
        info = result.get("information") if isinstance(result.get("information"), dict) else {}
        answer = {k: v for k, v in result.items() if k not in ("information", "_information")}
        turn["answer"] = answer["answer"] if set(answer) == {"answer"} and isinstance(answer["answer"], str) \
            else answer
        if isinstance(info.get("duration_ms"), int):
            turn["duration_ms"] = info["duration_ms"]
        calls = []
        for c in info.get("tool_calls") or []:
            entry = {"name": c.get("name"), "ok": bool(c.get("ok"))}
            path = (c.get("args") or {}).get("path") if isinstance(c.get("args"), dict) else None
            if isinstance(path, str):
                entry["path"] = path
            calls.append(entry)
        if calls:
            turn["tool_calls"] = calls
        if info.get("request_not_finished"):
            turn["request_not_finished"] = True
            if isinstance(info.get("unfinished_reason"), str):
                turn["unfinished_reason"] = info["unfinished_reason"]
    return turn
