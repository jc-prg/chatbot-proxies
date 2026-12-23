"""Ollama-Backend: Client für den Ollama-Proxy (Ollama-Proxy, POST /run, GET /models, GET /health).

Zustandslos: der Proxy kennt keinen Gesprächsverlauf, `history` und `systemprompt` gehen bei jedem Aufruf mit.
Schlüssel (OLLAMA_PROXY_KEY, OLLAMA_MCP_KEY) kommen nur aus der Umgebung, nie aus der Config und nie ins Log.
"""

import json
import os
from typing import Optional

import httpx

HISTORY_MAX_MESSAGES = 100       # Limits des Proxys
HISTORY_MAX_CHARS = 200_000
LOG_HIDDEN = ("mcp_key", "location")   # Felder, die nie ins Protokoll gehören


class OllamaError(Exception):
    """kind: unreachable | timeout | auth | busy | http | invalid. detail: Text des Proxys (gekürzt)."""

    def __init__(self, kind: str, detail: str = "", status: int = 0):
        super().__init__(f"{kind}: {detail}")
        self.kind, self.detail, self.status = kind, detail, status


def proxy_key() -> str:
    return os.environ.get("OLLAMA_PROXY_KEY", "").strip()


def mcp_key() -> str:
    return os.environ.get("OLLAMA_MCP_KEY", "").strip()


def make_client(url: str, timeout: float) -> httpx.AsyncClient:
    """Client mit X-API-Key; Tests ersetzen diese Funktion in main (_ollama_client) durch MockTransport."""
    headers = {"X-API-Key": proxy_key()} if proxy_key() else {}
    if mcp_key():   # /file, /upload und /sessions nehmen den MCP-Schlüssel aus diesem Header
        headers["X-MCP-Key"] = mcp_key()
    return httpx.AsyncClient(base_url=url.rstrip("/"), timeout=timeout, headers=headers)


def _error_from(resp: httpx.Response) -> OllamaError:
    try:
        detail = str(resp.json().get("error") or "")
    except (ValueError, AttributeError):
        detail = ""
    detail = (detail or resp.text or f"HTTP {resp.status_code}")[:200]
    if resp.status_code == 401:    # only the proxy key; a 403 is about the MCP key's rights (e.g. its file mode)
        return OllamaError("auth", detail, resp.status_code)
    if resp.status_code == 429:
        return OllamaError("busy", detail, resp.status_code)
    return OllamaError("http", detail, resp.status_code)


async def _call(client_factory, url: str, method: str, path: str, timeout: float, **kw) -> dict:
    try:
        async with client_factory(url, timeout) as client:
            r = await client.request(method, path, **kw)
    except httpx.ConnectError as e:
        raise OllamaError("unreachable", str(e)[:200]) from e
    except httpx.TimeoutException as e:
        raise OllamaError("timeout", str(e)[:200]) from e
    if r.status_code >= 400:
        raise _error_from(r)
    try:
        data = r.json()
    except ValueError as e:
        raise OllamaError("invalid", r.text[:200]) from e
    if not isinstance(data, dict):
        raise OllamaError("invalid", str(data)[:200])
    return data


async def fetch_models(client_factory, url: str) -> list[dict]:
    """[{id, label, tools, vision}] aus GET /models; Modelle ohne Tool-Support (tools is False) bleiben draußen."""
    data = await _call(client_factory, url, "GET", "/models", 15)
    out = []
    for m in data.get("models") or []:
        if not isinstance(m, dict) or not m.get("id") or m.get("tools") is False:
            continue
        out.append({"id": str(m["id"]), "label": str(m.get("display_name") or m["id"]),
                    "tools": m.get("tools"), "vision": m.get("vision"), "default": bool(m.get("default"))})
    return out


async def fetch_health(client_factory, url: str) -> dict:
    return await _call(client_factory, url, "GET", "/health", 40, params={"deep": "1"})


UPSTREAM_SEP = "__"   # the MCP server names tools of other MCP servers <server>__<tool>


async def fetch_mcp_info(client_factory, url: str) -> dict:
    """MCP servers and key name of the MCP key (GET /mcp/tools of the proxy, X-MCP-Key = OLLAMA_MCP_KEY or the
    proxy's own MCP_ACCESS_KEY): {key_name, servers: [{name, description, tools}]}. Tools of other MCP servers are
    counted by their name prefix; key_name / the servers' list are missing with an older proxy / MCP server."""
    data = await _call(client_factory, url, "GET", "/mcp/tools", 30)
    tools = [str(t) for t in data.get("tools") or [] if t]
    counts: dict = {}
    for t in tools:
        server = t.split(UPSTREAM_SEP, 1)[0] if UPSTREAM_SEP in t else ""
        counts[server] = counts.get(server, 0) + 1
    servers = [{"name": str(data.get("server") or "mcp-workspace"), "description": "", "tools": counts.pop("", 0)}]
    for s in data.get("mcp_servers") or []:
        if isinstance(s, dict) and s.get("name"):
            name = str(s["name"])
            servers.append({"name": name, "description": str(s.get("description") or "")[:200],
                            "tools": counts.pop(name, 0)})
    servers += [{"name": n, "description": "", "tools": c} for n, c in sorted(counts.items())]   # older MCP server
    key_name = data.get("key_name")
    return {"key_name": str(key_name)[:200] if key_name else None, "servers": servers}


def build_history(history: list[dict], max_messages: int = HISTORY_MAX_MESSAGES,
                  max_chars: int = HISTORY_MAX_CHARS) -> list[dict]:
    """Verlauf des gemeinsamen Gesprächs → history des Proxys: nur user/assistant (Fehler weg), Tool-Notiz
    an Assistant-Einträgen, älteste zuerst kürzen bis Anzahl- und Zeichenlimit passen."""
    msgs = []
    for e in history:
        role, text = e.get("role"), str(e.get("text") or "")
        if role not in ("user", "assistant") or not text.strip():
            continue
        if role == "user" and e.get("ctx"):   # aus dem Archiv geladene Kontextzeile (im Widget unsichtbar)
            text = f"{e['ctx']}\n\n{text}"
        if role == "assistant":
            names = [str(c.get("name")) for c in (e.get("meta") or {}).get("tool_calls") or [] if c.get("name")]
            if names:
                text += f"\n\n[Tools used in this turn: {', '.join(names)}]"
        msgs.append({"role": role, "content": text})
    msgs = msgs[-max_messages:]
    while msgs and sum(len(m["content"]) for m in msgs) > max_chars:
        msgs.pop(0)
    while msgs and msgs[0]["role"] != "user":   # beginnt mit der Frage, nicht mit einer halben Antwort
        msgs.pop(0)
    return msgs


def run_payload(prompt: str, systemprompt: str, model: str, history: list[dict], cfg: dict,
                session_title: Optional[str] = None, think: bool = False, session_id: Optional[str] = None,
                attachments: Optional[list] = None, location: Optional[dict] = None) -> dict:
    payload = {"prompt": prompt, "systemprompt": systemprompt, "model": model, "history": history,
               "stream": True, "timeout": cfg.get("timeout", 300),
               "tools": bool(cfg.get("tools", True)), "skills": bool(cfg.get("skills", True)),
               "mark_unfinished": True, "think": bool(think), "rich_output": True,
               "file_mode": cfg.get("file_mode") or "session"}
    if cfg.get("max_tool_rounds"):
        payload["max_tool_rounds"] = int(cfg["max_tool_rounds"])   # Tool-Budget; der Proxy begrenzt es auf sein Maximum
    if session_id:
        payload["session_id"] = session_id
    if attachments:
        payload["attachments"] = attachments
    if location:
        payload["location"] = location
    if mcp_key():
        payload["mcp_key"] = mcp_key()
    if session_title:
        payload["session_title"] = session_title[:80]
    return payload


def loggable(payload: dict) -> dict:
    """Payload fürs Protokoll: ohne Schlüssel und Standort, Verlauf nur als Anzahl."""
    out = {k: v for k, v in payload.items() if k not in LOG_HIDDEN}
    if "history" in out:
        out["history"] = f"<{len(out['history'])} messages>"
    if "systemprompt" in out:
        out["systemprompt"] = f"<systemprompt {len(out['systemprompt'])} chars>"
    return out


def answer_text(data: dict) -> str:
    """Antworttext: `answer`; antwortet das Modell als JSON, wird es (ohne information) wieder serialisiert."""
    if isinstance(data.get("answer"), str):
        return data["answer"].strip()
    rest = {k: v for k, v in data.items() if k not in ("information", "_information")}
    return json.dumps(rest, ensure_ascii=False, indent=2) if rest else ""


def usage_of(information: dict) -> Optional[dict]:
    """Token-Verbrauch im Format der Session-Summe (Kosten entfallen)."""
    t = (information or {}).get("tokens") or {}
    if not t:
        return None
    return {"input": t.get("input", 0) or 0, "cache_write": 0, "cache_read": 0, "output": t.get("output", 0) or 0,
            "total": t.get("total", 0) or 0, "cost_usd": 0, "api_calls": information.get("ollama_calls") or 1,
            "calls": 1}


def _stream_error(ev: dict) -> OllamaError:
    status, detail = int(ev.get("status") or 0), str(ev.get("error") or ev.get("code") or "")[:200]
    if status == 401:
        return OllamaError("auth", detail, status)
    if status == 429 or ev.get("code") == "busy":
        return OllamaError("busy", detail, status)
    return OllamaError("http", detail, status)


async def run_stream(client_factory, url: str, payload: dict, on_event) -> dict:
    """POST /run mit stream:true (NDJSON). Jedes Ereignis außer final/error/ping geht an `on_event(ev)`;
    Ergebnis = data des final-Ereignisses. Antwortet der Proxy ohne Stream (JSON), gilt das als Ergebnis.
    Bricht der Aufruf ab (Task-Cancel), schließt httpx die Verbindung → der Proxy gibt den Slot frei."""
    timeout = payload["timeout"] + 30
    try:
        async with client_factory(url, timeout) as client:
            async with client.stream("POST", "/run", json=payload) as r:
                if r.status_code >= 400:
                    await r.aread()
                    raise _error_from(r)
                if r.headers.get("content-type", "").startswith("application/json"):
                    await r.aread()
                    data = r.json()
                    if not isinstance(data, dict):
                        raise OllamaError("invalid", str(data)[:200])
                    return data
                final = None
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    kind = ev.get("type") if isinstance(ev, dict) else None
                    if kind == "final":
                        final = ev.get("data")
                    elif kind == "error":
                        raise _stream_error(ev)
                    elif kind and kind != "ping":
                        await on_event(ev)
    except httpx.ConnectError as e:
        raise OllamaError("unreachable", str(e)[:200]) from e
    except httpx.TimeoutException as e:
        raise OllamaError("timeout", str(e)[:200]) from e
    except httpx.TransportError as e:   # Verbindung mitten im Stream weg
        raise OllamaError("unreachable", str(e)[:200]) from e
    if not isinstance(final, dict):
        raise OllamaError("invalid", "stream ended without a final event")
    return final


async def run(client_factory, url: str, payload: dict) -> dict:
    return await _call(client_factory, url, "POST", "/run", payload["timeout"] + 30, json=payload)


class StepRecorder:
    """Verdichtet die Stream-Ereignisse zu `steps` (Zeitleiste) und `partial` (Antwort im Aufbau).
    step: {call, kind: thinking|tool|note, name?, args_short?, ok?, ms?, excerpt?, text?}"""

    TEXT_MAX, THINK_MAX, EXCERPT_MAX = 20_000, 4_000, 300

    def __init__(self):
        self.steps: list[dict] = []
        self.partial = ""

    def feed(self, ev: dict) -> bool:
        """True, wenn sich etwas Sichtbares geändert hat."""
        kind, call = ev.get("type"), ev.get("call")
        if kind == "call":
            self.partial = ""
        elif kind == "content":
            self.partial = (self.partial + str(ev.get("text") or ""))[-self.TEXT_MAX:]
        elif kind == "thinking":
            step = next((s for s in reversed(self.steps) if s["kind"] == "thinking" and s["call"] == call), None)
            if not step:
                step = {"call": call, "kind": "thinking", "text": ""}
                self.steps.append(step)
            step["text"] = (step["text"] + str(ev.get("text") or ""))[-self.THINK_MAX:]
        elif kind == "tool_call":
            args = ev.get("args")
            short = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False) if args else ""
            self.steps.append({"call": call, "kind": "tool", "name": str(ev.get("name") or ""),
                               "args_short": short[:200]})
        elif kind == "tool_result":
            step = next((s for s in reversed(self.steps)
                         if s["kind"] == "tool" and s.get("name") == ev.get("name") and "ok" not in s), None)
            if step:
                step.update(ok=bool(ev.get("ok")), ms=ev.get("duration_ms"),
                            excerpt=str(ev.get("excerpt") or "")[:self.EXCERPT_MAX])
        elif kind == "note":
            self.steps.append({"call": call, "kind": "note", "text": str(ev.get("text") or "")[:self.EXCERPT_MAX]})
        else:
            return False
        return True

    def compact(self) -> list[dict]:
        """Für den Verlaufseintrag: ohne Auszüge und Denktext."""
        return [{k: v for k, v in s.items() if k not in ("excerpt", "text") or s["kind"] == "note"}
                for s in self.steps]


# --- Dateien und Session-Ordner (Phase 3) ---

def clean_path(value) -> str:
    """Workspace-Pfad aus dem Browser: relativ, kein `..`, keine Steuerzeichen/Backslashes; sonst ValueError."""
    path = str(value or "").strip()
    if (not path or len(path) > 500 or path.startswith("/") or "\\" in path or "\x00" in path
            or any(ord(c) < 32 for c in path) or any(seg in ("..", ".") for seg in path.split("/"))):
        raise ValueError("invalid path")
    return path


def clean_attachments(raw) -> list:
    """attachments der App: [{path: uploads/…, name?, size?}] — nur Pfade aus dem Upload-Ordner."""
    out = []
    for a in (raw if isinstance(raw, list) else [])[:10]:
        if not isinstance(a, dict):
            continue
        try:
            path = clean_path(a.get("path"))
        except ValueError:
            continue
        if not path.startswith("uploads/"):
            continue
        item = {"path": path}
        if isinstance(a.get("name"), str):
            item["name"] = a["name"][:200]
        if isinstance(a.get("size"), int) and not isinstance(a.get("size"), bool) and a["size"] >= 0:
            item["size"] = a["size"]
        out.append(item)
    return out


async def create_session(client_factory, url: str, title: str) -> dict:
    data = await _call(client_factory, url, "POST", "/sessions", 20, json={"title": " ".join(title.split())[:80]})
    if not isinstance(data.get("id"), str):
        raise OllamaError("invalid", "session without id")
    return {"id": data["id"], "expires_at": data.get("expires_at")}


async def _raw(client_factory, url: str, method: str, path: str, **kw) -> httpx.Response:
    try:
        async with client_factory(url, 60) as client:
            r = await client.request(method, path, **kw)
    except httpx.ConnectError as e:
        raise OllamaError("unreachable", str(e)[:200]) from e
    except httpx.TimeoutException as e:
        raise OllamaError("timeout", str(e)[:200]) from e
    if r.status_code >= 400:
        raise _error_from(r)
    return r


async def fetch_file(client_factory, url: str, path: str, session_id: Optional[str]) -> httpx.Response:
    params = {"path": path, **({"session_id": session_id} if session_id else {})}
    return await _raw(client_factory, url, "GET", "/file", params=params)


async def fetch_file_info(client_factory, url: str, path: str, session_id: Optional[str]) -> dict:
    """Whether a workspace file exists (proxy GET /file?info=1, no download): {path, type, size?, modified?}."""
    params = {"path": path, "info": "1", **({"session_id": session_id} if session_id else {})}
    r = await _raw(client_factory, url, "GET", "/file", params=params)
    try:
        data = r.json()
    except ValueError as e:
        raise OllamaError("invalid", r.text[:200]) from e
    if not isinstance(data, dict):
        raise OllamaError("invalid", str(data)[:200])
    return {k: data[k] for k in ("path", "type", "size", "modified") if k in data}


async def upload_file(client_factory, url: str, name: str, body: bytes, session_id: Optional[str]) -> dict:
    params = {"name": name, **({"session_id": session_id} if session_id else {})}
    r = await _raw(client_factory, url, "POST", "/upload", params=params, content=body)
    try:
        data = r.json()
    except ValueError as e:
        raise OllamaError("invalid", r.text[:200]) from e
    if not isinstance(data, dict) or "path" not in data:
        raise OllamaError("invalid", str(data)[:200])
    return data


SESSION_ID_RE = r"\d{8}-\d{6}-[a-z2-7]{10}"


def clean_location(raw) -> Optional[dict]:
    """Standort aus dem Browser (Geolocation): {latitude, longitude, accuracy?, timestamp?} oder None."""
    if not isinstance(raw, dict):
        return None

    def num(key, lo, hi):
        v = raw.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else None

    lat, lon = num("latitude", -90, 90), num("longitude", -180, 180)
    if lat is None or lon is None:
        return None
    out = {"latitude": round(lat, 5), "longitude": round(lon, 5)}
    for key, hi in (("accuracy", 1e7), ("timestamp", 1e14)):
        if (v := num(key, 0, hi)) is not None:
            out[key] = v
    return out


async def sessions_call(client_factory, url: str, method: str, session_id: Optional[str] = None,
                        body: Optional[dict] = None, query: Optional[str] = None) -> dict:
    """Session-Archiv des MCP-Schlüssels über den Proxy: GET /sessions[?q=], PATCH|DELETE /sessions/<id>.
    `query` = Volltextsuche (Titel, Id, Prompts / Antworten); Treffer tragen `matches: [{where, turn, snippet}]`."""
    path = "/sessions" + (f"/{session_id}" if session_id else "")
    kw: dict = {"json": body} if body is not None else {}
    if query:
        kw["params"] = {"q": query}
    return await _call(client_factory, url, method, path, 30 if query else 20, **kw)
