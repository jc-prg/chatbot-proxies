# Development

```bash
# tests (code mounted into the containers; no local Python needed)
docker compose run --rm --no-deps -v "$PWD/server:/srv" mcp-server python -m pytest -q -p no:cacheprovider
docker compose run --rm --no-deps -v "$PWD/proxy:/srv" proxy python -m pytest -q -p no:cacheprovider

docker compose up -d --build          # rebuild after code changes
docker compose logs -f mcp-server     # access log as JSON lines
```

Server tests (`server/tests/`): path resolution (traversal, symlinks, excludes), file tools, web tools against a
local HTTP server (SSRF, redirects, size caps, Markdown), and end-to-end tests that start the MCP and admin apps
with uvicorn and use the official MCP client (auth, read-only, subdir, disable/rotate/expire, per-key logs).

Proxy tests (`proxy/tests/`): a scripted fake Ollama (real HTTP) and a fake MCP bridge; cover the original API,
the tool loop, round cap, JSON mode with tools, key override, busy (429).

## Adding a tool

1. Declare it in `server/app/catalog.py` (name, category, `writes`, description, JSON schema).
2. Implement it in `tools_fs.py` or `tools_web.py` with signature `(kc, resolver, **args) -> Result`; resolve every
   path with `resolver.resolve()`; raise `paths.ToolError` subclasses for expected failures.
3. Register it in `IMPLEMENTATIONS` in `mcp_app.py` (and in `NEEDS_RESOLVER` unless it touches no files).
4. Add tests and update [mcp-tools.md](mcp-tools.md). The admin frontend picks it up from `/api/config`.
