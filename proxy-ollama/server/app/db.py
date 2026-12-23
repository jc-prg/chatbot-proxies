"""SQLite storage for access keys and the access log. One connection, guarded by a lock."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    prefix       TEXT NOT NULL,
    key_hash     TEXT NOT NULL UNIQUE,
    enabled      INTEGER NOT NULL DEFAULT 1,
    rights       TEXT NOT NULL,
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL,
    expires_at   REAL,
    last_used_at REAL,
    folder       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS access_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    key_id      INTEGER,
    key_prefix  TEXT,
    event       TEXT NOT NULL,
    tool        TEXT,
    args        TEXT,
    status      TEXT NOT NULL,
    error       TEXT,
    duration_ms INTEGER,
    bytes       INTEGER,
    client_ip   TEXT
);
CREATE TABLE IF NOT EXISTS mcp_servers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL,
    headers     TEXT NOT NULL DEFAULT '{}',
    enabled     INTEGER NOT NULL DEFAULT 1,
    timeout     INTEGER NOT NULL DEFAULT 60,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    key_id       INTEGER,
    key_name     TEXT NOT NULL DEFAULT '',
    title        TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    last_used_at REAL NOT NULL,
    expires_at   REAL NOT NULL,
    turns        INTEGER NOT NULL DEFAULT 0,
    bytes        INTEGER NOT NULL DEFAULT 0,
    folder       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS temp_tools (
    key_id       INTEGER NOT NULL,
    name         TEXT NOT NULL,
    folder       TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    runtime      TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    last_used_at REAL NOT NULL,
    uses         INTEGER NOT NULL DEFAULT 0,
    bytes        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (key_id, name)
);
CREATE INDEX IF NOT EXISTS idx_sessions_key ON sessions(key_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_log_key_ts ON access_log(key_id, ts);
CREATE INDEX IF NOT EXISTS idx_log_ts ON access_log(ts);
"""

KEY_COLUMNS = ("id", "name", "description", "prefix", "enabled", "rights", "created_at", "updated_at",
               "expires_at", "last_used_at", "folder")


class Database:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(access_log)").fetchall()}
            if "session_id" not in cols:     # added with session directories
                self._conn.execute("ALTER TABLE access_log ADD COLUMN session_id TEXT")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_log_session ON access_log(session_id)")
            for table in ("keys", "sessions"):      # key folders (docs/dir-structure.md)
                cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "folder" not in cols:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN folder TEXT NOT NULL DEFAULT ''")
            # keys from before the key folders: their default folder is their prefix
            self._conn.execute("UPDATE keys SET folder = prefix WHERE folder = ''")

    def _exec(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def _all(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------------------ keys

    @staticmethod
    def _key_row(row: Optional[dict]) -> Optional[dict]:
        if row is None:
            return None
        row = dict(row)
        row["enabled"] = bool(row["enabled"])
        row["rights"] = json.loads(row["rights"])
        return row

    def insert_key(self, name: str, description: str, prefix: str, key_hash: str, rights: dict,
                   expires_at: Optional[float], enabled: bool = True, folder: str = "") -> int:
        now = time.time()
        cur = self._exec(
            "INSERT INTO keys (name, description, prefix, key_hash, enabled, rights, created_at, updated_at,"
            " expires_at, folder) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, description, prefix, key_hash, int(enabled), json.dumps(rights), now, now, expires_at,
             folder or prefix))
        return int(cur.lastrowid)

    def folder_taken(self, folder: str) -> bool:
        """Whether a default folder name is used by a key already (case-insensitive: macOS file systems)."""
        return bool(self._all("SELECT 1 FROM keys WHERE lower(folder) = lower(?)", (folder,)))

    def get_key(self, key_id: int) -> Optional[dict]:
        rows = self._all(f"SELECT {', '.join(KEY_COLUMNS)} FROM keys WHERE id = ?", (key_id,))
        return self._key_row(rows[0] if rows else None)

    def get_key_with_hash(self, key_id: int) -> Optional[dict]:
        rows = self._all(f"SELECT {', '.join(KEY_COLUMNS)}, key_hash FROM keys WHERE id = ?", (key_id,))
        return self._key_row(rows[0] if rows else None)

    def get_key_by_hash(self, key_hash: str) -> Optional[dict]:
        rows = self._all(f"SELECT {', '.join(KEY_COLUMNS)}, key_hash FROM keys WHERE key_hash = ?", (key_hash,))
        return self._key_row(rows[0] if rows else None)

    def list_keys(self) -> list[dict]:
        since = time.time() - 24 * 3600
        rows = self._all(
            f"SELECT {', '.join('k.' + c for c in KEY_COLUMNS)},"
            " (SELECT COUNT(*) FROM access_log l WHERE l.key_id = k.id AND l.ts >= ?) AS calls_24h,"
            " (SELECT COUNT(*) FROM access_log l WHERE l.key_id = k.id AND l.ts >= ? AND l.status != 'ok')"
            " AS failures_24h FROM keys k ORDER BY k.id", (since, since))
        return [self._key_row(r) for r in rows]

    def update_key(self, key_id: int, **fields: Any) -> None:
        allowed = {"name", "description", "enabled", "rights", "expires_at", "key_hash", "prefix"}
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"unknown field {k}")
            if k == "rights":
                v = json.dumps(v)
            elif k == "enabled":
                v = int(bool(v))
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return
        sets.append("updated_at = ?")
        params += [time.time(), key_id]
        self._exec(f"UPDATE keys SET {', '.join(sets)} WHERE id = ?", params)

    def touch_key(self, key_id: int) -> None:
        self._exec("UPDATE keys SET last_used_at = ? WHERE id = ?", (time.time(), key_id))

    def delete_key(self, key_id: int) -> bool:
        return self._exec("DELETE FROM keys WHERE id = ?", (key_id,)).rowcount > 0

    # ------------------------------------------------------------------ upstream MCP servers

    @staticmethod
    def _server_row(row: dict) -> dict:
        row = dict(row)
        row["enabled"] = bool(row["enabled"])
        row["headers"] = json.loads(row["headers"] or "{}")
        return row

    def list_mcp_servers(self) -> list[dict]:
        return [self._server_row(r) for r in self._all("SELECT * FROM mcp_servers ORDER BY name")]

    def get_mcp_server(self, name: str) -> Optional[dict]:
        rows = self._all("SELECT * FROM mcp_servers WHERE name = ?", (name,))
        return self._server_row(rows[0]) if rows else None

    def insert_mcp_server(self, s: dict) -> None:
        now = time.time()
        self._exec("INSERT INTO mcp_servers (name, description, url, headers, enabled, timeout, created_at, updated_at)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (s["name"], s["description"], s["url"], json.dumps(s["headers"]), int(s["enabled"]),
                    s["timeout"], now, now))

    def update_mcp_server(self, s: dict) -> None:
        self._exec("UPDATE mcp_servers SET description = ?, url = ?, headers = ?, enabled = ?, timeout = ?,"
                   " updated_at = ? WHERE name = ?",
                   (s["description"], s["url"], json.dumps(s["headers"]), int(s["enabled"]), s["timeout"],
                    time.time(), s["name"]))

    def delete_mcp_server(self, name: str) -> bool:
        """Deletes the server and removes it from the 'mcp_servers' right of all keys."""
        if self._exec("DELETE FROM mcp_servers WHERE name = ?", (name,)).rowcount == 0:
            return False
        for k in self.list_keys():
            granted = k["rights"].get("mcp_servers") or []
            if name in granted:
                self.update_key(k["id"], rights={**k["rights"], "mcp_servers": [n for n in granted if n != name]})
        return True

    # ------------------------------------------------------------------ sessions

    def insert_session(self, s: dict) -> None:
        self._exec("INSERT INTO sessions (id, key_id, key_name, title, created_at, last_used_at, expires_at, folder)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (s["id"], s["key_id"], s["key_name"], s["title"], s["created_at"], s["created_at"],
                    s["expires_at"], s["folder"]))

    def get_session(self, session_id: str) -> Optional[dict]:
        rows = self._all("SELECT * FROM sessions WHERE id = ?", (session_id,))
        return rows[0] if rows else None

    def list_sessions(self, key_id: Optional[int] = None, query: str = "") -> list[dict]:
        where, params = [], []
        if key_id is not None:
            where.append("s.key_id = ?")
            params.append(key_id)
        if query:
            where.append("(s.title LIKE ? OR s.id LIKE ?)")
            params += [f"%{query}%", f"%{query}%"]
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        return self._all("SELECT s.*, k.name AS current_key_name FROM sessions s LEFT JOIN keys k ON k.id = s.key_id"
                         f"{clause} ORDER BY s.last_used_at DESC", params)

    def update_session(self, session_id: str, **fields: Any) -> None:
        allowed = {"title", "expires_at", "last_used_at", "turns", "bytes"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown fields {bad}")
        if fields:
            self._exec(f"UPDATE sessions SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                       [*fields.values(), session_id])

    def add_session_turn(self, session_id: str, nbytes: int) -> None:
        self._exec("UPDATE sessions SET turns = turns + 1, bytes = bytes + ?, last_used_at = ? WHERE id = ?",
                   (nbytes, time.time(), session_id))

    def touch_session(self, session_id: str) -> None:
        self._exec("UPDATE sessions SET last_used_at = ? WHERE id = ?", (time.time(), session_id))

    def delete_session(self, session_id: str) -> bool:
        return self._exec("DELETE FROM sessions WHERE id = ?", (session_id,)).rowcount > 0

    def session_stats(self, now: float) -> dict:
        """Summary of the sessions that have not expired (admin overview)."""
        row = self._all("SELECT COUNT(*) AS active, COALESCE(SUM(turns), 0) AS turns, COALESCE(SUM(bytes), 0) AS bytes,"
                        " MIN(expires_at) AS next_expiry, COALESCE(SUM(created_at >= ?), 0) AS created_24h,"
                        " COUNT(DISTINCT key_id) AS keys, MAX(last_used_at) AS last_used"
                        " FROM sessions WHERE expires_at >= ?", (now - 86400, now))[0]
        return dict(row)

    def expired_sessions(self, now: float) -> list[dict]:
        return self._all("SELECT * FROM sessions WHERE expires_at < ?", (now,))

    def session_ids(self) -> set[str]:
        return {r["id"] for r in self._all("SELECT id FROM sessions")}

    def all_folders(self) -> set[str]:
        """Every key folder in use: default and custom folders of the keys, folders of the sessions."""
        out = {r["folder"] for r in self._all("SELECT folder FROM sessions WHERE folder != ''")}
        for k in self._all("SELECT folder, rights FROM keys"):
            custom = (json.loads(k["rights"]) or {}).get("folder")
            out.update(f for f in (k["folder"], custom) if f)
        return out

    # ------------------------------------------------------------------ temporary tools

    def upsert_temp_tool(self, t: dict) -> None:
        now = time.time()
        self._exec("INSERT INTO temp_tools (key_id, name, folder, description, runtime, created_at, last_used_at,"
                   " uses, bytes) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT(key_id, name) DO UPDATE SET"
                   " folder = excluded.folder, description = excluded.description, runtime = excluded.runtime,"
                   " last_used_at = excluded.last_used_at, bytes = excluded.bytes",
                   (t["key_id"], t["name"], t["folder"], t.get("description", ""), t.get("runtime", ""),
                    t.get("created_at", now), t.get("last_used_at", now), t.get("bytes", 0)))

    def list_temp_tools(self, key_id: Optional[int] = None, folder: Optional[str] = None) -> list[dict]:
        where, params = [], []
        if key_id is not None:
            where.append("key_id = ?")
            params.append(key_id)
        if folder is not None:
            where.append("folder = ?")
            params.append(folder)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        return self._all(f"SELECT * FROM temp_tools{clause} ORDER BY name", params)

    def get_temp_tool(self, key_id: int, name: str) -> Optional[dict]:
        rows = self._all("SELECT * FROM temp_tools WHERE key_id = ? AND name = ?", (key_id, name))
        return rows[0] if rows else None

    def use_temp_tool(self, key_id: int, name: str) -> None:
        self._exec("UPDATE temp_tools SET uses = uses + 1, last_used_at = ? WHERE key_id = ? AND name = ?",
                   (time.time(), key_id, name))

    def delete_temp_tool(self, key_id: int, name: str) -> bool:
        return self._exec("DELETE FROM temp_tools WHERE key_id = ? AND name = ?", (key_id, name)).rowcount > 0

    def expired_temp_tools(self, before: float) -> list[dict]:
        return self._all("SELECT * FROM temp_tools WHERE last_used_at < ?", (before,))

    # ------------------------------------------------------------------ access log

    def add_log(self, *, key_id: Optional[int], key_prefix: Optional[str], event: str, tool: Optional[str],
                args: Optional[dict], status: str, error: Optional[str], duration_ms: Optional[int],
                bytes_: Optional[int], client_ip: Optional[str], session_id: Optional[str] = None) -> None:
        self._exec(
            "INSERT INTO access_log (ts, key_id, key_prefix, event, tool, args, status, error, duration_ms, bytes,"
            " client_ip, session_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (time.time(), key_id, key_prefix, event, tool, json.dumps(args) if args is not None else None,
             status, error, duration_ms, bytes_, client_ip, session_id))

    def query_logs(self, *, key_id: Optional[int] = None, no_key: bool = False, status: Optional[str] = None,
                   tool: Optional[str] = None, since: Optional[float] = None, limit: int = 100,
                   offset: int = 0, session_id: Optional[str] = None) -> tuple[list[dict], int]:
        where, params = [], []
        if session_id:
            where.append("session_id = ?")
            params.append(session_id)
        if no_key:
            where.append("key_id IS NULL")
        elif key_id is not None:
            where.append("key_id = ?")
            params.append(key_id)
        if status == "failed":
            where.append("status != 'ok'")
        elif status:
            where.append("status = ?")
            params.append(status)
        if tool:
            where.append("tool = ?")
            params.append(tool)
        if since is not None:
            where.append("ts >= ?")
            params.append(since)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self._all(f"SELECT COUNT(*) AS n FROM access_log{clause}", params)[0]["n"]
        rows = self._all(f"SELECT * FROM access_log{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
                         params + [limit, offset])
        for r in rows:
            r["args"] = json.loads(r["args"]) if r["args"] else None
        return rows, total

    def log_stats(self, since: float) -> dict:
        """Access log figures since a time (admin overview): entries per status, failed logins, last entry."""
        by_status = {r["status"]: r["n"] for r in self._all(
            "SELECT status, COUNT(*) AS n FROM access_log WHERE ts >= ? GROUP BY status", (since,))}
        auth = self._all("SELECT COUNT(*) AS n FROM access_log WHERE ts >= ? AND event = 'auth' AND status != 'ok'",
                         (since,))[0]["n"]
        last = self._all("SELECT MAX(ts) AS ts FROM access_log")[0]["ts"]
        return {"total": sum(by_status.values()), "ok": by_status.get("ok", 0), "denied": by_status.get("denied", 0),
                "error": by_status.get("error", 0), "auth_failed": auth, "last_ts": last}

    def purge_logs(self, older_than_days: int) -> int:
        if older_than_days <= 0:
            return 0
        cutoff = time.time() - older_than_days * 86400
        return self._exec("DELETE FROM access_log WHERE ts < ?", (cutoff,)).rowcount
