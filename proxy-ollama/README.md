# MCP Workspace

Controlled access to one directory (and a few web tools) for LLMs via MCP, with access keys, per-key rights,
an admin frontend and access logs – plus an Ollama proxy for n8n that lets local models use these tools.

```bash
./scripts/init-env.sh            # creates .env with generated secrets, data/ and workspace/
# edit .env: WORKSPACE_DIR, EXCLUDE_NAMES, OLLAMA_MODEL, …
docker compose up -d --build
./scripts/init-keys.sh           # creates the proxy's MCP access key, writes it to .env, restarts the proxy
```

Proxy on another host than the MCP server: `docker-compose.mcp.yml` (MCP server + code runner) and
`docker-compose.proxy.yml` (proxy) with the same `.env` – see [docs/configuration.md](docs/configuration.md#proxy-on-another-host).

- Admin frontend: http://127.0.0.1:8766 (log in with `ADMIN_TOKEN` from `.env`)
- MCP endpoint (Streamable HTTP): http://127.0.0.1:8765/mcp, header `X-API-Key: mcpk_…`
- Proxy for n8n: http://localhost:8098/run (header `X-API-Key: <PROXY_API_KEY>`), test client at http://localhost:8098/

Documentation: [docs/](docs/) – architecture, configuration, tools, keys & rights, admin frontend, proxy, security, development.
