# Architecture

```
 n8n ──HTTP /run──▶ proxy (:8098) ──/api/chat──▶ Ollama (host, :11434)
                       │  ▲
                       │  └── tool_calls / tool results loop
                       ▼
              MCP client (Streamable HTTP, X-API-Key)
                       │
 other MCP clients ───▶ mcp-server (:8765/mcp) ──▶ /workspace (bind mount of WORKSPACE_DIR)
                       │                       ├─▶ internet (fetch / download)
                       │                       ├─▶ other MCP servers (admin-defined, Streamable HTTP)
                       │                       └─▶ code-runner (:8790, internal network) ── one sandbox per run:
                       │                             data/runs/<id> copy, optional live key root, optional network
 browser ─────────────▶ mcp-server admin (:8766) ──▶ SQLite /data/mcp.sqlite3 (keys, access log)
```

Three containers (`docker-compose.yml`; or split over two hosts with `docker-compose.mcp.yml` = `mcp-server` +
`code-runner` and `docker-compose.proxy.yml` = `proxy`, see [configuration.md](configuration.md#proxy-on-another-host)):

| Service | Code | Ports (host) | Purpose |
|---|---|---|---|
| `mcp-server` | `server/` | `127.0.0.1:8765` MCP, `127.0.0.1:8766` admin | MCP tools, admin API + frontend, access log |
| `proxy` | `proxy/` | `0.0.0.0:8098` | n8n → Ollama proxy with optional MCP tool use |
| `code-runner` | `runner/` | none (networks `runner` (internal) and `runner-egress`) | Runs `run_js`/`run_python`/skill scripts, each in its own sandbox (`server.py`, `sandbox.py`) |

## mcp-server (`server/app/`)

| File | Role |
|---|---|
| `main.py` | Starts two uvicorn servers (MCP app, admin app) in one process; daily log retention task |
| `config.py` | `Settings` from environment variables |
| `db.py` | SQLite: `keys` (hashed keys + rights JSON) and `access_log` |
| `keys.py` | Key generation/hashing, rights validation (`normalize_rights`), `KeyContext` (effective mode, allowed tools, limits) |
| `test_sessions.py` | Signed short-lived test session tokens for the proxy's test client (issued by the admin API, accepted as access key) |
| `catalog.py` | Single source of truth for tools: name, category, write flag, description, JSON schema |
| `paths.py` | `Resolver`: the only way tools turn a relative path into a file system path (excludes, symlinks, containment); `Resolver.for_skills` for skill folders |
| `tools_fs.py`, `tools_web.py`, `tools_exec.py`, `tools_skills.py` | Tool implementations (sync, run in worker threads); `tools_exec.py` copies the files for `run_js`/`run_python`, sends the key's grants and calls `code-runner`; `tools_skills.py` = skill tools |
| `upstream.py` | Other MCP servers defined by the admin: definitions, cached tool lists, forwarded calls (tools `<server>__<tool>` for keys with `mcp_servers`) |
| `skills.py` | Skill discovery in `.claude/skills` / `.skills` of the key root and workspace root, frontmatter parsing, precedence and conflicts |
| `mcp_app.py` | MCP low-level server + `StreamableHTTPSessionManager` (stateless, JSON responses); ASGI auth wrapper; `_call_tool` = rights check → schema validation → execution → access log |
| `admin_api.py` | Admin REST API and static frontend (`server/static/`) |
| `cli.py` | `python -m app.cli create-key|list-keys` inside the container |

Request flow for a tool call: HTTP request → `McpService.asgi` authenticates the key (401 + log entry on failure)
and stores the `KeyContext` in the request scope → MCP SDK dispatches `tools/call` → `_call_tool` checks that the
tool is allowed for the key (mode + tool list), validates the arguments, builds a `Resolver` for the key root,
runs the tool in a thread, writes the access log entry.

Stateless mode means every HTTP request is authenticated on its own: disabling, rotating or expiring a key takes
effect immediately.

## proxy (`proxy/app/`)

| File | Role |
|---|---|
| `main.py` | Starlette app, request parsing, `Runner` with the tool loop, skill index and `allowed-tools`, system prompt layering |
| `ollama.py` | Async Ollama client, model listing/probing, `build_information` |
| `mcp_bridge.py` | MCP client session per request, MCP → Ollama tool schema, tool execution |
| `jsonfix.py` | JSON extraction/repair of model output (ported from `../proxy`) |
| `test_session.py` | Checks test session tokens of the admin frontend (replace the proxy key, pin the MCP key) |
| `files.py` | Test client file transfer via the MCP tools: `/file` (chunked `read_file`), `/upload` (`write_file` to `uploads/`), `attachments`, images for vision models (`read_image`) |

See [proxy.md](proxy.md).
