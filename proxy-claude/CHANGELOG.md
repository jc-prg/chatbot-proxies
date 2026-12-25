# Changelog – proxy-claude

## v0.1.3 — 2026-12-25

- Uploads: the MCP server of the chat workspace is now called `chat_workspace` — Claude Code reserves the name
  `workspace` and did not load it, so Claude could not open uploaded files. Update with `install.sh socket`.

## v0.1.2 — 2026-12-25

- Chat workspaces for uploads (feature `workspace`): `POST /upload`, `GET /file`, `DELETE /workspace`, one folder per
  conversation under `CLAUDE_SOCKET_WORKSPACE_DIR` (default `~/.local/state/claude-proxy/workspaces`), upload limit
  `CLAUDE_SOCKET_UPLOAD_MAX_BYTES` (20 MB). A `/run` with `workspace` gives Claude the new MCP server
  `workspace_mcp.py` (list / read / write / delete, only inside that folder). Folders untouched for 7 days are removed
  at start. `install.sh` copies the new file.

## v0.1.1 — 2026-12-22

First tagged version (0.1.0 was never tagged) in the combined repo: the chatbot's socket proxy (formerly `proxy/` of the chatbot repo) and the n8n
Claude proxy (formerly `../claude-proxy`, no history) in one folder.

- Shared core `claude_cli.py`: configuration, reduced environment, CLI result parsing, cached health check.
- Settings from the repo's `.env` with prefixed names (`CLAUDE_SOCKET_*`, `CLAUDE_N8N_*`, shared `CLAUDE_BIN`);
  the names before the merge still work as fallback. `install.sh [socket|n8n|all]` takes over the old
  `~/.config/<service>/env` once.
- Security: the socket proxy no longer passes its whole environment to Claude (which has Bash) – only HOME, USER,
  LANG, PATH …, `CV_APP_DIR` and the names in `CLAUDE_SOCKET_ENV_PASSTHROUGH`. With the shared `.env` it would
  otherwise have seen the keys of all parts.
- Socket proxy: a claude that cannot be started now answers 500 instead of dropping the connection; error texts as
  in the n8n proxy (`claude error (code N): <result or stderr>`).
- n8n proxy: `GET /health?deep=1` reports the detailed CLI check of the socket proxy (`detail`, `auth_method`, …).
