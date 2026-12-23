# MCP Workspace

Controlled access to one directory (and a few web tools) for LLMs via MCP, with access keys, per-key rights,
an admin frontend and access logs – plus an Ollama proxy for n8n that lets local models use these tools.

Part of the combined repo (see the [root README](../README.md)): `.env` and the compose files are in the repo root,
run the commands there.

> Tested on a Mac mini only.

```bash
proxy-ollama/scripts/init-env.sh            # creates .env with generated secrets, proxy-ollama/data/ and workspace/
                                            # (--from <old .env> takes over an mcp.sicher .env)
# edit .env: MCP_DATA_ROOT, MCP_EXCLUDE_NAMES, OLLAMA_MODEL, …  (data layout: docs/dir-structure.md)
docker compose up -d --build
proxy-ollama/scripts/init-keys.sh           # creates the proxy's MCP access key, writes it to .env, restarts the proxy
```

Proxy on another host than the MCP server: `docker-compose-proxy-ollama-mcp.yml` (MCP server + code runner) and
`docker-compose-proxy-ollama-proxy.yml` (proxy) with the same `.env` – see [docs/configuration.md](docs/configuration.md#proxy-on-another-host).

- Admin frontend: http://127.0.0.1:8766 (log in with `MCP_ADMIN_TOKEN` from `.env`)
- MCP endpoint (Streamable HTTP): http://127.0.0.1:8765/mcp, header `X-API-Key: mcpk_…`
- Proxy for n8n: http://localhost:8098/run (header `X-API-Key: <OLLAMA_PROXY_API_KEY>`), test client at http://localhost:8098/

Documentation: [docs/](docs/) – architecture, configuration, tools, keys & rights, admin frontend, proxy, security, development.
