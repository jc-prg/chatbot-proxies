import asyncio
import contextlib
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import HERE, Config  # noqa: E402
from app.ollama import ProxyError  # noqa: E402
from app.sessions import SessionClient  # noqa: E402

API_KEY = "proxy-key-0123456789"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeOllama:
    """Scripted Ollama: each /api/chat call pops the next reply (a message dict); records payloads."""

    def __init__(self):
        self.requests: list[dict] = []
        self.replies: list[dict] = []
        self.delay = 0.0   # seconds before each reply
        self.capabilities = ["completion", "tools"]   # add "vision" for image tests
        self.port = free_port()

        async def chat(request: Request):
            payload = await request.json()
            self.requests.append(payload)
            if self.delay:
                await asyncio.sleep(self.delay)
            msg = self.replies.pop(0) if self.replies else {"role": "assistant", "content": "done"}
            final = {"model": payload["model"], "done": True, "done_reason": "stop", "prompt_eval_count": 10,
                     "eval_count": 5, "eval_duration": 1_000_000_000, "total_duration": 2_000_000_000}
            if not payload.get("stream"):
                return JSONResponse({**final, "message": msg})

            async def chunks():   # like Ollama: thinking and content in pieces, tool calls, then the final chunk
                for kind in ("thinking", "content"):
                    text = msg.get(kind) or ""
                    for piece in (text[: len(text) // 2], text[len(text) // 2:]):
                        if piece:
                            yield json.dumps({"message": {"role": "assistant", kind: piece}, "done": False}) + "\n"
                if msg.get("tool_calls"):
                    yield json.dumps({"message": {"role": "assistant", "content": "",
                                                  "tool_calls": msg["tool_calls"]}, "done": False}) + "\n"
                yield json.dumps({**final, "message": {"role": "assistant", "content": ""}}) + "\n"
            return StreamingResponse(chunks(), media_type="application/x-ndjson")

        async def tags(request: Request):
            return JSONResponse({"models": [{"name": "m1", "details": {"family": "fam", "parameter_size": "1B"},
                                             "capabilities": self.capabilities}]})

        self.generated: list[dict] = []          # /api/generate payloads (image model)
        self.image = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20   # returned by /api/generate; None → error

        async def generate(request: Request):
            import base64
            payload = await request.json()
            self.generated.append(payload)
            if self.image is None:
                return JSONResponse({"error": "image generation models are not currently supported"}, status_code=500)
            return JSONResponse({"model": payload["model"], "done": True, "response": "",
                                 "image": base64.b64encode(self.image).decode()})

        async def version(request: Request):
            return JSONResponse({"version": "0.99.1"})

        async def ps(request: Request):
            return JSONResponse({"models": [{"name": "m1", "size_vram": 1000}]})

        app = Starlette(routes=[Route("/api/chat", chat, methods=["POST"]), Route("/api/tags", tags),
                                Route("/api/generate", generate, methods=["POST"]), Route("/api/version", version),
                                Route("/api/ps", ps)])
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("fake ollama did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"


class FakeTool:
    def __init__(self, name):
        self.name = name
        self.description = f"{name} tool"
        self.inputSchema = {"type": "object", "properties": {"path": {"type": "string"}}}


class FakeMcpTools:
    CHUNK = 4   # bytes per read_file call, so downloads need several calls

    def __init__(self, names, calls, skills=None, files=None):
        self.tools = {n: FakeTool(n) for n in names}
        self.calls = calls
        self.skills = skills or {"skills": []}
        self.files = files if files is not None else {}

    def ollama_tools(self, names=None):
        from app.mcp_bridge import to_ollama_tool
        return [to_ollama_tool(t) for n, t in self.tools.items() if names is None or n in names]

    async def call(self, name, args, truncate=True):
        self.calls.append((name, args))
        if name == "list_skills":
            return json.dumps(self.skills), True
        if name == "list_temp_tools":
            return json.dumps({"temp_tools": [{"name": "csv-chart", "description": "Charts a CSV file."}],
                               "ttl_days": 30}), True
        if name == "load_skill":
            sk = next((s for s in self.skills["skills"] if s["name"] == args.get("name")), None)
            if sk is None:
                return "unknown skill", False
            return json.dumps({**sk, "files": [], "content_follows": "content"}) + "\n" + f"Instructions of {sk['name']}", True
        if name == "read_file" and args.get("path") == "missing.txt":
            return '{"error": "not found"}', False
        if name == "read_file" and args.get("encoding") == "base64":
            import base64
            data = self.files.get(args["path"])
            if data is None:
                return f"not found: {args['path']}", False
            off = args.get("offset", 0)
            chunk = data[off:off + self.CHUNK]
            meta = {"path": args["path"], "size": len(data), "offset": off, "length": len(chunk),
                    "truncated": off + len(chunk) < len(data), "encoding": "base64", "content_follows": "content"}
            return json.dumps(meta) + "\n" + base64.b64encode(chunk).decode(), True
        if name == "file_info":
            if args["path"] not in self.files:
                return f"not found: {args['path']}", False
            return json.dumps({"path": args["path"], "type": "file", "size": len(self.files[args["path"]])}), True
        if name == "write_file":
            import base64
            if args["path"] in self.files:
                return f"already exists: {args['path']} (set overwrite=true to replace)", False
            self.files[args["path"]] = base64.b64decode(args["content"])
            return json.dumps({"path": args["path"], "size": len(self.files[args["path"]]), "written": True}), True
        return f"result of {name}({args.get('path', '')})", True


class FakeSessions(SessionClient):
    """The MCP server's session API in memory: request() answers like the server."""

    def __init__(self, file_modes=("directory",), models=None, models_endpoint=True):
        super().__init__("http://mcp.invalid/mcp", 5)
        self.file_modes = list(file_modes)
        self.models_right = models                  # None = unrestricted; list = the key's "models" right
        self.models_endpoint = models_endpoint      # False = an older MCP server without GET /models
        self.sessions: dict = {}
        self.turns: dict = {}
        self.info_extra: dict = {}   # key_name / server / mcp_servers of a newer MCP server
        self.context_answer = None   # GET /context answer; None = an older MCP server without it (404)
        self.requests: list = []

    async def request(self, access_key, method, path, json=None):
        self.requests.append((method, path, json))
        path = path.split("?")[0]
        if path == "/models":
            if not self.models_endpoint:
                return 404, {"error": "not found"}
            return 200, {"models": self.models_right}
        if path == "/context":
            return (200, self.context_answer) if self.context_answer is not None else (404, {"error": "not found"})
        if path == "/sessions/info":
            return 200, {"file_modes": self.file_modes, "ttl_days": 7, "ttl_range": [1, 30], **self.info_extra}
        if path == "/sessions" and method == "POST":
            sid = "20261218-120000-abcdefghi" + "abcdefghij"[len(self.sessions) % 10]
            row = {"id": sid, "title": (json or {}).get("title", ""), "expires_at": 1e12,
                   "ttl_days": (json or {}).get("ttl_days")}
            self.sessions[sid] = row
            return 201, row
        if path == "/sessions":
            return 200, {"sessions": list(self.sessions.values())}
        sid = path.split("/")[2]
        if sid not in self.sessions:
            return 404, {"error": "session not found", "code": "session_not_found"}
        if path.endswith("/turns"):
            self.turns.setdefault(sid, []).append(json)
            return 200, {"ok": True}
        if method == "DELETE":
            del self.sessions[sid]
            return 200, {"deleted": sid}
        return 200, {**self.sessions[sid], "transcript": self.turns.get(sid, [])}


class FakeBridge:
    def __init__(self, names=("list_dir", "read_file"), skills=None, file_modes=("directory",),
                 models=None, models_endpoint=True):
        self.names = list(names)
        self.skills = skills
        self.calls: list = []
        self.keys: list = []
        self.session_ids: list = []
        self.files: dict = {}
        self.sessions = FakeSessions(file_modes, models, models_endpoint)

    @contextlib.asynccontextmanager
    async def open(self, access_key, session_id=None):
        if not access_key:
            raise ProxyError(400, "mcp_key_missing", "no key")
        self.keys.append(access_key)
        self.session_ids.append(session_id)
        yield FakeMcpTools(self.names, self.calls, self.skills, self.files)

    async def health(self, access_key):
        self.health_keys = getattr(self, "health_keys", []) + [access_key]
        return {"ok": True}


@pytest.fixture
def ollama():
    fake = FakeOllama().start()
    yield fake
    fake.stop()


@pytest.fixture
def cfg(ollama):
    return Config(api_key=API_KEY, ollama_url=ollama.url, default_model="m1", mcp_access_key="mcpk_default",
                  guard_prompt_file=HERE / "guard_prompt.md", tools_prompt_file=HERE / "tools_prompt.md")
