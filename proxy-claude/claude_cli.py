"""Shared core of the two Claude proxies (socket_proxy.py for the chatbot, http_proxy.py for n8n).

Only what both need: reading the configuration from the shared .env, the reduced environment Claude runs with,
parsing the CLI's JSON output and the cached health check of the CLI. What Claude may do (tools, permissions,
system prompt) stays in each proxy.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time

# What the CLI needs to run and to find its login. Everything else in the proxy's environment (the shared .env
# holds the keys of all parts: MCP admin token, Ollama / n8n proxy keys …) is NOT passed on to Claude.
ENV_PASSTHROUGH = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                   "XDG_RUNTIME_DIR", "CLAUDE_CONFIG_DIR")


def env(name: str, *old_names: str, default: str = "") -> str:
    """Value of the first of name, *old_names that is set (old names: the per-proxy env files before the merge)."""
    for n in (name, *old_names):
        v = os.environ.get(n)
        if v is not None and v != "":
            return v
    return default


def env_int(name: str, *old_names: str, default: int) -> int:
    return int(env(name, *old_names, default=str(default)))


def env_list(name: str, *old_names: str, default: str = "") -> list[str]:
    return [x.strip() for x in env(name, *old_names, default=default).split(",") if x.strip()]


def claude_env(claude_bin: str, extra_path: str = "", passthrough: tuple | list = (), set_vars: dict | None = None,
               source: dict | None = None) -> dict:
    """Environment for the claude process: ENV_PASSTHROUGH + passthrough from source (default os.environ), PATH =
    extra_path, the directory of claude_bin, the proxy's PATH (systemd --user starts with a minimal PATH), then
    set_vars."""
    src = os.environ if source is None else source
    out = {k: src[k] for k in (*ENV_PASSTHROUGH, *passthrough) if k in src}
    out["PATH"] = os.pathsep.join(p for p in (extra_path, os.path.dirname(claude_bin), src.get("PATH", "")) if p)
    out.update({k: v for k, v in (set_vars or {}).items() if v})
    return out


class CliError(RuntimeError):
    """claude failed (exit code, no JSON, is_error) – message for the caller, no secrets."""


def parse_result(proc: subprocess.CompletedProcess) -> dict:
    """The CLI's --output-format json result as dict, or CliError."""
    data = None
    try:
        data = json.loads((proc.stdout or "").strip() or "null")
    except json.JSONDecodeError:
        pass
    if proc.returncode != 0 or not isinstance(data, dict):
        detail = ((data.get("result") if isinstance(data, dict) else None) or (proc.stderr or "").strip()
                  or (proc.stdout or "")[:500])
        raise CliError(f"claude error (code {proc.returncode}): {detail}")
    if data.get("is_error"):
        raise CliError(f"claude returned error: {data.get('result', 'unknown')}")
    return data


def check_claude(claude_bin: str, workdir: str, claude_env: dict) -> dict:
    """Checks claude_bin, workdir, `claude --version` and `claude auth status` (no tokens used).
    Result: {ok, bin, workdir, error (code), detail, version, logged_in, auth_method, login_expires_at}."""
    res = {"ok": False, "bin": claude_bin, "workdir": workdir}
    if not (os.path.isfile(claude_bin) and os.access(claude_bin, os.X_OK)):
        return {**res, "error": "bin_not_found", "detail": f"Programm nicht gefunden oder nicht ausführbar: {claude_bin}"}
    if not os.path.isdir(workdir):
        return {**res, "error": "workdir_missing", "detail": f"Arbeitsverzeichnis fehlt: {workdir}"}
    try:
        v = subprocess.run([claude_bin, "--version"], cwd=workdir, env=claude_env,
                           capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {**res, "error": "timeout", "detail": "claude --version antwortet nicht (Timeout 20 s)"}
    except OSError as e:
        return {**res, "error": "bin_error", "detail": f"claude lässt sich nicht starten: {e}"}
    if v.returncode != 0:
        return {**res, "error": "bin_error",
                "detail": f"claude --version: Code {v.returncode}: {(v.stderr or v.stdout).strip()[:300]}"}
    res["version"] = v.stdout.strip()
    try:
        a = subprocess.run([claude_bin, "auth", "status"], cwd=workdir, env=claude_env,
                           capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {**res, "error": "timeout", "detail": "claude auth status antwortet nicht (Timeout 30 s)"}
    except OSError as e:
        return {**res, "error": "bin_error", "detail": f"claude lässt sich nicht starten: {e}"}
    try:
        info = json.loads(a.stdout.strip() or "{}")
    except json.JSONDecodeError:
        info = None
    if not isinstance(info, dict):
        # older CLI without `auth status`: the login cannot be checked, but the program runs
        return {**res, "ok": True, "logged_in": None,
                "detail": "Anmeldestatus nicht prüfbar (claude auth status nicht verfügbar)"}
    # only harmless fields (no e-mail / organisation)
    res.update(logged_in=bool(info.get("loggedIn")), auth_method=info.get("authMethod"),
               login_expires_at=info.get("loginExpiresAt"))
    if not res["logged_in"]:
        return {**res, "error": "not_logged_in", "detail": "Claude ist auf dem Host nicht angemeldet"}
    return {**res, "ok": True}


class ClaudeCheck:
    """check_claude() with a cache (GET /health?deep=1; ?fresh=1 forces a new check)."""

    def __init__(self, claude_bin: str, workdir: str, claude_env: dict, ttl: int = 60):
        self.args = (claude_bin, workdir, claude_env)
        self.ttl = ttl
        self._lock = threading.Lock()
        self._ts = 0.0
        self._result: dict | None = None

    def get(self, fresh: bool = False) -> dict:
        with self._lock:
            now = time.time()
            if fresh or self._result is None or now - self._ts > self.ttl:
                self._result, self._ts = check_claude(*self.args), now
            return {**self._result, "checked_at": self._ts}
