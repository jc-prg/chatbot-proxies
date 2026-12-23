# MCP tools

Endpoint: `POST http://<host>:8765/mcp` (MCP Streamable HTTP, stateless, JSON responses). Every request needs
`X-API-Key: mcpk_…` or `Authorization: Bearer mcpk_…`. `tools/list` returns only the tools the key may use.

All paths are **relative to the tool root** of the key: in workspace mode `<key folder>/workspace/` (default key
folder `mcpk_…`) or the custom key folder itself, in session mode the session's `files/` folder (see
[dir-structure.md](dir-structure.md)). `.` is the root. Absolute paths, `..`, `~` and NUL are refused. Excluded names
behave as if they did not exist (listing hides them, access reports "not found"). In a custom key folder every name
starting with `.` is excluded (at any depth), and `CLAUDE.md` / `WORKSPACE.md` at its root are **read-only**: write,
copy onto, rename, delete and `create_dir` of these names are refused (`denied`), also for `read_write` keys.

| Tool | Writes | Arguments | Result |
|---|---|---|---|
| `list_dir` | | `path` (default `.`), `recursive` | `{path, entries:[{path, type, size, modified}], truncated}` |
| `file_info` | | `path` | `{path, type, size, modified}` |
| `read_file` | | `path`, `encoding` (`utf-8`/`base64`), `offset`, `max_bytes` | metadata block + raw content block |
| `read_document` | | `path`, `offset`, `max_chars` | metadata `{path, format, size, offset, length, truncated, next_offset?, note?}` + Markdown block of a PDF, `.docx`, `.pptx`, `.odt`, `.odp` or `.ods` file (see below) |
| `write_file` | ✓ | `path`, `content`, `encoding`, `overwrite` | `{path, size, written}` – missing parent directories are created; a path ending in `/` is rejected; atomic |
| `copy_file` | ✓ | `source`, `destination`, `overwrite` | `{source, destination, size}` |
| `rename_file` | ✓ | `source`, `destination`, `overwrite` | rename or move a file |
| `delete_file` | ✓ | `path` | files only |
| `create_dir` | ✓ | `path`, `parents` | |
| `rename_dir` | ✓ | `source`, `destination` | destination must not exist; not into itself |
| `delete_dir` | ✓ | `path` | **only empty directories** (hidden/excluded files count as content) |
| `fetch_url` | | `url`, `max_bytes` | metadata `{url, status, content_type, truncated}` + raw text block; binary refused |
| `fetch_url_markdown` | | `url` | metadata `{url, status, title, truncated}` + Markdown block (trafilatura, markdownify fallback) |
| `download_file` | ✓ | `url`, `path`, `overwrite` | `{url, path, size, content_type, status}`; HTTP ≥ 400 or over the size limit → error, nothing written |

### `read_document`

Converts office documents to Markdown so a model can read them (`server/app/tools_docs.py`). Only structure that
helps reading is kept: PDF (pdfminer.six) → `## Page N` sections (text layer only, no OCR: scanned PDFs return a `note`; glyphs the file does not map to Unicode, e.g. some ligatures, appear as `�` with a `note`);
Word/ODT → headings, paragraphs, lists, tables; PowerPoint/ODP → `## Slide N: title`, body text, tables, speaker
notes as `>` quotes; ODS → one pipe table per sheet (empty cells/rows dropped). Images, layout and inline
formatting are omitted. Legacy `.doc`/`.ppt`/`.xls`/`.rtf` and `.xlsx` are refused with a hint. Encrypted PDFs
are not opened. Limits: files up to 50 MB (`MAX_DOCUMENT_BYTES` in `tools_docs.py`), zip based files up to 300 MB
unpacked; the output is cut at the key's `max_read_bytes`. Long documents are read in windows: while
`truncated` is true call again with `offset = next_offset` (offsets count characters of the Markdown text, which is
re-created on each call but only converted as far as needed). Parse errors are returned as a short tool error.

## File modes: workspace and session

A key's right `file_mode` (see [access-keys-and-rights.md](access-keys-and-rights.md)) says where the file tools
work – exactly one of:

- **workspace** (default): the key's workspace, as above. Sessions only record the conversation:
  `.sessions/<id>/transcript.jsonl`, no `files/` folder. A request with `X-MCP-Session` names the conversation
  (session id in the access log); its file tools still work in the workspace.
- **session**: every session (conversation) has its own, initially empty folder
  `<key folder>/.sessions/<id>/files`. A request works in it when it carries the header `X-MCP-Session: <id>`; the
  tools then see that folder as their root (`.`). The conversation is stored next to it in
  `.sessions/<id>/transcript.jsonl`, outside the tool root, so the model can neither read nor change it. The key
  has no persistent workspace (a default folder of a session key has no `workspace/`).
  A path that starts with `workspace/` or `files/` means the root itself (`workspace/a.png` = `a.png`; also `workspace` / `files` alone), so such a folder can never be created there and an old one is not listed: models took the `workspace:` link prefix or the folder name `files` for a subfolder and saved files where neither they nor the chat client looked. The proxy's session note tells the model to save files flat in the root (no subfolders unless asked; uploads stay in `uploads/`).

`.sessions/` is a server folder: in a default key folder it lies next to `workspace/` (outside the tool root), in a
custom folder it is hidden like every dot entry; the admin folder picker and live mounts of the code runner never
show it. `.sessions/` and each session folder are created with mode 0700. The session row stores the key folder, so
a session stays reachable when the key's folder is changed later. Skills are still found in the key folder and
`.shared/`; code tools with `run_workspace` mount the session folder. Clients still see the workspace mode as
`directory` (`/sessions/info` `file_modes`, the proxy's `/run`).

A session belongs to the key that created it; other keys get "not found". It expires after 1–30 days (given when
it is created; default the key's right `session_ttl_days`, else `MCP_SESSION_TTL_DAYS`, 7) and is then deleted with its folder and conversation (checked hourly). Errors of the
`X-MCP-Session` header: 404 `session_not_found` (unknown, expired or another key's). A session key without the header: the file tools are refused.

Session API on the MCP port (same key headers as `/mcp`, JSON; for keys in both file modes):

| Method & path | Purpose |
|---|---|
| `GET /sessions/info` | `{file_modes, file_mode, ttl_days, ttl_range, key_name, server, mcp_servers}` of the key (`file_modes` = `["directory"]` or `["session"]` as clients have always read it, `file_mode` = `workspace` or `session`; `ttl_days` = its default lifetime of new sessions; `key_name` = the key's name, `server` = this server's MCP name `mcp-workspace`, `mcp_servers` = `[{name, description}]` of the enabled other MCP servers the key may use – no URLs or headers) |
| `POST /sessions` | `{ttl_days?, title?}` → 201 `{id, key_id, key_name, title, created_at, last_used_at, expires_at, turns, bytes}` |
| `GET /sessions` | The key's sessions that have not expired: `{sessions: [...], ttl_days}`. With `?q=text` only sessions whose title, id or conversation (prompts, answers, errors; case-insensitive substring; no file contents) contain the text, each with `matches: [{where: title\|id\|prompt\|answer\|error, turn, snippet}]` (up to 3) |
| `GET /sessions/{id}` | Metadata plus `transcript` (list of turns) and `files: [{path, size, modified}]`, `truncated`; `?brief=1` = metadata only |
| `PATCH /sessions/{id}` | `{ttl_days?, title?}` – `ttl_days` sets the expiry to now + 1–30 days |
| `DELETE /sessions/{id}` | Deletes the session with its folder and conversation |
| `POST /sessions/{id}/turns` | Appends a turn: `{prompt, answer?, error?, model?, duration_ms?, attachments?, tool_calls?, request_not_finished?, unfinished_reason?}` (unknown fields → 400; over `MCP_SESSION_TRANSCRIPT_MAX_BYTES` → 413) |

Every call is logged (`event` `session`, the method and path in the `tool` column, the session in `session_id`;
never prompts or answers). Tool calls in a session carry its id in the log as well.

## Context: `GET /context`

`GET /context` on the MCP port (same key headers) returns the key's context files for the proxy's system prompt:
`{files: [{name, text, bytes}], truncated, etag}` with, in this order and only if they exist,
`.shared/CLAUDE.md` (data root, all keys), then `CLAUDE.md` and `WORKSPACE.md` of the key folder – for both file
modes. Empty files are left out; the total is cut at `MCP_CONTEXT_MAX_BYTES` (`truncated`). The access log records
an entry `context` with the names and sizes, never the text. The files are maintained by the admin (admin API
`/api/keys/{id}/context/{name}`, `/api/context/shared`, or directly on disk); a default folder keeps them outside
the tool root, a custom folder shows them to the model read-only.

The MCP port also answers `GET /models` (same key headers, no session involved): the key's Ollama models
`{"models": [...]}` (`null` = all, `[]` = none) – the right the proxy enforces before a model call (see
[proxy.md](proxy.md#model-rights)). The lookup is logged like the session API's (`event` `models`,
`tool` `GET /models`); failed authentication is logged as `auth`.

## Code (`run_js`, `run_python`)

| Tool | Args | Result |
|---|---|---|
| `run_js` | `path` (.js/.cjs/.mjs), `root` (default: the script's directory), `args` (≤ 20 strings), `timeout` (s) | `{path, root, files_copied, exit_code, timed_out, signal, duration_ms, runtime, stdout, stderr, output_truncated?, note?}` |
| `run_python` | `path` (.py), `root`, `args`, `timeout` | same; with the workspace grant `{path, workspace: "/workspace", files_copied: 0, …}` |

Runs a script (e.g. tests) with Node.js 24 or Python 3.12 in the `code-runner` container. Python has the standard
library plus numpy, pandas, pyyaml, regex, python-dateutil and beautifulsoup4 (build arg `PY_PACKAGES` in
`runner/Dockerfile`); nothing can be installed at run time. The tools are only offered when the runner is configured
(`MCP_RUNNER_TOKEN`) **and** the key has the right `run_code` – "all tools" never includes them.

Every run gets its own sandbox (see [security.md](security.md)): new mount/PID/IPC/UTS namespaces, the user
`MCP_RUN_UID`/`MCP_RUN_GID` without capabilities, only its own run directory, a fresh `/tmp` (`MCP_RUN_TMP_MB`); Node also runs
with its permission model (file access only to the run directory, `/tmp` and – if granted – `/workspace`; no child
processes). Limits: timeout (default `MCP_RUN_TIMEOUT`, max `MCP_RUN_MAX_TIMEOUT`; the whole sandbox is killed),
`MCP_RUN_MAX_MEMORY_MB` (Node heap), `MCP_RUN_PY_MAX_MEMORY_MB` (Python address space), the container's memory/CPU/process
limits.

**Default (no grants)**: the visible files under `root` are copied – through the `Resolver`, so excluded names,
symlinks and paths outside the tool root are left out – into a fresh run directory `data/runs/<run id>` (limits
`MCP_RUN_MAX_FILES`, `MCP_RUN_MAX_BYTES`); the script runs on that copy (cwd = its directory) in an empty network namespace;
the copy is deleted afterwards, so the workspace is never changed.

**Grants** (key rights, only with `run_code`; they apply to `run_js`, `run_python`, `run_skill_script` and
`run_temp_tool`):

| Right | Effect |
|---|---|
| `run_workspace` | The tool root (workspace, or the session's files folder) is mounted **live** at `/workspace` (env `MCP_WORKSPACE`): read-only, or read-write if the key's effective mode is `read_write`. Excluded names (`MCP_EXCLUDE_NAMES`, `extra_excludes`, `.claude`, `.skills`, `.sessions`, `.tools`; in a custom folder every dot entry) are masked (empty). If a script changes, creates or deletes the read-only `CLAUDE.md` / `WORKSPACE.md` of a custom folder, the server restores them after the run (`note_protected` in the result). `run_js`/`run_python` then run the script directly in `/workspace` (no copy, `root` ignored); skill scripts still run from their copied skill folder and find the workspace at `/workspace` (`workspace_root` ignored). Writes of scripts are not in the access log (only the run is) and are not limited by `MCP_MAX_WRITE_BYTES`. |
| `run_local_network` | Private addresses (10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10, fc00::/7, fe80::/10) – e.g. LAN services and the Docker host (`host.docker.internal`, Ollama). |
| `run_internet` | Public addresses. |

Never reachable, whatever the grants: the stack's own networks (mcp-server, the runner) and the stack's published
ports (`RUNNER_BLOCK_PORTS`: MCP, admin and proxy port) on private addresses, and other local services in the runner
container. DNS works with any network grant. The tool descriptions in `tools/list` end with a note that tells the
model what its key allows.

Output: the first 4 000 and last 12 000 characters of stdout and stderr each. A non-zero exit code is a normal
result (e.g. failing tests), not a tool error. Script output is never logged; the access log has path, args,
duration and output size. The tool's own status is an error only if it could not run (runner busy/unreachable,
root too large, not a script, network rules unavailable).

## Other MCP servers

The admin can define other MCP servers (tab "MCP servers" in the admin frontend, or the admin API): a name, the
Streamable HTTP URL and headers such as `Authorization: Bearer <access key>` – e.g. a Kanban server at
`http://192.168.1.26:3000/api/mcp`. A key gets access to a server as a whole with the right `mcp_servers`; its tools
then appear in `tools/list` as `<server>__<tool>` (e.g. `kanban__list_boards`), with the description prefixed by
`[MCP server '<name>']`. Tool names longer than 64 characters in total are not offered.

- **Rights**: what is allowed on the other server is decided by that server and the credentials stored for it.
  The key's `mode`, `tools`, `folder`, limits and `MCP_SERVER_MODE` do not apply; use different server entries (with
  different credentials) for different rights.
- **Calls** run through `_call_tool` like all tools: grant check, validation against the other server's input
  schema, forwarded call (one stateless MCP session per call, the server's timeout), access log entry with the
  prefixed tool name and arguments. Results (text, images, …) are passed on unchanged; an error result of the other
  server is an error here too.
- **Tool lists** are cached for `MCP_UPSTREAM_TOOLS_TTL` seconds. A server that cannot be reached does not break
  `tools/list` (its tools are missing; the error is in the `list_tools` log entry); calling one of its tools reports
  the error. Disabling a server hides its tools immediately.
- **Transport**: Streamable HTTP only (servers that only speak stdio or the old SSE transport cannot be added).
  Private addresses are allowed (the admin defines the URL); `MCP_ALLOW_PRIVATE_URLS` does not apply.
- **Secrets**: header values are stored in the database (`/data`) and never shown again. A value `${VAR}` is read
  from the mcp-server's environment at call time instead (add the variable to the `mcp-server` service).

## Skills

Claude-Code-style skills: a folder with a `SKILL.md` (plus optional supporting files and scripts) in one of

| Precedence | Location |
|---|---|
| 1 | `<key folder>/.skills/<folder>/SKILL.md` (the key's own skills) |
| 2 | `<data root>/.shared/.skills/<folder>/SKILL.md` (skills for all keys) |

(`.claude/skills` is not read any more.)

The most specific skill with a name wins; the others are ignored and reported as warnings ("exists more than once",
in `list_skills`, the admin frontend and the proxy). `SKILL.md` starts with YAML frontmatter:

```markdown
---
name: pdf-report            # optional, default = folder name; 1-64 of a-z 0-9 - _
description: Create a PDF report from CSV data. Use when asked for a report.   # required, ≤ 1024 chars
allowed-tools: read_file, write_file     # optional, list or comma-separated
---
# Instructions …
```

Example: [`examples/skills/csv-insights`](../examples/skills/csv-insights/SKILL.md) (Python analysis + JavaScript report; copy it to `<key folder>/.skills/` or `.shared/.skills/` to use it). Other frontmatter fields are ignored. Skills with invalid frontmatter, no description, a bad name or a `SKILL.md`
over 256 KB are skipped (warning). At most 200 skills. `allowed-tools` is applied by the proxy (see
[proxy.md](proxy.md)); other MCP clients get it in `list_skills`/`load_skill`.

Skills are **read-only** for the file tools: `.skills` is outside the tool root of a default key folder and hidden
in a custom one (`.claude`, `.skills`, `.sessions` and `.tools` are always excluded, whatever `MCP_EXCLUDE_NAMES`
says), so a model cannot read them with `read_file` or change them with `write_file`. Only the skill tools read
them, through `Resolver.for_container` (excludes such as `.env`/`.git` and the symlink rules still apply inside skill
folders; symlinked containers and skill folders are ignored). The tools need the key right `skills`
(see [access-keys-and-rights.md](access-keys-and-rights.md)); they are never part of "all tools".

| Tool | Args | Result |
|---|---|---|
| `list_skills` | – | `{skills: [{name, description, origin ("key"/"shared"), allowed_tools?}], warnings?}` |
| `load_skill` | `name` | metadata `{name, description, origin, allowed_tools?, files, truncated?}` + SKILL.md body (without frontmatter; cut at `MCP_MAX_READ_BYTES`) |
| `read_skill_file` | `name`, `path` (relative to the skill folder), `encoding`, `offset`, `max_bytes` | like `read_file`, plus `skill` |
| `run_skill_script` | `name`, `path` (.js/.cjs/.mjs or .py in the skill), `args`, `workspace_root`, `timeout` | like `run_js`, plus `skill`, `workspace_root?` / `workspace?` |
| `create_skill` | `name`, `description`, `instructions` (SKILL.md body), `allowed_tools?`, `files?` (`[{path, content, encoding?}]`, max. 50), `overwrite` | `{skill, created, files, size, note, shadows?}` |

`run_skill_script` additionally needs `run_code` and the runner. The run directory contains the skill folder as
`skill/` and, with `workspace_root`, that directory of the key as `workspace/` (copied like `run_js` does); the script
runs as `skill/<path>` with cwd = its directory. The key's grants apply (with `run_workspace` the tool root is at
`/workspace` instead of the `workspace/` copy). A key restricted to a skill list cannot see or load other skills
("unknown skill").

`create_skill` needs the key right `create_skills` (plus `skills` and mode `read_write`) and writes
`<key folder>/.skills/<name>/` (mode 0700) – also in session mode, so the skill is found by later requests (highest
precedence). The server writes `SKILL.md` itself (frontmatter `name`, `description`,
`allowed-tools` from the arguments, then `instructions`), the supporting files first and `SKILL.md` last. Rules: the
name must be covered by the key's `skills` right; a skill of that name (key folder or `.shared`) or an existing
folder is refused unless `overwrite` – then `SKILL.md` and the given files are replaced and other files of the folder
stay; a shared skill of the same name is never changed but shadowed for this key (`shadows`). File
paths are checked like other skill paths (no `..`, excludes such as `.env`, no symlinks; `SKILL.md` itself only via
`instructions`); each file is limited by `MCP_MAX_WRITE_BYTES`, `SKILL.md` also by 256 KB. The access log keeps the
name, description and file paths, never `instructions` or file contents.

## Temporary tools

A temporary tool is a script the model wrote and wants to run again later (also in other conversations), but that
is not (yet) a skill: `<key folder>/.tools/<name>/` with a `TOOL.md` (frontmatter `name`, `description`, `entry`,
`runtime`; body = usage notes) and the script with its files. Like skills they are invisible to the file tools.

| Tool | Writes | Args | Result |
|---|---|---|---|
| `save_temp_tool` | ✓ | `name`, `description`, `entry` (one of the files, .py/.js/.cjs/.mjs), `files` (`[{path, content, encoding?}]`, max. 50), `usage?`, `overwrite` | `{temp_tool, replaced, entry, size, expires_in_days, note}` |
| `list_temp_tools` | | – | `{temp_tools: [{name, description, runtime, uses, created_at, last_used_at, expires_at, bytes}], ttl_days}` |
| `run_temp_tool` | | `name`, `args`, `workspace_root`, `timeout` | like `run_skill_script` (the tool folder is `tool/` in the sandbox), plus `temp_tool` |
| `promote_temp_tool` | ✓ | `name`, `instructions?`, `description?` | the result of `create_skill` plus `promoted_from`; the temporary tool is deleted |
| `delete_temp_tool` | ✓ | `name` | `{temp_tool, deleted}` |

Rights: all five need `run_code` (and the runner); the writing ones need mode `read_write`; `promote_temp_tool`
also needs `skills` and `create_skills`. A name must not be the name of one of the key's skills. Limits:
`MCP_TEMP_TOOL_MAX` per key, `MCP_TEMP_TOOL_MAX_BYTES` per tool, each file `MCP_MAX_WRITE_BYTES`. Usage is tracked in
the table `temp_tools` (not in the folder, so a script cannot change it): `save_temp_tool` and `run_temp_tool` set
the last use and count it, listing does not. The hourly cleanup deletes tools unused for `MCP_TEMP_TOOL_TTL_DAYS`
(default 30) with their folder; a folder without a row (copied in by hand) gets one when it is found and expires
from then on. A key's temporary tools are shared by all its sessions. The access log keeps names, descriptions and
file paths, never `usage` or file contents. The proxy lists the key's temporary tools in the system prompt.

Tools with long text (`read_file`, `read_document`, `load_skill`, `read_skill_file`, `fetch_url`, `fetch_url_markdown`) return two text blocks: first JSON metadata
(with `"content_follows"`), then the unescaped text – easier for LLMs to read.

Errors are returned as MCP tool results with `isError: true` and a short message (no absolute host paths).
Write tools are listed only if the key's effective mode is `read_write`.

Test with the MCP Inspector: `npx @modelcontextprotocol/inspector`, transport "Streamable HTTP",
URL `http://127.0.0.1:8765/mcp`, header `X-API-Key`.
