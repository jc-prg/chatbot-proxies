"""Catalog of all MCP tools: name, category, whether it writes, description and JSON input schema.

The implementations live in tools_fs.py / tools_web.py / tools_exec.py; mcp_app.py maps names to functions.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    category: str          # "files", "directories", "web" or "code" (code tools need the key right run_code)
    writes: bool           # needs read_write mode
    description: str
    schema: dict


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


_PATH = {"type": "string", "description": "Path relative to the workspace root, e.g. 'notes/todo.txt'."}
_SRC = {"type": "string", "description": "Source path relative to the workspace root."}
_DST = {"type": "string", "description": "Destination path relative to the workspace root."}
_OVERWRITE = {"type": "boolean", "default": False, "description": "Replace an existing destination file."}
_URL = {"type": "string", "description": "Absolute http(s) URL."}

TOOLS: list[ToolSpec] = [
    ToolSpec("list_dir", "files", False,
             "List files and subdirectories of a directory in the workspace. Use '.' for the workspace root. "
             "Excluded names are not shown.",
             _obj({"path": {**_PATH, "default": "."},
                   "recursive": {"type": "boolean", "default": False,
                                 "description": "Include all nested entries (capped)."}}, [])),
    ToolSpec("file_info", "files", False,
             "Get type, size and modification time of a file or directory.",
             _obj({"path": _PATH}, ["path"])),
    ToolSpec("read_file", "files", False,
             "Read a file. Text files are returned as UTF-8 text; use encoding 'base64' for binary files. "
             "Large files can be read in parts with offset/max_bytes.",
             _obj({"path": _PATH,
                   "encoding": {"type": "string", "enum": ["utf-8", "base64"], "default": "utf-8"},
                   "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "Byte offset."},
                   "max_bytes": {"type": "integer", "minimum": 1,
                                 "description": "Maximum bytes to read (capped by the server limit)."}},
                  ["path"])),
    ToolSpec("write_file", "files", True,
             "Write a file. Missing parent directories are created. The path must name a file (not end with '/'). "
             "Fails if the file exists unless overwrite is true.",
             _obj({"path": _PATH,
                   "content": {"type": "string", "description": "File content (text, or base64 if encoding is base64)."},
                   "encoding": {"type": "string", "enum": ["utf-8", "base64"], "default": "utf-8"},
                   "overwrite": _OVERWRITE}, ["path", "content"])),
    ToolSpec("copy_file", "files", True,
             "Copy a file to a new path inside the workspace.",
             _obj({"source": _SRC, "destination": _DST, "overwrite": _OVERWRITE}, ["source", "destination"])),
    ToolSpec("rename_file", "files", True,
             "Rename or move a file inside the workspace.",
             _obj({"source": _SRC, "destination": _DST, "overwrite": _OVERWRITE}, ["source", "destination"])),
    ToolSpec("delete_file", "files", True,
             "Delete a file.",
             _obj({"path": _PATH}, ["path"])),
    ToolSpec("create_dir", "directories", True,
             "Create a subdirectory. With parents=true, missing parent directories are created too.",
             _obj({"path": _PATH, "parents": {"type": "boolean", "default": False}}, ["path"])),
    ToolSpec("rename_dir", "directories", True,
             "Rename or move a subdirectory inside the workspace. The destination must not exist.",
             _obj({"source": _SRC, "destination": _DST}, ["source", "destination"])),
    ToolSpec("delete_dir", "directories", True,
             "Delete a subdirectory. Only empty directories can be deleted.",
             _obj({"path": _PATH}, ["path"])),
    ToolSpec("fetch_url", "web", False,
             "Fetch a URL (GET) and return its text content with status code and content type. "
             "Binary content is refused; use download_file for that.",
             _obj({"url": _URL,
                   "max_bytes": {"type": "integer", "minimum": 1,
                                 "description": "Maximum bytes to read (capped by the server limit)."}}, ["url"])),
    ToolSpec("fetch_url_markdown", "web", False,
             "Fetch an HTML page and return its main content converted to Markdown.",
             _obj({"url": _URL}, ["url"])),
    ToolSpec("download_file", "web", True,
             "Download a URL into a file in the workspace. The parent directory must exist.",
             _obj({"url": _URL, "path": _PATH, "overwrite": _OVERWRITE}, ["url", "path"])),
]

TOOLS.append(
    ToolSpec("run_js", "code", False,
             "Run a JavaScript file with Node.js in an isolated sandbox, e.g. a test script, and get its exit code, "
             "stdout and stderr. The script works on a temporary copy of 'root' (default: the script's directory) "
             "and can read only that copy; it has no network access and cannot start other programs. Files it "
             "writes are discarded afterwards, so use write_file to change workspace files. Exit code 0 usually "
             "means success (e.g. all tests passed).",
             _obj({"path": {"type": "string", "description": "The .js/.cjs/.mjs file to run, relative to the "
                                                             "workspace root, e.g. 'game/test.js'."},
                   "root": {"type": "string", "description": "Directory copied into the sandbox; must contain the "
                                                             "script. Default: the script's directory. Set it to "
                                                             "the project directory if the script requires files "
                                                             "from parent directories."},
                   "args": {"type": "array", "items": {"type": "string", "maxLength": 1000}, "maxItems": 20,
                            "description": "Command line arguments for the script."},
                   "timeout": {"type": "integer", "minimum": 1, "maximum": 600,
                               "description": "Seconds before the script is stopped (capped by the server)."}},
                  ["path"])))

BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}
TOOL_NAMES: list[str] = [t.name for t in TOOLS]
