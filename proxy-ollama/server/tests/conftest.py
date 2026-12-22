import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.keys import KeyContext, normalize_rights  # noqa: E402
from app.paths import Resolver  # noqa: E402

ADMIN_TOKEN = "admin-token-0123456789"


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "hello.txt").write_text("hello world\n")
    (ws / ".env").write_text("SECRET=1\n")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("[core]\n")
    (ws / "sub").mkdir()
    (ws / "sub" / "inner.txt").write_text("inner\n")
    (ws / "empty").mkdir()
    (tmp_path / "outside.txt").write_text("outside\n")
    return ws


@pytest.fixture
def settings(workspace, tmp_path):
    return Settings(workspace=workspace, db_path=tmp_path / "db.sqlite3", admin_token=ADMIN_TOKEN,
                    allow_private_urls=False, fetch_timeout=5, max_read_bytes=1000, max_write_bytes=1000,
                    max_download_bytes=2000)


def make_kc(settings, **rights):
    return KeyContext(id=1, name="test", prefix="mcpk_test", rights=normalize_rights(rights), settings=settings)


def make_resolver(settings, kc):
    return Resolver(settings.workspace, kc.rights["subdir"], kc.excludes, settings.follow_symlinks)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerThread:
    """Runs an ASGI app with uvicorn in a background thread."""

    def __init__(self, app):
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(5)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"
