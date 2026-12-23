# Access keys and rights

Keys look like `mcpk_<43 random chars>`. Only the SHA-256 hash and a display prefix (`mcpk_abcdef`) are stored;
the secret is shown once on creation or rotation.

Create keys in the admin frontend, via the admin API, or on the command line:
```bash
proxy-ollama/scripts/create-key.sh <name> [read_only|read_write] [folder] [workspace|session]
docker compose exec mcp-server python -m app.cli list-keys
```

## Key fields

| Field | Meaning |
|---|---|
| `name`, `description` | Labels |
| `enabled` | Disabled keys get 401 immediately |
| `expires_at` | Optional; expired keys get 401 |
| `folder` | The key's **default folder** `<data root>/<prefix>/` (the display prefix at creation, unique also ignoring case). Fixed: rotating the key or renaming it does not change it. Created (mode 0700, with `workspace/` in workspace mode) when the key is created, with an admin-only `README.md` naming the key; see [dir-structure.md](dir-structure.md) |

## Rights (`rights` object)

| Field | Default | Meaning |
|---|---|---|
| `mode` | `read_only` | `read_only` or `read_write`. Effective mode = stricter of key mode and `MCP_SERVER_MODE` |
| `folder` | `""` | **Custom key folder** relative to the data root, used instead of the default folder: `""` = the default folder `mcpk_…/` (tool root `workspace/` inside it). A custom folder is the workspace itself (no `workspace/`): every dot entry is hidden from the tools, `CLAUDE.md` / `WORKSPACE.md` are read-only, `.sessions/`, `.skills/`, `.tools/` live in it. It must exist, must not contain a component starting with `.` or start with `mcpk_`, must not be excluded, and must not be, contain or lie in the folder of another key (409). Changing it moves no data |
| `tools` | `null` | `null` = all tools (also future ones), or a list of tool names. Write tools additionally need write mode |
| `extra_excludes` | `[]` | Additional excluded names on top of `MCP_EXCLUDE_NAMES` |
| `url_allow` | `[]` | Host patterns (`example.com`, `*.example.org`) the web tools may access; empty = all public hosts |
| `url_deny` | `[]` | Host patterns that are always refused (checked first) |
| `max_read_bytes`, `max_write_bytes`, `max_download_bytes` | `null` | Lower per-key limits; the server limit always applies |
| `run_code` | `false` | Allows code tools (`run_js`, `run_python`, `run_skill_script`, the temporary tools). Never implied by `tools: null`; works in both modes (runs on a copy unless `run_workspace`) |
| `run_workspace` | `false` | Scripts work live in the tool root at `/workspace` (read-write only if the effective mode is `read_write`); see [mcp-tools.md](mcp-tools.md#code-run_js-run_python) |
| `run_local_network` | `false` | Scripts may reach private addresses (LAN, Docker host) – never the MCP stack itself |
| `run_internet` | `false` | Scripts may reach public addresses |
| `skills` | `false` | Skills (see [mcp-tools.md](mcp-tools.md#skills)): `false` = off, `true` = all skills found for the key (also future ones), or a list of skill names. Never implied by `tools: null` |
| `create_skills` | `false` | Allows `create_skill` and `promote_temp_tool`: the model may write skills into `<key folder>/.skills/` (only names the `skills` right covers; needs `skills` and mode `read_write`). Never implied by `tools: null` |
| `file_mode` | `workspace` | Where the file tools work, exactly one: `workspace` (the key's workspace) or `session` (an own folder per session in `<key folder>/.sessions/`, chosen per request with the header `X-MCP-Session`; see [mcp-tools.md](mcp-tools.md#file-modes-workspace-and-session)). Changing it keeps all data |
| `session_ttl_days` | `null` | Lifetime of the key's new sessions in days (1–30); `null` = `MCP_SESSION_TTL_DAYS` of the server. A request may still choose its own (`session_ttl_days` of `/run`, `ttl_days` of `POST /sessions`), and the expiry of a single session can be changed later |
| `mcp_servers` | `[]` | Names of other MCP servers (see [mcp-tools.md](mcp-tools.md#other-mcp-servers)) whose tools the key may use. Never implied by `tools: null`; `mode`, `tools`, `folder` and the limits do **not** apply to them – the server's stored credentials decide what is allowed |
| `models` | `null` | Ollama models the key may use **via the proxy** (n8n, test client): `null` = all models, or a list of model names (an empty list = none). The proxy enforces it before a model call – the MCP server itself never calls a model – and asks the MCP server with the key on every `/run`, so changes take effect right away; a run is refused when the MCP server cannot be reached. Test sessions inherit the right |

Allowed tools = in `tools` (or all) AND (not a write tool OR effective mode is `read_write`) AND (not a code tool
OR (`run_code` AND the runner is configured)) AND (not a skill tool OR `skills` is not `false`) AND (not `create_skill` OR `create_skills`).
Plus the tools of every enabled server in `mcp_servers`. Rights changes take effect with the next request.

## Admin API

All endpoints need `Authorization: Bearer <MCP_ADMIN_TOKEN>`.

| Method & path | Purpose |
|---|---|
| `GET /api/overview` | Start page: `areas` (summaries of keys, MCP servers, sessions, logs of the last 24 h), `mcp` (version, start time `started_at`, counts), `runner`, `proxy` (status of the services) |
| `GET /api/config` | Effective server config, tool catalog, default rights |
| `GET /api/keys` | Keys incl. `calls_24h`, `failures_24h`, `last_used_at` |
| `POST /api/keys` | `{name, description?, enabled?, expires_at?, rights?, copy_of?}` → `{key, secret}`. `copy_of` (a key id, 404 if unknown): the new key is a copy – the frontend sends that key's settings, and the server copies its `CLAUDE.md` / `WORKSPACE.md` into the new default folder (`copied_context` lists them) and its skill folders `.skills/<name>/` into the new key's `.skills/` (`copied_skills`; symlinks are left out, a skill folder the new key has already is kept); files, sessions and temporary tools are not copied |
| `GET /api/keys/{id}` | One key |
| `PATCH /api/keys/{id}` | Any of the fields above; `rights` is merged with the current rights |
| `POST /api/keys/{id}/rotate` | New secret (old one stops working; also ends its test sessions) → `{key, secret}` |
| `POST /api/keys/{id}/test-session` | Test session for the proxy's test client → `{token, expires_at, key: {id, name}, proxy_url, proxy_port}`; 409 if the key is disabled/expired or `MCP_TEST_SESSION_SECRET` is not set. The token (`mcpt_<payload>.<HMAC>`, signed with `MCP_TEST_SESSION_SECRET`, payload: key id, expiry, fingerprint of the key's hash) is accepted by the MCP server as access key with that key's rights (log entries carry the key prefix plus "(test session)") and by the proxy instead of `OLLAMA_PROXY_API_KEY`. Rotating, disabling, expiring or deleting the key ends it |
| `DELETE /api/keys/{id}` | Delete (log entries are kept); `?delete_data=1` also moves its data to `<data root>/.trash/<folder>-<time>/` – the whole default folder, or only `.sessions/`, `.skills/`, `.tools/` of a custom folder (its user files stay) – and removes its sessions and temporary tools from the database → `{deleted, trash}` |
| `GET /api/keys/{id}/context` | `{folder, custom, files: {"CLAUDE.md": text\|null, "WORKSPACE.md": text\|null}, max_bytes}` |
| `PUT /api/keys/{id}/context/{name}` | `{text}` writes `CLAUDE.md` or `WORKSPACE.md` of the key folder (max. 256 KB); `null` or empty text deletes it |
| `GET\|PUT /api/context/shared` | The same for `<data root>/.shared/CLAUDE.md` (context of all keys) |
| `GET /api/keys/{id}/temp-tools` | The key's temporary tools (like `list_temp_tools`) |
| `DELETE /api/keys/{id}/temp-tools/{name}` | Deletes a temporary tool |
| `GET /api/logs` | Filters: `key_id` (or `none` = unauthenticated), `status` (`ok`/`denied`/`error`/`failed`), `tool`, `session_id`, `since`, `limit` (≤500), `offset`; entries carry `session_id` |
| `GET /api/sessions` | All sessions (also of deleted keys, `key_deleted: true`) until they expire; filters `key_id`, `q` (title or id) → `{sessions: [...], ttl_days, ttl_range}` |
| `GET /api/sessions/{id}` | Metadata, `transcript` (the turns) and `files: [{path, size, modified}]` |
| `GET /api/sessions/{id}/file?path=` | A file of the session as download (through the session's resolver: excluded names and symlink rules apply) |
| `PATCH /api/sessions/{id}` | `{ttl_days?, title?}` – `ttl_days` (1–30) sets the expiry to now + that many days |
| `DELETE /api/sessions/{id}` | Deletes the session with its folder and conversation |
| `GET /api/keys/{id}/skills` | Skills found in the key folder and `.shared`: `{enabled, skills: [{name, description, origin, location, allowed, allowed_tools?}], conflicts: [{name, used, shadowed}], invalid: [{location, error}], warnings}` |
| `GET /api/ollama-models` | The installed Ollama chat models for the key editor's model list, via the proxy's `/status`: `{ok, default_model, models: [{name, size, family, parameter_size}], message}`; `ok: false` with a `message` says why there are none (proxy not configured/unreachable, Ollama down) |
| `GET /api/dirs?path=` | Subdirectories of a data root path (for the custom folder picker; dot folders such as `.shared`/`.trash`, excluded names and the default key folders `mcpk_…` at the top are hidden and refused) → `{path, dirs, entries: [{name, empty}], can_create}` (`empty`: no entries at all, hidden and excluded ones included; `can_create`: a new folder here would be on level 1 or 2) |
| `POST /api/dirs` | `{"path": "a"}` or `{"path": "a/b"}`: creates an empty folder on the first level of the data root or one level below (201). Names: no leading dot, not `mcpk_…` at the top, none of `/ \ : * ? " < > \|`, max. 100 characters; excluded names are refused; 409 if it exists, 404 if the parent is missing |
| `DELETE /api/dirs?path=` | Deletes an **empty** folder (any level; hidden/excluded entries count as content → 409). Refused (409) if it is or contains the folder of a key |
| `GET /api/mcp-servers` | Other MCP servers: `{servers: [{name, description, url, headers: [{name, set, env}], enabled, timeout, keys: [{id, name}], …}]}` – header values are never returned |
| `POST /api/mcp-servers` | `{name, url, description?, headers?: [{name, value}], enabled?, timeout?, copy_of?}`; `name`: 1–30 of `a-z 0-9 -`, starting with a letter (409 if taken); `copy_of`: name of an existing server (404 if unknown) – a header with `value: null` takes that server's stored value |
| `PATCH /api/mcp-servers/{name}` | Any field but `name`; `headers` replaces the list, a header with `value: null` keeps its stored value |
| `DELETE /api/mcp-servers/{name}` | Delete; the server is removed from the `mcp_servers` right of all keys |
| `POST /api/mcp-servers/{name}/test` | Connect and list the tools now: `{ok, server_info, duration_ms, tools: [{name, description, read_only, exposed_as}]}` or `{ok: false, error}` |
| `GET /api/mcp-servers/{name}/tools` | The server's tools from the cache the MCP endpoint uses (fetched if missing or stale): `{ok, tools: [{name, description, read_only, exposed_as}]}` or `{ok: false, error}` |

`expires_at` / `since` accept a unix timestamp or an ISO date.
