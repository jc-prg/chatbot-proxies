"""End-to-end: admin API creates keys, an MCP client uses them over Streamable HTTP, logs are checked."""

import json

import anyio
import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.admin_api import build_admin_app
from app.db import Database
from app.main import build_mcp_app
from app.mcp_app import McpService
from conftest import ADMIN_TOKEN, ServerThread


@pytest.fixture
def servers(settings):
    db = Database(settings.db_path)
    service = McpService(settings, db)
    with ServerThread(build_mcp_app(service)) as mcp_srv, ServerThread(build_admin_app(settings, db)) as admin_srv:
        yield mcp_srv.url, admin_srv.url


def admin(base, method, path, **kw):
    r = httpx.request(method, base + path, headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}, **kw)
    return r.status_code, r.json()


def create_key(base, **rights):
    status, data = admin(base, "POST", "/api/keys", json={"name": "k", "rights": rights})
    assert status == 201, data
    return data["key"]["id"], data["secret"]


async def _session(url, key, fn):
    async with httpx.AsyncClient(headers={"X-API-Key": key}, timeout=30) as hc:
        async with streamable_http_client(url + "/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await fn(s)


def run(url, key, fn):
    return anyio.run(_session, url, key, fn)


def test_admin_requires_token(servers):
    _, admin_url = servers
    assert httpx.get(admin_url + "/api/keys").status_code == 401
    assert httpx.get(admin_url + "/api/keys", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert httpx.get(admin_url + "/health").status_code == 200


def test_admin_validation(servers, project):
    _, admin_url = servers
    for bad in ("../etc", "missing", ".hidden", "proj/.git", "mcpk_test", "mcpk_new"):
        assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"folder": bad}})[0] == 400, bad
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"subdir": "proj"}})[0] == 400
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"tools": ["rm_rf"]}})[0] == 400
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"mode": "god"}})[0] == 400
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"file_mode": "both"}})[0] == 400
    status, dirs = admin(admin_url, "GET", "/api/dirs")
    # the picker shows neither dot folders nor default key folders
    assert status == 200 and dirs["dirs"] == ["proj"]
    assert admin(admin_url, "GET", "/api/dirs?path=mcpk_test")[0] == 404
    assert admin(admin_url, "GET", "/api/dirs?path=proj")[1]["dirs"] == ["empty", "sub"]
    # two keys can never share or nest folders
    create_key(admin_url, folder="proj/sub")
    for clash in ("proj", "proj/sub", "PROJ/sub"):
        assert admin(admin_url, "POST", "/api/keys", json={"name": "y", "rights": {"folder": clash}})[0] \
            in (400, 409), clash


def test_default_folder_is_created(servers, data_root):
    mcp_url, admin_url = servers
    status, data = admin(admin_url, "POST", "/api/keys", json={"name": "d", "rights": {"mode": "read_write"}})
    key = data["key"]
    assert key["folder"] == key["prefix"] and (data_root / key["folder"] / "workspace").is_dir()
    _, rotated = admin(admin_url, "POST", f"/api/keys/{key['id']}/rotate")
    assert rotated["key"]["folder"] == key["folder"] and rotated["key"]["prefix"] != key["prefix"]

    async def body(s):
        w = await s.call_tool("write_file", {"path": "a.txt", "content": "x"})
        return w, await s.call_tool("list_dir", {"path": "."})
    w, listing = run(mcp_url, rotated["secret"], body)
    assert not w.isError and (data_root / key["folder"] / "workspace" / "a.txt").read_text() == "x"
    # a session key gets no workspace/
    _, sk = admin(admin_url, "POST", "/api/keys", json={"name": "s", "rights": {"file_mode": "session"}})
    assert (data_root / sk["key"]["folder"]).is_dir() and not (data_root / sk["key"]["folder"] / "workspace").exists()
    # delete with its data: the default folder goes to .trash
    status, out = admin(admin_url, "DELETE", f"/api/keys/{key['id']}?delete_data=1")
    assert status == 200 and out["trash"].startswith(".trash/" + key["folder"] + "-")
    assert not (data_root / key["folder"]).exists() and (data_root / out["trash"] / "workspace" / "a.txt").exists()


def test_copy_of_a_key(servers, data_root):
    mcp_url, admin_url = servers
    rights = {"mode": "read_write", "run_code": True, "skills": ["a"], "file_mode": "session"}
    _, src = admin(admin_url, "POST", "/api/keys", json={"name": "src", "description": "d", "rights": rights})
    src_dir = data_root / src["key"]["folder"]
    (src_dir / "CLAUDE.md").write_text("be brief")
    (src_dir / ".skills" / "brief" / "scripts").mkdir(parents=True)
    (src_dir / ".skills" / "brief" / "SKILL.md").write_text("---\ndescription: d\n---\nbody")
    (src_dir / ".skills" / "brief" / "scripts" / "run.py").write_text("print(1)")
    (src_dir / ".skills" / "brief" / "link").symlink_to(src_dir / "CLAUDE.md")
    status, cp = admin(admin_url, "POST", "/api/keys", json={"name": "src (copy)", "rights": src["key"]["rights"],
                                                           "copy_of": src["key"]["id"]})
    assert status == 201 and cp["copied_context"] == ["CLAUDE.md"] and cp["secret"] != src["secret"]
    new_dir = data_root / cp["key"]["folder"]
    assert cp["key"]["folder"] != src["key"]["folder"] and (new_dir / "CLAUDE.md").read_text() == "be brief"
    assert cp["copied_skills"] == ["brief"]
    assert (new_dir / ".skills" / "brief" / "scripts" / "run.py").read_text() == "print(1)"
    assert not (new_dir / ".skills" / "brief" / "link").exists()          # symlinks are not copied
    assert (src_dir / ".skills" / "brief" / "SKILL.md").exists()          # the source keeps its skills
    assert cp["key"]["rights"]["skills"] == ["a"] and cp["key"]["rights"]["file_mode"] == "session"
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "copy_of": 99999})[0] == 404
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "copy_of": "1"})[0] == 400


def test_model_right(servers):
    """The "models" right: validated on create/update, answered by GET /models on the MCP port, logged."""
    mcp_url, admin_url = servers
    assert admin(admin_url, "POST", "/api/keys", json={"name": "k", "rights": {"models": ["bad model!"]}})[0] == 400
    assert admin(admin_url, "POST", "/api/keys", json={"name": "k", "rights": {"models": 5}})[0] == 400
    key_id, secret = create_key(admin_url, models=["m1", "qwen4:35b-a3b", "m1"])
    r = httpx.get(mcp_url + "/models", headers={"X-API-Key": secret})
    assert r.status_code == 200 and r.json()["models"] == ["m1", "qwen4:35b-a3b"]   # duplicates removed
    _, plain = create_key(admin_url)                       # without the right: all models
    assert httpx.get(mcp_url + "/models", headers={"X-API-Key": plain}).json()["models"] is None
    _, none = create_key(admin_url, models=[])             # an empty list: no models
    assert httpx.get(mcp_url + "/models", headers={"X-API-Key": none}).json()["models"] == []
    assert httpx.get(mcp_url + "/models").status_code == 401            # unauthenticated
    _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}")
    assert any(l["event"] == "models" and l["status"] == "ok" for l in logs["logs"])
    admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"rights": {"models": ["m2"]}})
    assert httpx.get(mcp_url + "/models", headers={"X-API-Key": secret}).json()["models"] == ["m2"]
    admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"rights": {"models": None}})
    assert httpx.get(mcp_url + "/models", headers={"X-API-Key": secret}).json()["models"] is None


def test_unauthenticated_is_rejected_and_logged(servers):
    mcp_url, admin_url = servers
    r = httpx.post(mcp_url + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                   headers={"X-API-Key": "mcpk_wrong", "Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    _, logs = admin(admin_url, "GET", "/api/logs?key_id=none")
    assert logs["logs"][0]["event"] == "auth" and logs["logs"][0]["status"] == "denied"


def test_read_only_key(servers, project):
    mcp_url, admin_url = servers
    key_id, secret = create_key(admin_url, mode="read_only", folder="proj")

    async def body(s):
        tools = [t.name for t in (await s.list_tools()).tools]
        listing = await s.call_tool("list_dir", {"path": "."})
        read = await s.call_tool("read_file", {"path": "hello.txt"})
        write = await s.call_tool("write_file", {"path": "x.txt", "content": "x"})
        env = await s.call_tool("read_file", {"path": ".env"})
        trav = await s.call_tool("read_file", {"path": "../outside.txt"})
        return tools, listing, read, write, env, trav

    tools, listing, read, write, env, trav = run(mcp_url, secret, body)
    assert "read_file" in tools and "write_file" not in tools and "delete_dir" not in tools
    names = [e["path"] for e in json.loads(listing.content[0].text)["entries"]]
    assert ".env" not in names and "hello.txt" in names
    assert not read.isError and read.content[1].text == "hello world\n"
    assert write.isError and "not permitted" in write.content[0].text
    assert env.isError and "not found" in env.content[0].text
    assert trav.isError
    assert not (project / "x.txt").exists()

    _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}&event=tool")
    by_tool = {(l["tool"], l["status"]) for l in logs["logs"]}
    assert ("write_file", "denied") in by_tool and ("read_file", "ok") in by_tool
    _, failed = admin(admin_url, "GET", f"/api/logs?key_id={key_id}&status=failed")
    assert failed["total"] == 3
    _, keys = admin(admin_url, "GET", "/api/keys")
    assert keys["keys"][0]["last_used_at"] is not None


def test_write_key_confined_to_its_folder(servers, project):
    mcp_url, admin_url = servers
    _, secret = create_key(admin_url, mode="read_write", folder="proj/sub", tools=["list_dir", "write_file"])

    async def body(s):
        tools = [t.name for t in (await s.list_tools()).tools]
        w = await s.call_tool("write_file", {"path": "made.txt", "content": "hi"})
        d = await s.call_tool("delete_file", {"path": "inner.txt"})
        bad = await s.call_tool("write_file", {"path": "x.txt"})  # missing content
        return tools, w, d, bad

    tools, w, d, bad = run(mcp_url, secret, body)
    assert tools == ["list_dir", "write_file"]
    assert not w.isError and (project / "sub" / "made.txt").read_text() == "hi"
    assert d.isError and (project / "sub" / "inner.txt").exists()
    assert bad.isError and "invalid arguments" in bad.content[0].text


def test_server_read_only_mode_wins(servers, settings, workspace):
    mcp_url, admin_url = servers
    _, secret = create_key(admin_url, mode="read_write")
    settings.server_mode = "read_only"

    async def body(s):
        return [t.name for t in (await s.list_tools()).tools]

    assert "write_file" not in run(mcp_url, secret, body)


def test_disabled_and_rotated_keys(servers):
    mcp_url, admin_url = servers
    key_id, secret = create_key(admin_url)
    headers = {"X-API-Key": secret, "Accept": "application/json, text/event-stream"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 200
    admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"enabled": False})
    assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 401
    admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"enabled": True})
    _, rotated = admin(admin_url, "POST", f"/api/keys/{key_id}/rotate")
    assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 401
    headers["X-API-Key"] = rotated["secret"]
    assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 200
    admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"expires_at": "2000-01-01T00:00:00"})
    assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 401


def test_test_session(settings, workspace):
    settings.test_session_secret = "s" * 32
    db = Database(settings.db_path)
    with ServerThread(build_mcp_app(McpService(settings, db))) as mcp_srv, \
            ServerThread(build_admin_app(settings, db)) as admin_srv:
        mcp_url, admin_url = mcp_srv.url, admin_srv.url
        key_id, _ = create_key(admin_url, mode="read_only", tools=["list_dir"])
        status, data = admin(admin_url, "POST", f"/api/keys/{key_id}/test-session")
        assert status == 200 and data["token"].startswith("mcpt_") and data["key"]["id"] == key_id
        assert "secret" not in data and data["proxy_port"] == settings.proxy_published_port
        token = data["token"]

        async def body(s):
            return [t.name for t in (await s.list_tools()).tools]
        assert run(mcp_url, token, body) == ["list_dir"]          # the key's rights
        _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}")
        assert logs["logs"][0]["key_prefix"].endswith("(test session)")

        headers = {"X-API-Key": token, "Accept": "application/json, text/event-stream"}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "t", "version": "1"}}}
        forged = token[:-3] + ("AAA" if not token.endswith("AAA") else "BBB")
        assert httpx.post(mcp_url + "/mcp", json=init, headers={**headers, "X-API-Key": forged}).status_code == 401
        admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"enabled": False})
        assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 401
        assert admin(admin_url, "POST", f"/api/keys/{key_id}/test-session")[0] == 409
        admin(admin_url, "PATCH", f"/api/keys/{key_id}", json={"enabled": True})
        assert httpx.post(mcp_url + "/mcp", json=init, headers=headers).status_code == 200
        admin(admin_url, "POST", f"/api/keys/{key_id}/rotate")              # rotating ends the session
        r = httpx.post(mcp_url + "/mcp", json=init, headers=headers)
        assert r.status_code == 401 and r.json()["code"] == "test_session_revoked"
        assert admin(admin_url, "POST", "/api/keys/999/test-session")[0] == 404


def test_test_session_disabled_without_secret(servers):
    _, admin_url = servers
    key_id, _ = create_key(admin_url)
    status, data = admin(admin_url, "POST", f"/api/keys/{key_id}/test-session")
    assert status == 409 and "TEST_SESSION_SECRET" in data["error"]


def test_admin_folders(servers, data_root):
    workspace = data_root
    _, admin_url = servers
    assert admin(admin_url, "POST", "/api/dirs", json={"path": "newtop"})[0] == 201
    assert (workspace / "newtop").is_dir()
    assert admin(admin_url, "POST", "/api/dirs", json={"path": "newtop/child"})[0] == 201
    status, data = admin(admin_url, "POST", "/api/dirs", json={"path": "newtop/child/deep"})
    assert status == 400 and "first level" in data["error"]
    assert admin(admin_url, "POST", "/api/dirs", json={"path": "newtop"})[0] == 409
    for bad in (".hidden", "a:b", "../x", "", ".git/x", "missing/x", "mcpk_abc", ".shared/x"):
        assert admin(admin_url, "POST", "/api/dirs", json={"path": bad})[0] in (400, 404), bad
    status, listing = admin(admin_url, "GET", "/api/dirs?path=newtop")
    assert listing["entries"] == [{"name": "child", "empty": True}] and listing["can_create"] is True
    assert admin(admin_url, "GET", "/api/dirs?path=newtop/child")[1]["can_create"] is False
    # only empty folders, never a key's folder
    status, data = admin(admin_url, "DELETE", "/api/dirs?path=newtop")
    assert status == 409 and "not empty" in data["error"]
    create_key(admin_url, folder="newtop/child")
    status, data = admin(admin_url, "DELETE", "/api/dirs?path=newtop/child")
    assert status == 409 and "folder of key" in data["error"]
    assert admin(admin_url, "DELETE", "/api/dirs?path=mcpk_test")[0] == 409
    (workspace / "other").mkdir()
    (workspace / "other" / ".DS_Store").write_text("x")      # hidden content counts
    assert admin(admin_url, "DELETE", "/api/dirs?path=other")[0] == 409
    (workspace / "other" / ".DS_Store").unlink()
    assert admin(admin_url, "DELETE", "/api/dirs?path=other")[0] == 200 and not (workspace / "other").exists()
    assert admin(admin_url, "DELETE", "/api/dirs?path=other")[0] == 404
    assert admin(admin_url, "DELETE", "/api/dirs?path=")[0] == 400


def test_frontend_is_revalidated(servers):
    _, admin_url = servers
    for path in ("/", "/static/app.js"):
        r = httpx.get(admin_url + path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    # static files answer a revalidation with 304 (index.html is small and always sent in full)
    r = httpx.get(admin_url + "/static/app.js")
    assert httpx.get(admin_url + "/static/app.js", headers={"If-None-Match": r.headers["etag"]}).status_code == 304


def test_login_dialog_shows_version(servers):
    """The login dialog reads the version from /health of the admin port, which needs no admin token."""
    from app import __version__
    _, admin_url = servers
    r = httpx.get(admin_url + "/health")
    assert r.status_code == 200 and r.json() == {"status": "ok", "version": __version__}
    page = httpx.get(admin_url + "/").text
    assert 'id="login-version"' in page and 'id="login-status"' in page


def test_admin_overview(settings):
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    seen = []

    async def status(request: Request):
        seen.append(request.headers.get("x-api-key"))
        if request.headers.get("x-api-key") != "pk":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"proxy": {"busy": False}, "ollama": {"ok": True, "version": "0.40.22", "models": []},
                             "image_ollama": {"ok": False, "error": "ollama_unreachable"}})

    db = Database(settings.db_path)
    with ServerThread(build_admin_app(settings, db)) as admin_srv:
        create_key(admin_srv.url)
        status_code, d = admin(admin_srv.url, "GET", "/api/overview")
        assert status_code == 200 and d["mcp"]["keys"] == 1 and d["mcp"]["keys_active"] == 1
        assert d["proxy"] == {"configured": False} and d["runner"] == {"configured": False}
        a = d["areas"]
        assert a["keys"]["total"] == 1 and a["keys"]["active"] == 1 and a["keys"]["sessions"] == 0
        assert a["servers"] == {"total": 0, "enabled": 0, "keys_using": 0}
        assert a["sessions"]["active"] == 0 and a["sessions"]["turns"] == 0 and a["sessions"]["ttl_days"] == 7
        assert a["logs"]["total"] >= 0 and set(a["logs"]) >= {"ok", "denied", "error", "auth_failed", "last_ts"}
    with ServerThread(Starlette(routes=[Route("/status", status)])) as proxy_srv:
        settings.proxy_url, settings.proxy_api_key = proxy_srv.url, "pk"
        with ServerThread(build_admin_app(settings, db)) as admin_srv:
            d = admin(admin_srv.url, "GET", "/api/overview")[1]
            assert d["proxy"]["ok"] and d["proxy"]["ollama"]["version"] == "0.40.22"
            assert d["proxy"]["image_ollama"]["ok"] is False and seen == ["pk"]
            settings.proxy_api_key = "wrong"
            assert admin(admin_srv.url, "GET", "/api/overview")[1]["proxy"]["message"] == "the proxy rejected OLLAMA_PROXY_API_KEY"
        settings.proxy_url = "http://127.0.0.1:9"
        with ServerThread(build_admin_app(settings, db)) as admin_srv:
            p = admin(admin_srv.url, "GET", "/api/overview")[1]["proxy"]
            assert p["ok"] is False and p["message"].startswith("not reachable")


def test_ollama_models_endpoint(settings):
    """GET /api/ollama-models: the installed chat models for the key editor's model list, via the proxy."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def status(request: Request):
        if request.headers.get("x-api-key") != "pk":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"proxy": {"default_model": "m1", "busy": False},
                             "ollama": {"url": "http://ollama", "ok": True, "version": "0.99.1",
                                        "models": [{"name": "m1", "size": 2000, "family": "qwen",
                                                    "parameter_size": "35B", "loaded": None},
                                                   {"name": "m2", "loaded": None}]},
                             "image_ollama": {"configured": False}})

    db = Database(settings.db_path)
    with ServerThread(build_admin_app(settings, db)) as admin_srv:
        assert httpx.get(admin_srv.url + "/api/ollama-models").status_code == 401
        status_code, d = admin(admin_srv.url, "GET", "/api/ollama-models")
        assert status_code == 200 and d == {"ok": False, "default_model": None, "models": [],
                                            "message": "the proxy is not configured (MCP_OLLAMA_PROXY_URL)"}
    with ServerThread(Starlette(routes=[Route("/status", status)])) as proxy_srv:
        settings.proxy_url, settings.proxy_api_key = proxy_srv.url, "pk"
        with ServerThread(build_admin_app(settings, db)) as admin_srv:
            status_code, d = admin(admin_srv.url, "GET", "/api/ollama-models")
            assert status_code == 200 and d["ok"] is True and d["default_model"] == "m1" and d["message"] is None
            assert d["models"][0] == {"name": "m1", "size": 2000, "family": "qwen", "parameter_size": "35B"}
            assert [m["name"] for m in d["models"]] == ["m1", "m2"]
            settings.proxy_api_key = "wrong"
            assert admin(admin_srv.url, "GET", "/api/ollama-models")[1]["message"] == "the proxy rejected OLLAMA_PROXY_API_KEY"
