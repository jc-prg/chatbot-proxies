# Configuration

All configuration is in `.env` (template: `.env.example`, created by `scripts/init-env.sh`). `docker-compose.yml`
passes each service only the variables it needs. Change `.env`, then `docker compose up -d` to apply.

## Shared

| Variable | Default | Meaning |
|---|---|---|
| `RUN_UID`, `RUN_GID` | 1000 | User the containers run as; files written to the workspace belong to it. `init-env.sh` sets your own ids. |

## MCP server

| Variable | Default | Meaning |
|---|---|---|
| `WORKSPACE_DIR` | `./workspace` | Host directory that is mounted to `/workspace` and made accessible |
| `ADMIN_TOKEN` | – (required, ≥16 chars) | Token for the admin frontend/API |
| `SERVER_MODE` | `read_write` | `read_only` disables all write tools for every key, regardless of key rights |
| `EXCLUDE_NAMES` | `.env,.env.*,.git,.claude,.ssh,.DS_Store` | Names that are never accessible at any depth; comma-separated, `fnmatch` wildcards, case-insensitive. Keys can add more (`extra_excludes`). |
| `FOLLOW_SYMLINKS` | `false` | If `true`, symlinks are followed when their target stays inside the key root and is not excluded; otherwise any path through a symlink is refused |
| `MAX_READ_BYTES` | 1000000 | Max bytes returned by `read_file`/`fetch_url` (Markdown output too) |
| `MAX_WRITE_BYTES` | 5000000 | Max size for `write_file`/`copy_file` |
| `MAX_DOWNLOAD_BYTES` | 50000000 | Max size for `download_file` |
| `MAX_LIST_ENTRIES` | 1000 | Max entries returned by `list_dir` |
| `FETCH_TIMEOUT` | 30 | Seconds per web request |
| `ALLOW_PRIVATE_URLS` | `false` | Allow URLs that resolve to private/loopback/link-local addresses (see [security.md](security.md)) |
| `LOG_RETENTION_DAYS` | 90 | Access log entries older than this are deleted daily (0 = keep forever) |
| `MCP_BIND`, `MCP_PUBLISHED_PORT` | `127.0.0.1`, 8765 | Where the MCP endpoint is published on the host |
| `ADMIN_BIND`, `ADMIN_PUBLISHED_PORT` | `127.0.0.1`, 8766 | Where the admin frontend is published on the host |

Inside the container: `WORKSPACE_PATH=/workspace`, `DB_PATH=/data/mcp.sqlite3` (host `./data/`).

## Proxy

| Variable | Default | Meaning |
|---|---|---|
| `PROXY_API_KEY` | – (required) | Key n8n sends as `X-API-Key` |
| `PROXY_BIND`, `PROXY_PUBLISHED_PORT` | `0.0.0.0`, 8098 | Where the proxy is published (8098 avoids a clash with `../proxy` on 8099) |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Ollama on the Docker host |
| `OLLAMA_MODEL` | `qwen4:35b-a3b` | Default model; must support tools for tool use |
| `ALLOWED_MODELS` | – | Optional comma-separated allow list |
| `OLLAMA_KEEP_ALIVE`, `OLLAMA_NUM_CTX` | `10m`, – | Passed to Ollama |
| `OLLAMA_TIMEOUT` | 300 | Default request timeout (s), clamped to 30–900; covers the whole tool loop |
| `MAX_CONCURRENT` | 1 | Parallel `/run` requests; more → 429 `busy` |
| `MAX_BODY_BYTES` | 1048576 | Request body limit |
| `CORS_ORIGINS` | – | Only for a browser client from another origin |
| `MCP_ACCESS_KEY` | – | MCP key the proxy uses unless a request sends `mcp_key` |
| `TOOLS_DEFAULT` | `false` | Use tools when a request does not contain `tools` |
| `MAX_TOOL_ROUNDS` | 8 | Upper bound for tool rounds per request (a request can only lower it) |
| `MAX_TOOL_RESULT_CHARS` | 20000 | Tool output passed to the model is truncated to this length |
| `MCP_TIMEOUT` | 120 | HTTP timeout for MCP calls (s) |

The guard and tool prompts are `proxy/guard_prompt.md` and `proxy/tools_prompt.md` (baked into the image; mount your
own over `/srv/guard_prompt.md` / `/srv/tools_prompt.md`, see the comment in `docker-compose.yml`). They are re-read on
every request.
