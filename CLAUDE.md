# CLAUDE.md

MCP server giving access-key-controlled access to one workspace directory and a few web tools, an admin web
frontend for keys/rights/logs, and an Ollama proxy for n8n that lets the model use these tools.
Details live in `docs/` (start with `docs/architecture.md`). Keep this file short.

## Commands
```bash
./scripts/init-env.sh && docker compose up -d --build     # first start (creates .env with secrets)
./scripts/init-keys.sh [read_only|read_write] [subdir]    # then: proxy's MCP_ACCESS_KEY into .env
./scripts/create-key.sh <name> [read_only|read_write] [subdir]
docker compose run --rm --no-deps -v "$PWD/server:/srv" mcp-server python -m pytest -q -p no:cacheprovider   # server tests
docker compose run --rm --no-deps -v "$PWD/proxy:/srv" proxy python -m pytest -q -p no:cacheprovider   # proxy tests
docker compose run --rm --no-deps --cap-add CHOWN -e RUNNER_NET_TESTS=1 -v "$PWD/runner:/app" code-runner python3 -m unittest discover -s tests   # runner (sandbox) tests
```

## Rules
- English everywhere (code, comments, docs, UI, log/error messages).
- Every file system access of a tool goes through `server/app/paths.py` (`Resolver.resolve`); never build paths otherwise.
- Every tool is declared in `server/app/catalog.py`, implemented in `tools_fs.py`/`tools_web.py`/`tools_docs.py`/`tools_exec.py`/`tools_skills.py`, and runs only via
  `McpService._call_tool` (rights check, validation, access log). Never log file contents. Only exception: tools of
  admin-defined other MCP servers (`upstream.py`, named `<server>__<tool>`) – they also run only via `_call_tool`.
- Session folders (`<workspace>/sessions`, file mode "session") are touched only through `server/app/sessions.py`
  and session resolvers (`Resolver(..., session=True)`); for everything else `sessions` at the workspace root must not exist.
- The proxy's `/run` API must stay compatible with `../proxy` (new fields only optional).
- Update the matching file in `docs/` when behavior or configuration changes.
