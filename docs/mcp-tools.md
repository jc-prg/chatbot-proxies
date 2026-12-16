# MCP tools

Endpoint: `POST http://<host>:8765/mcp` (MCP Streamable HTTP, stateless, JSON responses). Every request needs
`X-API-Key: mcpk_…` or `Authorization: Bearer mcpk_…`. `tools/list` returns only the tools the key may use.

All paths are **relative to the key root** (workspace root, or the key's `subdir`). `.` is the root. Absolute
paths, `..`, `~` and NUL are refused. Excluded names behave as if they did not exist (listing hides them, access
reports "not found").

| Tool | Writes | Arguments | Result |
|---|---|---|---|
| `list_dir` | | `path` (default `.`), `recursive` | `{path, entries:[{path, type, size, modified}], truncated}` |
| `file_info` | | `path` | `{path, type, size, modified}` |
| `read_file` | | `path`, `encoding` (`utf-8`/`base64`), `offset`, `max_bytes` | metadata block + raw content block |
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

## Code (`run_js`)

| Tool | Args | Result |
|---|---|---|
| `run_js` | `path` (.js/.cjs/.mjs), `root` (default: the script's directory), `args` (≤ 20 strings), `timeout` (s) | `{path, root, files_copied, exit_code, timed_out, signal, duration_ms, node, stdout, stderr, output_truncated?, note?}` |

Runs a JavaScript file with Node.js (e.g. tests) in the `js-runner` container. Only offered when the runner is
configured (`RUNNER_TOKEN`) **and** the key has the right `run_code` – "all tools" never includes it. How it works:

1. The visible files under `root` are copied – through the `Resolver`, so excluded names, symlinks and paths
   outside the key root are left out – into a fresh run directory `data/runs/<run id>` (limits `RUN_MAX_FILES`,
   `RUN_MAX_BYTES`).
2. The runner starts `node --permission --allow-fs-read=<run dir> --allow-fs-write=<run dir> <script>` with a
   minimal environment, cwd = the script's directory, `--max-old-space-size=RUN_MAX_MEMORY_MB`, and kills it after
   `timeout` (default `RUN_TIMEOUT`, max `RUN_MAX_TIMEOUT`).
3. The run directory is deleted. Files the script wrote are discarded; the workspace is never changed by `run_js`.

Output: the first 4 000 and last 12 000 characters of stdout and stderr each. A non-zero exit code is a normal
result (e.g. failing tests), not a tool error. Script output is never logged; the access log has path, args,
duration and output size. The tool's own status is an error only if it could not run (runner busy/unreachable,
root too large, not a script).

Tools with long text (`read_file`, `fetch_url`, `fetch_url_markdown`) return two text blocks: first JSON metadata
(with `"content_follows"`), then the unescaped text – easier for LLMs to read.

Errors are returned as MCP tool results with `isError: true` and a short message (no absolute host paths).
Write tools are listed only if the key's effective mode is `read_write`.

Test with the MCP Inspector: `npx @modelcontextprotocol/inspector`, transport "Streamable HTTP",
URL `http://127.0.0.1:8765/mcp`, header `X-API-Key`.
