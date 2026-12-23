# Admin frontend

"Ollama Proxy Admin" at `http://127.0.0.1:8766` (published on localhost only by default). Plain HTML/CSS/JS in `server/static/`, no build
step; it talks to the admin API described in [access-keys-and-rights.md](access-keys-and-rights.md).

- **Sign in** with `MCP_ADMIN_TOKEN` (kept in `sessionStorage` for the tab). The dialog shows the version and whether the server answers (public `GET /health`, no token needed).
- **Navigation**: the header shows the current section next to the title; the sections (Overview, Access keys, MCP
  servers, Sessions, Logs, Server config) and "Log out" are in the burger menu at the right (closed by a choice,
  Esc or a click elsewhere). Leaving the key editor with unsaved changes asks first.
- **Overview** (start page, `GET /api/overview`, "Refresh" checks again): first the **area tiles** – summaries that
  open their section on a click, each with one figure and one line: *Access keys* (active of all; disabled/expired,
  else the last use), *MCP servers* (enabled of all; keys using them), *Sessions* (active sessions; new in 24 h),
  *Logs (24 h)* (entries; failed ones; opens the log view without filters); a tile with expired keys or failed log
  entries has an orange edge.
  Below them the **service tiles** for the MCP server (active keys,
  calls/failures in 24 h), the code runner (`/health`), the proxy (idle/busy, default model), the chat Ollama and the
  image Ollama – green, red (not reachable, default or image model missing) or grey (not configured). Below: per
  Ollama server its URL as seen from the proxy, version and installed models (details, size, capabilities, loaded
  now with memory use; the default model and the image model are marked); a stopped image Ollama is shown in red with
  the command to start it. The image Ollama card lets you switch the image model among the installed ones (with only one installed the button stays disabled) ([image-generation.md](image-generation.md)). The proxy tile and the "MCP server and proxy" table show `OLLAMA_MAX_CONCURRENT` (parallel
  requests) and whether a slot is free. The image Ollama also shows whether it starts at login (`proxy-ollama/scripts/ollama-imagegen.sh autostart`
  leaves its state in `proxy-ollama/data/imagegen-autostart`; "unknown" until it was run once). The MCP server asks the proxy (`GET <MCP_OLLAMA_PROXY_URL>/status` with `OLLAMA_PROXY_API_KEY`), so the
  Ollama data are also available when the proxy runs on another host – set `MCP_OLLAMA_PROXY_URL` there.
- **Access keys**: list with mode, folder (the default `mcpk_…` folder or the custom one, marked "(custom)"; "session mode" plus the key's session lifetime if set), tools (+ skills, + models for the proxy, + code with its grants), status, last use and calls/failures in the last 24 h. Actions:
  Edit, Copy, Logs, Enable/Disable, *Test client* – icon buttons, the label appears on mouseover (also the reason
  why *Test client* is disabled). The row actions of MCP servers (Test, Copy, Edit) and sessions (Open, Delete) are icon
  buttons as well.
- **Copy** (also "Copy key" in the editor): opens the new-key form with the settings of that key (name "… (copy)",
  same description, expiry, status and rights); the copy gets its own default folder (a custom folder cannot be
  shared, so the folder field starts empty) and, on saving, the source's `CLAUDE.md` / `WORKSPACE.md` and its skills (`.skills/`). Files,
  sessions and temporary tools are not copied. The new secret is shown once, as for a new key.
- **Test client**: opens the proxy's test client (`proxy/static/client.html`) in a new tab with the rights of that key –
  no proxy key or MCP key has to be entered, and the key's secret is never revealed. The admin API issues a test
  session token (`POST /api/keys/{id}/test-session`, valid `MCP_TEST_SESSION_TTL`, at most until the key expires); it is
  passed in the URL fragment (`#session=…&name=…&exp=…`, never sent to a server), moved into the tab's
  `sessionStorage` and removed from the address bar. The client then shows a box "Test session for access key …"
  with the expiry and "End test session", and its key fields are hidden. The proxy URL is `OLLAMA_PROXY_PUBLIC_URL`, or
  the admin frontend's host name with port `OLLAMA_PROXY_PUBLISHED_PORT`. The button is disabled (reason as tooltip) for
  disabled or expired keys and when `MCP_TEST_SESSION_SECRET` is not set.
- **Key editor layout**: on the left a sticky overview that lists the sections with a live one-line summary of
  their effective values (e.g. "read & write · /projects/alpha · workspace mode", "on · internet"; risky combinations
  such as network grants or a missing folder in orange, changed sections marked with a dot); a click
  scrolls to the section and opens it. On the right collapsible sections (General, Workspace access, Tools, Running
  code, Skills, Other MCP servers, Models, Restrictions, Limits) whose header shows the same summary. Section view (kept in
  `localStorage`): "Show one" (default) opens only the selected section (header or overview entry) and closes the
  others, starting with General; "Expand all" / "Collapse all" open or close all, after which each section opens
  and closes on its own and its state is remembered (Restrictions and Limits start collapsed). Tools
  have a quick selection (all / read-only tools / none) and a warning when write tools are selected for a
  read-only key; Limits show the server limits. Long explanations are in collapsible "About …" boxes. The actions
  (Save, Cancel, "unsaved changes", Copy, Rotate, Delete) are below the overview. Delete asks a second time whether the
  key's data go to `.trash/` (the whole default folder; for a custom folder only its `.sessions`, `.skills`, `.tools`). On wide screens the header, the title
  row with the section view buttons and the left column stay in place and only the sections scroll (narrow screens
  scroll the whole page); leaving the editor with
  unsaved changes (Cancel, a tab, closing the page) asks first.
- **New key / Edit**: name, description, expiry, mode, file mode (radio buttons "Workspace" and "Session"; the
  overview shows e.g. "· workspace mode" or "· session mode (14 d)"), "Sessions are deleted after" (server default or
  1–30 days for the key's new sessions; only active with "Session"), custom folder (empty = the key's own folder
  `mcpk_…/`; with a folder browser over the data root that hides dot folders, excluded names and the default key
  folders; it can create a folder in the shown directory on the first level of the data root and one level below,
  and delete empty folders – "Delete" appears on hover and asks first; key folders cannot be deleted); if the
  entered folder does not exist (or is excluded or reserved), a hint below
  the field says so (saving would be refused), with "Create it now" when it is on level 1 or 2, and the overview
  marks it "(missing!)",
  tool checkboxes grouped by category (or "all tools"), "Allow running code" with its script grants (live workspace,
  local network, internet; only active when running code is allowed), skills (off / all / selected: the
  skills found in the saved key's folder and in `.shared/.skills` are listed with checkboxes, names of skills that do
  not exist yet can be typed; a yellow box warns about skill names that exist more than once and about invalid
  skills; “Allow creating skills” sets `create_skills`), other MCP servers (one checkbox per defined server), models for the proxy (“All models (incl. new ones)”
  or a checkbox per installed model – the list comes from the proxy's Ollama – plus a field for names that are not
  installed; the proxy enforces them when a request runs with the key, see [proxy.md](proxy.md#model-rights)), extra
  excludes, URL allow/deny lists, per-key byte
  limits. The tools are shown grouped by category (files, web, …), one column per group.
  On creation and on *Rotate key* the secret is shown **once** with a copy button.
- **MCP servers**: other MCP servers whose tools are passed on to keys: name, URL, header names (values are never
  shown again; "from environment" for `${VAR}` values), status, its tools and the keys that use it. *Tools* lists the
  names of the server's tools (from the cached tool list, loaded after the table; the description on mouseover; red:
  name too long, not offered; "not reachable" with the error on mouseover). Each server is a card (name, status, *Test*/*Copy*/*Edit*, URL, headers, keys, tools); the ▸ before its name
  expands all its tools with their descriptions. *Copy* opens the new-server form with that server's settings (name
  "<name>-copy", URL, description, timeout, status, headers – the stored values come along unless a new one is typed);
  no key is granted the copy. In the key editor, every server checkbox has a “details ↗” link that
  opens this view with that server expanded. *Test* connects and lists the tools with
  the names the keys see (`<server>__<tool>`) or shows the error (unreachable, credentials rejected), and refreshes
  the *Tools* column.
  *New / Edit*: name (fixed after creation), URL, description, timeout, enabled, headers (an empty value keeps the
  stored one); saving runs the test. Deleting removes the server from all keys.
- **Sessions** (file mode "session", see [mcp-tools.md](mcp-tools.md#file-modes-directory-and-session)): all
  sessions that have not expired, newest use first, filtered by key and by title/id: title, key ("deleted key" if
  the key is gone), created, last used, expiry (with the time left), turns, transcript size; *Open* and *Delete*
  (asks first). The detail view shows the metadata, the files of the session folder (download on click, through
  the admin API with the admin token), the conversation (questions, answers as plain text, tools used with their
  paths, attachments, errors and unfinished-request notes), "Expires in" (1–30 days from now, preset to the key's
  lifetime; *Set expiry*),
  *Logs of this session* (the log view filtered by the session) and *Delete session*.
- **Logs**: filter by key (or unauthenticated attempts), status and tool, or by a session (from a session's detail
  view; shown as a chip with ✕ to remove it); 100 entries per page, failed entries highlighted. Columns: time, key,
  session (the end of its id; a click opens the session), event (`auth`, `list_tools`, `tool`, `session`, `models`), tool,
  arguments (file contents are never logged, only their length), status, error, duration, bytes, client IP.
- **Server config**: the effective, read-only server settings.

The page and its files are sent with `Cache-Control: no-cache`, so the browser checks for a new version on every
load (an update of the server is visible without clearing the cache).

Logs are also written as JSON lines to stdout: `docker compose logs -f mcp-server`.

To reach the frontend from another machine, set `MCP_ADMIN_BIND=0.0.0.0` – preferably only behind a TLS reverse proxy.
