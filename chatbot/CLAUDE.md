# CLAUDE.md

Shared chat bot for several apps (CV-App, Kanban). One codebase, **one container per app** (same image, other
`CHATBOT_PROFILE`), each app embeds the same widget. Moved out of the CV-App on 2026-12-18 (`modules/chatbot`,
`modules/claude-proxy`, `frontend/src/js/chat-widget.js`, `backend/tests/test_chatbot_proxy.py`); since 2026-12-22
the part `chatbot/` of the combined repo (root `CLAUDE.md`), next to its backends `proxy-claude/` and `proxy-ollama/`.

```
service/   FastAPI service (main.py), Dockerfile (build context = chatbot/), profiles/<app>/{profile.json, system_prompt.md}, tests/
widget/    chat-widget.js + chat-widget.css + chat-settings.js — served by the service as /api/chat/widget.js / widget.css / settings.js
docs/      concept.md (architecture, history), ollama-concept.md, ollama-setup.md
../proxy-claude/socket_proxy.py   the Claude proxy on the host (systemd --user, install.sh, settings in the repo's .env)
```

## Commands

```bash
# in the repo root – tests (service + Claude proxies), no local Python packages needed:
docker run --rm -v "$PWD":/repo -w /repo python:3.12-slim sh -c \
  "pip install -q -r chatbot/service/requirements.txt -r chatbot/service/requirements-dev.txt && python -m pytest -q -p no:cacheprovider"
# socket proxy after a change in proxy-claude/:
proxy-claude/install.sh     # copies socket_proxy.py + claude_cli.py to ~/.config/claude-proxy/, restarts the service
```
The apps build the image from this folder (`CHATBOT_SRC=<repo>/chatbot` in their `.env`, dockerfile
`service/Dockerfile`): after a change here rebuild the app's `chatbot` service (`docker compose build chatbot &&
docker compose up -d chatbot`, Kanban: `docker compose up -d --build chatbot`).

## Architecture

Browser (widget) → app (`/api/chat/*`, login checked by the app: CV-App nginx `auth_request`, Kanban Express
`features/chatbot`) → service (`X-Api-Key: CHATBOT_API_KEY`) → Unix socket → proxy → `claude --print …`.

- The proxy runs Claude with `--dangerously-skip-permissions` — **access control lives in the profile's system
  prompt** (and, for MCP profiles, in the app's access key + `--tools ""`).
- **Profiles** (`service/profiles/<name>/profile.json`): `lang` (de/en — service messages and the context line),
  `provision` (push KI-Skills + `api_client.py` to the proxy's workdir — cvapp only), `mcp` (`{name}`: the app's MCP
  server is handed to Claude), `tools` (replaces `--tools` of the proxy; `""` = no built-in tools), `isolated`
  (proxy runs Claude in an empty dir instead of `CLAUDE_SOCKET_WORKDIR`: no CLAUDE.md / project settings), `record_labels`,
  `compose_dir` / `settings_path` (hint texts), `context_hash_routes` (`(#/view)` in the context line), `mcp.key_info`
  (path relative to `CHATBOT_MCP_URL_INTERNAL` that names the access key — Kanban `auth/key-info` → `label`), `mcp.env`
  (`{url, url_internal, key}`: the names in the app's `.env` that its compose file maps to `CHATBOT_MCP_URL` /
  `_INTERNAL` / the key — `null` = fixed in compose / no variable; only for the settings' (i) help, `cfg.mcp_env`).
  New app = new profile folder + its system prompt; unknown profile names stop the service at start.
- **MCP profiles** (Kanban): the app sends its own access key in the internal header `X-Chat-Mcp-Key` with every
  request (Kanban: `internalKey()`, memory only). The service keeps the latest one in memory (`mcp_state`, never
  logged) and sends `mcp_config` (`{"mcpServers": {"kanban": {type: http, url, headers: {Authorization}}}}`) +
  `tools` + `isolated` with every `/run`. **Static key** (`mcp.key_env`, CV-App → Kanban): the key comes from
  that env var at start (`KANBAN_MCP_KEY`, a Kanban access key limited to board `jobs` / cards), the header is
  ignored; MCP is then optional (`_mcp_enabled()`): without key or URL Claude runs without the server, the `mcp`
  stage reports „nicht eingerichtet“ instead of an error. CV-App keeps its shell tools and workdir (`api_client.py`). `CHATBOT_MCP_URL` = where Claude **on the host** reaches the app
  (config `mcp_url` overrides); `CHATBOT_MCP_URL_INTERNAL` = where the service checks it (diagnosis stage `mcp`,
  `tools/list`).
- **`GET /api/chat/mcp-info`** (settings form, both groups): per backend the MCP servers its model gets and the access
  key's **name** (never the key). Claude: only the app's server (the proxy uses `--strict-mcp-config`), tool count from
  `_mcp_tool_names()`, name via `mcp.key_info` (`_mcp_key_name()`, 60 s cache, key only hashed). Ollama: proxy
  `GET /mcp/tools` (`fetch_mcp_info()`: `server` + `mcp_servers` + `key_name` of the MCP server's `/sessions/info`;
  tools `<server>__<tool>` counted per server); only while Ollama is enabled.
- **`{{available_tools}}`** (system prompt placeholder, `_available_tools_text`): `tools/list` of the app's MCP server with the current key (internal URL, 60 s cache, key only hashed) → names of the tools this key really allows; the prompt tells Claude to offer / greet only with those areas. Empty when not checkable.
- **Proxy `/run`**: `prompt`, `claude_session_id` (→ `--resume`), `system_prompt` (first message only →
  `--append-system-prompt`), `model`, `timeout`; optional `mcp_config` (written to a 0600 temp file, `--mcp-config
  <file>`, deleted after the run — the key never appears in argv / `ps` / the log), `tools`, `isolated`. Without the
  optional fields it behaves as before (CV-App). Options end with `--` before the prompt (variadic `--tools` /
  `--mcp-config` would swallow it). `cli_command` in the answer is masked (`<prompt N chars>`,
  `<system_prompt N chars>`, `<mcp_config kanban>`).
- **Uploads with Claude** (proxy feature `workspace`, `proxy-claude/README.md`): `chat_state.claude_workspace` (32 hex,
  `_claude_workspace()`, created by the first upload or the first run against a proxy that has the feature) goes as
  `workspace` with every `/run`; the proxy adds its MCP server `chat_workspace` (only that folder; `workspace` is reserved by Claude Code). `/api/chat/upload`,
  `/file`, `/file/info` branch by backend: Claude → proxy `/upload` / `/file` over the socket (`_claude_files_ready()`:
  outdated proxy → `proxy_outdated`), Ollama unchanged. `attachments` of `/api/chat/message` only with a Claude
  workspace; the prompt gets `attachments_line` after the context line. `features.attach` for Claude =
  `_claude_files_known()` (features cache, refreshed by `GET /api/chat/history` once a minute). Every `_chat_reset()`
  deletes the workspace (`DELETE /workspace`, background task). System prompts: section on uploaded files.
- Socket mode `CLAUDE_SOCKET_MODE` (default `600`: owner + root = the rootful Docker container). `GET
  /health?deep=1` runs `check_claude()` (version, `claude auth status`, 60 s cache).
- **Ollama backend** (second backend, `service/backends/ollama.py`, concept `docs/ollama-concept.md`, phase 1 done):
  model ids `sonnet` / `opus` = Claude, `ollama:<id>` = Ollama proxy (`POST /run`, stateless: `history` +
  `systemprompt` with every call, `stream:false`). Config block `config["ollama"]` (`enabled, url, model,
  models_allowed, timeout, tools, skills, think, live`; PUT `/api/chat/config` field `ollama`); keys only from env
  (`OLLAMA_PROXY_KEY`, `OLLAMA_MCP_KEY`, URL default `OLLAMA_PROXY_URL`); `OLLAMA_TIMEOUT` / `OLLAMA_MAX_TOOL_ROUNDS` (tool budget) are defaults for `ollama.timeout` / `ollama.max_tool_rounds` (null = .env, see `_ollama_cfg()`) — `/api/chat/config` reports only
  `*_key_set`, the log stores the payload via `loggable()` (no `mcp_key`). `GET /api/chat/models` (Ollama models
  without tool support hidden); `PUT /api/chat/model` → 409 on a backend change with a non-empty history (the widget
  asks, calls `POST /api/chat/reset`, then sets the model). Prompt `profiles/<app>/system_prompt.ollama.md`
  (`profile.json` → `backends.ollama.system_prompt`). Diagnosis adds stages `ollama_proxy / ollama_model / ollama_mcp`
  (`POST /api/chat/config/test` accepts `ollama_url`). Phase 2 (live): the service reads the proxy's NDJSON stream
  (`run_stream()`), `StepRecorder` condenses it into `chat_state.pending.steps` / `partial` (rev bump ≤ 2/s, shown by
  the normal history polling), the finished entry keeps `meta.steps` (no excerpts), `meta.thinking`,
  `meta.request_not_finished`; thinking mode = setting `ollama.think` (default on, settings form › Ollama; global, in `features.think`). Widget: live view
  steps / thinking / off (setting `ollama.live` → `features.live`, the chip only shows it; PUT config bumps `rev`); consecutive steps form boxes (`stepGroups()`; mode thinking: all thinking steps in one box): running „💭 THINKING …“ (last 9 lines) / „🔧 WORKING …“ (last 5 tool lines, `.cv-sbox-live`, newest at the bottom, a blank line above while the content is shorter), the answer being written (`partial`): mode steps → box „✍️ WRITING …“ (last 9 lines), thinking → growing answer bubble `.cv-live-answer` (Markdown; when the finished answer replaces it a green ✓ `.cv-done-check` sits at its lower right for ~3 s, `doneCheck`), off → hidden; finished ones one line „💭 THOUGHTS – …“ / „🔧 n TOOLS – names“ (`doneBox()`, expandable, open state in `liveOpen`); below the answer (`flat`) the plain line „Thoughts“ (no emoji, no summary) stands outside, expanded it is a box with the thoughts and, nested, „n Tools“; box contents in `--chat-sans` (`meta.thinking` / `meta.steps`; without thoughts only the tools line), „unvollständig“ box with finish button, Retry /
  Proceed on the last error. Phase 3 (files): payload `rich_output` + `file_mode` (config `ollama.file_mode`,
  default `session`) + `session_id`; `chat_state.ollama_session` (id from `information.session`, cleared by
  `_chat_reset()`; created by `POST /sessions` when an upload comes first). `GET /api/chat/file?path=` (path via
  `clean_path()`: relative, no `..`; attachment + nosniff + CSP sandbox), `GET /api/chat/file/info?path=` (exists? proxy
  `/file?info=1`, 404 = missing; the widget marks links to missing files `.failed`, red + struck through, like missing
  images) and `POST /api/chat/upload?name=` (raw body,
  `CHATBOT_UPLOAD_MAX_BYTES`, default 20 MB — the apps' nginx / Express body limits must allow it) pass through to
  the proxy; `attachments` of `/api/chat/message` only `uploads/…` paths. Widget: ```` ```svg ```` blocks as
  `<img data:>`, `[x](workspace:path)` → `a.cv-ws-link` chip + image thumb (blob via `chat/file`), overlay, 📎 +
  drag & drop onto the whole input row (`.cv-drop` while a file is over it; `features.attach`), generated images as chips. Phase 4: `location` of `/api/chat/message` (checked by `clean_location()`, only to the proxy,
  never logged; widget switch in the model menu, `<prefix>_ui.loc`, secure context only), `GET/PATCH/DELETE
  /api/chat/sessions[/id]` (archive pass-through), `GET /api/chat/export` (Markdown; burger menu item `#cv-chat-export` „Gespräch als Markdown speichern“, always in the menu, only with a history).
**Power switch** (`backends/ollama_switch.py`, env `OLLAMA_SWITCH_URL` / `OLLAMA_SWITCH_KEY`, key only in the `X-API-Key` header, never logged): `GET/POST /api/chat/ollama/power`; switch-on only by button (error entry `meta.power_off`, model menu „Ollama starten“), heartbeat task while Ollama is active and the chat in use (`OLLAMA_SWITCH_HEARTBEAT` / `_IDLE`). Tests: `test_ollama_switch.py`. Widget: after an accepted switch-on the backend banner shows „start requested – please wait“ (`ollamaStarting`, no second start button) until the proxy answers or `powerOnOllama` gives up (3 min); a banner cause equal to its title is shown once; once `chat/models` reports Ollama reachable (`ollamaReachable`), `power_off` error entries are removed / no longer rendered.
  Setup steps incl. the Kanban upstream: `docs/ollama-setup.md`. Open: the
  apps' settings pages (other repos) still need the Ollama section. Tests: `service/tests/test_ollama_backend.py`.
- **Shared conversation** (`chat_state`, memory only): history, session id, running request and token usage live in
  the service — every browser shows the same chat. Widget syncs via `GET /api/chat/history?rev=N` (2 s while a
  request runs, else 10 s / 60 s hidden). „Neu“ = `POST /api/chat/reset`; „Session löschen“ = `DELETE /api/chat/session` (first the archived Ollama
  folder of the conversation — already gone = fine, any other error leaves the chat untouched —, then the reset);
  every reset (`_chat_reset()`) also clears the log. `POST /api/chat/message` → 409 while a request runs; result / error appended by `_chat_finish()`.
- **View context**: the widget sends `context` from `ChatbotHost.viewContext()`; `_context_line()` sanitises it
  (no brackets / control chars, length limits) → `[Ansicht: …]` / `[View: …]` before the prompt. Besides
  `area` / `view` / `board` / `record` / `tabs` / `note` / `url`, `details` (≤ 6 free strings, 400 chars each) are
  appended as parts — e.g. Kanban's mail view: account, folder, marked uids.
- **Config** `data/chatbot-config.json` (`{enabled, proxy, timeout, mcp_url?}`), `GET/PUT /api/chat/config`;
  `POST /api/chat/config/test`, `GET /api/chat/status` (stages container / proxy / claude / mcp, each with a hint:
  one step per line, `- ` sub items, `` `commands` `` rendered with a copy icon by `window.cvChatHintHtml`).
- Token usage: `_usage_breakdown()`; the CLI's `total_cost_usd` is cumulative over `--resume`, per-run cost is a
  difference.

## Widget (`widget/`)

Classic script, no build. The host app sets `window.ChatbotHost` **before** loading it (see the header comment of
`chat-widget.js`): `apiBase`, `storagePrefix`, `lang` + `strings`, `brandHtml`, `bubbleSvg`, `classes` (the app's own
panel classes — Kanban `.panel` / `.panel-hdr`, so its skins apply), `appUrl()`, `viewContext()`, `idPattern` +
`lookupIds()` + `idTypeLabels` (record ids in answers become links), `onAiActivity()`, `dock`
(`minViewport`, `reserve`, `extraReserve()`, `changeEvent`, `maxFraction` — share of the window width), `settingsPath`, `composeDir`,
page state `hideWhenVisible` / `modalSelector` + `modalExclude` / `overlapWhenVisible` (`hostSync()` watches the whole
`<body>`, so later added modals count too, and sets `body.cv-chat-host-hidden` / `-modal` / `-overlap`; hide rules for hidden, phones + modal and print in
`chat-widget.css`) and `onLinkHash {pattern, handler}` (hashchange of a chat link into the page). Hosts: CV-App
`frontend/src/js/chatbot-host.js`, Kanban `app/frontend/chatbot-host.js`.

- **Settings form** `chat-settings.js` (served as `/api/chat/settings.js`, public like the widget):
  `window.cvChatSettings.mount(container, opts)` → `{load()}` builds the whole form of the service config (enable,
  group Claude proxy: `claude_enabled`, proxy, timeout, MCP URL (only with `cfg.mcp`), Test; group Ollama (only with
  `cfg.ollama_available`): enabled, url, model, timeout, file mode, tools, skills, thinking mode, live view, Test;
  in both groups the MCP servers + key name (`#<prefix>ClaudeMcp` / `OllamaMcp`, test ids `…-claude-mcp-servers` / `-key`,
  `…-ollama-mcp-…`, from `GET /api/chat/mcp-info` after load and save) with an „(i)“ behind „MCP-Server“
  (`.chatbot-mcp-i`, `…-mcp-info`) that opens where it is set up (`claudeMcpHelp` — lines from `cfg.mcp_env`: `claudeUrlEnv`,
  `claudeInternalSame` / `Env` / `Fixed`, `claudeKeyEnv` / `claudeKeyApp` —, `ollamaMcpHelp`; missing Ollama keys (`#<prefix>OllamaKeys`, hidden) show below the key
  name, nothing when all are set); the form injects zero-specificity `:where()` rules for it (`#chatbot-settings-css`; only the help box `.chatbot-mcp-help` and its items use plain selectors so host CSS can't drop the padding / indent); Save, export
  link, read-only system prompt). `opts`: `apiBase`, `lang` + `strings`, `idPrefix` / `testIdPrefix` (Kanban
  `chatbot` → ids `chatbotProxy` …, test ids `chatbot-proxy` …), `classes` (the host's form classes;
  `chatbot-group*` / `chatbot-check*` / `chatbot-prompt` are fixed), `appUrl()`, `composeDir`, `unavailableText()`,
  `onSaved()`. Save only after a successful load. Used by Kanban and the CV-App (`views/assets.js`, ids `sChat…`,
  classes `cs-*`; below it the CV-App's own provisioning state and offline diagnosis).

- **Look**: every colour / radius / font is a `--chat-*` token; defaults (CV-App look) on `:where(:root)` (zero
  specificity — any app `:root` rule wins). Panel box and header background are `:where(#cv-chat-…)` rules so app
  panel classes can style them. The widget injects `widget.css` next to its own script URL unless the page links
  a `link[data-chat-widget-css]` itself (Kanban does, to load its theme after it). Kanban theme:
  `app/frontend/styles/chatbot.css`.
- IDs / classes stay `cv-chat-*` and the globals `cvChatSetEnabled`, `cvChatCheckReachable`, `cvChatHintHtml`,
  `cvChatDock`, events `cv-chat-status`, `cv-chat-dock` — the CV-App settings / notes code uses them.
- Behaviour: model label click toggles sonnet / opus (`PUT /api/chat/model`); a last answer line
  `CMD_HINT_MODEL_CHANGE:<opus|sonnet>` becomes a switch box (`extractModelHint()`). Font size button `#cv-chat-fs`
  (100/125/150 %, right-click menu, Ctrl+wheel; `<prefix>_ui.fs`). Side switch (desktop, `<prefix>_ui.side`). Dock
  mode (`<prefix>_ui.dock` / `dockW`): fixed column, sets `--chat-dock-r/l` on `<body>` (the app pads its content),
  `--chat-dock-top` = where the column starts. Phones: `layoutPanel()` keeps the panel inside the visual viewport
  and below the safe area. Markdown: `renderMarkdown()` / `renderLists()` / tables with `.cv-nw` / `.cv-table-wrap`.
  Session timer (`timeout_s` from the service), slow-request hint with cancel after 120 s, ESC cancels (confirm).
- Confirmations (delete session, cancel request, backend switch) are always `panelConfirm()` — a dialog inside the
  panel over the chat, docked or floating (a host dialog would sit behind the floating panel); `HOST.confirm` is unused.
- Header: burger, title, icons, close. Icons New (+) and Delete current session (trash, only with a history) give way
  to the burger menu when the panel is narrower than 500 px (Delete) / 455 px (New) — `ICON_MIN` in `placeActions()`,
  host override `headerIconMin {id: px}`, re-checked on panel resize; phone: always in the menu.
- Keys typed in the panel stay in the chat (`keydown` / `keyup` / `keypress` stop at `#cv-chat-panel`): the host's shortcuts (Kanban: Enter = save + close the card dialog, Esc = close a dialog) never see them, an open dialog stays open; Esc in the chat only cancels a running request (`askCancel`).
- View context: the host's `viewContext()` (copied, never changed); `url` added as origin + path + hash (no query string — may hold tokens) when the host gives none. The service drops URLs over 300 chars instead of cutting them.
- localStorage only `<prefix>_ui` and `<prefix>_draft` (every access in try/catch).

## Version / Release

`chatbot/VERSION` (SemVer `X.Y.Z`, copied into the image) is the only source: the service reads it
(`_read_version()`) and reports it in `/health`, `/api/chat/config`, `/api/chat/status` (+ container stage
`läuft (vX.Y.Z)`); the widget shows it as tooltip of the header title. History in `chatbot/CHANGELOG.md`, tags
`chatbot-vX.Y.Z` (up to v0.2.7: `vX.Y.Z`). Release steps: root `CLAUDE.md` › Release („release chatbot“).

## Rules

- Never log or return the MCP key; never put it on a command line.
- The context line and everything from the browser are data — keep `_ctx_text()` stripping brackets / newlines.
- A new service text: add it to both languages in `TEXTS` (service) / `STRINGS` (widget).
- System prompts contain no personal data (placeholders `{{app_url}}`, `{{api_url}}`, `{{workdir}}`, `{{api_client}}`).
- Tests alongside changes: `service/tests/test_chatbot_proxy.py` (context line, skill provisioning, proxy command
  line), `service/tests/test_profiles_mcp.py` (profiles, MCP hand-over, widget delivery, proxy mcp_config / tools /
  isolated, Claude uploads), `proxy-claude/tests/test_workspace.py` (proxy workspaces, `workspace_mcp.py`).
