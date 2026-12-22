"""Stromschalter des Ollama-Hosts: Header statt URL, Zustand, Einschalten, Fehlertext, Heartbeat-Regeln."""

import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from test_chatbot_proxy import SERVICE, _load

SWITCH = "https://sw.test/ctrl/api/hooks/switch/mac-mini"
KEY = "switch-secret-key-123"
OLLAMA_URL = "http://ollama.test:8098"


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_SWITCH_URL", SWITCH)
    monkeypatch.setenv("OLLAMA_SWITCH_KEY", KEY)
    mod = _load("chatbot_switch", SERVICE, {"CHATBOT_DATA_DIR": str(tmp_path), "CHATBOT_PROFILE": "kanban"})
    mod.config["ollama"].update(enabled=True, url=OLLAMA_URL)
    mod._chat_reset()
    mod.ollama_switch.reset_cache()
    return mod


def switch_mock(mod, monkeypatch, state="on"):
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"id": "mac-mini", "state": state, "available": True, "shutdownAt": None})
        return httpx.Response(200, json={"ok": True})

    def factory(url, timeout):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout, headers={"X-API-Key": KEY})

    monkeypatch.setattr(mod, "_switch_client", factory)
    return seen


def test_key_in_header_never_in_url(svc, monkeypatch):
    seen = switch_mock(svc, monkeypatch)
    c = TestClient(svc.app)
    assert c.get("/api/chat/ollama/power").json() == {"configured": True, "on": True, "shutdown_at": None}
    assert c.post("/api/chat/ollama/power").json()["on"] is True
    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/ctrl/api/hooks/switch/mac-mini"),
        ("POST", "/ctrl/api/hooks/switch/mac-mini/keepalive"),
        ("GET", "/ctrl/api/hooks/switch/mac-mini")]
    assert all(r.headers["x-api-key"] == KEY and KEY not in str(r.url) for r in seen)
    assert KEY not in c.get("/api/chat/config").text


def test_not_configured(svc, monkeypatch):
    monkeypatch.delenv("OLLAMA_SWITCH_KEY")
    c = TestClient(svc.app)
    assert c.get("/api/chat/ollama/power").json() == {"configured": False}
    assert c.post("/api/chat/ollama/power").status_code == 400


def test_models_off_shows_power_state(svc, monkeypatch):
    switch_mock(svc, monkeypatch, state="off")

    def down(url, timeout):
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))),
                                 base_url=url, timeout=timeout)
    monkeypatch.setattr(svc, "_ollama_client", down)
    svc._models_cache["models"] = None
    d = TestClient(svc.app).get("/api/chat/models").json()
    assert d["ollama_power"] == {"configured": True, "on": False}
    assert d["ollama_error"] == svc._t("ollama_power_off")


def test_heartbeat_rules(svc, monkeypatch):
    seen = switch_mock(svc, monkeypatch, state="on")
    svc.active_model = "ollama:qwen"
    beats = lambda: [r for r in seen if r.url.path.endswith("/heartbeat")]

    svc.chat_state["last_active"] = None
    assert asyncio.run(svc._heartbeat_once()) is False and not beats()      # Chat ungenutzt
    svc.chat_state["last_active"] = time.time() - svc.SWITCH_IDLE - 5
    assert asyncio.run(svc._heartbeat_once()) is False and not beats()      # zu lange her
    svc.chat_state["last_active"] = time.time()
    assert asyncio.run(svc._heartbeat_once()) is True and len(beats()) == 1
    svc.active_model = "sonnet"
    assert asyncio.run(svc._heartbeat_once()) is False and len(beats()) == 1  # Claude aktiv


def test_heartbeat_not_sent_when_off(svc, monkeypatch):
    seen = switch_mock(svc, monkeypatch, state="off")
    svc.active_model = "ollama:qwen"
    svc.chat_state["last_active"] = time.time()
    assert asyncio.run(svc._heartbeat_once()) is False
    assert not [r for r in seen if r.method == "POST"]


def test_countdown_from_shutdown_at(svc, monkeypatch):
    soon = time.time() + 300
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"state": "on", "shutdownAt": soon * 1000})   # ms
        return httpx.Response(200, json={"ok": True})
    monkeypatch.setattr(svc, "_switch_client", lambda u, t: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), timeout=t, headers={"X-API-Key": KEY}))
    svc.active_model = "sonnet"
    asyncio.run(svc._power_state(fresh=True))
    assert svc._chat_out()["power_ms"] is None                    # Claude aktiv: kein Countdown
    svc.active_model = "ollama:qwen"
    assert 290_000 < svc._chat_out()["power_ms"] <= 300_000
    assert svc.ollama_switch._to_ts("2026-12-21T18:00:00Z") == svc.ollama_switch._to_ts("2026-12-21T19:00:00+01:00")
    assert svc.ollama_switch._to_ts(None) is None


def test_heartbeat_sent_when_message_goes_to_ollama(svc, monkeypatch):
    seen = switch_mock(svc, monkeypatch, state="on")
    monkeypatch.setattr(svc, "_ollama_client", lambda url, timeout: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"answer": "ok"})), base_url=url, timeout=timeout))
    svc.active_model = "ollama:qwen"
    beats = lambda: [r for r in seen if r.method == "POST" and r.url.path.endswith("/heartbeat")]
    with TestClient(svc.app) as c:
        assert c.post("/api/chat/message", json={"message": "hi"}).status_code == 200
        for _ in range(40):
            if beats():
                break
            time.sleep(0.05)
    assert len(beats()) == 1
    svc.active_model = "sonnet"


def test_history_countdown_without_message(svc, monkeypatch):
    """Nach Reload / Neustart ohne neue Nachricht: der Verlauf liefert den Countdown (auch bei unchanged)."""
    soon = time.time() + 120
    monkeypatch.setattr(svc, "_switch_client", lambda u, t: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"state": "on", "shutdownAt": soon})),
        timeout=t, headers={"X-API-Key": KEY}))
    svc.active_model = "ollama:qwen"
    c = TestClient(svc.app)
    d = c.get("/api/chat/history").json()
    assert 100_000 < d["power_ms"] <= 120_000
    u = c.get(f"/api/chat/history?rev={d['rev']}").json()
    assert u["unchanged"] and 100_000 < u["power_ms"] <= 120_000
    svc.active_model = "sonnet"
