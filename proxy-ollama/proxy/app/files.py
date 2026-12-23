"""File transfer between the test client and the workspace, always through the MCP tools (read_file, write_file).

The proxy never touches the workspace itself: the MCP server checks the key's rights, resolves the path and logs
every call. Used by the /file, /upload and /mcp/tools endpoints and by the 'attachments' field of /run.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import posixpath
import re
from datetime import datetime
from typing import Any, Optional

from .mcp_bridge import McpTools
from .ollama import ProxyError

UPLOAD_DIR = "uploads"
MAX_ATTACHMENTS = 10
MAX_PATH_CHARS = 500
_NAME_BAD = re.compile(r"[^A-Za-z0-9._-]+")


def clean_path(raw: Any, code: str = "invalid_path") -> str:
    """A workspace-relative path as the client sends it: no absolute path, no '..', no control characters.
    The MCP server checks it again (Resolver); this only gives early, clear errors."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_PATH_CHARS:
        raise ProxyError(400, code, "'path' must be a non-empty workspace path")
    p = raw.strip().replace("\\", "/")
    if p.startswith("/") or any(ord(c) < 32 for c in p) or ".." in p.split("/"):
        raise ProxyError(400, code, "'path' must be relative to the workspace root, without '..'")
    p = posixpath.normpath(p)
    if p in (".", ""):
        raise ProxyError(400, code, "'path' must name a file")
    return p


def safe_name(raw: Optional[str]) -> str:
    """File name for an upload: base name only, unusual characters replaced, never hidden, at most 100 chars."""
    name = posixpath.basename(str(raw or "").replace("\\", "/"))
    name = _NAME_BAD.sub("_", name).strip("._") or "file"
    stem, ext = posixpath.splitext(name)
    return (stem[: 100 - len(ext[:20])] + ext[:20]) if len(name) > 100 else name


def upload_path(name: str, now: Optional[datetime] = None) -> str:
    return f"{UPLOAD_DIR}/{(now or datetime.now()).strftime('%Y%m%d-%H%M%S')}-{safe_name(name)}"


def media_type(path: str) -> str:
    mt, _ = mimetypes.guess_type(path)
    if path.lower().endswith((".md", ".markdown")):
        mt = "text/markdown"
    mt = mt or "application/octet-stream"
    return mt + "; charset=utf-8" if mt.startswith("text/") or mt in ("image/svg+xml", "application/json") else mt


def content_disposition(path: str) -> str:
    """attachment with an ASCII fallback name and the UTF-8 name (RFC 6266 / 5987)."""
    from urllib.parse import quote
    name = posixpath.basename(path) or "download"
    ascii_name = _NAME_BAD.sub("_", name) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def tool_error(text: str, fallback_code: str) -> ProxyError:
    """Map an MCP tool error message to an HTTP error (the server's messages are stable phrases)."""
    msg = text.strip()
    try:
        v = json.loads(msg)
        if isinstance(v, dict) and isinstance(v.get("error"), str):
            msg = v["error"]
    except ValueError:
        pass
    low = msg.lower()
    if "not found" in low or "does not exist" in low:
        return ProxyError(404, "file_not_found", msg)
    if any(w in low for w in ("not permitted", "not allowed", "denied", "excluded", "outside")):
        return ProxyError(403, "file_denied", msg)
    if "larger than" in low or "limit" in low:
        return ProxyError(413, "file_too_large", msg)
    return ProxyError(400, fallback_code, msg)


def _split_result(text: str) -> tuple[dict, str]:
    """read_file returns a JSON meta line plus the content as a second text part (joined with a newline)."""
    head, _, rest = text.partition("\n")
    try:
        meta = json.loads(head)
    except ValueError:
        raise ProxyError(502, "mcp_error", "unexpected read_file result")
    if not isinstance(meta, dict):
        raise ProxyError(502, "mcp_error", "unexpected read_file result")
    return meta, rest


async def read_workspace_file(mcp: McpTools, path: str, max_bytes: int) -> bytes:
    """The whole file via read_file (base64), in chunks of the server's read limit, up to max_bytes."""
    if "read_file" not in mcp.tools:
        raise ProxyError(403, "file_denied", "read_file is not permitted for this MCP key")
    out = bytearray()
    offset = 0
    while True:
        text, ok = await mcp.call("read_file", {"path": path, "encoding": "base64", "offset": offset}, truncate=False)
        if not ok:
            raise tool_error(text, "file_error")
        meta, content = _split_result(text)
        if int(meta.get("size") or 0) > max_bytes:
            raise ProxyError(413, "file_too_large", f"file is larger than {max_bytes} bytes")
        try:
            chunk = base64.b64decode(content.strip(), validate=True) if content.strip() else b""
        except ValueError:
            raise ProxyError(502, "mcp_error", "read_file returned invalid base64")
        out += chunk
        offset += len(chunk)
        if not meta.get("truncated") or not chunk:
            return bytes(out)


async def workspace_file_info(mcp: McpTools, path: str) -> dict:
    """Whether a workspace file exists, without reading it (file_info): {path, type, size?, modified}.
    A missing file raises file_not_found (404), like read_workspace_file."""
    if "file_info" not in mcp.tools:
        raise ProxyError(403, "file_denied", "file_info is not permitted for this MCP key")
    text, ok = await mcp.call("file_info", {"path": path}, truncate=False)
    if not ok:
        raise tool_error(text, "file_error")
    try:
        info = json.loads(text)
    except ValueError:
        raise ProxyError(502, "mcp_error", "file_info returned no JSON")
    if not isinstance(info, dict):
        raise ProxyError(502, "mcp_error", "file_info returned no object")
    return {k: info[k] for k in ("path", "type", "size", "modified") if k in info}


async def write_upload(mcp: McpTools, name: str, data: bytes) -> dict:
    if "write_file" not in mcp.tools:
        raise ProxyError(403, "upload_not_permitted", "write_file is not permitted for this MCP key "
                                                     "(a read_write key is needed to upload files)")
    path = upload_path(name)
    text, ok = await mcp.call("write_file", {"path": path, "content": base64.b64encode(data).decode("ascii"),
                                             "encoding": "base64", "overwrite": False}, truncate=False)
    if not ok:
        raise tool_error(text, "upload_failed")
    return {"path": path, "name": safe_name(name), "size": len(data)}


def parse_attachments(raw: Any) -> list[dict]:
    """'attachments' of /run: files uploaded before with /upload; only their workspace paths are sent."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ATTACHMENTS:
        raise ProxyError(400, "invalid_attachments", f"'attachments' must be a list of at most {MAX_ATTACHMENTS} "
                                                     "objects with 'path'")
    out = []
    for a in raw:
        if not isinstance(a, dict):
            raise ProxyError(400, "invalid_attachments", "each attachment must be an object with 'path'")
        path = clean_path(a.get("path"), "invalid_attachments")
        if not path.startswith(UPLOAD_DIR + "/"):
            raise ProxyError(400, "invalid_attachments", f"attachment paths must be in '{UPLOAD_DIR}/'")
        name = a.get("name")
        size = a.get("size")
        out.append({"path": path,
                    "name": safe_name(name) if isinstance(name, str) and name else posixpath.basename(path),
                    "size": size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else None})
    return out


def attachments_note(attachments: list[dict]) -> str:
    lines = ["Attached files (uploaded by the user to the workspace; read them with the file tools):"]
    for a in attachments:
        extra = f"{a['name']}" + (f", {a['size']} bytes" if a["size"] is not None else "")
        lines.append(f"- {a['path']} ({extra})")
    return "\n".join(lines)


# ---------------------------------------------------------------------------- images for vision models

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


def is_image_path(path: str) -> bool:
    return path.lower().endswith(IMAGE_EXTENSIONS)


def image_kind(data: bytes) -> Optional[str]:
    """PNG, JPEG or WebP by their magic bytes (the extension alone is not trusted)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


async def read_image(mcp: McpTools, path: str, max_bytes: int) -> dict:
    """An image file via read_file → {"path", "kind", "size", "b64"} for Ollama's 'images'."""
    data = await read_workspace_file(mcp, path, max_bytes)
    kind = image_kind(data)
    if not kind:
        raise ProxyError(400, "not_an_image", f"{path} is not a PNG, JPEG or WebP image")
    return {"path": path, "kind": kind, "size": len(data), "b64": base64.b64encode(data).decode("ascii")}
