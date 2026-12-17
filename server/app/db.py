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
    last_used_at REAL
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
CREATE INDEX IF NOT EXISTS idx_log_key_ts ON access_log(key_id, ts);
CREATE INDEX IF NOT EXISTS idx_log_ts ON access_log(ts);
"""

KEY_COLUMNS = ("id", "name", "description", "prefix", "enabled", "rights", "created_at", "updated_at",
               "expires_at", "last_used_at")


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
                   expires_at: Optional[float], enabled: bool = True) -> int:
        now = time.time()
        cur = self._exec(
            "INSERT INTO keys (name, description, prefix, key_hash, enabled, rights, created_at, updated_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, description, prefix, key_hash, int(enabled), json.dumps(rights), now, now, expires_at))
        return int(cur.lastrowid)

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

    # ------------------------------------------------------------------ access log

    def add_log(self, *, key_id: Optional[int], key_prefix: Optional[str], event: str, tool: Optional[str],
                args: Optional[dict], status: str, error: Optional[str], duration_ms: Optional[int],
                bytes_: Optional[int], client_ip: Optional[str]) -> None:
        self._exec(
            "INSERT INTO access_log (ts, key_id, key_prefix, event, tool, args, status, error, duration_ms, bytes,"
            " client_ip) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (time.time(), key_id, key_prefix, event, tool, json.dumps(args) if args is not None else None,
             status, error, duration_ms, bytes_, client_ip))

    def query_logs(self, *, key_id: Optional[int] = None, no_key: bool = False, status: Optional[str] = None,
                   tool: Optional[str] = None, since: Optional[float] = None, limit: int = 100,
                   offset: int = 0) -> tuple[list[dict], int]:
        where, params = [], []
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

    def purge_logs(self, older_than_days: int) -> int:
        if older_than_days <= 0:
            return 0
        cutoff = time.time() - older_than_days * 86400
        return self._exec("DELETE FROM access_log WHERE ts < ?", (cutoff,)).rowcount
