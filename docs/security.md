# Security model

- **Authentication**: MCP requests need an access key (hash lookup, constant-time compare); admin API needs
  `ADMIN_TOKEN`; proxy needs `PROXY_API_KEY`. Each HTTP request is checked (stateless MCP), so disabling/rotating
  a key is immediate. Failed authentication is logged (key prefix only).
- **Path containment** (`server/app/paths.py`): relative paths only; no `..`, `~`, drive letters, NUL; result must
  equal its `realpath` (no symlinks) unless `FOLLOW_SYMLINKS`, in which case the target must stay inside the key root
  and not be excluded. Keys can be confined to a `subdir`.
- **Excludes**: `EXCLUDE_NAMES` + per-key `extra_excludes` are matched against every path component, case-insensitive.
  Excluded entries are hidden and reported as "not found". Note: `delete_dir` refuses directories that contain
  hidden/excluded entries ("not empty").
- **Read-only**: `SERVER_MODE=read_only` or key mode `read_only` → write tools neither listed nor callable.
- **Writes** are atomic (temp file + rename in the target directory); size limits apply before writing.
- **Web (SSRF)**: http/https only, no credentials in URLs, per-key host allow/deny lists, all resolved addresses
  must be public unless `ALLOW_PRIVATE_URLS=true`; redirects are followed manually (max 5) and each hop is checked
  again; byte limits while streaming; timeout.
  Known limitation: the DNS check and the connection resolve separately (DNS rebinding could bypass the private
  address check). Use `url_allow` lists for keys used by untrusted prompts if this matters.
- **Logging**: arguments are logged, file contents never (only their length); long values truncated.
- **Network exposure**: MCP and admin ports are bound to `127.0.0.1` by default; only the proxy listens on all
  interfaces. Use a TLS reverse proxy before exposing anything beyond the host.
- **Prompt injection**: tool output can contain instructions. The guard/tool prompts tell the model to treat it as
  data, but the real protection is the key's rights – give LLM-facing keys the least rights possible (read-only,
  subdir, tool list, URL allow list).
- **Containers** run as a non-root user (`RUN_UID`/`RUN_GID`).
- **Code execution (`run_js`)**: opt-in per key (`run_code`, never part of "all tools") and only with a configured
  runner. Scripts run in the separate `js-runner` container, which has no workspace and no database mount – only
  `data/runs`, where `mcp-server` puts a copy of the visible files (excluded names such as `.env`/`.git` and symlinks
  are not copied). Inside, Node's permission model limits file access to the run's own copy and blocks child
  processes, workers, native add-ons and WASI; the environment contains no secrets. The container sits on an
  internal Docker network (no internet, no host access), runs with a read-only root file system, no capabilities,
  `no-new-privileges` and memory/CPU/process limits; runs are killed at their timeout and the copy is deleted.
  Residual risk: a script can reach `mcp-server` on that network, whose endpoints still require a key or the admin
  token.
