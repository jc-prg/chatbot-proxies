# proxy-claude

Two host-side proxies for the `claude` CLI (subscription login on the host, so no Docker), each a systemd `--user`
service. Both forked from an earlier Claude proxy (2026-12-02) and share `claude_cli.py`; what Claude may do
stays in each proxy.

| | `socket_proxy.py` — `claude-proxy.service` | `http_proxy.py` — `n8n-claude-proxy.service` |
|---|---|---|
| For | the chatbot containers (jc://flow/ and other apps) | n8n workflows (and the test client) |
| Reached via | Unix socket (`CLAUDE_SOCKET_PATH`, mode 600), no auth | HTTP `CLAUDE_N8N_HOST:CLAUDE_N8N_PORT`, `X-API-Key` |
| Claude runs with | `--dangerously-skip-permissions`, tools from `CLAUDE_SOCKET_EXTRA_ARGS` / the request, `--resume`, MCP config of the app | **no tools** (`--tools ""` + `--disallowedTools`), guard prompt, empty workdir, no session |
| Settings | `.env` section A (`CLAUDE_SOCKET_*`) | `.env` section B (`CLAUDE_N8N_*`) |

`claude_cli.py`: `env()` (prefixed name, then the name before the merge), `claude_env()` (the reduced environment –
the shared `.env` holds the keys of all parts, none of them reaches Claude), `parse_result()` (CLI JSON → dict or
`CliError`), `ClaudeCheck` (`claude --version` + `claude auth status`, 60 s cache, for `GET /health?deep=1`).

## Install / update

```bash
proxy-claude/install.sh            # socket proxy (default)
proxy-claude/install.sh n8n        # n8n proxy
proxy-claude/install.sh all
loginctl enable-linger $USER       # optional: keep running without a login
```
`install.sh` creates the repo's `.env` from `.env.example` if missing, fills in `CLAUDE_BIN`, generates
`CLAUDE_N8N_API_KEY`, copies `claude_cli.py` + the entry point to `~/.config/<service>/`, writes the unit
(`EnvironmentFile=<repo>/.env`) and restarts it, then waits for `/health`. Run it again after a change in
`proxy-claude/` or `.env`. An old per-proxy file (`~/.config/claude-proxy/env`, `~/.config/n8n-claude-proxy/env`) is
taken over once: its values go to `.env` under the new names (only where `.env` has none), the file is renamed to
`env.migrated`.

The socket proxy also creates the socket directory (and `/etc/tmpfiles.d/claude-proxy.conf` for `/tmp` / `/run`,
so Docker does not create it as root after a reboot). Check:
`curl --unix-socket /tmp/claude-sockets/proxy.sock 'http://proxy/health?deep=1'`.

## Socket proxy API (chatbot)

`POST /run` `{prompt, claude_session_id?, system_prompt?, model?, timeout?, mcp_config?, tools?, isolated?, workspace?}` →
`{response, claude_session_id, raw, cli_command}` (masked command line); `POST /provision` (skills + `api_client.py`
into the workdir, for profiles with `provision`); `GET /health[?deep=1]` (`features`: optional `/run` fields this version knows).

**Chat workspaces** (feature `workspace`): one folder per conversation, `<CLAUDE_SOCKET_WORKSPACE_DIR>/<id>/` (id = 32
hex chars from the chatbot, mode 700). `POST /upload?workspace=&name=` (raw body, ≤ `CLAUDE_SOCKET_UPLOAD_MAX_BYTES`)
→ `{path: "uploads/<ms>-<name>", name, size}`; `GET /file?workspace=&path=[&info=1]` (relative path, no escape via
`..` / symlinks; 404 = missing); `DELETE /workspace?workspace=`. A `/run` with `workspace` adds the stdio MCP server
`chat_workspace` (Claude Code reserves the name `workspace`; `workspace_mcp.py <dir>`: `list_files`, `read_file` — text, images —, `write_file`, `delete_file`, nothing
outside the folder) to the MCP config, so profiles without built-in tools (Kanban, `--tools ""`) can work with uploads;
profiles with `Read` open PDFs via the absolute path `list_files` reports. Folders untouched for 7 days are removed
when the proxy starts.
Details: `chatbot/CLAUDE.md` › Architecture.

## n8n proxy API

`POST /run`, header `X-API-Key: <CLAUDE_N8N_API_KEY>` (or `Authorization: Bearer <key>`):

```json
{ "model": "claude-haiku-5-5", "systemprompt": "You extract data as JSON.", "prompt": "…" }
```
| Field | Required | Meaning |
|---|---|---|
| `prompt` | yes | the prompt |
| `systemprompt` | no | the workflow's system prompt (subordinate to the server-side guard prompt) |
| `model` | no | else `CLAUDE_N8N_MODEL`; optionally restricted by `CLAUDE_N8N_ALLOWED_MODELS` |
| `timeout` | no | seconds, 30–900 |

Answer (always `application/json`):
- Claude returns a JSON object (also in ```` ```json ```` blocks, with text around it, trailing commas, single quotes …): the repaired object
- Claude returns a JSON array: `{"data": […]}`
- otherwise: `{"answer": "…"}`
- errors: `{"error": "…", "code": "…"}` with HTTP 400/401/404/413/429/500/504

Successful answers also carry `information` (`_information` if Claude used that key itself):
```json
"information": {
  "model": "claude-haiku-5-5", "models_used": ["claude-haiku-5-5"],
  "duration_ms": 2776, "claude_duration_ms": 1588, "api_duration_ms": 1438,
  "tokens": {"input": 2, "output": 46, "cache_creation": 567, "cache_read": 747, "total": 1362},
  "cost_usd": 0.00014407, "stop_reason": "end_turn"
}
```
`duration_ms` is the total time in the proxy, `cost_usd` the list-price equivalent (not billed with a subscription).

- `GET /health` → `{"status":"ok"}`; with key also the configuration, with `?deep=1` the CLI / login check.
- `GET /` → the test client (`client.html`).
- `GET /models` (key) → the model list; `source`: `allowed_models` (`CLAUDE_N8N_ALLOWED_MODELS`), `api` (Anthropic
  Models API with `CLAUDE_N8N_MODELS_API_KEY` – only for the list, claude keeps using the subscription login; cached
  `CLAUDE_N8N_MODELS_LIST_TTL`, `&fresh=1` reloads) or `config` (`CLAUDE_N8N_MODELS`, also the fallback when the API
  fails: `api_error` / `api_error_code` = `key_invalid_or_expired`, `key_permission_denied`, `rate_limited`,
  `api_unavailable`, `api_unreachable`; also in `GET /health` › `models_api`). `?check=1` probes every model with a
  tiny request and remembers it `CLAUDE_N8N_MODEL_CHECK_TTL` seconds (`available: null` = not checked yet).
- `GET /models/check?model=<id>` (key) probes one model (`available`, `error`); the test client uses it for a
  model id typed in by hand.

### n8n: HTTP Request node
- Method `POST`, URL `http://host.docker.internal:8098/run`
- Authentication: *Generic Credential Type → Header Auth*, name `X-API-Key`, value = the key
- Body: JSON, e.g. `{"systemprompt": "...", "prompt": "{{ $json.text }}"}`
- Timeout in the node options ≥ `CLAUDE_N8N_TIMEOUT`

Arrays come back as `data`; add a *Split Out* node on `data` for one item per entry. The Ollama proxy
(`proxy-ollama`) has the same API: a workflow switches by changing URL and key.

### Hardening
- guard system prompt first, the workflow's prompt fenced in `<n8n_systemprompt>`, a reminder at the end
  (`--system-prompt` replaces Claude Code's default prompt)
- `--tools ""` + `--disallowedTools …`, no `--dangerously-skip-permissions`, `--strict-mcp-config`, `--safe-mode`,
  `--disable-slash-commands`, `--no-session-persistence`
- empty working directory, reduced environment (no key of `.env` reaches claude), prompt via stdin
- concurrency limit (`CLAUDE_N8N_MAX_CONCURRENT`, else 429), body limit (`CLAUDE_N8N_MAX_BODY_BYTES`)

## Tests

In the repo root (no Claude call): `pytest` runs `proxy-claude/tests` with the chatbot tests (command in the root
`CLAUDE.md`). Locally: `CLAUDE_N8N_API_KEY=test-key-123456 CLAUDE_N8N_PORT=18098 python3 proxy-claude/http_proxy.py`,
then http://localhost:18098/.
