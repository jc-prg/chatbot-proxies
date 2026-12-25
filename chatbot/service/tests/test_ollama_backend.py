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


def claude_diag(svc, monkeypatch, ok):
    async def fake(proxy, fresh=False):
        return {"ok": ok, "message": "" if ok else "Claude-Proxy nicht erreichbar.", "hint": "", "checks": []}
    monkeypatch.setattr(svc, "_diagnose_claude", fake)
    svc._claude_diag.update(t=0.0, res=None)


def test_models_claude_down_only_ollama(svc, monkeypatch):
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json=MODELS))
    claude_diag(svc, monkeypatch, False)
    d = TestClient(svc.app).get("/api/chat/models").json()
    assert {m["id"]: m["available"] for m in d["models"]} == {"opus": False, "sonnet": False, "ollama:qwen:35b": True}
    assert d["claude_error"] and d["ollama_error"] is None
    assert d["defaults"] == {"claude": "sonnet", "ollama": "ollama:qwen:35b"}


def test_models_ollama_down_keeps_last_list_disabled(svc, monkeypatch):
    state = {"up": True}
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json=MODELS) if state["up"] else httpx.Response(503))
    claude_diag(svc, monkeypatch, True)
    c = TestClient(svc.app)
    assert c.get("/api/chat/models").json()["ollama_error"] is None
    state["up"] = False
    d = c.get("/api/chat/models?fresh=1").json()
    assert d["ollama_error"]
    assert {m["id"]: m["available"] for m in d["models"]} == {"opus": True, "sonnet": True, "ollama:qwen:35b": False}


def test_models_image_flag(svc, monkeypatch):
    health = {"status": "ok", "image_generation": {"model": "x/z", "ok": True}}
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json=health if r.url.path == "/health" else MODELS))
    claude_diag(svc, monkeypatch, True)
    svc._image_diag.update(t=0.0, res=None)
    c = TestClient(svc.app)
    d = c.get("/api/chat/models").json()
    assert {m["id"]: m["image"] for m in d["models"] if m["backend"] == "ollama"} == {"ollama:qwen:35b": True}
    health["image_generation"]["ok"] = False   # Bild-Ollama ausgefallen → nach dem Cache kein Symbol mehr
    d = c.get("/api/chat/models?fresh=1").json()
    assert d["models"][-1]["image"] is False


def test_models_filters_tools_and_choose(svc, monkeypatch):
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json=MODELS))
    claude_diag(svc, monkeypatch, True)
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
    (401, {"error": "no"}, "Schlüssel"), (429, {"error": "busy"}, "belegt"), (502, {"error": "upstream down"}, "upstream down"),
    (403, {"error": "the MCP key works in file mode 'directory', not 'session'", "code": "file_mode_not_allowed"}, "")])
def test_run_ollama_errors(svc, monkeypatch, status, body, expect):
    _run(svc, monkeypatch, lambda r: httpx.Response(status, json=body))
    j = svc.jobs["j1"]
    assert j["status"] == "error"
    text = j["error"]
    # Kanban-Profil ist englisch
    # a 403 is about the MCP key's rights, not the proxy key: the proxy's own message is shown
    assert {401: "rejects the key", 429: "busy", 502: "upstream down", 403: "file mode 'directory'"}[status] in text
    assert status == 401 or "rejects the key" not in text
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
    assert out["model"] == "sonnet" and out["features"] == {"backend": "claude", "ollama": True, "think": True, "think_ok": True, "live": "steps", "attach": False}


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
    svc.config["ollama"]["think"] = True
    _run(svc, monkeypatch, handler)
    last = svc.chat_state["history"][-1]
    steps = last["meta"]["steps"]
    assert [s["kind"] for s in steps] == ["thinking", "tool"]
    assert steps[1]["name"] == "kanban__get_card" and steps[1]["ok"] is True and steps[1]["ms"] == 12
    assert "excerpt" not in steps[1] and "text" not in steps[0]
    assert last["meta"]["request_not_finished"] is True and last["meta"]["thinking"] == "hmm"
    svc.config["ollama"]["think"] = False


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


def test_pending_exposes_steps(svc):
    svc.chat_state["pending"] = {"job_id": "x", "started": 0, "steps": [{"kind": "tool"}], "partial": "abc"}
    out = svc._chat_out()
    assert out["pending"]["steps"] == [{"kind": "tool"}] and out["pending"]["partial"] == "abc"


def test_think_is_a_saved_ollama_setting(svc, monkeypatch):
    """Thinking mode lives in the settings (config.ollama.think, default on), no longer in the widget's model menu."""
    monkeypatch.setattr(svc, "_check_auth", lambda k: None)
    c = TestClient(svc.app)
    assert c.get("/api/chat/config").json()["ollama"]["think"] is True
    r = c.put("/api/chat/config", json={"ollama": {"think": False}})
    assert r.status_code == 200 and r.json()["ollama"]["think"] is False
    assert svc._chat_out()["features"]["think"] is False
    assert json.loads(svc.CONFIG_FILE.read_text())["ollama"]["think"] is False
    svc._load_config()   # survives a restart
    assert svc._think_enabled() is False
    assert c.put("/api/chat/think", json={"think": True}).status_code in (404, 405)


def test_live_view_is_a_saved_ollama_setting(svc, monkeypatch):
    """Live view (steps / thinking / off) is a service setting (config.ollama.live), reported in features.live."""
    monkeypatch.setattr(svc, "_check_auth", lambda k: None)
    c = TestClient(svc.app)
    assert c.get("/api/chat/config").json()["ollama"]["live"] == "steps"
    assert svc._chat_out()["features"]["live"] == "steps"
    rev = svc.chat_state["rev"]
    assert c.put("/api/chat/config", json={"ollama": {"live": "thinking"}}).status_code == 200
    assert svc._chat_out()["features"]["live"] == "thinking" and svc.chat_state["rev"] > rev
    svc._load_config()
    assert svc.config["ollama"]["live"] == "thinking"
    assert c.put("/api/chat/config", json={"ollama": {"live": "loud"}}).status_code == 400
    assert svc.config["ollama"]["live"] == "thinking"


def test_clean_path_and_attachments(svc):
    b = svc.ollama_backend
    assert b.clean_path("reports/a b.md") == "reports/a b.md"
    for bad in ("", "/etc/passwd", "../x", "a/../b", "a\\b", "a\x00b", "x" * 600, "a/./b"):
        with pytest.raises(ValueError):
            b.clean_path(bad)
    out = b.clean_attachments([{"path": "uploads/1-a.png", "name": "a.png", "size": 3},
                               {"path": "reports/x"}, {"path": "../uploads/x"}, "x"])
    assert out == [{"path": "uploads/1-a.png", "name": "a.png", "size": 3}]


def test_run_sends_session_files_and_stores_session(svc, monkeypatch):
    svc.chat_state["ollama_session"] = {"id": "sess-1"}
    final = {"answer": "ok", "information": {"session": {"id": "sess-1", "expires_at": "2027-01-01"},
                                             "images": {"generated": ["images/a.png"]}}}
    seen = _run(svc, monkeypatch, lambda r: httpx.Response(200, json=final))
    body = json.loads(seen[0].content)
    assert body["rich_output"] is True and body["file_mode"] == "session" and body["session_id"] == "sess-1"
    meta = svc.chat_state["history"][-1]["meta"]
    assert meta["images"]["generated"] == ["images/a.png"] and meta["session_expires_at"] == "2027-01-01"
    svc.chat_state["ollama_session"] = None


async def _no_features():
    return []


def test_file_endpoint(svc, monkeypatch):
    svc.active_model = "ollama:qwen:35b"
    seen = mock(svc, monkeypatch, lambda r: httpx.Response(
        200, content=b"<svg/>", headers={"content-type": "image/svg+xml",
                                          "content-disposition": 'attachment; filename="a.svg"'}))
    c = TestClient(svc.app)
    svc.chat_state["ollama_session"] = {"id": "sess-1"}
    r = c.get("/api/chat/file", params={"path": "images/a.svg"})
    assert r.status_code == 200 and r.content == b"<svg/>"
    assert r.headers["x-content-type-options"] == "nosniff" and "attachment" in r.headers["content-disposition"]
    assert seen[0].url.params["session_id"] == "sess-1" and seen[0].url.params["path"] == "images/a.svg"
    assert c.get("/api/chat/file", params={"path": "../etc/passwd"}).status_code == 400
    svc.active_model = "sonnet"   # Claude: files of the Claude proxy's workspace — this proxy has none
    monkeypatch.setattr(svc, "_proxy_features", _no_features)
    assert c.get("/api/chat/file", params={"path": "a"}).status_code == 400
    svc.chat_state["ollama_session"] = None


def test_file_info_endpoint(svc, monkeypatch):
    svc.active_model = "ollama:qwen:35b"
    svc.chat_state["ollama_session"] = {"id": "sess-1"}

    def answer(r):
        if r.url.params["path"] == "gone.md":
            return httpx.Response(404, json={"error": "not found: gone.md", "code": "file_not_found"})
        return httpx.Response(200, json={"path": "a.md", "type": "file", "size": 3, "extra": 1})
    seen = mock(svc, monkeypatch, answer)
    c = TestClient(svc.app)
    r = c.get("/api/chat/file/info", params={"path": "a.md"})
    assert r.status_code == 200 and r.json() == {"path": "a.md", "type": "file", "size": 3}
    assert seen[0].url.path == "/file" and seen[0].url.params["info"] == "1"
    assert seen[0].url.params["session_id"] == "sess-1"
    assert c.get("/api/chat/file/info", params={"path": "gone.md"}).status_code == 404
    assert c.get("/api/chat/file/info", params={"path": "../x"}).status_code == 400
    svc.active_model = "sonnet"   # Claude: files of the Claude proxy's workspace — this proxy has none
    monkeypatch.setattr(svc, "_proxy_features", _no_features)
    assert c.get("/api/chat/file/info", params={"path": "a.md"}).status_code == 400
    svc.chat_state["ollama_session"] = None


def test_upload_creates_session_and_forwards(svc, monkeypatch):
    svc.active_model = "ollama:qwen:35b"
    calls = []

    def handler(r):
        calls.append((r.method, r.url.path, dict(r.url.params)))
        if r.url.path == "/sessions":
            return httpx.Response(200, json={"id": "new-sess", "expires_at": "x"})
        return httpx.Response(200, json={"path": "uploads/1-a.txt", "name": "a.txt", "size": 2})
    mock(svc, monkeypatch, handler)
    c = TestClient(svc.app)
    r = c.post("/api/chat/upload", params={"name": "../a.txt"}, content=b"hi")
    assert r.status_code == 200 and r.json()["path"] == "uploads/1-a.txt"
    assert calls[0][:2] == ("POST", "/sessions") and calls[1][2]["session_id"] == "new-sess"
    assert "/" not in calls[1][2]["name"]
    assert svc.chat_state["ollama_session"]["id"] == "new-sess"
    assert c.post("/api/chat/upload", content=b"").status_code in (400, 413)
    svc._chat_reset()
    assert svc.chat_state["ollama_session"] is None
    svc.active_model = "sonnet"


def test_attach_feature_flag(svc):
    svc.active_model = "ollama:x"
    assert svc._chat_out()["features"]["attach"] is True
    svc.active_model = "sonnet"
    assert svc._chat_out()["features"]["attach"] is False


def test_clean_location(svc):
    b = svc.ollama_backend
    assert b.clean_location({"latitude": 52.123456, "longitude": 13.4, "accuracy": 20, "timestamp": 1e12,
                             "x": 1}) == {"latitude": 52.12346, "longitude": 13.4, "accuracy": 20.0, "timestamp": 1e12}
    for bad in (None, "x", {"latitude": 99, "longitude": 1}, {"latitude": 1}, {"latitude": True, "longitude": 1}):
        assert b.clean_location(bad) is None


def test_location_goes_to_proxy_but_not_into_log(svc, monkeypatch):
    sid, session = svc._get_or_create(None)
    svc.chat_state["session_id"] = sid
    svc._chat_push({"role": "user", "text": "Wetter?"})
    svc.chat_state["pending"] = {"job_id": "j9", "started": 0}
    svc.jobs["j9"] = {"status": "pending", "response": None, "error": None, "session_id": sid,
                      "created_at": 0, "total_tokens": None}
    svc.active_model = "ollama:qwen:35b"
    seen = mock(svc, monkeypatch, lambda r: httpx.Response(200, json={"answer": "ok"}))
    asyncio.run(svc._run_ollama("j9", "Wetter?", session, sid, "", None, {"latitude": 1.0, "longitude": 2.0}))
    assert json.loads(seen[0].content)["location"] == {"latitude": 1.0, "longitude": 2.0}
    assert "latitude" not in json.dumps(svc.logs)
    svc.active_model = "sonnet"


def test_sessions_api(svc, monkeypatch):
    sid = "20261219-101010-abcdefghij"
    calls = []

    def handler(r):
        calls.append((r.method, r.url.path, r.content, r.url.query.decode()))
        return httpx.Response(200, json={"sessions": [{"id": sid}]} if r.method == "GET" else {"ok": True})
    mock(svc, monkeypatch, handler)
    svc.chat_state["ollama_session"] = {"id": sid}
    c = TestClient(svc.app)
    assert c.get("/api/chat/sessions").json()["current"] == sid
    assert c.get("/api/chat/sessions", params={"q": "  Wetter  heute "}).status_code == 200
    assert calls[-1][3] == "q=Wetter%20heute"
    assert c.patch(f"/api/chat/sessions/{sid}", json={"ttl_days": 14}).status_code == 200
    assert json.loads(calls[-1][2]) == {"ttl_days": 14}
    assert c.patch("/api/chat/sessions/not-an-id", json={"ttl_days": 1}).status_code == 400
    assert c.delete(f"/api/chat/sessions/{sid}").status_code == 200
    assert svc.chat_state["ollama_session"] is None
    svc.config["ollama"]["enabled"] = False
    assert c.get("/api/chat/sessions").status_code == 400


def test_delete_current_session(svc, monkeypatch):
    """DELETE /api/chat/session: archived Ollama folder first (gone already = fine), then the shared history."""
    sid = "20261219-101010-abcdefghij"
    status = {"code": 200}
    calls = []

    def handler(r):
        calls.append((r.method, r.url.path))
        return httpx.Response(status["code"], json={"ok": True} if status["code"] == 200 else {"error": "x"})
    mock(svc, monkeypatch, handler)
    c = TestClient(svc.app)

    # Claude / no folder yet: only the history is cleared, the archive is not called
    svc.chat_state["history"] = [{"role": "user", "text": "hi"}]
    out = c.delete("/api/chat/session").json()
    assert out["history"] == [] and calls == []

    svc.chat_state.update(history=[{"role": "user", "text": "hi"}], ollama_session={"id": sid})
    assert c.delete("/api/chat/session").status_code == 200
    assert calls == [("DELETE", f"/sessions/{sid}")]
    assert svc.chat_state["history"] == [] and svc.chat_state["ollama_session"] is None

    status["code"] = 404   # already deleted in the archive: still clears the conversation
    svc.chat_state.update(history=[{"role": "user", "text": "hi"}], ollama_session={"id": sid})
    assert c.delete("/api/chat/session").status_code == 200 and svc.chat_state["history"] == []

    status["code"] = 500   # archive fails: nothing is cleared (no half delete)
    svc.chat_state.update(history=[{"role": "user", "text": "hi"}], ollama_session={"id": sid})
    assert c.delete("/api/chat/session").status_code == 502
    assert svc.chat_state["history"] and svc.chat_state["ollama_session"] == {"id": sid}


def test_export_markdown(svc):
    svc._chat_push({"role": "user", "text": "Hallo"})
    svc._chat_push({"role": "assistant", "text": "Moin"})
    r = TestClient(svc.app).get("/api/chat/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert "Hallo" in r.text and "Moin" in r.text and r.text.startswith("# Kanban")


def test_message_stores_attachments_in_history(svc, monkeypatch):
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json={"answer": "ok"}))
    svc.active_model = "ollama:qwen:35b"
    c = TestClient(svc.app)
    r = c.post("/api/chat/message", json={"message": "Lies das", "attachments": [
        {"path": "uploads/1-a.pdf", "name": "a.pdf"}, {"path": "etc/passwd"}]})
    assert r.status_code == 200
    user = next(e for e in svc.chat_state["history"] if e["role"] == "user")
    assert user["attachments"] == [{"path": "uploads/1-a.pdf", "name": "a.pdf"}]
    svc.active_model = "sonnet"


def test_think_default_on_and_fallback_for_models_without_thinking(svc, monkeypatch):
    assert svc._think_enabled() is True
    bodies = []

    def handler(r):
        body = json.loads(r.content)
        bodies.append(body["think"])
        if body["think"]:
            return httpx.Response(400, json={"error": "\"qwen:35b\" does not support thinking"})
        return httpx.Response(200, json={"answer": "ok"})
    _run(svc, monkeypatch, handler)
    assert bodies == [True, False]
    assert svc.jobs["j1"]["status"] == "done" and "qwen:35b" in svc.no_think_models
    assert svc._chat_out()["features"]["think_ok"] is False
    svc.no_think_models.clear()


def test_env_defaults_for_timeout_and_tool_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_TIMEOUT", "600")
    monkeypatch.setenv("OLLAMA_MAX_TOOL_ROUNDS", "12")
    mod = _load("chatbot_ollama_env", SERVICE, {"CHATBOT_DATA_DIR": str(tmp_path), "CHATBOT_PROFILE": "kanban"})
    eff = mod._config_out()["ollama_effective"]
    assert eff == {"timeout": 600, "max_tool_rounds": 12}
    p = mod.ollama_backend.run_payload("q", "s", "m", [], mod._ollama_cfg())
    assert p["timeout"] == 600 and p["max_tool_rounds"] == 12
    c = TestClient(mod.app)
    # Einstellung hat Vorrang, leer = .env
    out = c.put("/api/chat/config", json={"ollama": {"timeout": 100, "max_tool_rounds": 3}}).json()
    assert out["ollama_effective"] == {"timeout": 100, "max_tool_rounds": 3}
    out = c.put("/api/chat/config", json={"ollama": {"timeout": None, "max_tool_rounds": None}}).json()
    assert out["ollama_effective"] == {"timeout": 600, "max_tool_rounds": 12}
    assert c.put("/api/chat/config", json={"ollama": {"max_tool_rounds": 0.5}}).status_code == 400
    assert c.put("/api/chat/config", json={"ollama": {"max_tool_rounds": 500}}).status_code == 400


def test_tool_budget_unset_by_default(svc):
    p = svc.ollama_backend.run_payload("q", "s", "m", [], svc._ollama_cfg())
    assert "max_tool_rounds" not in p and p["timeout"] == 300


def test_full_thinking_kept_in_history(svc, monkeypatch):
    long = "gedanke " * 10_000   # 80k Zeichen, mehr als das frühere Limit von 20k
    svc.config["ollama"]["think"] = True
    _run(svc, monkeypatch, lambda r: httpx.Response(200, json={"answer": "ok", "information": {"thinking": long}}))
    assert svc.chat_state["history"][-1]["meta"]["thinking"] == long


def test_load_session_builds_history(monkeypatch):
    import asyncio
    import main
    detail = {"id": "20260101-000000-abcdefghij", "expires_at": 123, "transcript": [
        {"ts": 1.0, "prompt": "Hallo", "answer": "Hi", "duration_ms": 5, "tool_calls": [{"name": "x"}]},
        {"ts": 2.0, "prompt": "[View: Area Board · Board free · URL https://x.example/todo/board/free]\n\nFehler?",
         "error": "kaputt"}]}

    async def fake(method, sid=None, body=None):
        return detail
    monkeypatch.setattr(main, "_sessions", fake)
    monkeypatch.setattr(main, "_sessions_ready", lambda: None)
    monkeypatch.setattr(main, "_check_auth", lambda k: None)
    monkeypatch.setattr(main, "active_model", "ollama:test")
    main._chat_reset()
    out = asyncio.run(main.load_session(detail["id"], None))
    roles = [e["role"] for e in out["history"]]
    assert roles == ["user", "assistant", "user", "error"]
    assert out["history"][1]["meta"]["tool_calls"] == [{"name": "x"}]
    assert main.chat_state["ollama_session"]["id"] == detail["id"]
    # the context line is not shown, but goes into the request history again
    assert out["history"][2]["text"] == "Fehler?"
    hist = main.ollama_backend.build_history(main.chat_state["history"])
    assert hist[-1]["content"].startswith("[View: Area Board") and hist[-1]["content"].endswith("\n\nFehler?")
    assert hist[0]["content"] == "Hallo"
    # the log is restored from the archive too
    assert [(l["request_message"], l["response"], l["error"]) for l in main.logs] == [("Hallo", "Hi", None), ("Fehler?", None, "kaputt")]
    assert main.logs[1]["request_context"].startswith("[View: Area Board") and main.logs[0]["raw"]["tool_calls"] == [{"name": "x"}]
    assert main.logs[0]["elapsed_ms"] == 5 and main.logs[0]["session_id"] == detail["id"]
    main._chat_reset()


# ── MCP servers + key name (settings form, GET /api/chat/mcp-info) ──────────────

def test_mcp_info_ollama_servers_and_key_name(svc, monkeypatch):
    def handler(r):
        assert r.url.path == "/mcp/tools"
        return httpx.Response(200, json={
            "tools": ["list_dir", "read_file", "kanban__list_boards", "kanban__get_card", "old__x"],
            "file_modes": ["session"], "key_name": "chatbot", "server": "mcp-workspace",
            "mcp_servers": [{"name": "kanban", "description": "Boards"}]})
    mock(svc, monkeypatch, handler)
    info = asyncio.run(svc._ollama_mcp_info())
    assert info["key_name"] == "chatbot"
    assert info["servers"] == [{"name": "mcp-workspace", "description": "", "tools": 2},
                               {"name": "kanban", "description": "Boards", "tools": 2},
                               {"name": "old", "description": "", "tools": 1}]
    assert "mcp-secret-key" not in json.dumps(info)


def test_mcp_info_ollama_older_proxy_and_errors(svc, monkeypatch):
    mock(svc, monkeypatch, lambda r: httpx.Response(200, json={"tools": ["list_dir"]}))
    info = asyncio.run(svc._ollama_mcp_info())
    assert info == {"key_name": None, "servers": [{"name": "mcp-workspace", "description": "", "tools": 1}]}
    mock(svc, monkeypatch, lambda r: httpx.Response(400, json={
        "error": "tools requested but no MCP access key is configured (MCP_ACCESS_KEY) or given ('mcp_key')"}))
    assert asyncio.run(svc._ollama_mcp_info())["note"] == svc._t("ollama_mcp_no_key")
    mock(svc, monkeypatch, lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")))
    assert asyncio.run(svc._ollama_mcp_info())["error"]
    svc.config["ollama"]["enabled"] = False
    assert asyncio.run(svc._ollama_mcp_info()) == {"servers": [], "key_name": None, "note": svc._t("ollama_off")}
