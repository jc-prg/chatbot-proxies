# Changelog – proxy-ollama

(Before the merge the versions were only tagged: v0.1.1 → tag `proxy-ollama-v0.1.1`.)

## v0.4.0 — 2026-12-23

- **Session files stay flat in the session folder**: in session mode a path starting with `workspace/` or `files/`
  now means the session root (`workspace/a.png` = `a.png`). Files the model saved under such a path no longer end up
  in a subfolder that neither the model nor the chat client finds; an old folder of that name is no longer listed.
- The session note in the system prompt tells the model to save files directly in the root (no subfolders unless
  asked) and that `workspace:` is only the link prefix, not a folder. `generate_image`'s example path is now a plain
  file name.
- **File existence check**: `GET /file?path=…&info=1` answers whether a workspace file exists (`file_info`, 404 if
  missing) without downloading it – the chat bot uses it to mark links to missing files.

## v0.3.0 — 2026-12-23

- **Admin README per key folder**: every key folder has a note for the admin naming its key (name, id, prefix,
  folder, file mode, description, created) – `README.md` in a default folder, `.README.md` in a custom one. No tool
  or chat client can read it. Written when a key is created and at server start, updated on rename, rotate and
  rights changes; moved to `.trash` with the key's data.
- **Copy a key** now also copies its skills (`.skills/`, without symlinks).
- **Copy an MCP server**: *Copy* button on the server card (API `copy_of`); the new server keeps the stored header
  values unless new ones are typed, and no key is granted it.

## v0.2.0 — 2026-12-23

Fresh start: the data layout changed and there is no migration (see `docs/dir-structure.md`). Point `MCP_DATA_ROOT`
at an empty directory and create the keys again (`init-keys.sh`, admin frontend).

- **Data root** `MCP_DATA_ROOT` (replaces `MCP_WORKSPACE_DIR`) with `.shared/` (skills and `CLAUDE.md` for all keys),
  `.trash/` and one folder per access key: by default `mcpk_<prefix>/` with `workspace/` inside, or a custom folder
  (right `folder`) in which every dot entry is hidden and `CLAUDE.md` / `WORKSPACE.md` are read-only. Key folders
  can't overlap.
- **File mode** right `file_mode`: a key works either in its workspace or in per-session folders. Conversations are
  recorded in `<key folder>/.sessions/<id>/transcript.jsonl` in both modes.
- **Skills** are found in `<key folder>/.skills` and `.shared/.skills` (`.claude/skills` is no longer read).
- **Context:** `CLAUDE.md` / `WORKSPACE.md` of the key folder and `.shared/CLAUDE.md` go into the proxy's system prompt
  (`GET /context`; `/run` field `context: false` turns it off; limit `MCP_CONTEXT_MAX_BYTES`). The admin API edits
  them.
- **Temporary tools:** `save_temp_tool`, `list_temp_tools`, `run_temp_tool`, `promote_temp_tool`, `delete_temp_tool`
  (right `run_code`). They are kept in `<key folder>/.tools/` and deleted after `MCP_TEMP_TOOL_TTL_DAYS` (30) without use.
- **Proxy:** `file_mode: "workspace"` is accepted as an alias of `"directory"`; asking for the file mode the key
  doesn't use gets 403 `file_mode_not_allowed`; `session_id` works in both modes; the key's temporary tools are listed
  in the system prompt.
- **Admin:** now called "Ollama Proxy Admin". New: copy a key (same settings, own folder, its context files), a custom
  folder picker, and a file mode choice. Deleting a key can move its data to `.trash/`. Row actions are icon buttons
  with tooltips.
- **CLI / scripts:** `create-key.sh <name> [mode] [folder] [workspace|session]`, `init-keys.sh [mode] [folder]`.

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
