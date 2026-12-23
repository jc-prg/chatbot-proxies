# Changelog – proxy-ollama

(Before the merge the versions were only tagged: v0.1.1 → tag `proxy-ollama-v0.1.1`.)

## v0.1.5 — 2026-12-23

- `GET /health?deep=1` checks the MCP server with the key a run would use: the client's `X-MCP-Key` (or test
  session), else `MCP_ACCESS_KEY`. Before, the apps' connection test failed with "MCP server rejected the access key"
  whenever the proxy's default key was invalid, even though the app's own key worked. A too long `X-MCP-Key` is
  reported in the `mcp` result instead of failing the request.

## v0.1.4 — 2026-12-22

- `GET /sessions/info` of the MCP server also returns the key's name (`key_name`), its own MCP name (`server`) and the
  other MCP servers the key may use (`mcp_servers`: name + description, no URLs or headers); the proxy's
  `GET /mcp/tools` passes them on (shown in the chat bot's settings)

## v0.1.3 — 2026-12-22

- New MCP tool `create_skill`: the model can create skills (SKILL.md from name, description and instructions, plus
  optional supporting files) in `<key root>/.claude/skills/<name>/` and update them with `overwrite`. Needs the new
  key right `create_skills` (off by default, checkbox "Allow creating skills" in the admin frontend) plus `skills`
  and mode `read_write`; only names the key's skills right covers. Instructions and file contents are not logged.

## v0.1.2 — 2026-12-22

- Part of the combined repo (formerly mcp.sicher): compose files `docker-compose-proxy-ollama*.yml` and `.env` in the
  repo root, `COMPOSE_FILE` in `.env` chooses the stack of a host.
- `.env` names prefixed: `MCP_…` for MCP server and code runner (`MCP_ADMIN_TOKEN`, `MCP_RUNNER_TOKEN`, …),
  `OLLAMA_…` for the proxy (`OLLAMA_PROXY_API_KEY`, `OLLAMA_IMAGE_URL`, …); the containers keep their variable names.
  `scripts/init-env.sh --from <old .env>` takes over an mcp.sicher `.env`.
- Data and workspace default to `proxy-ollama/data` and `proxy-ollama/workspace` (`MCP_DATA_DIR`, `MCP_WORKSPACE_DIR`).
- Image model switch in the admin overview, imagegen autostart, proxy slot status (last mcp.sicher commit).
