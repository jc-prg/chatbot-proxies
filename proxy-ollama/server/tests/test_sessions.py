"""Session directories: resolver rules, the session API on the MCP port, session mode of the tools, cleanup,
admin endpoints."""

import json
import os
import stat
import time

import anyio
import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import sessions, tools_exec
from app.admin_api import build_admin_app
from app.db import Database
from app.keys import RightsError, normalize_rights
from app.main import build_mcp_app
from app.mcp_app import McpService
from app.paths import Denied, NotFound, Resolver
from conftest import ADMIN_TOKEN, ServerThread, make_kc

EXCL = [".env", ".git", ".claude"]


# ---------------------------------------------------------------------------- resolver


def test_sessions_hidden_at_workspace_root(workspace):
    (workspace / "sessions" / "x").mkdir(parents=True)
    (workspace / "sub" / "sessions").mkdir()
    r = Resolver(workspace, "", EXCL)
    for rel in ("sessions", "Sessions/x", "./sessions/x"):
        with pytest.raises(NotFound):
            r.resolve(rel)
    assert not r.visible("sessions", r.root) and not r.visible("SESSIONS")
    # a folder with that name further down is an ordinary folder
    assert r.resolve("sub/sessions").is_dir()
    assert r.visible("sessions", workspace / "sub")
    sub = Resolver(workspace, "sub", EXCL)
    assert sub.visible("sessions") and sub.resolve("sessions").is_dir()


def test_subdir_in_sessions_needs_session_flag(workspace):
    (workspace / "sessions" / "a" / "files").mkdir(parents=True)
    with pytest.raises(Denied):
        Resolver(workspace, "sessions/a/files", EXCL)
    with pytest.raises(Denied):
        Resolver(workspace, "sub", EXCL, session=True)
    assert Resolver(workspace, "sessions/a/files", EXCL, session=True).root.name == "files"
    with pytest.raises(RightsError):
        normalize_rights({"subdir": "sessions/a"})


def test_symlink_into_sessions_is_refused(workspace):
    (workspace / "sessions" / "a").mkdir(parents=True)
    os.symlink(workspace / "sessions" / "a", workspace / "link")
    with pytest.raises(Denied):
        Resolver(workspace, "", EXCL).resolve("link")
    with pytest.raises(NotFound):
        Resolver(workspace, "", EXCL, follow_symlinks=True).resolve("link")


def test_file_modes_right():
    assert normalize_rights({})["file_modes"] == ["directory"]
    assert normalize_rights({"file_modes": ["session", "directory"]})["file_modes"] == ["directory", "session"]
    for bad in ([], ["folder"], "nope"):
        with pytest.raises(RightsError):
            normalize_rights({"file_modes": bad})


def test_session_ttl_right(settings):
    assert normalize_rights({})["session_ttl_days"] is None
    assert normalize_rights({"session_ttl_days": 14})["session_ttl_days"] == 14
    assert normalize_rights({"session_ttl_days": ""})["session_ttl_days"] is None
    for bad in (0, 31, "7", True, 2.5):
        with pytest.raises(RightsError):
            normalize_rights({"session_ttl_days": bad})
    db = Database(settings.db_path)
    own = make_kc(settings, file_modes=["session"], session_ttl_days=21)
    row = sessions.create(db, settings, own)
    assert abs(row["expires_at"] - row["created_at"] - 21 * 86400) < 5
    row = sessions.create(db, settings, own, ttl_days=2)          # the request wins
    assert abs(row["expires_at"] - row["created_at"] - 2 * 86400) < 5
    default = make_kc(settings, file_modes=["session"])
    row = sessions.create(db, settings, default)
    assert abs(row["expires_at"] - row["created_at"] - settings.session_ttl_days * 86400) < 5


def test_runner_grant_in_session_mode(settings):
    kc = make_kc(settings, mode="read_write", run_code=True, run_workspace=True,
                 file_modes=["directory", "session"])
    grant = tools_exec.workspace_grant(kc)
    assert grant["subdir"] == "" and grant["hide"] == ["sessions"]
    kc.session_id = "20261218-120000-abcdefghij"
    grant = tools_exec.workspace_grant(kc)
    assert grant["subdir"] == "sessions/20261218-120000-abcdefghij/files" and "hide" not in grant
    only = make_kc(settings, run_code=True, run_workspace=True, file_modes=["session"])
    assert tools_exec.workspace_grant(only) is None
    sub = make_kc(settings, subdir="sub", run_code=True, run_workspace=True)
    assert "hide" not in tools_exec.workspace_grant(sub)


# ---------------------------------------------------------------------------- module


def test_create_append_purge(settings):
    db = Database(settings.db_path)
    kc = make_kc(settings, file_modes=["session"])
    row = sessions.create(db, settings, kc, ttl_days=3, title="  Hello\n world ")
    assert sessions.valid_id(row["id"]) and row["title"] == "Hello world"
    assert 3 * 86400 - 5 < row["expires_at"] - row["created_at"] <= 3 * 86400
    d = settings.workspace / "sessions" / row["id"]
    assert stat.S_IMODE((settings.workspace / "sessions").stat().st_mode) == 0o700
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and (d / "files").is_dir()
    sessions.append_turn(db, settings, row["id"], sessions.clean_turn({"prompt": "hi", "answer": "ho"}))
    assert sessions.read_transcript(settings, row["id"])[0]["answer"] == "ho"
    assert db.get_session(row["id"])["turns"] == 1
    settings.session_transcript_max_bytes = 50
    with pytest.raises(sessions.TooLarge):
        sessions.append_turn(db, settings, row["id"], {"prompt": "x" * 100})
    with pytest.raises(Exception):
        sessions.create(db, settings, kc, ttl_days=31)
    with pytest.raises(Exception):
        sessions.create(db, settings, make_kc(settings), ttl_days=1)     # directory-only key

    # expired sessions and old orphans are removed, a fresh orphan is kept
    db.update_session(row["id"], expires_at=time.time() - 1)
    old = settings.workspace / "sessions" / "20200101-000000-aaaaaaaaaa"
    old.mkdir()
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    fresh = settings.workspace / "sessions" / "20200101-000000-bbbbbbbbbb"
    fresh.mkdir()
    other = settings.workspace / "sessions" / "keep-me"
    other.mkdir()
    assert sessions.purge_expired(db, settings) == 2
    assert not d.exists() and not old.exists() and fresh.exists() and other.exists()
    assert db.get_session(row["id"]) is None


# ---------------------------------------------------------------------------- HTTP


@pytest.fixture
def servers(settings):
    db = Database(settings.db_path)
    service = McpService(settings, db)
    with ServerThread(build_mcp_app(service)) as mcp_srv, ServerThread(build_admin_app(settings, db)) as admin_srv:
        yield mcp_srv.url, admin_srv.url


def admin(base, method, path, **kw):
    r = httpx.request(method, base + path, headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}, **kw)
    return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else r)


def create_key(base, **rights):
    status, data = admin(base, "POST", "/api/keys", json={"name": "k", "rights": rights})
    assert status == 201, data
    return data["key"]["id"], data["secret"]


def api(base, key, method, path, **kw):
    r = httpx.request(method, base + path, headers={"X-API-Key": key}, **kw)
    return r.status_code, r.json()


def run(url, key, fn, session_id=None):
    async def go():
        headers = {"X-API-Key": key}
        if session_id:
            headers["X-MCP-Session"] = session_id
        async with httpx.AsyncClient(headers=headers, timeout=30) as hc:
            async with streamable_http_client(url + "/mcp", http_client=hc) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return await fn(s)
    return anyio.run(go)


def test_session_mode_end_to_end(servers, workspace):
    mcp_url, admin_url = servers
    key_id, secret = create_key(admin_url, mode="read_write", file_modes=["directory", "session"])
    _, other = create_key(admin_url, mode="read_write", file_modes=["session"])
    _, dir_only = create_key(admin_url, mode="read_write")
    _, long_ttl = create_key(admin_url, file_modes=["session"], session_ttl_days=30)
    assert api(mcp_url, long_ttl, "GET", "/sessions/info")[1]["ttl_days"] == 30
    assert api(mcp_url, long_ttl, "POST", "/sessions")[1]["expires_at"] > time.time() + 29.9 * 86400

    info = api(mcp_url, dir_only, "GET", "/sessions/info")[1]
    assert info["file_modes"] == ["directory"]
    assert info["server"] == "mcp-workspace" and info["mcp_servers"] == [] and isinstance(info["key_name"], str)
    assert api(mcp_url, secret, "GET", "/sessions/info")[1]["file_modes"] == ["directory", "session"]
    status, s = api(mcp_url, secret, "POST", "/sessions", json={"ttl_days": 2, "title": "Report"})
    assert status == 201
    sid = s["id"]

    async def write(sess):
        w = await sess.call_tool("write_file", {"path": "a.txt", "content": "in session"})
        listing = await sess.call_tool("list_dir", {"path": "."})
        return w, listing

    w, listing = run(mcp_url, secret, write, sid)
    assert not w.isError
    assert (workspace / "sessions" / sid / "files" / "a.txt").read_text() == "in session"
    assert [e["path"] for e in json.loads(listing.content[0].text)["entries"]] == ["a.txt"]

    # directory mode of the same key: the session directories do not exist
    async def root(sess):
        listing = await sess.call_tool("list_dir", {"path": "."})
        read = await sess.call_tool("read_file", {"path": f"sessions/{sid}/files/a.txt"})
        return listing, read

    listing, read = run(mcp_url, secret, root)
    assert "sessions" not in [e["path"] for e in json.loads(listing.content[0].text)["entries"]]
    assert read.isError and "not found" in read.content[0].text

    # another key: the session does not exist for it; a directory-only key may not use sessions
    headers = {"X-MCP-Session": sid, "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    r = httpx.post(mcp_url + "/mcp", json=body, headers={**headers, "X-API-Key": other})
    assert r.status_code == 404 and r.json()["code"] == "session_not_found"
    r = httpx.post(mcp_url + "/mcp", json=body, headers={**headers, "X-API-Key": dir_only})
    assert r.status_code == 403
    assert api(mcp_url, other, "GET", f"/sessions/{sid}")[0] == 404
    assert api(mcp_url, dir_only, "POST", "/sessions")[0] == 403

    # a session-only key without a session: file tools are refused
    async def no_session(sess):
        return await sess.call_tool("list_dir", {"path": "."})

    res = run(mcp_url, other, no_session)
    assert res.isError and "session mode" in res.content[0].text

    # turns, details, listing, update
    assert api(mcp_url, secret, "POST", f"/sessions/{sid}/turns", json={"prompt": "q", "answer": "a"})[0] == 200
    assert api(mcp_url, secret, "POST", f"/sessions/{sid}/turns", json={"answer": "a"})[0] == 400
    assert api(mcp_url, secret, "POST", f"/sessions/{sid}/turns", json={"prompt": "q", "evil": 1})[0] == 400
    status, det = api(mcp_url, secret, "GET", f"/sessions/{sid}")
    assert status == 200 and det["turns"] == 1 and det["transcript"][0]["prompt"] == "q"
    assert det["files"][0]["path"] == "a.txt"
    status, lst = api(mcp_url, secret, "GET", "/sessions")
    assert [x["id"] for x in lst["sessions"]] == [sid]
    # search: title, id and conversation, only the key's own sessions
    status, found = api(mcp_url, secret, "GET", "/sessions?q=REPORT")
    assert [x["id"] for x in found["sessions"]] == [sid] and found["sessions"][0]["matches"][0]["where"] == "title"
    status, found = api(mcp_url, secret, "POST", f"/sessions/{sid}/turns",
                        json={"prompt": "p", "answer": {"text": "The quarterly Budget figures"}})
    status, found = api(mcp_url, secret, "GET", "/sessions?q=budget%20fig")
    m = found["sessions"][0]["matches"][0]
    assert m["where"] == "answer" and "Budget figures" in m["snippet"] and m["turn"] == 1
    assert api(mcp_url, secret, "GET", "/sessions?q=nothing-like-this")[1]["sessions"] == []
    assert api(mcp_url, other, "GET", "/sessions?q=budget")[1]["sessions"] == []
    status, upd = api(mcp_url, secret, "PATCH", f"/sessions/{sid}", json={"ttl_days": 30})
    assert status == 200 and upd["expires_at"] > time.time() + 29 * 86400
    assert api(mcp_url, secret, "PATCH", f"/sessions/{sid}", json={"ttl_days": 0})[0] == 400

    # log entries carry the session
    _, logs = admin(admin_url, "GET", f"/api/logs?session_id={sid}")
    assert {l["tool"] for l in logs["logs"]} >= {"write_file", "list_dir"}

    # admin archive
    status, lst = admin(admin_url, "GET", f"/api/sessions?key_id={key_id}")
    assert status == 200 and lst["sessions"][0]["id"] == sid and lst["sessions"][0]["key_deleted"] is False
    status, det = admin(admin_url, "GET", f"/api/sessions/{sid}")
    assert det["transcript"][0]["answer"] == "a" and det["files"][0]["path"] == "a.txt"
    status, f = admin(admin_url, "GET", f"/api/sessions/{sid}/file?path=a.txt")
    assert status == 200 and f.text == "in session" and "attachment" in f.headers["content-disposition"]
    assert admin(admin_url, "GET", f"/api/sessions/{sid}/file?path=../transcript.jsonl")[0] == 404
    assert admin(admin_url, "PATCH", f"/api/sessions/{sid}", json={"ttl_days": 1, "title": "New"})[1]["title"] == "New"
    assert admin(admin_url, "PATCH", f"/api/sessions/{sid}", json={"ttl_days": 31})[0] == 400
    assert admin(admin_url, "DELETE", f"/api/sessions/{sid}")[0] == 200
    assert not (workspace / "sessions" / sid).exists()
    assert api(mcp_url, secret, "GET", f"/sessions/{sid}")[0] == 404


def test_admin_folders_hide_sessions(servers, workspace):
    _, admin_url = servers
    (workspace / "sessions").mkdir(exist_ok=True)
    status, dirs = admin(admin_url, "GET", "/api/dirs")
    assert status == 200 and "sessions" not in dirs["dirs"]
    assert admin(admin_url, "GET", "/api/dirs?path=sessions")[0] == 404
    assert admin(admin_url, "POST", "/api/dirs", json={"path": "sessions/x"})[0] == 400
    assert admin(admin_url, "DELETE", "/api/dirs?path=sessions")[0] == 404
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"subdir": "sessions"}})[0] == 400
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"file_modes": []}})[0] == 400
    assert admin(admin_url, "POST", "/api/keys", json={"name": "x", "rights": {"session_ttl_days": 31}})[0] == 400
