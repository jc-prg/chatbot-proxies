"""Other MCP servers: admin API, per-key grant, tool listing and forwarded calls (with a fake upstream server)."""

import contextlib
import json

import httpx
import mcp.types as types
import pytest
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.admin_api import build_admin_app
from app.db import Database
from app.main import AsgiEndpoint, build_mcp_app
from app.mcp_app import McpService
from conftest import ServerThread
from test_http import admin, create_key, run

TOKEN = "kanban-secret"


def fake_upstream():
    """A small MCP server like kanban: needs 'Authorization: Bearer kanban-secret'; records what it receives."""
    seen = {"calls": [], "auth": []}
    server = Server("fake-kanban")

    @server.list_tools()
    async def list_tools():
        return [types.Tool(name="list_boards", description="List all boards", inputSchema={"type": "object"},
                           annotations=types.ToolAnnotations(readOnlyHint=True)),
                types.Tool(name="get_board", description="Get one board",
                           inputSchema={"type": "object", "properties": {"board": {"type": "string"}},
                                        "required": ["board"]}),
                types.Tool(name="fail", description="Always fails", inputSchema={"type": "object"})]

    @server.call_tool()
    async def call_tool(name, args):
        seen["calls"].append((name, args))
        if name == "list_boards":
            return [types.TextContent(type="text", text=json.dumps([{"name": "todo"}, {"name": "jobs"}]))]
        if name == "get_board":
            return [types.TextContent(type="text", text=f"board {args['board']}")]
        raise ValueError("board store is broken")

    manager = StreamableHTTPSessionManager(app=server, json_response=True, stateless=True)

    async def endpoint(scope, receive, send):
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        seen["auth"].append(headers.get("authorization"))
        if headers.get("authorization") != f"Bearer {TOKEN}":
            await JSONResponse({"error": "Unauthorized"}, status_code=401)(scope, receive, send)
            return
        await manager.handle_request(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield

    app = Starlette(routes=[Route("/api/mcp", AsgiEndpoint(endpoint), methods=None)], lifespan=lifespan)
    return app, seen


@pytest.fixture
def stack(settings):
    db = Database(settings.db_path)
    service = McpService(settings, db)
    up_app, seen = fake_upstream()
    with ServerThread(build_mcp_app(service)) as mcp_srv, \
            ServerThread(build_admin_app(settings, db, upstreams=service.upstreams)) as admin_srv, \
            ServerThread(up_app) as up_srv:
        yield {"mcp": mcp_srv.url, "admin": admin_srv.url, "upstream": up_srv.url + "/api/mcp", "seen": seen}


def add_server(st, name="kanban", token=TOKEN, **extra):
    return admin(st["admin"], "POST", "/api/mcp-servers",
                 json={"name": name, "url": st["upstream"], "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
                       **extra})


def tool_names(st, secret):
    async def body(s):
        return [t.name for t in (await s.list_tools()).tools]
    return run(st["mcp"], secret, body)


def test_admin_api_hides_header_values_and_validates(stack):
    status, data = add_server(stack, description="Kanban board")
    assert status == 201, data
    srv = data["server"]
    assert srv["headers"] == [{"name": "Authorization", "set": True, "env": False}]
    assert TOKEN not in json.dumps(admin(stack["admin"], "GET", "/api/mcp-servers")[1])
    assert add_server(stack)[0] == 409
    for bad in ({"name": "Kanban", "url": "http://x/mcp"}, {"name": "k_b", "url": "http://x/mcp"},
                {"name": "kb", "url": "ftp://x"}, {"name": "kb", "url": "http://u:p@x/mcp"},
                {"name": "kb", "url": "http://x/mcp", "headers": [{"name": "Host", "value": "y"}]},
                {"name": "kb", "url": "http://x/mcp", "headers": [{"name": "X-A", "value": "a\nb"}]},
                {"name": "kb", "url": "http://x/mcp", "headers": [{"name": "Bearer", "value": "jck_x"}]}):
        assert admin(stack["admin"], "POST", "/api/mcp-servers", json=bad)[0] == 400, bad
    # update: a header without value keeps the stored one; the name cannot change
    status, data = admin(stack["admin"], "PATCH", "/api/mcp-servers/kanban",
                         json={"timeout": 20, "headers": [{"name": "Authorization", "value": None}]})
    assert status == 200 and data["server"]["timeout"] == 20
    assert admin(stack["admin"], "POST", "/api/mcp-servers/kanban/test")[1]["ok"] is True
    assert admin(stack["admin"], "PATCH", "/api/mcp-servers/kanban", json={"name": "other"})[0] == 400
    assert admin(stack["admin"], "POST", "/api/keys", json={"name": "k", "rights": {"mcp_servers": ["nope"]}})[0] == 400


def test_copy_of_takes_the_stored_header_values_of_the_source(stack):
    add_server(stack, description="Kanban board")
    status, data = admin(stack["admin"], "POST", "/api/mcp-servers", json={
        "name": "kanban-2", "url": stack["upstream"], "copy_of": "kanban",
        "headers": [{"name": "Authorization", "value": None}, {"name": "X-Extra", "value": "1"}]})
    assert status == 201, data
    assert [h["name"] for h in data["server"]["headers"]] == ["Authorization", "X-Extra"]
    assert admin(stack["admin"], "POST", "/api/mcp-servers/kanban-2/test")[1]["ok"] is True   # the token came along
    # without copy_of a header needs a value; an unknown source is a 404, a wrong type a 400
    assert admin(stack["admin"], "POST", "/api/mcp-servers", json={
        "name": "kanban-3", "url": stack["upstream"], "headers": [{"name": "Authorization", "value": None}]})[0] == 400
    assert admin(stack["admin"], "POST", "/api/mcp-servers", json={
        "name": "kanban-3", "url": stack["upstream"], "copy_of": "nope"})[0] == 404
    assert admin(stack["admin"], "POST", "/api/mcp-servers", json={
        "name": "kanban-3", "url": stack["upstream"], "copy_of": 1})[0] == 400


def test_test_endpoint_lists_tools_or_reports_errors(stack):
    add_server(stack)
    add_server(stack, name="wrong", token="bad")
    _, ok = admin(stack["admin"], "POST", "/api/mcp-servers/kanban/test")
    assert ok["ok"] and ok["server_info"]["name"] == "fake-kanban"
    assert [(t["name"], t["exposed_as"], t["read_only"]) for t in ok["tools"]][:2] == [
        ("list_boards", "kanban__list_boards", True), ("get_board", "kanban__get_board", False)]
    _, bad = admin(stack["admin"], "POST", "/api/mcp-servers/wrong/test")
    assert not bad["ok"] and "rejected the stored credentials" in bad["error"] and "Authorization" in bad["error"]
    assert "Bearer bad" in stack["seen"]["auth"]


def test_tools_endpoint_lists_cached_tools(stack):
    add_server(stack)
    add_server(stack, name="wrong", token="bad")
    status, ok = admin(stack["admin"], "GET", "/api/mcp-servers/kanban/tools")
    assert status == 200 and ok["ok"]
    assert [(t["name"], t["exposed_as"]) for t in ok["tools"]][:2] == [
        ("list_boards", "kanban__list_boards"), ("get_board", "kanban__get_board")]
    assert all("description" in t for t in ok["tools"])
    _, bad = admin(stack["admin"], "GET", "/api/mcp-servers/wrong/tools")
    assert not bad["ok"] and "rejected the stored credentials" in bad["error"]
    assert admin(stack["admin"], "GET", "/api/mcp-servers/none/tools")[0] == 404


def test_only_granted_keys_see_and_call_upstream_tools(stack):
    add_server(stack)
    key_id, granted = create_key(stack["admin"], mode="read_only", tools=["list_dir"], mcp_servers=["kanban"])
    _, plain = create_key(stack["admin"])
    assert tool_names(stack, granted) == ["list_dir", "kanban__list_boards", "kanban__get_board", "kanban__fail"]
    assert not any("__" in n for n in tool_names(stack, plain))

    async def calls(s):
        return (await s.call_tool("kanban__list_boards", {}), await s.call_tool("kanban__get_board", {"board": "todo"}),
                await s.call_tool("kanban__get_board", {}), await s.call_tool("kanban__fail", {}),
                await s.call_tool("kanban__nope", {}))

    boards, board, invalid, fail, unknown = run(stack["mcp"], granted, calls)
    # read-only mode and the tool list of the key do not restrict the upstream server
    assert not boards.isError and json.loads(boards.content[0].text)[0]["name"] == "todo"
    assert not board.isError and board.content[0].text == "board todo"
    assert invalid.isError and "invalid arguments" in invalid.content[0].text
    assert fail.isError and "board store is broken" in fail.content[0].text
    assert unknown.isError and "has no tool 'nope'" in unknown.content[0].text
    assert stack["seen"]["calls"][:2] == [("list_boards", {}), ("get_board", {"board": "todo"})]
    assert ("get_board", {}) not in stack["seen"]["calls"]      # rejected before forwarding

    async def denied(s):
        return await s.call_tool("kanban__list_boards", {})
    res = run(stack["mcp"], plain, denied)
    assert res.isError and "not permitted for this access key" in res.content[0].text

    _, logs = admin(stack["admin"], "GET", f"/api/logs?key_id={key_id}&tool=kanban__get_board")
    assert {(l["status"], json.dumps(l["args"])) for l in logs["logs"]} >= {("ok", '{"board": "todo"}'), ("error", "{}")}


def test_disabled_or_deleted_server(stack):
    add_server(stack)
    key_id, secret = create_key(stack["admin"], mcp_servers=["kanban"])
    admin(stack["admin"], "PATCH", "/api/mcp-servers/kanban", json={"enabled": False})
    assert not any(n.startswith("kanban__") for n in tool_names(stack, secret))
    admin(stack["admin"], "PATCH", "/api/mcp-servers/kanban", json={"enabled": True})
    assert "kanban__list_boards" in tool_names(stack, secret)
    _, servers = admin(stack["admin"], "GET", "/api/mcp-servers")
    assert servers["servers"][0]["keys"] == [{"id": key_id, "name": "k"}]
    assert admin(stack["admin"], "DELETE", "/api/mcp-servers/kanban")[0] == 200
    assert admin(stack["admin"], "GET", f"/api/keys/{key_id}")[1]["key"]["rights"]["mcp_servers"] == []
    assert not any(n.startswith("kanban__") for n in tool_names(stack, secret))


def test_unreachable_server_does_not_break_the_listing(stack, monkeypatch):
    admin(stack["admin"], "POST", "/api/mcp-servers", json={"name": "dead", "url": "http://127.0.0.1:9/mcp", "timeout": 3})
    monkeypatch.setenv("KANBAN_TEST_AUTH", f"Bearer {TOKEN}")
    admin(stack["admin"], "POST", "/api/mcp-servers", json={
        "name": "kanban", "url": stack["upstream"], "headers": {"Authorization": "${KANBAN_TEST_AUTH}"}})
    _, secret = create_key(stack["admin"], tools=["list_dir"], mcp_servers=["dead", "kanban"])
    assert tool_names(stack, secret) == ["list_dir", "kanban__list_boards", "kanban__get_board", "kanban__fail"]
    _, servers = admin(stack["admin"], "GET", "/api/mcp-servers")
    assert next(s for s in servers["servers"] if s["name"] == "kanban")["headers"][0]["env"] is True

    async def call(s):
        return await s.call_tool("dead__anything", {})
    res = run(stack["mcp"], secret, call)
    assert res.isError and "not reachable" in res.content[0].text
