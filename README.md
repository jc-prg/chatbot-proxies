# MCP Workspace

Controlled access to one directory (and a few web tools) for LLMs via MCP, with access keys, per-key rights,
an admin frontend and access logs – plus an Ollama proxy for n8n that lets local models use these tools.

```bash
./scripts/init-env.sh            # creates .env (admin token, proxy key), data/ and workspace/
# edit .env: WORKSPACE_DIR, EXCLUDE_NAMES, OLLAMA_MODEL, …
docker compose up -d --build
./scripts/create-key.sh proxy read_write   # put the printed key into .env as MCP_ACCESS_KEY
docker compose up -d proxy
```

- Admin frontend: http://127.0.0.1:8766 (log in with `ADMIN_TOKEN` from `.env`)
- MCP endpoint (Streamable HTTP): http://127.0.0.1:8765/mcp, header `X-API-Key: mcpk_…`
- Proxy for n8n: http://localhost:8098/run (header `X-API-Key: <PROXY_API_KEY>`), test client at http://localhost:8098/

Documentation: [docs/](docs/) – architecture, configuration, tools, keys & rights, admin frontend, proxy, security, development.
