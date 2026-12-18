# Access keys and rights

Keys look like `mcpk_<43 random chars>`. Only the SHA-256 hash and a display prefix (`mcpk_abcdef`) are stored;
the secret is shown once on creation or rotation.

Create keys in the admin frontend, via the admin API, or on the command line:
```bash
./scripts/create-key.sh <name> [read_only|read_write] [subdir]
docker compose exec mcp-server python -m app.cli list-keys
```

## Key fields

| Field | Meaning |
|---|---|
| `name`, `description` | Labels |
| `enabled` | Disabled keys get 401 immediately |
| `expires_at` | Optional; expired keys get 401 |

## Rights (`rights` object)

| Field | Default | Meaning |
|---|---|---|
| `mode` | `read_only` | `read_only` or `read_write`. Effective mode = stricter of key mode and `SERVER_MODE` |
| `subdir` | `""` | Key root inside the workspace; must exist and not be excluded. The key cannot see anything outside it |
| `tools` | `null` | `null` = all tools (also future ones), or a list of tool names. Write tools additionally need write mode |
| `extra_excludes` | `[]` | Additional excluded names on top of `EXCLUDE_NAMES` |
| `url_allow` | `[]` | Host patterns (`example.com`, `*.example.org`) the web tools may access; empty = all public hosts |
| `url_deny` | `[]` | Host patterns that are always refused (checked first) |
| `max_read_bytes`, `max_write_bytes`, `max_download_bytes` | `null` | Lower per-key limits; the server limit always applies |
| `run_code` | `false` | Allows code tools (`run_js`, `run_python`, `run_skill_script`). Never implied by `tools: null`; works in both modes (runs on a copy unless `run_workspace`) |
| `run_workspace` | `false` | Scripts work live in the key root at `/workspace` (read-write only if the effective mode is `read_write`); see [mcp-tools.md](mcp-tools.md#code-run_js-run_python) |
| `run_local_network` | `false` | Scripts may reach private addresses (LAN, Docker host) – never the MCP stack itself |
| `run_internet` | `false` | Scripts may reach public addresses |
| `skills` | `false` | Skills (see [mcp-tools.md](mcp-tools.md#skills)): `false` = off, `true` = all skills found for the key (also future ones), or a list of skill names. Never implied by `tools: null` |
| `mcp_servers` | `[]` | Names of other MCP servers (see [mcp-tools.md](mcp-tools.md#other-mcp-servers)) whose tools the key may use. Never implied by `tools: null`; `mode`, `tools`, `subdir` and the limits do **not** apply to them – the server's stored credentials decide what is allowed |

Allowed tools = in `tools` (or all) AND (not a write tool OR effective mode is `read_write`) AND (not a code tool
OR (`run_code` AND the runner is configured)) AND (not a skill tool OR `skills` is not `false`).
Plus the tools of every enabled server in `mcp_servers`. Rights changes take effect with the next request.

## Admin API

All endpoints need `Authorization: Bearer <ADMIN_TOKEN>`.

| Method & path | Purpose |
|---|---|
| `GET /api/config` | Effective server config, tool catalog, default rights |
| `GET /api/keys` | Keys incl. `calls_24h`, `failures_24h`, `last_used_at` |
| `POST /api/keys` | `{name, description?, enabled?, expires_at?, rights?}` → `{key, secret}` |
| `GET /api/keys/{id}` | One key |
| `PATCH /api/keys/{id}` | Any of the fields above; `rights` is merged with the current rights |
| `POST /api/keys/{id}/rotate` | New secret (old one stops working; also ends its test sessions) → `{key, secret}` |
| `POST /api/keys/{id}/test-session` | Test session for the proxy's test client → `{token, expires_at, key: {id, name}, proxy_url, proxy_port}`; 409 if the key is disabled/expired or `TEST_SESSION_SECRET` is not set. The token (`mcpt_<payload>.<HMAC>`, signed with `TEST_SESSION_SECRET`, payload: key id, expiry, fingerprint of the key's hash) is accepted by the MCP server as access key with that key's rights (log entries carry the key prefix plus "(test session)") and by the proxy instead of `PROXY_API_KEY`. Rotating, disabling, expiring or deleting the key ends it |
| `DELETE /api/keys/{id}` | Delete (log entries are kept) |
| `GET /api/logs` | Filters: `key_id` (or `none` = unauthenticated), `status` (`ok`/`denied`/`error`/`failed`), `tool`, `since`, `limit` (≤500), `offset` |
| `GET /api/keys/{id}/skills` | Skills found for the key's roots: `{enabled, skills: [{name, description, origin, location, allowed, allowed_tools?}], conflicts: [{name, used, shadowed}], invalid: [{location, error}], warnings}` |
| `GET /api/dirs?path=` | Subdirectories of a workspace path (for the subdir picker) → `{path, dirs, entries: [{name, empty}], can_create}` (`empty`: no entries at all, hidden and excluded ones included; `can_create`: a new folder here would be on level 1 or 2) |
| `POST /api/dirs` | `{"path": "a"}` or `{"path": "a/b"}`: creates an empty folder on the first level of the workspace or one level below (201). Names: no leading dot, none of `/ \ : * ? " < > \|`, max. 100 characters; excluded names are refused; 409 if it exists, 404 if the parent is missing |
| `DELETE /api/dirs?path=` | Deletes an **empty** folder (any level; hidden/excluded entries count as content → 409). Refused (409) if it is the subdirectory of a key or contains one |
| `GET /api/mcp-servers` | Other MCP servers: `{servers: [{name, description, url, headers: [{name, set, env}], enabled, timeout, keys: [{id, name}], …}]}` – header values are never returned |
| `POST /api/mcp-servers` | `{name, url, description?, headers?: [{name, value}], enabled?, timeout?}`; `name`: 1–30 of `a-z 0-9 -`, starting with a letter (409 if taken) |
| `PATCH /api/mcp-servers/{name}` | Any field but `name`; `headers` replaces the list, a header with `value: null` keeps its stored value |
| `DELETE /api/mcp-servers/{name}` | Delete; the server is removed from the `mcp_servers` right of all keys |
| `POST /api/mcp-servers/{name}/test` | Connect and list the tools now: `{ok, server_info, duration_ms, tools: [{name, description, read_only, exposed_as}]}` or `{ok: false, error}` |
| `GET /api/mcp-servers/{name}/tools` | The server's tools from the cache the MCP endpoint uses (fetched if missing or stale): `{ok, tools: [{name, description, read_only, exposed_as}]}` or `{ok: false, error}` |

`expires_at` / `since` accept a unix timestamp or an ISO date.
