"""Catalog of all MCP tools: name, category, whether it writes, description and JSON input schema.

The implementations live in tools_fs.py / tools_web.py / tools_docs.py / tools_exec.py / tools_skills.py /
tools_temp.py; mcp_app.py maps names to functions.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    category: str          # "files", "directories", "web", "skills" or "code" (code tools need the right run_code)
    writes: bool           # needs read_write mode
    description: str
    schema: dict
    skill: bool = False    # needs the key right skills
    right: str = ""        # an additional boolean key right the tool needs (e.g. "create_skills")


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
    ToolSpec("read_document", "files", False,
             "Read a PDF, Word (.docx), PowerPoint (.pptx) or OpenDocument (.odt, .odp, .ods) file and return its "
             "text as Markdown: headings, lists, tables, slides with speaker notes, sheets. Images and layout are "
             "not included, and scanned PDFs without a text layer return nothing. Long documents are read in "
             "parts: if the result is truncated, call again with offset = next_offset. Use read_file for plain "
             "text files.",
             _obj({"path": _PATH,
                   "offset": {"type": "integer", "minimum": 0, "default": 0,
                              "description": "Character offset in the Markdown text."},
                   "max_chars": {"type": "integer", "minimum": 1,
                                 "description": "Maximum characters to return (capped by the server limit)."}},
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

def _run_schema(kind: str, suffixes: str, example: str) -> dict:
    return _obj({"path": {"type": "string", "description": f"The {suffixes} file to run, relative to the "
                                                          f"workspace root, e.g. '{example}'."},
                 "root": {"type": "string", "description": "Directory copied into the sandbox; must contain the "
                                                           "script. Default: the script's directory. Set it to "
                                                           f"the project directory if the {kind} needs files from "
                                                           "parent directories. Ignored when your key runs "
                                                           "scripts live in the workspace."},
                 "args": {"type": "array", "items": {"type": "string", "maxLength": 1000}, "maxItems": 20,
                          "description": "Command line arguments for the script."},
                 "timeout": {"type": "integer", "minimum": 1, "maximum": 600,
                             "description": "Seconds before the script is stopped (capped by the server)."}},
                ["path"])


_RUN_COMMON = ("The script runs in an isolated sandbox. By default it works on a temporary copy of 'root' (default: "
               "the script's directory), can read only that copy, has no network access, and files it writes are "
               "discarded, so use write_file to change workspace files. The note at the end of this description says "
               "what your key allows. Exit code 0 usually means success (e.g. all tests passed).")

TOOLS += [
    ToolSpec("run_js", "code", False,
             "Run a JavaScript file with Node.js, e.g. a test script, and get its exit code, stdout and stderr. "
             + _RUN_COMMON,
             _run_schema("script", ".js/.cjs/.mjs", "game/test.js")),
    ToolSpec("run_python", "code", False,
             "Run a Python 3 file, e.g. a test or data script, and get its exit code, stdout and stderr. The "
             "standard library and numpy, pandas, pyyaml, regex, python-dateutil and beautifulsoup4 are available; "
             "packages cannot be installed. " + _RUN_COMMON,
             _run_schema("script", ".py", "tools/report.py")),
]

_SKILL = {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$",
          "description": "Skill name as returned by list_skills, e.g. 'pdf-report'."}

TOOLS += [
    ToolSpec("list_skills", "skills", False,
             "List the skills available to you: reusable instructions for specific kinds of tasks, each with a "
             "name and a description of when to use it. Call load_skill before a task that matches a skill's "
             "description.",
             _obj({}, []), skill=True),
    ToolSpec("load_skill", "skills", False,
             "Load a skill: returns its instructions (SKILL.md) and the list of its supporting files. Follow the "
             "instructions for the task; read supporting files with read_skill_file only when the instructions "
             "refer to them.",
             _obj({"name": _SKILL}, ["name"]), skill=True),
    ToolSpec("read_skill_file", "skills", False,
             "Read a supporting file of a skill (path relative to the skill folder, e.g. 'reference/format.md'). "
             "Skill files are read-only and cannot be accessed with the regular file tools.",
             _obj({"name": _SKILL,
                   "path": {"type": "string", "description": "Path relative to the skill folder."},
                   "encoding": {"type": "string", "enum": ["utf-8", "base64"], "default": "utf-8"},
                   "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "Byte offset."},
                   "max_bytes": {"type": "integer", "minimum": 1,
                                 "description": "Maximum bytes to read (capped by the server limit)."}},
                  ["name", "path"]), skill=True),
    ToolSpec("run_skill_script", "code", False,
             "Run a script of a skill (JavaScript with Node.js or Python 3) in the isolated sandbox and get its exit "
             "code, stdout and stderr. The skill folder is copied to 'skill/' in the sandbox and the script runs in "
             "its own directory. By default, with workspace_root, that workspace directory is copied to "
             "'workspace/' next to the skill folder, the script has no network access, and files it writes are "
             "discarded; use write_file to change workspace files. The note at the end of this description says "
             "what your key allows.",
             _obj({"name": _SKILL,
                   "path": {"type": "string", "description": "The .js/.cjs/.mjs or .py file relative to the skill "
                                                             "folder, e.g. 'scripts/convert.py'."},
                   "args": {"type": "array", "items": {"type": "string", "maxLength": 1000}, "maxItems": 20,
                            "description": "Command line arguments for the script."},
                   "workspace_root": {"type": "string", "description": "Optional workspace directory (relative "
                                                                       "to the workspace root) to copy into the "
                                                                       "sandbox as 'workspace/'. Ignored when "
                                                                       "your key mounts the workspace live."},
                   "timeout": {"type": "integer", "minimum": 1, "maximum": 600,
                               "description": "Seconds before the script is stopped (capped by the server)."}},
                  ["name", "path"]), skill=True),
    ToolSpec("create_skill", "skills", True,
             "Create a new skill (or update one created before with overwrite=true) so it can be loaded with "
             "load_skill in later conversations: a name, a description that says when to use it, Markdown "
             "instructions, and optional supporting files (reference texts, templates, .py/.js scripts). Write "
             "the instructions for a future model that knows nothing about this conversation: goal, steps, "
             "inputs and expected output. The skill is stored in your key's own skill folder; you cannot read or "
             "change it with the regular file tools.",
             _obj({"name": {**_SKILL, "description": "Skill name: 1-64 lowercase letters, digits, '-' or '_', "
                                                       "e.g. 'pdf-report'."},
                   "description": {"type": "string", "minLength": 1, "maxLength": 1024,
                                   "description": "When to use the skill and what it does (one or two "
                                                  "sentences; shown in the skill list)."},
                   "instructions": {"type": "string", "minLength": 1,
                                    "description": "The SKILL.md body in Markdown (without frontmatter)."},
                   "allowed_tools": {"type": "array", "items": {"type": "string", "maxLength": 100},
                                     "maxItems": 50,
                                     "description": "Optional: the only tools to use while following the skill."},
                   "files": {"type": "array", "maxItems": 50,
                             "description": "Optional supporting files, written next to SKILL.md.",
                             "items": _obj({"path": {"type": "string",
                                                     "description": "Path relative to the skill folder, e.g. "
                                                                    "'scripts/convert.py'."},
                                            "content": {"type": "string"},
                                            "encoding": {"type": "string", "enum": ["utf-8", "base64"],
                                                         "default": "utf-8"}}, ["path", "content"])},
                   "overwrite": {"type": "boolean", "default": False,
                                 "description": "Replace SKILL.md and the given files of an existing skill of "
                                                "your key; other files of it are kept."}},
                  ["name", "description", "instructions"]), skill=True, right="create_skills"),
]

_TEMP = {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$",
         "description": "Name of the temporary tool, e.g. 'csv-to-chart'."}
_ARGS = {"type": "array", "items": {"type": "string", "maxLength": 1000}, "maxItems": 20,
         "description": "Command line arguments for the script."}

TOOLS += [
    ToolSpec("save_temp_tool", "code", True,
             "Save a script you wrote as a temporary tool of your access key, so you can run it again later (also "
             "in other conversations) with run_temp_tool. Give a name, a description of what it does, the files "
             "(at least the entry script, .py or .js) and optional usage notes. A temporary tool is deleted after "
             "some days without use; turn a tool that proved useful into a skill with promote_temp_tool. Its "
             "files cannot be read or changed with the regular file tools.",
             _obj({"name": {**_TEMP, "description": "1-64 lowercase letters, digits, '-' or '_'."},
                   "description": {"type": "string", "minLength": 1, "maxLength": 1024,
                                   "description": "What the tool does and when to use it (one or two sentences)."},
                   "entry": {"type": "string", "description": "The script to run, one of the paths in 'files', "
                                                              "e.g. 'chart.py'."},
                   "files": {"type": "array", "minItems": 1, "maxItems": 50,
                             "items": _obj({"path": {"type": "string",
                                                     "description": "Path relative to the tool folder."},
                                            "content": {"type": "string"},
                                            "encoding": {"type": "string", "enum": ["utf-8", "base64"],
                                                         "default": "utf-8"}}, ["path", "content"])},
                   "usage": {"type": "string", "maxLength": 20000,
                             "description": "Optional Markdown notes: arguments, inputs, output."},
                   "overwrite": {"type": "boolean", "default": False,
                                 "description": "Replace an existing temporary tool of the same name."}},
                  ["name", "description", "entry", "files"])),
    ToolSpec("list_temp_tools", "code", False,
             "List your access key's temporary tools: name, description, runtime, number of uses, last use and "
             "when it will be deleted if not used again.",
             _obj({}, [])),
    ToolSpec("run_temp_tool", "code", False,
             "Run a temporary tool (its entry script) in the isolated sandbox and get its exit code, stdout and "
             "stderr. The tool folder is copied to 'tool/' in the sandbox; with workspace_root that workspace "
             "directory is copied to 'workspace/' next to it. Every run counts as use and keeps the tool from "
             "being deleted. The note at the end of this description says what your key allows.",
             _obj({"name": _TEMP, "args": _ARGS,
                   "workspace_root": {"type": "string", "description": "Optional workspace directory to copy into "
                                                                       "the sandbox as 'workspace/'. Ignored when "
                                                                       "your key mounts the workspace live."},
                   "timeout": {"type": "integer", "minimum": 1, "maximum": 600,
                               "description": "Seconds before the script is stopped (capped by the server)."}},
                  ["name"])),
    ToolSpec("promote_temp_tool", "code", True,
             "Turn a temporary tool into a skill of your access key (it is then listed by list_skills and kept "
             "for good) and delete the temporary tool. The skill instructions are the tool's usage notes unless "
             "you give better ones: write them for a future model that knows nothing about this conversation.",
             _obj({"name": _TEMP,
                   "instructions": {"type": "string", "description": "Optional SKILL.md body in Markdown."},
                   "description": {"type": "string", "maxLength": 1024,
                                   "description": "Optional new description (default: the tool's)."}},
                  ["name"]), skill=True, right="create_skills"),
    ToolSpec("delete_temp_tool", "code", True,
             "Delete a temporary tool of your access key.",
             _obj({"name": _TEMP}, ["name"])),
]

BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}
TOOL_NAMES: list[str] = [t.name for t in TOOLS]
