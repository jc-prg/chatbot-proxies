# Directory structure per access key

The layout of the data the MCP server and the Ollama proxy keep on disk. Tool details: [mcp-tools.md](mcp-tools.md),
rights: [access-keys-and-rights.md](access-keys-and-rights.md). "Not implemented yet" at the end lists what is still
open.

## Goals

- One clear place per access key for everything that belongs to it: working files, session data, skills, tool state.
- A layout you can follow from the admin panel: by default the key's folder is named after its prefix.
- A strict split between **server-owned** data (dot entries) and **user-visible** data.
- Per-key context (`CLAUDE.md` / `WORKSPACE.md`) that is added to every request of the key.

## Layout

### Data root

`MCP_DATA_ROOT` (mounted to `/workspace`, default `./proxy-ollama/workspace`) is the **main directory** for all keys.
At its top level it holds only:

| Entry | Purpose |
|---|---|
| `.shared/` | Data for all keys: `.shared/.skills/<name>/SKILL.md` (skills of all keys) and `.shared/CLAUDE.md` (context of all keys, optional) |
| `.trash/` | Archived data of deleted keys (`.trash/<folder>-<YYYY-MM-DD-HHMMSS>/`; `/` in a custom folder path becomes `_`) |
| `mcpk_XXXXXX/` | Default key folders (see below) |
| other folders | Custom key folders (see below) |

`.shared/` and `.trash/` exist **only** at this level and are used by every key, including keys with a custom
folder. The server creates `.shared/`, `.shared/.skills/` and `.trash/` at startup. No key folder may be the data
root itself, and none may lie in `.shared/`, `.trash/` or any other dot folder.

### Key folder: default or custom

Every key has exactly one **key folder**, relative to `MCP_DATA_ROOT`. It is one of two kinds:

| | Default folder | Custom folder |
|---|---|---|
| Path | `<data root>/<key prefix>/`, the display prefix shown in the admin panel (`mcpk_` + 6 characters, e.g. `mcpk_a1B2c3`) | A folder chosen by the admin (admin folder picker), e.g. `projects/sales` |
| Set | Automatically when the key is created (`keys.folder`) | Right `folder` on create or edit |
| User files | In `workspace/` | Directly in the key folder, **no** `workspace/` |
| Tool root (workspace mode) | `<key folder>/workspace/` | `<key folder>/` |
| Hidden from the tools | Everything outside `workspace/` | Every entry whose name starts with `.` at **any** depth |
| `CLAUDE.md` / `WORKSPACE.md` | Beside `workspace/`, so the model cannot see it | In the tool root: the model can read it, but it is **read-only**, even for a `read_write` key |

Both kinds have the same server-owned dot folders: `.sessions/`, `.skills/`, `.tools/`.

Rules for both kinds:

- A key folder must be a plain directory below `MCP_DATA_ROOT` (no symlink, no dot component on the way, not
  starting with `mcpk_` for a custom folder). It must not contain another key's folder and must not lie inside one.
  Two keys can never share a folder.
- Default folder names are unique among all keys. On a case-insensitive file system (macOS) they are also unique
  ignoring case: key creation draws a new random key if there is a collision. The name never changes, even if the
  key is renamed or rotated.
- A default folder is created with mode 0700 when the key is created. A custom folder must exist. The server creates
  only the dot folders it needs inside it.
- Changing a key from default to custom (or between two custom folders) does not move any data.
- When a key is deleted, its folder is kept by default. The admin option "move data to `.trash`" moves a default
  folder to `<data root>/.trash/<folder name>-<time>/`. For a custom folder only the dot folders `.sessions/`,
  `.skills/`, `.tools/` and `.README.md` move there. The user files stay in place, because they may be shared with people outside
  this server.
- Test sessions of the admin frontend use the folder of the key they were issued for.

### File mode: session or workspace, never both

A key works in exactly **one** file mode, the right `file_mode`:

- **workspace** (default): the tools work in the key's workspace (`<folder>/workspace/` or the custom folder). Its
  conversations are still recorded: `<folder>/.sessions/<id>/transcript.jsonl` (no `files/`). The header
  `X-MCP-Session` only names the conversation; the tools stay in the workspace.
- **session**: the tools work only in `<folder>/.sessions/<id>/files/`. Every file tool request needs
  `X-MCP-Session`; without it the file tools are refused. The key never sees a persistent workspace. A default
  folder of a session key has no `workspace/` at all. In a custom folder the user files (everything that is not a
  dot entry) are not reachable by the key's tools. Files go flat into `files/`: a path starting with
  `workspace/` or `files/` means the root (`sessions.SESSION_ROOT_ALIASES`, `Resolver.root_aliases`).

Changing the file mode of a key keeps all data. The other mode's data is just not reachable until the mode is
changed back.

### Inside a key folder

| Entry | Owner | Purpose |
|---|---|---|
| `README.md` (custom folder: `.README.md`) | server | For the admin: which key the folder belongs to (name, id, prefix, folder, file mode, description, created). Written at key creation and startup, updated on rename, rotate and rights changes. Never reachable by a tool or chat client: outside the tool root of a default folder, a hidden dot entry in a custom folder (whose own `README.md` belongs to the user) |
| `CLAUDE.md` / `WORKSPACE.md` | admin | Per-key context for every request (see below); read-only for the tools |
| `workspace/` (default folder, workspace mode only) | user | Tool root in workspace mode |
| `<tool root>/uploads/` | user | Files uploaded through the proxy (`/upload`, attachments) |
| `<tool root>/images/` | user | Generated images (`generate_image`) |
| `.sessions/<id>/files/` | user (per session) | Tool root in **session** mode (with its own `uploads/`, `images/`) |
| `.sessions/<id>/transcript.jsonl` | server | The conversation, outside the tool root, in **both** file modes (workspace mode: no `files/` next to it) |
| `.skills/<name>/SKILL.md` | admin / skill tools | Key-specific skills |
| `.tools/<name>/` | server / temporary-tool tools | Temporary tools of the key (see below), deleted after 30 days without use unless made a skill |

`uploads/` and `images/` are **inside the tool root**, because the model and the chat clients address them by
relative path (`uploads/…`, `images/…`).

### Rule for dot entries

- **Default folder:** the tool root is `workspace/`, so the key folder level (`CLAUDE.md`, `WORKSPACE.md`,
  `.sessions/`, `.skills/`, `.tools/`) cannot be reached by relative paths at all. Inside `workspace/` the exclude
  rules apply (`MCP_EXCLUDE_NAMES`, `extra_excludes`, always `.claude`, `.skills`, `.sessions`, `.tools`).
- **Custom folder:** the tool root is the key folder itself, so every name starting with `.` is hidden at every
  depth, files and folders alike. That includes `.sessions/`, `.skills/`, `.tools/`, `.git`, `.env` and
  `.gitignore`. The excludes apply on top.
- In both cases a hidden entry is never listed, searched, read, written, mounted into the code runner or shown in
  the admin folder picker. Access to it reports "not found", like an excluded name, so its existence is not
  revealed. Only a session resolver (`.sessions/<id>/files/`), the skill tools (`.skills/`, `.shared/.skills/`) and
  the temporary-tool tools (`.tools/`) work inside dot folders, through `paths.Resolver`.

Skill precedence is "most specific wins": 1. `<key folder>/.skills`, 2. `<data root>/.shared/.skills`.

### Temporary tools: `.tools/`

A temporary tool is a small script the model wrote for a task and wants to reuse, but that is not (yet) worth a
skill. It lives in `.tools/` until it is made a skill or has not been used for 30 days.

- Layout: `.tools/<name>/TOOL.md` (frontmatter `name`, `description`, `entry` = script path, `runtime` = `python`
  or `js`; body = short usage notes) plus the script and its supporting files. Names follow the skill name rules
  and are unique per key. A temporary tool cannot have the name of a skill of the key.
- Tools (in `catalog.py`, implemented in `tools_temp.py`, run through `_call_tool` like every tool):

  | Tool | Purpose |
  |---|---|
  | `save_temp_tool` | Create or replace a temporary tool (name, description, entry, files, usage notes) |
  | `list_temp_tools` | Name, description, runtime, uses, last use and expiry date of the key's temporary tools |
  | `run_temp_tool` | Run its entry script in the code runner with the key's grants (like `run_skill_script`) |
  | `promote_temp_tool` | Make it a skill: create `.skills/<name>/` with a `SKILL.md` built from `TOOL.md`, then delete the temporary tool |
  | `delete_temp_tool` | Delete it |

- Rights: the tools follow the key's `tools` list. All five are code tools: they need `run_code` (and the runner).
  `save_temp_tool`, `promote_temp_tool` and `delete_temp_tool` are writes and need a `read_write` key;
  `promote_temp_tool` also needs `skills` and `create_skills`. The temporary tools of a key are shared by all its
  sessions.
- **Usage tracking** is kept in the table `temp_tools` (`key_id`, `name`, `folder`, `created_at`, `last_used_at`,
  `uses`, `bytes`), not in the folder, so the model cannot change it. `save_temp_tool` and `run_temp_tool` set
  `last_used_at` and count `uses`. Listing does not count as use. Every call is also in the access log (tool name
  and the temporary tool's name, never the script).
- **Expiry:** the hourly cleanup that deletes expired sessions also deletes every temporary tool whose
  `last_used_at` is older than `MCP_TEMP_TOOL_TTL_DAYS` (default 30, 1–365). It removes the folder and the row. A
  folder in `.tools/` without a row (e.g. copied in by hand) gets a row with the time it is found, so it expires
  30 days later.
- Limits: `MCP_TEMP_TOOL_MAX` (default 50 per key) and `MCP_TEMP_TOOL_MAX_BYTES` (default 1 MiB per tool). Writes
  above them are refused.
- The proxy lists the key's temporary tools (name and description) in the system prompt after the skills index
  (only for requests with tools), so the model finds them again in later conversations.
- Admin API: `GET /api/keys/{id}/temp-tools`, `DELETE /api/keys/{id}/temp-tools/{name}`.

### Per-key context: CLAUDE.md / WORKSPACE.md

- If `<key folder>/CLAUDE.md` or `<key folder>/WORKSPACE.md` exists, the proxy puts its content into the system
  prompt of every `/run` request of that key, in both file modes. If both exist, both are used (`CLAUDE.md` first).
- Order in the system prompt: guard prompt → date → `.shared/CLAUDE.md` → key `CLAUDE.md` → key `WORKSPACE.md` →
  tools prompt → skills index → temporary tools → the request's own system prompt. The guard prompt stays first and
  cannot be overridden by the context.
- The MCP server provides the files through the key-authenticated API (`GET /context` on the MCP port, next to
  `/sessions` and `/models`; returns `{files: [{name, text, bytes}], truncated, etag}`). The proxy does not read the
  disk; it asks on every request (best effort: without an answer the context is left out). Size limit
  `MCP_CONTEXT_MAX_BYTES` (default 32 KiB in total, truncated). A request can leave it out with `context: false`.
- The files are **read-only for the key's tools** in every case. Default folder: they are outside the tool root.
  Custom folder: they are in the tool root, so the model can read them, but `write_file`, `copy_file`,
  `rename_file`, `delete_file`, `create_dir`, `rename_dir`, `delete_dir` and every other write onto these two names
  at the tool root are refused (`Denied`), even for a `read_write` key. With `run_workspace` the mount stays
  writable; the server snapshots the two files before the run and restores them afterwards (`note_protected` in the
  result).
- They are edited by the admin (admin API `GET /api/keys/{id}/context`, `PUT /api/keys/{id}/context/{name}`,
  `GET|PUT /api/context/shared`) or outside this server.
- The access log records `context` events (name and size only, never the content).

## Sample

```
/srv/mcp-data/                          MCP_DATA_ROOT (mounted to /workspace)
├── .shared/                            for all keys (default and custom folders)
│   ├── CLAUDE.md                       "Answer in German unless asked otherwise."
│   └── .skills/
│       └── pdf-report/SKILL.md
├── .trash/
│   └── mcpk_Zx81Qp-2026-12-01-101500/  data of a deleted key
├── mcpk_a1B2c3/                        key "n8n sales": default folder, workspace mode
│   ├── README.md                       admin note: key "n8n sales", id, prefix, mode (hidden from the model)
│   ├── CLAUDE.md                       hidden from the model
│   ├── WORKSPACE.md                    hidden from the model
│   ├── workspace/                      ← the model sees this as "."
│   │   ├── sales.csv
│   │   ├── reports/2026-12.md
│   │   ├── uploads/20261222-101530-invoice.pdf
│   │   └── images/revenue-chart.png
│   ├── .sessions/
│   │   └── 20261222-101400-uvwxyzabcd/
│   │       └── transcript.jsonl        the conversation only (workspace mode: no files/)
│   ├── .skills/
│   │   └── sales-forecast/
│   │       ├── SKILL.md
│   │       └── forecast.py
│   └── .tools/
│       └── csv-to-chart/               temporary tool (expires 30 days after its last use)
│           ├── TOOL.md
│           └── chart.py
├── mcpk_Q7rT9w/                        key "chatbot": default folder, session mode (no workspace/)
│   ├── CLAUDE.md
│   ├── .tools/
│   └── .sessions/
│       ├── 20261222-143012-abcdefghij/
│       │   ├── files/                  ← the model sees this as "." in this session
│       │   │   ├── uploads/photo.jpg
│       │   │   └── images/sketch.png
│       │   └── transcript.jsonl
│       └── 20261223-080001-klmnopqrst/
│           ├── files/
│           └── transcript.jsonl
└── projects/
    └── games/                          key "game dev": custom folder "projects/games", workspace mode
        ├── CLAUDE.md                   context; visible to the model, read-only
        ├── README.md                   the project's own README (user file)
        ├── .README.md                  admin note of the key (hidden, dot entry)
        ├── Sudoku/
        ├── Tetris/
        ├── uploads/
        ├── images/
        ├── .gitignore                  hidden (dot entry)
        ├── .git/                       hidden (dot entry)
        ├── .sessions/                  hidden, server-owned
        ├── .skills/                    hidden, skill tools only
        └── .tools/                     hidden, server-owned
```

The key "game dev" sees `CLAUDE.md`, `Sudoku/`, `Tetris/`, `uploads/` and `images/` as `.`.

## Implementation

- `folders.py` computes the layout: key folders (default and custom, with validation and the overlap check),
  `workspace/`, `.sessions`, `.skills`, `.tools`, `.shared`, `.trash`, the context files, and the workspace resolver
  of a key.
- `paths.Resolver` gets the key's tool root: `<folder>/workspace` (default), `<folder>` (custom) or
  `<folder>/.sessions/<id>/files` (session). For custom folders the exclude pattern `.*` hides every dot component,
  so the code runner's masks follow automatically. `Resolver.protected` + `check_write` refuse writes onto
  `CLAUDE.md` / `WORKSPACE.md` at a custom folder's tool root, in every write tool. Every file system access goes
  through `Resolver.resolve`; `Resolver.for_container` opens server folders (`.skills/<name>`, `.tools/<name>`).
- `sessions.py` works in `<folder>/.sessions/`; the `sessions` table holds the metadata and the folder of each
  session, so a session stays reachable when the key's folder changes.
- `skills.py` searches `<folder>/.skills`, then `<data root>/.shared/.skills`.
- Rights: `folder` (empty = the default folder `mcpk_…`) and `file_mode` (`workspace` or `session`).
- `tools_temp.py` + catalog entries for the temporary tools, the table `temp_tools`, and their purge in the hourly
  cleanup next to `sessions.purge_expired`.
- Code runner: `run_workspace` mounts the tool root. Dot entries are masked for custom folders. In default folders
  the dot folders are outside the mount anyway.
- Admin frontend: the key list shows the folder and whether it is default or custom; the editor has a folder picker
  for custom folders and the file mode as radio buttons; deleting a key can move its data to `.trash/`.
- Proxy: the context step in the system prompt build. `/run` stays compatible with `proxy-claude/http_proxy.py`
  (all session and context fields are optional; `context: false` turns the context off per request;
  `file_mode: "workspace"` is an alias of `"directory"`). Clients see the workspace mode as `directory` in
  `file_modes`.
- Settings: `MCP_DATA_ROOT`, `MCP_CONTEXT_MAX_BYTES`, `MCP_TEMP_TOOL_TTL_DAYS`, `MCP_TEMP_TOOL_MAX`,
  `MCP_TEMP_TOOL_MAX_BYTES` (see [configuration.md](configuration.md)).

## Decisions

1. `.tools/` holds temporary tools until they are made a skill. A temporary tool is deleted 30 days after its last
   use, and use is tracked in the `temp_tools` table.
2. A key works in exactly one file mode, `workspace` or `session`, never both. Both modes record the conversations
   in `.sessions/<id>/transcript.jsonl`.
3. `CLAUDE.md` / `WORKSPACE.md` are read-only for the key's tools. Dedicated tools with specific rules for editing
   them are planned for a later stage.
4. The default folder is named after the key's display prefix (`mcpk_` + 6 characters). These characters are
   already shown in the admin panel and logs, so showing them on disk is acceptable.

## Not implemented yet

- Admin frontend views for the context files and the temporary tools (the admin API exists).
- Moving a key's data when its folder changes ("move data").
- Context as MCP `instructions` of the initialize response for other MCP clients; caching of the context in the
  proxy.
- Dedicated tools that edit `CLAUDE.md` / `WORKSPACE.md` under rules (decision 3), e.g. only certain sections, with
  an access log entry and a size limit.
