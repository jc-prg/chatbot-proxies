# CLAUDE.md

MCP server giving access-key-controlled access to one workspace directory and a few web tools, an admin web
frontend for keys/rights/logs, and an Ollama proxy for n8n that lets the model use these tools.
Details live in `docs/` (start with `docs/architecture.md`). Keep this file short.
Part of the combined repo: `.env` and `docker-compose-proxy-ollama*.yml` are in the repo root (`COMPOSE_FILE` in
`.env`), `.env` names are prefixed (`MCP_…` / `OLLAMA_…`) and mapped to the container names by the compose files.

## Commands (in the repo root)
```bash
proxy-ollama/scripts/init-env.sh && docker compose up -d --build     # first start (creates .env with secrets)
proxy-ollama/scripts/init-keys.sh [read_only|read_write] [folder]    # then: proxy's MCP_ACCESS_KEY into .env
proxy-ollama/scripts/create-key.sh <name> [read_only|read_write] [folder] [workspace|session]
docker compose run --rm --no-deps -v "$PWD/proxy-ollama/server:/srv" mcp-server python -m pytest -q -p no:cacheprovider   # server tests
docker compose run --rm --no-deps -v "$PWD/proxy-ollama/proxy:/srv" proxy python -m pytest -q -p no:cacheprovider   # proxy tests
docker compose run --rm --no-deps --cap-add CHOWN -e RUNNER_NET_TESTS=1 -v "$PWD/proxy-ollama/runner:/app" code-runner python3 -m unittest discover -s tests   # runner (sandbox) tests
```

## Rules
- English everywhere (code, comments, docs, UI, log/error messages).
- Every file system access of a tool goes through `server/app/paths.py` (`Resolver.resolve`); never build paths otherwise.
- Every tool is declared in `server/app/catalog.py`, implemented in `tools_fs.py`/`tools_web.py`/`tools_docs.py`/`tools_exec.py`/`tools_skills.py`/`tools_temp.py`, and runs only via
  `McpService._call_tool` (rights check, validation, access log). Never log file contents. Only exception: tools of
  admin-defined other MCP servers (`upstream.py`, named `<server>__<tool>`) – they also run only via `_call_tool`.
- Data layout per `docs/dir-structure.md`: key folders, `workspace/`, `.sessions`/`.skills`/`.tools`, `.shared`, `.trash`
  are computed only in `server/app/folders.py`; session folders are touched only through `server/app/sessions.py`.
  Dot entries of a key folder are server-only: never a tool root, never listed or mounted (custom folders: `.*` excluded).
- The proxy's `/run` API must stay compatible with the n8n Claude proxy (`proxy-claude/http_proxy.py`) (new fields only optional).
- Update the matching file in `docs/` when behavior or configuration changes. A new setting: container name in
  `config.py`, prefixed `.env` name in `docker-compose-proxy-ollama.yml` + root `.env.example` + `docs/configuration.md`.
