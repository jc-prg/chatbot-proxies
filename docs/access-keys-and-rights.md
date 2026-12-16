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
| `run_code` | `false` | Allows code tools (`run_js`). Never implied by `tools: null`; works in both modes (runs on a copy) |

Allowed tools = in `tools` (or all) AND (not a write tool OR effective mode is `read_write`) AND (not a code tool
OR (`run_code` AND the runner is configured)).
Rights changes take effect with the next request.

## Admin API

All endpoints need `Authorization: Bearer <ADMIN_TOKEN>`.

| Method & path | Purpose |
|---|---|
| `GET /api/config` | Effective server config, tool catalog, default rights |
| `GET /api/keys` | Keys incl. `calls_24h`, `failures_24h`, `last_used_at` |
| `POST /api/keys` | `{name, description?, enabled?, expires_at?, rights?}` → `{key, secret}` |
| `GET /api/keys/{id}` | One key |
| `PATCH /api/keys/{id}` | Any of the fields above; `rights` is merged with the current rights |
| `POST /api/keys/{id}/rotate` | New secret (old one stops working) → `{key, secret}` |
| `DELETE /api/keys/{id}` | Delete (log entries are kept) |
| `GET /api/logs` | Filters: `key_id` (or `none` = unauthenticated), `status` (`ok`/`denied`/`error`/`failed`), `tool`, `since`, `limit` (≤500), `offset` |
| `GET /api/dirs?path=` | Subdirectories of a workspace path (for the subdir picker) |

`expires_at` / `since` accept a unix timestamp or an ISO date.
