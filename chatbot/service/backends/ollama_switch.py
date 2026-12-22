"""Stromschalter des Ollama-Hosts (Webhooks): einschalten, Zustand lesen, Heartbeat.

  POST {base}/keepalive   einschalten (die Keepalive-Dauer legt der Schalter fest)
  GET  {base}             Zustand
  POST {base}/heartbeat   setzt die Keepalive-Zeit zurück

URL und Schlüssel nur aus der Umgebung (OLLAMA_SWITCH_URL, OLLAMA_SWITCH_KEY); der Schlüssel geht nur im Header
X-API-Key hinaus, nie in der URL, nie ins Log.
"""

import os
import time
from datetime import datetime
from typing import Optional

import httpx

from .ollama import OllamaError, _error_from

TIMEOUT = 10
STATE_TTL = 5.0
_cache: dict = {"ts": 0.0, "state": None}


def base_url() -> str:
    return os.environ.get("OLLAMA_SWITCH_URL", "").strip().rstrip("/")


def key() -> str:
    return os.environ.get("OLLAMA_SWITCH_KEY", "").strip()


def configured() -> bool:
    return bool(base_url() and key())


def make_client(url: str, timeout: float) -> httpx.AsyncClient:
    """Tests ersetzen diese Funktion in main (_switch_client) durch MockTransport."""
    return httpx.AsyncClient(timeout=timeout, headers={"X-API-Key": key()})


async def _call(client_factory, method: str, suffix: str = "") -> dict:
    try:
        async with client_factory(base_url(), TIMEOUT) as client:
            r = await client.request(method, base_url() + suffix)
    except httpx.ConnectError as e:
        raise OllamaError("unreachable", type(e).__name__) from e
    except httpx.TimeoutException as e:
        raise OllamaError("timeout", type(e).__name__) from e
    if r.status_code >= 400:
        raise _error_from(r)
    try:
        data = r.json()
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def parse_state(data: dict) -> dict:
    """{on, state, available, shutdown_at}: `on` = Zustand "on" (tolerant: auch bool / "running")."""
    raw = data.get("state", data.get("status", data.get("on")))
    on = raw is True or str(raw).lower() in ("on", "true", "running", "1")
    return {"on": on, "state": str(raw) if raw is not None else "", "available": data.get("available") is not False,
            "shutdown_at": data.get("shutdownAt"), "shutdown_ts": _to_ts(data.get("shutdownAt"))}


def _to_ts(value) -> Optional[float]:
    """Abschaltzeitpunkt als Epoch-Sekunden: Zahl (s oder ms) oder ISO-8601-Text; sonst None."""
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000 if value > 1e11 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def cached_state() -> Optional[dict]:
    return _cache["state"]


async def get_state(client_factory, fresh: bool = False) -> dict:
    if not fresh and _cache["state"] and time.time() - _cache["ts"] < STATE_TTL:
        return _cache["state"]
    st = parse_state(await _call(client_factory, "GET"))
    _cache.update(ts=time.time(), state=st)
    return st


async def switch_on(client_factory) -> dict:
    data = await _call(client_factory, "POST", "/keepalive")
    _cache["state"] = None   # nächster Zustand frisch lesen
    return data


async def heartbeat(client_factory) -> None:
    await _call(client_factory, "POST", "/heartbeat")


def reset_cache() -> None:
    _cache.update(ts=0.0, state=None)
