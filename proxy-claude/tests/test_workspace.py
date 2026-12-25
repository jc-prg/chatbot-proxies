"""Chat workspaces of the socket proxy (uploads, /file, DELETE /workspace, /run → MCP server "chat_workspace") and the
workspace MCP server itself (workspace_mcp.py: stays inside its directory)."""

import base64
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parents[1]
WS = "a" * 32


def _load(name, file, env, monkeypatch):
    for k in list(os.environ):
        if k.startswith("CLAUDE_"):
            monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def proxy(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    mod = _load("socket_proxy_ws", "socket_proxy.py", {
        "CLAUDE_SOCKET_WORKDIR": str(work), "CLAUDE_BIN": "/bin/false",
        "CLAUDE_SOCKET_WORKSPACE_DIR": str(tmp_path / "ws"), "CLAUDE_SOCKET_UPLOAD_MAX_BYTES": "1000"}, monkeypatch)
    return mod


@pytest.fixture()
def server(proxy, tmp_path):
    sock = str(tmp_path / "p.sock")
    srv = proxy.UnixSocketHttpServer(sock, proxy.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = httpx.Client(transport=httpx.HTTPTransport(uds=sock), base_url="http://proxy")
    yield proxy, client
    client.close()
    srv.shutdown()
    srv.server_close()


def test_feature_and_settings(proxy, tmp_path):
    assert "workspace" in proxy.FEATURES
    assert proxy.WORKSPACE_DIR == str(tmp_path / "ws") and proxy.UPLOAD_MAX == 1000


@pytest.mark.parametrize("bad", [None, "", "../x", "A" * 32, "a" * 31, "a" * 33, "g" * 32, "a" * 31 + "/"])
def test_workspace_id_checked(proxy, bad):
    assert proxy.workspace_path(bad) is None
    with pytest.raises(ValueError):
        proxy.delete_workspace(bad)


def test_upload_file_and_delete(server, tmp_path):
    proxy, c = server
    r = c.post("/upload", params={"workspace": WS, "name": "../Notes .txt"}, content=b"hello")
    assert r.status_code == 200
    d = r.json()
    assert d["path"].startswith("uploads/") and d["path"].endswith("-_Notes .txt") and d["size"] == 5
    root = tmp_path / "ws" / WS
    assert (root / d["path"]).read_bytes() == b"hello"
    assert oct(os.stat(root).st_mode & 0o777) == "0o700"

    info = c.get("/file", params={"workspace": WS, "path": d["path"], "info": "1"})
    assert info.status_code == 200 and info.json()["size"] == 5
    f = c.get("/file", params={"workspace": WS, "path": d["path"]})
    assert f.content == b"hello" and f.headers["content-type"] == "text/plain"
    assert 'filename="_Notes .txt"' in f.headers["content-disposition"]   # without the upload time stamp

    assert c.delete("/workspace", params={"workspace": WS}).json() == {"deleted": True}
    assert not root.exists()
    assert c.delete("/workspace", params={"workspace": WS}).json() == {"deleted": False}
    assert c.get("/file", params={"workspace": WS, "path": d["path"]}).status_code == 404


def test_upload_limits(server):
    _, c = server
    assert c.post("/upload", params={"workspace": WS}, content=b"").status_code == 400
    assert c.post("/upload", params={"workspace": WS}, content=b"x" * 1001).status_code == 413
    assert c.post("/upload", params={"workspace": "nope"}, content=b"x").status_code == 400


def test_file_cannot_leave_workspace(server, tmp_path):
    proxy, c = server
    c.post("/upload", params={"workspace": WS, "name": "a.txt"}, content=b"a")
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    os.symlink(secret, tmp_path / "ws" / WS / "link.txt")
    for path in ("../secret.txt", "../../secret.txt", "link.txt", str(secret), "uploads/../../" + "b" * 32):
        r = c.get("/file", params={"workspace": WS, "path": path})
        assert r.status_code == 404, path
    assert proxy.workspace_file(WS, "link.txt") is None


def test_safe_download_types(proxy):
    assert proxy._safe_type("a.png") == "image/png"
    assert proxy._safe_type("a.pdf") == "application/pdf"
    assert proxy._safe_type("a.svg") == "application/octet-stream"
    assert proxy._safe_type("a.html") == "application/octet-stream"


def test_run_adds_workspace_server(proxy, monkeypatch, tmp_path):
    seen = {}

    class R:
        returncode, stderr = 0, ""
        stdout = json.dumps({"result": "ok", "session_id": "s"})

    def fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        seen["cfg"] = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text()) if "--mcp-config" in cmd else None
        return R()
    monkeypatch.setattr(proxy.subprocess, "run", fake_run)

    out = proxy.run_claude("hi", None, None, workspace=WS)
    srv = seen["cfg"]["mcpServers"]["chat_workspace"]
    assert srv["type"] == "stdio" and srv["args"] == [proxy.WORKSPACE_MCP, str(tmp_path / "ws" / WS)]
    assert "--strict-mcp-config" in seen["cmd"] and "<mcp_config chat_workspace>" in out["cli_command"]
    assert (tmp_path / "ws" / WS).is_dir()

    app = {"mcpServers": {"kanban": {"type": "http", "url": "http://x"}}}
    out = proxy.run_claude("hi", None, None, mcp_config=app, workspace=WS)
    assert set(seen["cfg"]["mcpServers"]) == {"kanban", "chat_workspace"}
    assert "<mcp_config kanban, chat_workspace>" in out["cli_command"]
    assert app == {"mcpServers": {"kanban": {"type": "http", "url": "http://x"}}}, "caller's config unchanged"

    proxy.run_claude("hi", None, None)
    assert "--mcp-config" not in seen["cmd"], "without a workspace nothing changes"


def test_run_refuses_bad_workspace(server):
    _, c = server
    r = c.post("/run", json={"prompt": "hi", "workspace": "../../etc"})
    assert r.status_code == 400 and "workspace" in r.json()["error"]


def test_sweep_removes_only_old_workspaces(proxy, tmp_path):
    old, new = "b" * 32, "c" * 32
    for ws in (old, new):
        proxy.save_upload(ws, "f.txt", b"x")
    past = time.time() - 8 * 24 * 3600
    for p in [tmp_path / "ws" / old, *(tmp_path / "ws" / old).rglob("*")]:
        os.utime(p, (past, past))
    (tmp_path / "ws" / "not-a-workspace").mkdir()
    assert proxy.sweep_workspaces() == [old]
    assert not (tmp_path / "ws" / old).exists() and (tmp_path / "ws" / new).exists()
    assert (tmp_path / "ws" / "not-a-workspace").exists()


# ── workspace_mcp.py ──────────────────────────────────────────────────────────

@pytest.fixture()
def mcp(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("workspace_mcp", HERE / "workspace_mcp.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    root = tmp_path / "root"
    root.mkdir()
    return mod, mod.Workspace(str(root)), root


def _call(mod, ws, name, **args):
    r = mod.handle(ws, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r["result"]


def test_mcp_protocol(mcp):
    mod, ws, _ = mcp
    init = mod.handle(ws, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    assert init["result"]["protocolVersion"] == "2025-03-26" and "tools" in init["result"]["capabilities"]
    assert mod.handle(ws, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = [t["name"] for t in mod.handle(ws, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == ["list_files", "read_file", "write_file", "delete_file"]
    assert mod.handle(ws, {"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601


def test_mcp_write_read_list_delete(mcp):
    mod, ws, root = mcp
    r = _call(mod, ws, "write_file", path="results/sum.md", content="# Hi")
    assert not r["isError"] and "(workspace:results/sum.md)" in r["content"][0]["text"]
    assert (root / "results" / "sum.md").read_text() == "# Hi"
    assert _call(mod, ws, "read_file", path="results/sum.md")["content"][0]["text"] == "# Hi"
    listing = json.loads(_call(mod, ws, "list_files")["content"][0]["text"])
    assert listing[0]["path"] == "results/sum.md" and listing[0]["absolute_path"] == str(root / "results" / "sum.md")
    assert _call(mod, ws, "read_file", path=str(root / "results" / "sum.md"))["content"][0]["text"] == "# Hi"
    assert not _call(mod, ws, "delete_file", path="results/sum.md")["isError"]
    assert not (root / "results" / "sum.md").exists()


def test_mcp_images_and_binary(mcp):
    mod, ws, root = mcp
    (root / "p.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00")
    img = _call(mod, ws, "read_file", path="p.png")["content"][0]
    assert img["type"] == "image" and img["mimeType"] == "image/png" and base64.b64decode(img["data"]).startswith(b"\x89PNG")
    (root / "a.pdf").write_bytes(b"%PDF-1.4\x00\x01")
    txt = _call(mod, ws, "read_file", path="a.pdf")["content"][0]["text"]
    assert "Binary file" in txt and str(root / "a.pdf") in txt


@pytest.mark.parametrize("path", ["../x.txt", "/etc/passwd", "a/../../x.txt", "link/x.txt", "link"])
def test_mcp_stays_inside(mcp, tmp_path, path):
    mod, ws, root = mcp
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("secret")
    (tmp_path / "x.txt").write_text("secret")
    os.symlink(outside, root / "link")
    for tool, extra in (("read_file", {}), ("write_file", {"content": "pwned"}), ("delete_file", {})):
        r = _call(mod, ws, tool, path=path, **extra)
        assert r["isError"], (tool, path)
    assert (outside / "x.txt").read_text() == "secret" and (tmp_path / "x.txt").read_text() == "secret"


def test_mcp_over_stdio(tmp_path):
    """The real process: one JSON line in, one out (as Claude Code talks to it)."""
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "write_file", "arguments": {"path": "a.txt", "content": "x"}}}]
    p = subprocess.run([sys.executable, str(HERE / "workspace_mcp.py"), str(tmp_path / "w")],
                       input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, timeout=10)
    lines = [json.loads(x) for x in p.stdout.splitlines()]
    assert [x["id"] for x in lines] == [1, 2] and not lines[1]["result"]["isError"]
    assert (tmp_path / "w" / "a.txt").read_text() == "x"


def test_mcp_parse_error_keeps_running(mcp):
    mod, _, root = mcp
    out = io.StringIO()
    mod.serve(str(root), io.StringIO("not json\n" + json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}) + "\n"), out)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700 and lines[1] == {"jsonrpc": "2.0", "id": 5, "result": {}}
