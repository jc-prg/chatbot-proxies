"""Session directories: one private working directory per session (conversation) inside the key's folder.

Layout: <key folder>/.sessions/<id>/files/            root of the file tools in session mode (resolver())
        <key folder>/.sessions/<id>/transcript.jsonl  the conversation (one JSON object per turn), outside the tool root
A key in workspace mode has sessions too, but only for the conversation: no files/ directory, its file tools work
in the key's workspace.

.sessions/ and every session directory are created with mode 0700, so other users of the host cannot read them;
.sessions is a server folder (folders.py): no tool of the workspace mode, no admin folder picker and no live mount
of the code runner sees it. A session belongs to exactly one key; other keys get "not found". Metadata (owner,
folder, title, expiry, counters) is stored in the 'sessions' table; the folder is stored with the session, so it
stays reachable when the key's folder changes. Expired sessions are deleted with their directory by
purge_expired(). This module is the only place that touches the session directories outside the file tools.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from . import folders
from .config import SESSION_TTL_MAX, SESSION_TTL_MIN, Settings
from .db import Database
from .keys import KeyContext
from .paths import Invalid, NotFound, Resolver, ToolError

SESSIONS_DIR = folders.SESSIONS_DIR
FILES_DIR = "files"
TRANSCRIPT = "transcript.jsonl"
SESSION_ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z2-7]{10}$")
MAX_TITLE = 200
MAX_TREE_ENTRIES = 2000
_B32 = "abcdefghijklmnopqrstuvwxyz234567"


class TooLarge(ToolError):
    status = "error"


def new_id(now: Optional[float] = None) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now or time.time()))
    return f"{stamp}-{''.join(secrets.choice(_B32) for _ in range(10))}"


def valid_id(session_id: Any) -> bool:
    return isinstance(session_id, str) and bool(SESSION_ID_RE.fullmatch(session_id))


def subdir(folder: str, session_id: str) -> str:
    """The session's tool root relative to the data root."""
    return f"{folder}/{SESSIONS_DIR}/{session_id}/{FILES_DIR}"


def session_dir(settings: Settings, row: dict) -> Path:
    """<key folder>/.sessions/<id> of a session row (no check that it exists)."""
    if not valid_id(row.get("id")):
        raise Invalid("invalid session id")
    if not row.get("folder"):
        raise NotFound(f"session not found: {row['id']}")
    return folders.data_root(settings).joinpath(*row["folder"].split("/"), SESSIONS_DIR, row["id"])


def ensure_base(settings: Settings, folder: str) -> Path:
    """Create <key folder>/.sessions (0700) or tighten its mode. Refuses a symlink or a file in its place."""
    return folders.ensure_server_dir(settings, folder, SESSIONS_DIR)


def check_ttl(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not SESSION_TTL_MIN <= value <= SESSION_TTL_MAX:
        raise Invalid(f"'ttl_days' must be an integer from {SESSION_TTL_MIN} to {SESSION_TTL_MAX}")
    return value


def clean_title(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Invalid("'title' must be a string")
    return " ".join(value.split())[:MAX_TITLE]


# ---------------------------------------------------------------------------- lifecycle

def create(db: Database, settings: Settings, kc: KeyContext, ttl_days: Optional[int] = None,
           title: Any = None) -> dict:
    ttl = check_ttl(ttl_days) if ttl_days is not None else kc.session_ttl_days
    if not kc.custom_folder:
        folders.ensure_default(settings, kc.folder, with_workspace=False)
    base = ensure_base(settings, kc.folder)
    now = time.time()
    for _ in range(5):
        sid = new_id(now)
        d = base / sid
        try:
            d.mkdir(mode=0o700)
            break
        except FileExistsError:
            continue
    else:
        raise ToolError("could not create a session directory")
    if kc.session_allowed:
        (d / FILES_DIR).mkdir(mode=0o700)
    row = {"id": sid, "key_id": kc.id, "key_name": kc.name, "title": clean_title(title), "created_at": now,
           "expires_at": now + ttl * 86400, "folder": kc.folder}
    db.insert_session(row)
    return public(db.get_session(sid))


def public(row: dict) -> dict:
    out = {k: row[k] for k in ("id", "key_id", "key_name", "title", "created_at", "last_used_at", "expires_at",
                               "turns", "bytes")}
    if "current_key_name" in row:
        out["key_deleted"] = row["current_key_name"] is None
    return out


def get_active(db: Database, session_id: str, key_id: Optional[int] = None) -> dict:
    """The session row if it exists, is not expired and (with key_id) belongs to that key; else NotFound."""
    row = db.get_session(session_id) if valid_id(session_id) else None
    if row is None or row["expires_at"] < time.time() or (key_id is not None and row["key_id"] != key_id):
        raise NotFound(f"session not found: {session_id}")
    return row


def set_expiry(db: Database, session_id: str, ttl_days: Any) -> None:
    db.update_session(session_id, expires_at=time.time() + check_ttl(ttl_days) * 86400)


def delete(db: Database, settings: Settings, row: dict) -> bool:
    found = db.delete_session(row["id"])
    try:
        d = session_dir(settings, row)
    except ToolError:
        return found
    if d.is_dir() and not d.is_symlink() and not d.parent.is_symlink():
        shutil.rmtree(d, ignore_errors=True)
        found = True
    return found


def purge_expired(db: Database, settings: Settings) -> int:
    """Delete expired sessions and session directories without a database row (in every key folder known to the
    database). Returns the number removed."""
    n = 0
    folder_set = db.all_folders()          # before the expired rows (and their folders) are gone
    for row in db.expired_sessions(time.time()):
        delete(db, settings, row)
        n += 1
    known = db.session_ids()
    root = folders.data_root(settings)
    for folder in folder_set:
        base = root.joinpath(*folder.split("/"), SESSIONS_DIR)
        if not base.is_dir() or base.is_symlink():
            continue
        for entry in base.iterdir():
            # orphans only after an hour: create() makes the directory just before the database row
            if valid_id(entry.name) and entry.name not in known and entry.is_dir() and not entry.is_symlink() \
                    and entry.stat().st_mtime < time.time() - 3600:
                shutil.rmtree(entry, ignore_errors=True)
                n += 1
    return n


# ---------------------------------------------------------------------------- content
SESSION_ROOT_ALIASES = ("workspace", "files")


def resolver(settings: Settings, kc_or_excludes, row: dict) -> Resolver:
    """The session's files directory as tool root. The server-built components '.sessions', id and 'files' are not
    checked against the excludes; the key folder (validated when it was set) and everything below the root are.
    'workspace/…' and 'files/…' mean the root (SESSION_ROOT_ALIASES): models take the 'workspace:' link prefix or the
    folder name for a subfolder, and files then land where neither they nor the chat client look."""
    excludes = kc_or_excludes.excludes if isinstance(kc_or_excludes, KeyContext) else kc_or_excludes
    if not valid_id(row.get("id")) or not row.get("folder"):
        raise NotFound("session not found")
    n = len(row["folder"].split("/"))
    return Resolver(settings.workspace, subdir(row["folder"], row["id"]), excludes, settings.follow_symlinks,
                    _exempt=(n, n + 3), root_aliases=SESSION_ROOT_ALIASES)


def append_turn(db: Database, settings: Settings, row: dict, turn: dict) -> int:
    """Append one turn to the transcript. Returns the bytes written."""
    session_id = row["id"]
    t = path_of_transcript(settings, row)
    line = json.dumps({"ts": time.time(), **turn}, ensure_ascii=False) + "\n"
    data = line.encode("utf-8")
    size = t.stat().st_size if t.exists() else 0
    if size + len(data) > settings.session_transcript_max_bytes:
        raise TooLarge(f"the session transcript would exceed {settings.session_transcript_max_bytes} bytes")
    fd = os.open(t, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab") as f:
        f.write(data)
    db.add_session_turn(session_id, len(data))
    return len(data)


TURN_FIELDS = {"prompt": str, "answer": (str, dict, list), "error": str, "model": str, "duration_ms": int,
               "attachments": list, "tool_calls": list, "request_not_finished": bool, "unfinished_reason": str}


def clean_turn(body: dict) -> dict:
    """Validate a turn sent by a client (proxy): known fields with the expected types only."""
    unknown = set(body) - set(TURN_FIELDS)
    if unknown:
        raise Invalid(f"unknown turn fields: {', '.join(sorted(unknown))}")
    if not isinstance(body.get("prompt"), str):
        raise Invalid("'prompt' must be a string")
    out = {}
    for k, typ in TURN_FIELDS.items():
        if k in body and body[k] is not None:
            v = body[k]
            if isinstance(v, bool) and typ is int or not isinstance(v, typ):
                raise Invalid(f"'{k}' has the wrong type")
            out[k] = v
    return out


def path_of_transcript(settings: Settings, row: dict) -> Path:
    d = session_dir(settings, row)
    if not d.is_dir() or d.is_symlink():
        raise NotFound(f"session not found: {row['id']}")
    return d / TRANSCRIPT


def read_transcript(settings: Settings, row: dict) -> list[dict]:
    t = path_of_transcript(settings, row)
    if not t.is_file() or t.is_symlink():
        return []
    out = []
    with open(t, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue      # a damaged line (e.g. an interrupted write) is skipped
    return out


MAX_QUERY = 200
SNIPPET_CONTEXT = 60
MAX_SNIPPETS = 3


def _flatten(value: Any) -> str:
    """The searchable text of a transcript value (strings, nested lists/dicts)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_flatten(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(_flatten(v) for v in value)
    return ""


def _snippet(text: str, pos: int, length: int) -> str:
    a, b = max(0, pos - SNIPPET_CONTEXT), min(len(text), pos + length + SNIPPET_CONTEXT)
    return ("…" if a else "") + " ".join(text[a:b].split()) + ("…" if b < len(text) else "")


def search(settings: Settings, rows: list[dict], query: str) -> list[dict]:
    """Sessions among rows whose title, id or transcript (prompts, answers, errors) contain the query
    (case-insensitive substring). Each hit is public(row) plus 'matches': [{where, turn, snippet}] (at most
    MAX_SNIPPETS; file contents and tool results are not searched). Order of rows is kept."""
    q = " ".join(query.split())[:MAX_QUERY].lower()
    if not q:
        return [public(r) for r in rows]
    out = []
    for row in rows:
        matches = []
        if q in row["title"].lower():
            matches.append({"where": "title", "turn": None, "snippet": row["title"]})
        if q in row["id"]:
            matches.append({"where": "id", "turn": None, "snippet": row["id"]})
        try:
            turns = read_transcript(settings, row)
        except ToolError:
            turns = []
        for i, turn in enumerate(turns):
            for field in ("prompt", "answer", "error"):
                text = _flatten(turn.get(field))
                pos = text.lower().find(q)
                if pos >= 0 and len(matches) < MAX_SNIPPETS:
                    matches.append({"where": field, "turn": i, "snippet": _snippet(text, pos, len(q))})
        if matches:
            out.append({**public(row), "matches": matches})
    return out


def file_tree(settings: Settings, excludes: list[str], row: dict) -> dict:
    """The visible files of the session: [{path, size, modified}] (directories are implied by the paths)."""
    try:
        res = resolver(settings, excludes, row)
    except ToolError:
        return {"files": [], "truncated": False}
    files: list[dict] = []
    truncated = False

    def walk(d: Path) -> None:
        nonlocal truncated
        for name in sorted(os.listdir(d)):
            if not res.visible(name, d):
                continue
            if len(files) >= MAX_TREE_ENTRIES:
                truncated = True
                return
            try:
                p = res.resolve(res.rel(d / name))
            except ToolError:
                continue
            if p.is_dir():
                walk(p)
            elif p.is_file():
                st = p.stat()
                files.append({"path": res.rel(p), "size": st.st_size, "modified": st.st_mtime})

    if res.root.is_dir():           # a session of a workspace key has no files directory
        walk(res.root)
    return {"files": files, "truncated": truncated}


def ensure_files(settings: Settings, row: dict) -> None:
    """The files directory of a session used in session mode (missing if it was created in workspace mode)."""
    d = session_dir(settings, row) / FILES_DIR
    if d.parent.is_dir() and not d.is_dir():
        d.mkdir(mode=0o700)


def details(db: Database, settings: Settings, excludes: list[str], row: dict) -> dict:
    try:
        transcript = read_transcript(settings, row)
    except ToolError:
        transcript = []
    return {**public(row), "transcript": transcript, **file_tree(settings, excludes, row)}
