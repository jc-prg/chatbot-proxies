"""Session directories of the MCP server, used by the proxy.

A request with "file_mode": "session" works in its own directory on the MCP server (<workspace>/sessions/<id>/
files); the MCP connection carries the header X-MCP-Session. The proxy creates the session when the request has no
'session_id', and appends each turn (prompt, answer, tools used) to the session's transcript, so it can be viewed
in the archive later. All of it goes through the MCP server's session API (/sessions on the MCP port, same key);
the proxy keeps no state itself. The same client asks the key's "models" right (GET /models), which the proxy
enforces before a model call.
"""

from __future__ import annotations

import re
from typing import Any, Optional

import httpx

from .ollama import ProxyError

FILE_MODES = ("directory", "session")
SESSION_ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z2-7]{10}$")
TTL_RANGE = (1, 30)
MAX_TITLE = 200
MAX_TURN_CHARS = 1_000_000      # answer and prompt are shortened to this in the transcript


def parse_fields(body: dict) -> dict:
    """The session fields of a /run body: file_mode, session_id, session_ttl_days, session_title."""
    mode = body.get("file_mode")
    if mode is not None and mode not in FILE_MODES:
        raise ProxyError(400, "invalid_file_mode", "'file_mode' must be 'directory' or 'session'")
    sid = body.get("session_id")
    if sid in ("", None):
        sid = None
    elif not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
        raise ProxyError(400, "invalid_session", "'session_id' is not a valid session id")
    if sid and mode == "directory":
        raise ProxyError(400, "invalid_session", "'session_id' needs 'file_mode' 'session' (or no file_mode)")
    if sid:
        mode = "session"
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

    async def resolve(self, access_key: str, r: dict) -> Optional[dict]:
        """Decide the request's file mode and return its session ({id, created, expires_at}) or None.
        Without 'file_mode' the key's modes decide: directory if allowed, else session."""
        mode = r.get("file_mode")
        if mode is None:
            if not r.get("tools") or not access_key:
                return None
            modes = (await self.info(access_key))["file_modes"]
            mode = "directory" if "directory" in modes else "session"
        if mode == "directory":
            return None
        if r.get("session_id"):
            data = await self.call(access_key, "GET", f"/sessions/{r['session_id']}?brief=1")
            return {"id": data["id"], "created": False, "expires_at": data["expires_at"], "title": data["title"]}
        body: dict = {"title": r.get("session_title") or " ".join(r["prompt"].split())[:80]}
        if r.get("session_ttl_days"):
            body["ttl_days"] = r["session_ttl_days"]
        data = await self.call(access_key, "POST", "/sessions", body)
        return {"id": data["id"], "created": True, "expires_at": data["expires_at"], "title": data["title"]}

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
