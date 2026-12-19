"""Phase 1 Ollama-Backend: Verlauf, Payload ohne Schlüssel im Log, Fehler, Modelle, Modellwechsel, Diagnose."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from test_chatbot_proxy import SERVICE, _load

OLLAMA_URL = "http://ollama.test:8098"


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_PROXY_KEY", "proxy-secret-key")
    monkeypatch.setenv("OLLAMA_MCP_KEY", "mcp-secret-key-1234567890")
    mod = _load("chatbot_ollama", SERVICE, {"CHATBOT_DATA_DIR": str(tmp_path), "CHATBOT_PROFILE": "kanban"})
    mod.config["ollama"].update(enabled=True, url=OLLAMA_URL)
    mod._chat_reset()
    mod.active_model = "sonnet"
    return mod


def mock(mod, monkeypatch, handler):
    seen = []

    def factory(url, timeout):
        def h(request):
            seen.append(request)
            return handler(request)
        return httpx.AsyncClient(transport=httpx.MockTransport(h), base_url=url, timeout=timeout,
                                 headers={"X-API-Key": "proxy-secret-key"})
    monkeypatch.setattr(mod, "_ollama_client", factory)
    mod._models_cache["models"] = None
    return seen


MODELS = {"models": [{"id": "qwen:35b", "display_name": "Qwen", "tools": True, "vision": False},
                     {"id": "plain:7b", "tools": False, "vision": False}]}


def test_build_history_filters_and_limits(svc):
    b = svc.ollama_backend
    hist = [{"role": "user", "text": "a"},
            {"role": "assistant", "text": "b", "meta": {"tool_calls": [{"name": "kanban__get_card"}]}},
            {"role": "error", "text": "boom"},
            {"role": "user", "text": "c"}]
    out = b.build_history(hist)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert "[Tools used in this turn: kanban__get_card]" in out[1]["content"]
    short = b.build_history([{"role": "user", "text": "x" * 10}, {"role": "assistant", "text": "y" * 10},
                             {"role": "user", "text": "z" * 10}], max_chars=15)
    assert [m["content"] for m in short] == ["z" * 10]


def test_loggable_hides_keys(svc):
    p = svc.ollama_backend.run_payload("q", "sys", "m", [{"role": "user", "content": "x"}], svc.config["ollama"])
    assert p["mcp_key"] == "mcp-secret-key-1234567890"
    shown = json.dumps(svc.ollama_backend.loggable({**p, "location": {"lat": 1}}))
    assert "secret" not in shown and "location" not in shown and "mcp_key" not in shown


def test_models_filters_tools_and_choose(svc, monkeypatch):
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json=MODELS))
    c = TestClient(svc.app)
    ids = [m["id"] for m in c.get("/api/chat/models").json()["models"]]
    assert ids == ["opus", "sonnet", "ollama:qwen:35b"]
    assert c.put("/api/chat/model", json={"model": "ollama:plain:7b"}).status_code == 400
    assert c.put("/api/chat/model", json={"model": "ollama:qwen:35b"}).json() == {"model": "ollama:qwen:35b"}


def test_backend_switch_needs_reset(svc, monkeypatch):
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json=MODELS))
    c = TestClient(svc.app)
    svc._chat_push({"role": "user", "text": "hi"})
    assert c.put("/api/chat/model", json={"model": "ollama:qwen:35b"}).status_code == 409
    assert c.put("/api/chat/model", json={"model": "opus"}).status_code == 200   # gleiches Backend
    c.post("/api/chat/reset")
    assert c.put("/api/chat/model", json={"model": "ollama:qwen:35b"}).status_code == 200


def test_ollama_off_rejects_model(svc):
    svc.config["ollama"]["enabled"] = False
    r = TestClient(svc.app).put("/api/chat/model", json={"model": "ollama:x"})
    assert r.status_code == 400


def _run(svc, monkeypatch, handler):
    seen = mock(svc, monkeypatch, handler)
    svc.active_model = "ollama:qwen:35b"
    sid, session = svc._get_or_create(None)
    svc.chat_state["session_id"] = sid
    svc._chat_push({"role": "user", "text": "Hallo"})
    svc.chat_state["pending"] = {"job_id": "j1", "started": 0}
    svc.jobs["j1"] = {"status": "pending", "response": None, "error": None, "session_id": sid,
                      "created_at": 0, "total_tokens": None}
    asyncio.run(svc._run_ollama("j1", "Hallo", session, sid, "[View: Today]"))
    return seen


def test_run_ollama_ok(svc, monkeypatch):
    answer = {"answer": "Moin", "information": {"tokens": {"input": 10, "output": 5, "total": 15},
                                                "tokens_per_second": 20.5, "request_not_finished": False,
                                                "tool_calls": [{"name": "kanban__get_card"}], "ollama_calls": 2}}
    seen = _run(svc, monkeypatch, lambda r: httpx.Response(200, json=answer))
    body = json.loads(seen[0].content)
    assert seen[0].headers["X-API-Key"] == "proxy-secret-key"
    assert body["model"] == "qwen:35b" and body["stream"] is True and body["history"] == []
    assert body["prompt"].startswith("[View: Today]") and "Kanban" in body["systemprompt"]
    assert svc.jobs["j1"]["status"] == "done" and svc.jobs["j1"]["total_tokens"] == 15
    last = svc.chat_state["history"][-1]
    assert last["role"] == "assistant" and last["text"] == "Moin" and last["meta"]["backend"] == "ollama"
    assert last["meta"]["tool_calls"][0]["name"] == "kanban__get_card"
    assert svc.chat_state["usage"]["total"] == 15
    assert "secret" not in json.dumps(svc.logs)
    assert svc.logs[-1]["request"]["history"] == "<0 messages>"


@pytest.mark.parametrize("status,body,expect", [
    (401, {"error": "no"}, "Schlüssel"), (429, {"error": "busy"}, "belegt"), (502, {"error": "upstream down"}, "upstream down")])
def test_run_ollama_errors(svc, monkeypatch, status, body, expect):
    _run(svc, monkeypatch, lambda r: httpx.Response(status, json=body))
    j = svc.jobs["j1"]
    assert j["status"] == "error"
    text = j["error"]
    # Kanban-Profil ist englisch
    assert {401: "rejects the key", 429: "busy", 502: "upstream down"}[status] in text
    assert svc.chat_state["history"][-1]["role"] == "error"


def test_run_ollama_unreachable(svc, monkeypatch):
    def boom(r):
        raise httpx.ConnectError("down")
    _run(svc, monkeypatch, boom)
    assert "not reachable" in svc.jobs["j1"]["error"]


def test_config_never_returns_keys(svc):
    c = TestClient(svc.app)
    r = c.put("/api/chat/config", json={"ollama": {"enabled": True, "url": OLLAMA_URL + "/", "timeout": 120}})
    out = r.json()
    assert out["ollama"]["url"] == OLLAMA_URL and out["ollama"]["timeout"] == 120
    assert out["ollama_key_set"] is True and out["ollama_mcp_key_set"] is True
    assert "secret" not in json.dumps(out)
    assert c.put("/api/chat/config", json={"ollama": {"timeout": 5}}).status_code == 400
    assert c.put("/api/chat/config", json={"ollama": {"url": "ftp://x"}}).status_code == 400


def test_disable_ollama_resets_model(svc):
    svc.active_model = "ollama:qwen:35b"
    TestClient(svc.app).put("/api/chat/config", json={"ollama": {"enabled": False}})
    assert svc.active_model == "sonnet"


def test_diagnose_ollama_stages(svc, monkeypatch):
    def handler(r):
        if r.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "mcp_key_configured": True,
                                             "ollama": {"ok": True, "version": "0.9", "models": 2},
                                             "mcp": {"ok": True}})
        return httpx.Response(200, json=MODELS)
    mock(svc, monkeypatch, handler)
    checks = asyncio.run(svc._check_ollama(OLLAMA_URL, True))
    assert [c["key"] for c in checks] == ["ollama_proxy", "ollama_model", "ollama_mcp"]
    assert all(c["ok"] for c in checks)
    assert "1 models" in checks[1]["detail"]
    assert "TLS" in checks[0]["hint"]   # http:// im LAN


def test_diagnose_ollama_down(svc, monkeypatch):
    def boom(r):
        raise httpx.ConnectError("down")
    mock(svc, monkeypatch, boom)
    checks = asyncio.run(svc._check_ollama(OLLAMA_URL, True))
    assert checks[0]["ok"] is False and checks[1]["ok"] is None


def test_chat_out_features(svc):
    out = svc._chat_out()
    assert out["model"] == "sonnet" and out["features"] == {"backend": "claude", "ollama": True, "think": False}


def _ndjson(*events):
    return httpx.Response(200, content="".join(json.dumps(e) + "\n" for e in events).encode(),
                          headers={"content-type": "application/x-ndjson"})


def test_stream_steps_and_meta(svc, monkeypatch):
    final = {"answer": "Fertig", "information": {"tokens": {"input": 1, "output": 2, "total": 3},
                                                 "request_not_finished": True, "unfinished_reason": "limit",
                                                 "thinking": "hmm"}}
    seen_pending = []

    def handler(r):
        return _ndjson({"type": "start", "model": "qwen:35b"}, {"type": "ping"},
                       {"type": "call", "call": 1}, {"type": "thinking", "call": 1, "text": "ab"},
                       {"type": "thinking", "call": 1, "text": "cd"},
                       {"type": "tool_call", "call": 1, "name": "kanban__get_card", "args": {"id": 1}},
                       {"type": "tool_result", "call": 1, "name": "kanban__get_card", "ok": True,
                        "duration_ms": 12, "excerpt": "x" * 500},
                       {"type": "call", "call": 2}, {"type": "content", "call": 2, "text": "Fer"},
                       {"type": "final", "data": final})
    svc.think_enabled = True
    _run(svc, monkeypatch, handler)
    last = svc.chat_state["history"][-1]
    steps = last["meta"]["steps"]
    assert [s["kind"] for s in steps] == ["thinking", "tool"]
    assert steps[1]["name"] == "kanban__get_card" and steps[1]["ok"] is True and steps[1]["ms"] == 12
    assert "excerpt" not in steps[1] and "text" not in steps[0]
    assert last["meta"]["request_not_finished"] is True and last["meta"]["thinking"] == "hmm"
    svc.think_enabled = False


def test_recorder_live_state(svc):
    rec = svc.ollama_backend.StepRecorder()
    for ev in ({"type": "call", "call": 1}, {"type": "thinking", "call": 1, "text": "a"},
               {"type": "tool_call", "call": 1, "name": "t", "args": "q"},
               {"type": "tool_result", "call": 1, "name": "t", "ok": False, "duration_ms": 5, "excerpt": "e" * 999},
               {"type": "call", "call": 2}, {"type": "content", "call": 2, "text": "Hi"}):
        assert rec.feed(ev)
    assert not rec.feed({"type": "start"})
    assert rec.partial == "Hi" and rec.steps[1]["excerpt"] == "e" * 300 and rec.steps[1]["ok"] is False


def test_stream_error_event(svc, monkeypatch):
    _run(svc, monkeypatch, lambda r: _ndjson({"type": "start"}, {"type": "error", "status": 429, "code": "busy",
                                                                  "error": "too many"}))
    assert "busy" in svc.jobs["j1"]["error"]


def test_stream_without_final(svc, monkeypatch):
    _run(svc, monkeypatch, lambda r: _ndjson({"type": "start"}))
    assert svc.jobs["j1"]["status"] == "error"


def test_pending_exposes_steps_and_think_toggle(svc):
    svc.chat_state["pending"] = {"job_id": "x", "started": 0, "steps": [{"kind": "tool"}], "partial": "abc"}
    out = svc._chat_out()
    assert out["pending"]["steps"] == [{"kind": "tool"}] and out["pending"]["partial"] == "abc"
    c = TestClient(svc.app)
    assert c.put("/api/chat/think", json={"think": True}).json() == {"think": True}
    assert svc._chat_out()["features"]["think"] is True
    c.put("/api/chat/think", json={"think": False})
