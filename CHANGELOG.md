# Changelog

Versions follow [SemVer](https://semver.org/) (`VERSION`, tags `vX.Y.Z`). Release process: see `CLAUDE.md` › Release.

## v0.1.0 — 2026-12-18

First versioned state of the shared chat bot (moved out of the CV-App).

- FastAPI service with profiles (CV-App, Kanban), one container per app; shared conversation across browsers
- Chat widget for both apps (dock mode, font size, model switch, markdown, view context incl. page URL)
- Claude proxy on the host (Unix socket, `mcp_config` / `tools` / `isolated`)
- Kanban MCP for the Kanban app and — optional, static key `KANBAN_MCP_KEY` — for the CV-App
- System prompts: content-only answers, no information about the system or tool connections
- Version shown in `/health`, `/api/chat/config`, the diagnosis and as tooltip of the widget title
