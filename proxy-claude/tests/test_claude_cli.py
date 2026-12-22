"""Shared core of the Claude proxies: config fallback, reduced environment (no keys of the shared .env reach
Claude), result parsing, cached health check."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import claude_cli  # noqa: E402

# what the shared .env of the repo puts into the proxies' environment
SHARED_ENV = {
    "HOME": "/home/u", "PATH": "/usr/bin", "LANG": "de_DE.UTF-8",
    "MCP_ADMIN_TOKEN": "admin-secret", "OLLAMA_PROXY_API_KEY": "ollama-secret", "CLAUDE_N8N_API_KEY": "n8n-secret",
    "MCP_RUNNER_TOKEN": "runner-secret", "MCP_TEST_SESSION_SECRET": "ts-secret",
}


def _load(name, file, env, monkeypatch):
    for k in list(os.environ):
        if k.endswith(("_KEY", "_TOKEN", "_SECRET")) or k.startswith(("CLAUDE_", "MCP_", "OLLAMA_")):
            monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_env_prefixed_name_wins_old_name_is_fallback(monkeypatch):
    monkeypatch.setenv("CLAUDE_WORKDIR", "/old")
    assert claude_cli.env("CLAUDE_SOCKET_WORKDIR", "CLAUDE_WORKDIR", default="/d") == "/old"
    monkeypatch.setenv("CLAUDE_SOCKET_WORKDIR", "/new")
    assert claude_cli.env("CLAUDE_SOCKET_WORKDIR", "CLAUDE_WORKDIR", default="/d") == "/new"
    monkeypatch.setenv("CLAUDE_SOCKET_WORKDIR", "")      # empty = not set (KEY= lines of .env.example)
    assert claude_cli.env("CLAUDE_SOCKET_WORKDIR", default="/d") == "/d"
    monkeypatch.setenv("X_LIST", " a, ,b ")
    assert claude_cli.env_list("X_LIST") == ["a", "b"]


def test_claude_env_drops_everything_but_the_passthrough():
    out = claude_cli.claude_env("/opt/claude/bin/claude", extra_path="/x/bin", passthrough=("TERM",),
                                set_vars={"CV_APP_DIR": "/cv", "EMPTY": ""}, source={**SHARED_ENV, "TERM": "xterm"})
    assert out["PATH"] == os.pathsep.join(["/x/bin", "/opt/claude/bin", "/usr/bin"])
    assert out["HOME"] == "/home/u" and out["TERM"] == "xterm" and out["CV_APP_DIR"] == "/cv"
    assert "EMPTY" not in out
    assert not any(v.endswith("-secret") for v in out.values())


@pytest.mark.parametrize("file", ["socket_proxy.py", "http_proxy.py"])
def test_no_key_of_the_shared_env_reaches_claude(file, monkeypatch, tmp_path):
    mod = _load(f"leak_{file[:-3]}", file, {**SHARED_ENV, "CLAUDE_SOCKET_WORKDIR": str(tmp_path),
                                            "CLAUDE_N8N_WORKDIR": str(tmp_path)}, monkeypatch)
    assert not any(v.endswith("-secret") for v in mod.CLAUDE_ENV.values()), mod.CLAUDE_ENV
    assert mod.WORKDIR == str(tmp_path)


def test_socket_proxy_reads_prefixed_names(monkeypatch, tmp_path):
    mod = _load("socket_prefixed", "socket_proxy.py", {
        "CLAUDE_SOCKET_PATH": "/tmp/x/p.sock", "CLAUDE_SOCKET_MODE": "660", "CLAUDE_SOCKET_WORKDIR": str(tmp_path),
        "CLAUDE_SOCKET_TIMEOUT": "240", "CLAUDE_SOCKET_EXTRA_ARGS": "--tools Bash", "CLAUDE_SOCKET_CV_APP_DIR": "/cv/",
        "CLAUDE_SOCKET_ENV_PASSTHROUGH": "FOO", "FOO": "bar"}, monkeypatch)
    assert (mod.SOCKET_PATH, mod.SOCKET_MODE, mod.TIMEOUT, mod.EXTRA_ARGS) == ("/tmp/x/p.sock", "660", 240, ["--tools", "Bash"])
    assert mod.CLAUDE_ENV["CV_APP_DIR"] == "/cv" and mod.CLAUDE_ENV["FOO"] == "bar"


def test_http_proxy_reads_prefixed_names(monkeypatch, tmp_path):
    mod = _load("http_prefixed", "http_proxy.py", {
        "CLAUDE_N8N_API_KEY": "k" * 20, "CLAUDE_N8N_PORT": "8097", "CLAUDE_N8N_ALLOWED_MODELS": "a,b",
        "CLAUDE_N8N_WORKDIR": str(tmp_path), "PROXY_API_KEY": "old-key"}, monkeypatch)
    assert (mod.API_KEY, mod.PORT, mod.ALLOWED_MODELS) == ("k" * 20, 8097, ["a", "b"])
    assert mod.CLAUDE_ENV["DISABLE_AUTOUPDATER"] == "1"


def _proc(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


def test_parse_result():
    assert claude_cli.parse_result(_proc(out='{"result": "hi", "session_id": "s"}'))["result"] == "hi"
    with pytest.raises(claude_cli.CliError, match=r"code 1\): boom"):
        claude_cli.parse_result(_proc(1, err="boom"))
    with pytest.raises(claude_cli.CliError, match="limit reached"):
        claude_cli.parse_result(_proc(1, out='{"result": "limit reached"}', err="x"))
    with pytest.raises(claude_cli.CliError, match="returned error: nope"):
        claude_cli.parse_result(_proc(out='{"is_error": true, "result": "nope"}'))
    with pytest.raises(claude_cli.CliError, match="not json"):
        claude_cli.parse_result(_proc(out="not json"))
    assert issubclass(claude_cli.CliError, RuntimeError)   # the socket proxy's handler catches RuntimeError


def test_check_claude(tmp_path, monkeypatch):
    assert claude_cli.check_claude(str(tmp_path / "nope"), str(tmp_path), {})["error"] == "bin_not_found"
    assert claude_cli.check_claude("/bin/sh", str(tmp_path / "nope"), {})["error"] == "workdir_missing"
    answers = {"--version": _proc(out="2.5.0 (Claude Code)\n"),
               "auth": _proc(out='{"loggedIn": true, "authMethod": "claude.ai", "email": "x@y"}')}
    calls = []
    monkeypatch.setattr(claude_cli.subprocess, "run", lambda cmd, **kw: (calls.append(cmd), answers[cmd[1]])[1])
    check = claude_cli.ClaudeCheck("/bin/sh", str(tmp_path), {})
    res = check.get()
    assert res["ok"] and res["version"] == "2.5.0 (Claude Code)" and res["auth_method"] == "claude.ai"
    assert "email" not in res and "checked_at" in res
    check.get()
    assert len(calls) == 2, "cached"
    check.get(fresh=True)
    assert len(calls) == 4
    answers["auth"] = _proc(out='{"loggedIn": false}')
    assert check.get(fresh=True)["error"] == "not_logged_in"
