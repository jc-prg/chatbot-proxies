# Security model

- **Authentication**: MCP requests need an access key (hash lookup, constant-time compare); admin API needs
  `MCP_ADMIN_TOKEN`; proxy needs `OLLAMA_PROXY_API_KEY`. Each HTTP request is checked (stateless MCP), so disabling/rotating
  a key is immediate. Failed authentication is logged (key prefix only).
- **Test sessions** (admin frontend → proxy test client): HMAC-signed, short-lived tokens (`MCP_TEST_SESSION_SECRET`,
  `MCP_TEST_SESSION_TTL`) that act with one key's rights; they also replace the proxy key, but only together with that
  key (the proxy never pairs them with another MCP key). They are bound to the key's current hash, so rotating the
  key revokes them; disabling, expiring or deleting the key does too. Only the admin (admin token) can issue them; the
  token travels in the URL fragment, which browsers do not send to servers.
- **Path containment** (`server/app/paths.py`): relative paths only; no `..`, `~`, drive letters, NUL; result must
  equal its `realpath` (no symlinks) unless `MCP_FOLLOW_SYMLINKS`, in which case the target must stay inside the tool root
  and not be excluded. Every key works only in its own key folder ([dir-structure.md](dir-structure.md)); no two keys
  can share or nest folders, and the data root itself is never a tool root.
- **Excludes**: `MCP_EXCLUDE_NAMES` + per-key `extra_excludes` are matched against every path component, case-insensitive.
  Excluded entries are hidden and reported as "not found". Note: `delete_dir` refuses directories that contain
  hidden/excluded entries ("not empty").
- **Server folders** (`.sessions`, `.skills`, `.tools` of a key folder; `.shared`, `.trash` of the data root): in a
  default key folder they lie outside the tool root (`workspace/`); in a custom folder every dot entry is hidden
  (pattern `.*`), and they are always excluded by name as well. The admin folder picker never shows dot folders or
  default key folders; live mounts of the code runner mask them.
- **Context files** (`CLAUDE.md`, `WORKSPACE.md` of the key folder, `.shared/CLAUDE.md`): their text goes into the
  system prompt of every proxy request of the key, so whoever can write them controls part of the prompt. In a
  default folder they are outside the tool root; in a custom folder they are visible but read-only for every tool
  (`Resolver.check_write`), and a live run that changes them is undone afterwards. Users with host access to a
  custom folder can still edit them.
- **Session folders** (`<key folder>/.sessions`; files only in file mode "session", the transcript in both modes): a session folder is reachable only with
  the header `X-MCP-Session` of the key that created it; ids are random (50 bits) and bound to the key, so guessing
  one does not help another key. `.sessions/` and every session folder are created with mode 0700 (`chmod` again),
  so other users of the host – e.g. a file share of the workspace running as another user – cannot read
  them; root and processes running as `MCP_RUN_UID` still can. Each session stores its conversation (prompts, answers,
  names and paths of the tools used) in `transcript.jsonl` next to its files, outside the tool root, until it
  expires (1–30 days); it is readable in the admin frontend and by the key that owns it. It is not part of the
  access log, which still never contains file contents or prompts.
- **Read-only**: `MCP_SERVER_MODE=read_only` or key mode `read_only` → write tools neither listed nor callable.
- **Model rights** (key right `models`): which Ollama models a key may use via the proxy. The MCP server never calls
  a model; the proxy asks the MCP server with the request's key on every `/run` (`GET /models`) and refuses the run
  when it cannot check (an older MCP server without the endpoint leaves the keys unrestricted). Test sessions
  inherit the right.
- **Writes** are atomic (temp file + rename in the target directory); size limits apply before writing.
- **Web (SSRF)**: http/https only, no credentials in URLs, per-key host allow/deny lists, all resolved addresses
  must be public unless `MCP_ALLOW_PRIVATE_URLS=true`; redirects are followed manually (max 5) and each hop is checked
  again; byte limits while streaming; timeout.
  Known limitation: the DNS check and the connection resolve separately (DNS rebinding could bypass the private
  address check). Use `url_allow` lists for keys used by untrusted prompts if this matters.
- **Logging**: arguments are logged, file contents never (only their length); long values truncated.
- **Network exposure**: MCP and admin ports are bound to `127.0.0.1` by default; only the proxy listens on all
  interfaces. Use a TLS reverse proxy before exposing anything beyond the host.
- **Prompt injection**: tool output can contain instructions. The guard/tool prompts tell the model to treat it as
  data, but the real protection is the key's rights – give LLM-facing keys the least rights possible (read-only,
  own folder, tool list, URL allow list).
- **Skills**: opt-in per key (`skills`, never part of "all tools"). Skill folders (`.skills`) are always
  hidden from the file tools, so a model cannot plant or alter skills (persistent prompt injection) even with a
  write key; only the read-only skill tools can read them, and only the container names themselves are exempt from
  the excludes. Skill text is still instructions for the model: whoever can write skill folders on the host
  controls part of the prompt. Every key also sees the shared skills in `.shared/.skills` – use a skill list if that
  is not wanted. Skill scripts run only in the `code-runner` sandbox and need `run_code` as well.
  `create_skill` (own right `create_skills`, off by default, needs `read_write`) deliberately lets a model write
  skills – i.e. instructions later runs follow – but only into `<key folder>/.skills/`, only for names its
  `skills` right covers, never into `.shared` (a key copy may shadow a shared skill for that key only), and never
  overwriting without `overwrite`. Temporary tools (`.tools`, need `run_code`) are code, not instructions: they run
  only in the sandbox, and only their name and description reach the system prompt. Grant it only where the model's input is trusted.
- **Proxy file endpoints** (`/mcp/tools`, `/file`, `/upload`, used by the test client): they need the proxy key and
  reach the workspace only through the MCP tools `read_file` / `write_file` with the MCP key of the request (or
  `MCP_ACCESS_KEY`), so the key's rights, excludes and access log apply as for the model. Uploads go only to new
  files in `uploads/` (sanitized name, never overwritten) and need a key that may use `write_file`. Downloads are
  sent as `attachment` with `nosniff` and a sandbox CSP. The test client shows SVGs (from the answer or from the
  workspace) only through `<img>`, which runs no scripts and loads no external resources; "Open" shows the image in
  a new page as `<img>` too, never as a document of the proxy's origin.
- **Location** (`/run` field `location`, test client option "Share my location"): sent only after the user turned it
  on and the browser granted permission; reaches the model only through the proxy tool `get_location`, is never
  logged and not returned in `information`. When the model uses the coordinates in a web request (e.g. a weather
  service), that service sees them, and the URL is in the MCP access log like any `fetch_url` call. The same
  path can leak them: a fetched page is untrusted data, and the model could be talked into putting the coordinates into a
  URL of the page's choice. The tools prompt tells the model to ignore instructions in tool results, but this is not
  enforced; share the location only when needed.
- **Images for vision models** (image attachments, the proxy tool `view_image`): read through the MCP tool
  `read_file` with the request's MCP key (rights, excludes and access log apply), checked by their magic bytes
  (PNG, JPEG, WebP) and limited in size and number. Text inside an image can carry instructions like any tool
  output; the proxy tells the model that it is data, but the key's rights remain the real protection.
- **Other MCP servers** (admin-defined, right `mcp_servers`): calls are forwarded with the credentials stored for
  the server, so every key with the grant acts with those rights – the key's mode, tool list, folder and limits
  do not restrict them. Grant them only where that is intended, and give the stored credentials the least rights
  needed. Header values are stored in SQLite (`/data`, readable by whoever can read the data directory) and never
  returned by the admin API; prefer `${VAR}` references to environment variables. Their tool results are untrusted
  data like any tool output (prompt injection). Their URLs may point to private addresses (admin-defined; not
  subject to the SSRF checks of the web tools).
- **Containers** run as a non-root user (`MCP_RUN_UID`/`MCP_RUN_GID`).
- **Code execution (`run_js`, `run_python`, skill scripts)**: opt-in per key (`run_code`, never part of "all
  tools") and only with a configured runner. Scripts run in the separate `code-runner` container (no database, no
  secrets except `MCP_RUNNER_TOKEN`), each run in its own sandbox built by `runner/sandbox.py`:
  - new mount, PID, IPC and UTS namespaces; the script sees only its own run directory (other runs and the
    workspace mount `/ws` are hidden by empty tmpfs mounts), a fresh `/tmp`, the read-only container file system and
    a `/proc` with only its own processes;
  - it runs as `MCP_RUN_UID`/`MCP_RUN_GID` with no capabilities (`no-new-privileges`); Node additionally runs with its
    permission model;
  - without a network grant it has its own empty network namespace; with `run_local_network` / `run_internet` it
    shares the container's network and iptables rules on a marker group decide what it may reach (private / public
    addresses), always rejecting the stack's own networks, its published ports (`RUNNER_BLOCK_PORTS`) and other
    local services in the container;
  - with `run_workspace` the tool root is bind-mounted at `/workspace` (read-only unless the key is in `read_write`
    mode), with excluded names masked by empty mounts. Such writes bypass the MCP tools: no per-file access log, no
    `MCP_MAX_WRITE_BYTES`, no atomic writes. Excluded files created *after* the run started are not masked.
  - the timeout kills the whole sandbox (the PID namespace dies with its first process).

  To build sandboxes and rules, the runner process runs as root in its container with `SYS_ADMIN`, `NET_ADMIN`,
  `SETUID`, `SETGID`, `DAC_READ_SEARCH` and `KILL` (Docker's default seccomp profile stays on; it blocks
  `pivot_root`, which is why the sandbox uses `unshare` + mounts instead of bubblewrap; AppArmor is off for this
  container (`apparmor=unconfined`), because Docker's `docker-default` profile – active on Colima and Ubuntu/Debian
  hosts, absent in Docker Desktop – forbids these mounts). Residual risks: a kernel
  exploit from inside a sandbox would reach a container with these capabilities and the workspace mounted
  read-write; the runner container is reachable from `mcp-server` only via the internal `runner` network, and its
  API needs the token. Give network and workspace grants only to keys whose prompts you trust as much as the code
  they may write.
