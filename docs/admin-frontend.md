# Admin frontend

`http://127.0.0.1:8766` (published on localhost only by default). Plain HTML/CSS/JS in `server/static/`, no build
step; it talks to the admin API described in [access-keys-and-rights.md](access-keys-and-rights.md).

- **Sign in** with `ADMIN_TOKEN` (kept in `sessionStorage` for the tab).
- **Access keys**: list with mode, subdir, tools (+ skills, + code with its grants), status, last use and calls/failures in the last 24 h. Actions:
  Edit, Logs, Enable/Disable.
- **New key / Edit**: name, description, expiry, mode, subdir (with a directory browser that hides excluded names),
  tool checkboxes grouped by category (or "all tools"), "Allow running code" with its script grants (live workspace,
  local network, internet; only active when running code is allowed), skills (off / all / selected: the
  skills found for the saved key's subdir and the workspace root are listed with checkboxes, names of skills that do
  not exist yet can be typed; a yellow box warns about skill names that exist more than once and about invalid
  skills), extra excludes, URL allow/deny lists, per-key byte limits.
  On creation and on *Rotate key* the secret is shown **once** with a copy button.
- **Logs**: filter by key (or unauthenticated attempts), status and tool; 100 entries per page, failed entries
  highlighted. Columns: time, key, event (`auth`, `list_tools`, `tool`), tool, arguments (file contents are never
  logged, only their length), status, error, duration, bytes, client IP.
- **Server config**: the effective, read-only server settings.

Logs are also written as JSON lines to stdout: `docker compose logs -f mcp-server`.

To reach the frontend from another machine, set `ADMIN_BIND=0.0.0.0` – preferably only behind a TLS reverse proxy.
