#!/usr/bin/env python3
"""
Workspace MCP server (stdio, stdlib only): gives Claude read / write access to ONE directory — the chat
conversation's workspace that socket_proxy.py creates (uploads land in <workspace>/uploads/).

    workspace_mcp.py <workspace dir>

socket_proxy.py adds it to every /run with a `workspace` (server name "chat_workspace" — Claude Code reserves "workspace"), so profiles without built-in
tools (Kanban: --tools "") can still work with uploaded files, and nothing outside the directory is reachable:
every path is resolved (symlinks included) and must stay inside the root.

Protocol: newline-delimited JSON-RPC 2.0 on stdin / stdout (MCP stdio transport); initialize, tools/list,
tools/call, ping. Notifications (no id) are ignored.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from datetime import datetime, timezone

SERVER_INFO = {"name": "chat_workspace", "version": "1.0.0"}
DEFAULT_PROTOCOL = "2025-06-18"
TEXT_MAX = 200_000            # characters returned by read_file (longer files are cut, with a note)
IMAGE_MAX = 5 * 1024 * 1024   # bytes of an image returned as MCP image content
WRITE_MAX = 5 * 1024 * 1024   # bytes write_file accepts
LIST_MAX = 500                # entries list_files returns
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}

TOOLS = [
    {"name": "list_files",
     "description": "List the files of the conversation workspace (uploaded files are in uploads/). Gives the "
                    "relative path, size, modification time and the absolute path (for Read / Bash, if available).",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "Folder relative to the workspace, default: the whole workspace"}}}},
    {"name": "read_file",
     "description": "Read a file of the workspace. Text files are returned as text, images (png, jpeg, gif, webp) "
                    "as image. Other binary files (PDF, Office …) only report size and absolute path.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "Path relative to the workspace, e.g. uploads/1-notes.txt"}}}},
    {"name": "write_file",
     "description": "Write a text file into the workspace (creates folders, replaces an existing file). The user "
                    "can open it from the chat via a link [name](workspace:<path>).",
     "inputSchema": {"type": "object", "required": ["path", "content"], "properties": {
         "path": {"type": "string", "description": "Path relative to the workspace, e.g. results/summary.md"},
         "content": {"type": "string"}}}},
    {"name": "delete_file",
     "description": "Delete a file of the workspace.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "Path relative to the workspace"}}}},
]


class ToolError(Exception):
    pass


class Workspace:
    def __init__(self, root: str):
        self.root = os.path.realpath(root)

    def resolve(self, rel, allow_root: bool = False) -> str:
        """Absolute path inside the root; symlinks are resolved first, so a link out of the root is refused."""
        if rel is None or rel == "":
            if allow_root:
                return self.root
            raise ToolError("path is required")
        if not isinstance(rel, str) or "\x00" in rel:
            raise ToolError("invalid path")
        rel = rel.replace("\\", "/")
        # absolute paths only when they point into the workspace (list_files reports them)
        full = os.path.realpath(rel if os.path.isabs(rel) else os.path.join(self.root, rel))
        if full == self.root and allow_root:
            return full
        if not full.startswith(self.root + os.sep):
            raise ToolError("path is outside the workspace")
        return full

    def rel(self, full: str) -> str:
        return os.path.relpath(full, self.root).replace(os.sep, "/")

    # --- tools ---

    def list_files(self, args: dict) -> list:
        base = self.resolve(args.get("path"), allow_root=True)
        if not os.path.isdir(base):
            raise ToolError("folder not found" if not os.path.exists(base) else "not a folder")
        entries = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                if os.path.islink(full):
                    continue
                st = os.stat(full)
                entries.append({"path": self.rel(full), "size": st.st_size,
                                "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds"),
                                "absolute_path": full})
                if len(entries) >= LIST_MAX:
                    break
            if len(entries) >= LIST_MAX:
                break
        if not entries:
            return [_text("The workspace is empty." if base == self.root else "The folder is empty.")]
        return [_text(json.dumps(entries, ensure_ascii=False, indent=1))]

    def read_file(self, args: dict) -> list:
        full = self.resolve(args.get("path"))
        if not os.path.isfile(full):
            raise ToolError("file not found")
        size = os.path.getsize(full)
        ext = os.path.splitext(full)[1].lower()
        if ext in IMAGE_TYPES:
            if size > IMAGE_MAX:
                raise ToolError(f"image too large ({size} bytes, limit {IMAGE_MAX}); absolute path: {full}")
            with open(full, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
            return [{"type": "image", "data": data, "mimeType": IMAGE_TYPES[ext]}]
        with open(full, "rb") as f:
            head = f.read(min(size, TEXT_MAX * 4))
        if b"\x00" in head[:8192]:
            return [_text(f"Binary file ({size} bytes), not readable as text here. Absolute path: {full} — open it "
                          f"with the Read tool if you have it (PDFs and images are supported there).")]
        text = head.decode("utf-8", errors="replace")
        if len(text) > TEXT_MAX or len(head) < size:
            text = text[:TEXT_MAX] + f"\n\n[… cut: the file has {size} bytes, absolute path: {full}]"
        return [_text(text)]

    def write_file(self, args: dict) -> list:
        full = self.resolve(args.get("path"))
        content = args.get("content")
        if not isinstance(content, str):
            raise ToolError("content must be a string")
        data = content.encode("utf-8")
        if len(data) > WRITE_MAX:
            raise ToolError(f"content too large ({len(data)} bytes, limit {WRITE_MAX})")
        if os.path.isdir(full):
            raise ToolError("path is a folder")
        os.makedirs(os.path.dirname(full), mode=0o700, exist_ok=True)
        # the folder may be a symlink created meanwhile: check again after makedirs
        full = self.resolve(self.rel(full))
        tmp = full + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, full)
        rel = self.rel(full)
        return [_text(f"Written: {rel} ({len(data)} bytes). Link for the user: [{os.path.basename(rel)}](workspace:{rel})")]

    def delete_file(self, args: dict) -> list:
        full = self.resolve(args.get("path"))
        if not os.path.isfile(full):
            raise ToolError("file not found")
        os.unlink(full)
        return [_text(f"Deleted: {self.rel(full)}")]


def _text(s: str) -> dict:
    return {"type": "text", "text": s}


def handle(ws: Workspace, msg: dict) -> dict | None:
    """One JSON-RPC message → answer (None for notifications)."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    mid = msg.get("id")
    method = msg.get("method")
    if mid is None:
        return None   # notification (notifications/initialized, cancelled …)
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        return ok({"protocolVersion": params.get("protocolVersion") or DEFAULT_PROTOCOL,
                   "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        fn = {t["name"]: getattr(ws, t["name"]) for t in TOOLS}.get(name)
        if not fn:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        try:
            return ok({"content": fn(args), "isError": False})
        except ToolError as e:
            return ok({"content": [_text(str(e))], "isError": True})
        except OSError as e:
            return ok({"content": [_text(f"error: {e.strerror or e}")], "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve(root: str, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    os.makedirs(root, mode=0o700, exist_ok=True)
    ws = Workspace(root)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            answer = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            answer = handle(ws, msg)
        if answer is not None:
            stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: workspace_mcp.py <workspace dir>", file=sys.stderr)
        sys.exit(2)
    serve(sys.argv[1])
