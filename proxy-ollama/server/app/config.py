"""Server configuration, read from environment variables (see .env.example and docs/configuration.md)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

READ_ONLY = "read_only"
READ_WRITE = "read_write"
MODES = (READ_ONLY, READ_WRITE)
# file mode of a key (exactly one): its workspace ("workspace") or one directory per session ("session")
FILE_MODE_WORKSPACE = "workspace"
FILE_MODE_SESSION = "session"
FILE_MODES = (FILE_MODE_WORKSPACE, FILE_MODE_SESSION)
# the name clients (proxy, chat bot) have always used for the workspace mode in /sessions/info and /run
FILE_MODE_WORKSPACE_WIRE = "directory"
SESSION_TTL_MIN, SESSION_TTL_MAX = 1, 30

DEFAULT_EXCLUDES = ".env,.env.*,.git,.claude,.skills,.ssh,.DS_Store"


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _list(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


@dataclass
class Settings:
    # the data root (host: MCP_DATA_ROOT): .shared/, .trash/ and the key folders, see folders.py
    workspace: Path = Path("/workspace")
    db_path: Path = Path("/data/mcp.sqlite3")
    server_mode: str = READ_WRITE
    exclude_names: list[str] = field(default_factory=lambda: _list(DEFAULT_EXCLUDES))
    follow_symlinks: bool = False
    max_read_bytes: int = 1_000_000
    max_write_bytes: int = 5_000_000
    max_download_bytes: int = 50_000_000
    max_list_entries: int = 1000
    fetch_timeout: int = 30
    allow_private_urls: bool = False
    log_retention_days: int = 90
    admin_token: str = ""
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8765
    admin_host: str = "0.0.0.0"
    admin_port: int = 8766
    user_agent: str = "mcp-workspace-server/1.0"
    # run_js: the isolated JavaScript runner (empty URL or token = tool not offered)
    runner_url: str = ""
    runner_token: str = ""
    runs_dir: Path = Path("/data/runs")
    run_timeout: int = 30
    run_max_timeout: int = 120
    run_max_files: int = 5000
    run_max_bytes: int = 100_000_000
    # other MCP servers (admin-defined): how long their tool lists are cached
    upstream_tools_ttl: int = 300
    # test sessions of the proxy's test client (shared signing secret with the proxy; empty = off)
    test_session_secret: str = ""
    test_session_ttl: int = 8 * 3600
    proxy_public_url: str = ""          # where the admin frontend opens the test client; empty = same host
    proxy_published_port: int = 8098
    proxy_url: str = ""                 # where the admin overview asks the proxy for its status (/status)
    proxy_api_key: str = ""
    # session directories (<key folder>/.sessions/<id>): default lifetime and transcript size limit
    session_ttl_days: int = 7
    session_transcript_max_bytes: int = 5_000_000
    # CLAUDE.md / WORKSPACE.md (.shared and key folder) given to the proxy as context: total size limit
    context_max_bytes: int = 32_768
    # temporary tools (<key folder>/.tools): days without use until deleted, count per key, size per tool
    temp_tool_ttl_days: int = 30
    temp_tool_max: int = 50
    temp_tool_max_bytes: int = 1_048_576

    @classmethod
    def from_env(cls) -> "Settings":
        mode = os.environ.get("SERVER_MODE", READ_WRITE).strip() or READ_WRITE
        if mode not in MODES:
            raise ValueError(f"SERVER_MODE must be one of {MODES}, got {mode!r}")
        return cls(
            workspace=Path(os.environ.get("WORKSPACE_PATH", "/workspace")),
            db_path=Path(os.environ.get("DB_PATH", "/data/mcp.sqlite3")),
            server_mode=mode,
            exclude_names=_list(os.environ.get("EXCLUDE_NAMES", DEFAULT_EXCLUDES)),
            follow_symlinks=_bool("FOLLOW_SYMLINKS", False),
            max_read_bytes=_int("MAX_READ_BYTES", 1_000_000),
            max_write_bytes=_int("MAX_WRITE_BYTES", 5_000_000),
            max_download_bytes=_int("MAX_DOWNLOAD_BYTES", 50_000_000),
            max_list_entries=_int("MAX_LIST_ENTRIES", 1000),
            fetch_timeout=_int("FETCH_TIMEOUT", 30),
            allow_private_urls=_bool("ALLOW_PRIVATE_URLS", False),
            log_retention_days=_int("LOG_RETENTION_DAYS", 90),
            admin_token=os.environ.get("ADMIN_TOKEN", "").strip(),
            mcp_port=_int("MCP_PORT", 8765),
            admin_port=_int("ADMIN_PORT", 8766),
            runner_url=os.environ.get("RUNNER_URL", "").strip().rstrip("/"),
            runner_token=os.environ.get("RUNNER_TOKEN", "").strip(),
            runs_dir=Path(os.environ.get("RUNS_DIR", "/data/runs")),
            run_timeout=_int("RUN_TIMEOUT", 30),
            run_max_timeout=_int("RUN_MAX_TIMEOUT", 120),
            run_max_files=_int("RUN_MAX_FILES", 5000),
            run_max_bytes=_int("RUN_MAX_BYTES", 100_000_000),
            upstream_tools_ttl=_int("UPSTREAM_TOOLS_TTL", 300),
            test_session_secret=os.environ.get("TEST_SESSION_SECRET", "").strip(),
            test_session_ttl=max(60, _int("TEST_SESSION_TTL", 8 * 3600)),
            proxy_public_url=os.environ.get("PROXY_PUBLIC_URL", "").strip().rstrip("/"),
            proxy_published_port=_int("PROXY_PUBLISHED_PORT", 8098),
            proxy_url=os.environ.get("PROXY_URL", "").strip().rstrip("/"),
            proxy_api_key=os.environ.get("PROXY_API_KEY", "").strip(),
            session_ttl_days=min(SESSION_TTL_MAX, max(SESSION_TTL_MIN, _int("SESSION_TTL_DAYS", 7))),
            session_transcript_max_bytes=max(10_000, _int("SESSION_TRANSCRIPT_MAX_BYTES", 5_000_000)),
            context_max_bytes=max(1024, _int("CONTEXT_MAX_BYTES", 32_768)),
            temp_tool_ttl_days=min(365, max(1, _int("TEMP_TOOL_TTL_DAYS", 30))),
            temp_tool_max=max(1, _int("TEMP_TOOL_MAX", 50)),
            temp_tool_max_bytes=max(1024, _int("TEMP_TOOL_MAX_BYTES", 1_048_576)),
        )

    @property
    def runner_enabled(self) -> bool:
        return bool(self.runner_url and self.runner_token)

    def public_dict(self) -> dict:
        """Effective configuration without secrets (shown in the admin UI)."""
        return {
            "workspace": str(self.workspace),
            "server_mode": self.server_mode,
            "exclude_names": self.exclude_names,
            "follow_symlinks": self.follow_symlinks,
            "max_read_bytes": self.max_read_bytes,
            "max_write_bytes": self.max_write_bytes,
            "max_download_bytes": self.max_download_bytes,
            "max_list_entries": self.max_list_entries,
            "fetch_timeout": self.fetch_timeout,
            "allow_private_urls": self.allow_private_urls,
            "log_retention_days": self.log_retention_days,
            "runner_enabled": self.runner_enabled,
            "run_timeout": self.run_timeout,
            "run_max_timeout": self.run_max_timeout,
            "upstream_tools_ttl": self.upstream_tools_ttl,
            "test_sessions_enabled": bool(self.test_session_secret),
            "test_session_ttl": self.test_session_ttl,
            "mcp_port": self.mcp_port,
            "proxy_url": self.proxy_url or None,
            "session_ttl_days": self.session_ttl_days,
            "session_ttl_range": [SESSION_TTL_MIN, SESSION_TTL_MAX],
            "session_transcript_max_bytes": self.session_transcript_max_bytes,
            "context_max_bytes": self.context_max_bytes,
            "temp_tool_ttl_days": self.temp_tool_ttl_days,
            "temp_tool_max": self.temp_tool_max,
            "temp_tool_max_bytes": self.temp_tool_max_bytes,
        }
