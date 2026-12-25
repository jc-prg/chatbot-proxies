#!/usr/bin/env python3
"""
Claude socket proxy (chatbot): host-side HTTP server on a Unix socket that runs claude --print.
Runs as systemd --user service on the host; the socket gets around the Docker / NixOS firewall.

Uses Claude's own session management via --resume <session_id>. Settings: the CLAUDE_SOCKET_* section of the
repo's .env (names before the merge, e.g. CLAUDE_WORKDIR, still work as fallback).
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import shutil
import shlex
import socketserver
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claude_cli  # noqa: E402
from claude_cli import env  # noqa: E402

SOCKET_PATH   = env("CLAUDE_SOCKET_PATH", "CLAUDE_PROXY_SOCKET", default="/tmp/claude-proxy.sock")
SOCKET_MODE   = env("CLAUDE_SOCKET_MODE", "CLAUDE_PROXY_SOCKET_MODE", default="600")
CLAUDE_BIN    = env("CLAUDE_BIN", default="/run/current-system/sw/bin/claude")
WORKDIR       = os.path.expanduser(env("CLAUDE_SOCKET_WORKDIR", "CLAUDE_WORKDIR",
                                       default="/mnt/Daten/Daten/Christoph/Karriere/Lebenslauf"))
# Standard-Timeout; der Chatbot schickt seinen Wert (Einstellungen der CV-App) je /run mit
TIMEOUT       = claude_cli.env_int("CLAUDE_SOCKET_TIMEOUT", "CLAUDE_TIMEOUT", default=180)
TIMEOUT_LIMIT = (30, 900)
DEFAULT_MODEL = env("CLAUDE_SOCKET_MODEL", "CLAUDE_MODEL", default="claude-sonnet-4-6")
# Zusätzliche CLI-Optionen, z.B. um den Grundkontext je Anfrage zu verkleinern:
# --strict-mcp-config --tools Bash,Read,Write,Edit,Skill --setting-sources project,local
EXTRA_ARGS    = shlex.split(env("CLAUDE_SOCKET_EXTRA_ARGS", "CLAUDE_EXTRA_ARGS"))
# Ordner der CV-App auf dem Host (z.B. /projects/prod/cvapp): api_client.py liest die Schlüssel
# (CV_APP_API_KEY/API_KEY, KANBAN_API_KEY) aus <CV_APP_DIR>/.env. Claude bekommt ihn als CV_APP_DIR.
CV_APP_DIR    = env("CLAUDE_SOCKET_CV_APP_DIR", "CV_APP_DIR").rstrip("/")
# Leeres Arbeitsverzeichnis für Läufe mit "isolated" (z.B. Kanban-Chatbot: nur MCP-Werkzeuge, kein CLAUDE.md
# und keine Projekt-Settings aus CLAUDE_WORKDIR). Claude legt seine Sessions je Verzeichnis ab, --resume passt dazu.
ISOLATED_WORKDIR = os.path.expanduser(env("CLAUDE_SOCKET_ISOLATED_WORKDIR", "CLAUDE_ISOLATED_WORKDIR")) or os.path.join(
    os.path.expanduser("~"), ".local", "state", "claude-proxy", "isolated")
CV_APP_ENV    = os.path.join(CV_APP_DIR, ".env") if CV_APP_DIR else ""
# Arbeitsbereich je Chat-Gespräch (Uploads, von Claude geschriebene Dateien): <WORKSPACE_DIR>/<id>/. Claude erreicht
# ihn über den MCP-Server workspace_mcp.py (nur dieses Verzeichnis). Der Chatbot löscht ihn bei jedem Reset.
WORKSPACE_DIR = os.path.expanduser(env("CLAUDE_SOCKET_WORKSPACE_DIR")) or os.path.join(
    os.path.expanduser("~"), ".local", "state", "claude-proxy", "workspaces")
UPLOAD_MAX    = claude_cli.env_int("CLAUDE_SOCKET_UPLOAD_MAX_BYTES", default=20 * 1024 * 1024)
WORKSPACE_MAX_AGE = 7 * 24 * 3600   # Sicherheitsnetz beim Start: Arbeitsbereiche, die so lange unberührt sind
WORKSPACE_ID_RE = re.compile(r"[0-9a-f]{32}")
# Name des MCP-Servers: "workspace" ist in Claude Code reserviert (wird still nicht geladen)
WORKSPACE_SERVER = "chat_workspace"
WORKSPACE_MCP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workspace_mcp.py")

# Claude (mit Bash) bekommt nur eine reduzierte Umgebung: die gemeinsame .env enthält die Schlüssel aller Teile
# (MCP-Admin-Token, Ollama-/n8n-Proxy-Keys …). systemd --user startet mit minimalem PATH (NixOS: nur systemd/bin);
# Claudes Shell braucht python3 (api_client.py) und Standardwerkzeuge: CLAUDE_SOCKET_EXTRA_PATH und das
# Verzeichnis von CLAUDE_BIN vorangestellt. Weitere Variablen: CLAUDE_SOCKET_ENV_PASSTHROUGH (Namen, kommagetrennt).
CLAUDE_ENV = claude_cli.claude_env(
    CLAUDE_BIN,
    extra_path=env("CLAUDE_SOCKET_EXTRA_PATH", "CLAUDE_EXTRA_PATH"),
    passthrough=("TERM", "SSH_AUTH_SOCK", *claude_cli.env_list("CLAUDE_SOCKET_ENV_PASSTHROUGH")),
    set_vars={"CV_APP_DIR": CV_APP_DIR},
)

FEATURES = ["mcp_config", "tools", "isolated", "workspace"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("claude-proxy")


class UnixSocketHttpServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    # Threaded: /health muss antworten, während ein /run (bis CLAUDE_TIMEOUT) läuft
    daemon_threads = True

    def get_request(self):
        request, client_address = super().get_request()
        return request, ["local", 0]


def _extra_args(tools: str | list | None) -> list:
    """CLAUDE_EXTRA_ARGS; mit tools (str "Bash,Read" / "" für keine / Liste) wird der Wert von --tools ersetzt
    bzw. --tools ergänzt. None = unverändert."""
    args = list(EXTRA_ARGS)
    if tools is None:
        return args
    value = ",".join(str(t) for t in tools) if isinstance(tools, list) else str(tools)
    # --tools ist variadisch: alle folgenden Nicht-Optionen gehören dazu
    if "--tools" in args:
        i = args.index("--tools")
        j = i + 1
        while j < len(args) and not args[j].startswith("-"):
            j += 1
        args[i:j] = ["--tools", value]
    else:
        args += ["--tools", value]
    return args


def _write_mcp_config(mcp_config: dict) -> str:
    """MCP-Konfiguration in eine Datei mit Rechten 600 (enthält Zugriffsschlüssel; nicht in argv / ps)."""
    fd, path = tempfile.mkstemp(prefix="claude-mcp-", suffix=".json")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(mcp_config, f)
    except Exception:
        os.unlink(path)
        raise
    return path


def workspace_path(ws_id) -> str | None:
    """Verzeichnis des Arbeitsbereichs zu einer gültigen Id (32 Hex-Zeichen), sonst None."""
    if not isinstance(ws_id, str) or not WORKSPACE_ID_RE.fullmatch(ws_id):
        return None
    return os.path.join(WORKSPACE_DIR, ws_id)


def ensure_workspace(ws_id: str) -> str:
    path = workspace_path(ws_id)
    if not path:
        raise ValueError("invalid workspace id")
    os.makedirs(WORKSPACE_DIR, mode=0o700, exist_ok=True)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _workspace_server(path: str) -> dict:
    return {"type": "stdio", "command": sys.executable, "args": [WORKSPACE_MCP, path]}


def safe_name(name) -> str:
    name = re.sub(r"[\x00-\x1f\x7f/\\]+", "_", str(name or "")).strip().lstrip(".")[:150]
    return name or "file"


def save_upload(ws_id: str, name: str, body: bytes) -> dict:
    """Datei nach <workspace>/uploads/<ms>-<name>; Antwort {path, name, size} (path relativ zum Arbeitsbereich)."""
    root = ensure_workspace(ws_id)
    name = safe_name(name)
    up = os.path.join(root, "uploads")
    os.makedirs(up, mode=0o700, exist_ok=True)
    rel = f"uploads/{int(time.time() * 1000)}-{name}"
    target = _inside(root, rel)
    if not target:
        raise ValueError("invalid name")
    with open(target, "xb") as f:
        f.write(body)
    return {"path": rel, "name": name, "size": len(body)}


def workspace_file(ws_id, rel) -> str | None:
    """Datei des Arbeitsbereichs (relativer Pfad, ohne Ausbruch per .. / Symlink), None wenn ungültig / fehlt."""
    root = workspace_path(ws_id)
    if not root or not isinstance(rel, str) or not rel or "\x00" in rel or not os.path.isdir(root):
        return None
    full = _inside(root, rel.lstrip("/"))
    return full if full and os.path.isfile(full) else None


def _safe_type(name: str) -> str:
    """Content-Type für Downloads: Bilder (ohne SVG), PDF, Klartext; alles andere als Binärdatei."""
    ctype = mimetypes.guess_type(name)[0] or ""
    if (ctype.startswith("image/") and ctype != "image/svg+xml") or ctype in ("application/pdf", "text/plain"):
        return ctype
    return "application/octet-stream"


def delete_workspace(ws_id) -> bool:
    path = workspace_path(ws_id)
    if not path:
        raise ValueError("invalid workspace id")
    if not os.path.isdir(path):
        return False
    shutil.rmtree(path)
    return True


def sweep_workspaces(max_age: int = WORKSPACE_MAX_AGE) -> list:
    """Arbeitsbereiche, die länger als max_age unberührt sind (Dienst vor dem Reset beendet …), entfernen."""
    removed = []
    if not os.path.isdir(WORKSPACE_DIR):
        return removed
    now = time.time()
    for name in os.listdir(WORKSPACE_DIR):
        path = workspace_path(name)
        if not path or not os.path.isdir(path):
            continue
        newest = os.path.getmtime(path)
        for dirpath, _, files in os.walk(path):
            for f in files:
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(dirpath, f)))
                except OSError:
                    pass
        if now - newest > max_age:
            shutil.rmtree(path, ignore_errors=True)
            removed.append(name)
    return removed


def run_claude(prompt: str, claude_session_id: str | None, system_prompt: str | None, model: str | None = None,
               timeout: int = TIMEOUT, mcp_config: dict | None = None, tools: str | list | None = None,
               isolated: bool = False, workspace: str | None = None) -> dict:
    """
    Ruft claude --print --output-format json auf.
    Erste Nachricht: optionaler --append-system-prompt.
    Folgenachrichten: --resume <claude_session_id>.
    mcp_config: MCP-Server der aufrufenden App (--mcp-config <Datei>, nach dem Lauf gelöscht).
    tools: ersetzt --tools aus CLAUDE_EXTRA_ARGS ("" = keine eingebauten Werkzeuge).
    isolated: Lauf im leeren ISOLATED_WORKDIR statt in CLAUDE_WORKDIR.
    workspace: Id des Arbeitsbereichs des Gesprächs → MCP-Server "chat_workspace" (workspace_mcp.py, nur dieses Verzeichnis).
    Gibt { "response": str, "claude_session_id": str } zurück.
    """
    cmd = [CLAUDE_BIN, "--print", "--dangerously-skip-permissions", "--output-format", "json", *_extra_args(tools)]

    if workspace:
        servers = dict((mcp_config or {}).get("mcpServers") or {})
        servers[WORKSPACE_SERVER] = _workspace_server(ensure_workspace(workspace))
        mcp_config = {**(mcp_config or {}), "mcpServers": servers}

    mcp_file = None
    if mcp_config:
        mcp_file = _write_mcp_config(mcp_config)
        cmd += ["--mcp-config", mcp_file]
        if "--strict-mcp-config" not in cmd:
            cmd.append("--strict-mcp-config")   # nur die übergebenen Server, keine des Proxy-Benutzers

    if model:
        cmd += ["--model", model]

    if claude_session_id:
        cmd += ["--resume", claude_session_id]
    elif system_prompt:
        cmd += ["--append-system-prompt", system_prompt]

    # "--" beendet die Optionen: variadische Optionen wie --tools würden sonst den Prompt schlucken
    cmd += ["--", prompt]

    # Lesbarer Befehl fürs Protokoll (Prompt-, System-Prompt- und MCP-Inhalte ersetzt)
    def _display_arg(i, arg):
        if i > 0 and cmd[i - 1] == "--append-system-prompt":
            return f"<system_prompt {len(system_prompt)} chars>"
        if i > 0 and cmd[i - 1] == "--mcp-config":
            return f"<mcp_config {', '.join((mcp_config.get('mcpServers') or {}).keys())}>"
        if i == len(cmd) - 1:
            return f"<prompt {len(prompt)} chars>"
        return arg if arg != "" else '""'
    cli_command = " ".join(_display_arg(i, a) for i, a in enumerate(cmd))

    log.info("Running claude, resume=%s, prompt=%d chars, mcp=%s", claude_session_id or "new", len(prompt),
             ",".join((mcp_config or {}).get("mcpServers", {}).keys()) or "-")
    cwd = WORKDIR
    if isolated:
        os.makedirs(ISOLATED_WORKDIR, mode=0o700, exist_ok=True)
        cwd = ISOLATED_WORKDIR
    try:
        result = subprocess.run(cmd, cwd=cwd, env=CLAUDE_ENV, capture_output=True, text=True, timeout=timeout)
    finally:
        if mcp_file:
            try:
                os.unlink(mcp_file)
            except OSError:
                pass

    try:
        data = claude_cli.parse_result(result)   # CliError is a RuntimeError → 500 in the handler
    except claude_cli.CliError as e:
        log.error("%s", e)
        raise

    return {
        "response": data.get("result", "").strip(),
        "claude_session_id": data.get("session_id", ""),
        "raw": data,
        "cli_command": cli_command,
    }


# --- Diagnose: läuft die Claude-CLI und ist sie angemeldet? (ohne Tokenverbrauch, 60 s gecacht) ---
check_claude = claude_cli.ClaudeCheck(CLAUDE_BIN, WORKDIR, CLAUDE_ENV).get


# --- Arbeitsverzeichnis einrichten (vom Chatbot beim Start angestoßen) ---
API_CLIENT_ORIG = os.path.join("CV-App", "modules", "scripts", "api_client.py")
API_CLIENT_COPY = os.path.join(".cv-app", "api_client.py")


def _inside(base: str, rel: str) -> str | None:
    """Absoluter Pfad von rel unterhalb von base, None bei Ausbruch (.., absolute Pfade)."""
    full = os.path.realpath(os.path.join(base, rel))
    return full if full.startswith(os.path.realpath(base) + os.sep) else None


def _write(path: str, content: str, mode: int | None = None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def _app_mtime(value) -> float | None:
    """updated_at eines KI-Skills (ISO, ohne Zone = lokale Zeit wie im Backend, TZ Europe/Berlin) → Epoch."""
    try:
        return datetime.fromisoformat(str(value)).timestamp() if value else None
    except ValueError:
        return None


def _sync_skills(skills_dir: str, skills: list) -> tuple[list, list]:
    """Vorhandenes .claude/skills/ abgleichen: fehlende Dateien anlegen, Dateien ersetzen, deren
    KI-Skill in der App neuer ist als die Datei (updated_at > mtime) und deren Inhalt abweicht.
    Lokal neuer bearbeitete Dateien bleiben. Gibt (angelegt, aktualisiert) zurück."""
    added, updated = [], []
    for f in skills:
        target = _inside(skills_dir, str(f.get("path") or ""))
        if not target or not target.endswith(".md"):
            continue
        content = str(f.get("content") or "")
        rel = os.path.relpath(target, WORKDIR)
        if not os.path.isfile(target):
            _write(target, content)
            added.append(rel)
            continue
        app_ts = _app_mtime(f.get("updated_at"))
        if app_ts is None or app_ts <= os.path.getmtime(target):
            continue
        try:
            same = open(target, encoding="utf-8").read() == content
        except OSError:
            same = False
        if not same:
            _write(target, content)
            updated.append(rel)
    return added, updated


def _cv_app_env_status() -> dict:
    """Wo api_client.py die Schlüssel sucht (CV_APP_DIR); nur Pfad und ob die Datei lesbar ist, keine Werte."""
    if not CV_APP_ENV:
        return {"path": None, "ok": None}
    return {"path": CV_APP_ENV, "ok": os.access(CV_APP_ENV, os.R_OK)}


def provision(body: dict) -> dict:
    """Legt fehlende Werkzeuge im Arbeitsverzeichnis an:
    - .claude/skills/ fehlt → Ordner anlegen, Skills aus der App hineinschreiben (skills: [{path, content, updated_at}]);
      vorhanden → Dateien aktualisieren, deren Skill in der App neuer ist, fehlende anlegen (_sync_skills)
    - CV-App/modules/scripts/api_client.py fehlt → .cv-app/api_client.py (immer aktuell) und .cv-app/.env
      (nur wenn noch nicht vorhanden, Rechte 600) mit dem API-Key
    Sonst wird Vorhandenes nicht überschrieben, außer der eigenen Kopie .cv-app/api_client.py."""
    res: dict = {"workdir": WORKDIR, "cv_app_env": _cv_app_env_status()}
    if not os.path.isdir(WORKDIR):
        return {**res, "error": f"Arbeitsverzeichnis fehlt: {WORKDIR}"}

    skills_dir = os.path.join(WORKDIR, ".claude", "skills")
    if os.path.isdir(skills_dir):
        added, updated = _sync_skills(skills_dir, body.get("skills") or [])
        res["skills"] = "updated" if added or updated else "exists"
        if added or updated:
            res["skills_written"] = added + updated
            res["skills_added"], res["skills_updated"] = added, updated
            log.info("Skills aus der App: angelegt %s, aktualisiert %s", added, updated)
    elif body.get("skills"):
        written = []
        for f in body["skills"]:
            target = _inside(skills_dir, str(f.get("path") or ""))
            if not target or not target.endswith(".md"):
                continue
            _write(target, str(f.get("content") or ""))
            written.append(os.path.relpath(target, WORKDIR))
        res["skills"] = "created"
        res["skills_written"] = written
        log.info("Skills angelegt: %s", ", ".join(written))
    else:
        res["skills"] = "missing"

    if os.path.isfile(os.path.join(WORKDIR, API_CLIENT_ORIG)):
        res["api_client"] = API_CLIENT_ORIG
    else:
        copy = os.path.join(WORKDIR, API_CLIENT_COPY)
        src = body.get("api_client")
        if src:
            try:
                same = open(copy, encoding="utf-8").read() == src
            except OSError:
                same = False
            if not same:
                _write(copy, src, 0o755)
                log.info("API-Client abgelegt: %s", copy)
            env = os.path.join(os.path.dirname(copy), ".env")
            if body.get("api_key") and not CV_APP_ENV and not os.path.exists(env):
                _write(env, f"CV_APP_API_KEY={body['api_key']}\n", 0o600)
        res["api_client"] = API_CLIENT_COPY if os.path.isfile(copy) else None
    return res


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        log.info(format % args)

    def _send_json(self, status: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _query(self) -> tuple[str, dict]:
        url = urlsplit(self.path)
        return url.path, {k: v[0] for k, v in parse_qs(url.query).items()}

    def _send_file(self, full: str):
        name = os.path.basename(full)
        if "-" in name and name.split("-", 1)[0].isdigit():
            name = name.split("-", 1)[1]   # Upload-Zeitstempel weglassen
        with open(full, "rb") as f:
            data = f.read()
        ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "file"
        self.send_response(200)
        self.send_header("Content-Type", _safe_type(name))
        self.send_header("Content-Disposition", f'attachment; filename="{ascii_name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_DELETE(self):
        path, q = self._query()
        if path != "/workspace":
            self._send_json(404, {"error": "not found"})
            return
        try:
            removed = delete_workspace(q.get("workspace"))
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
            return
        except OSError as e:
            log.error("Arbeitsbereich nicht gelöscht: %s", e)
            self._send_json(500, {"error": str(e)})
            return
        log.info("Workspace %s %s", q.get("workspace"), "deleted" if removed else "already gone")
        self._send_json(200, {"deleted": removed})

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/file":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if not workspace_path(q.get("workspace")):
                self._send_json(400, {"error": "invalid workspace id"})
                return
            full = workspace_file(q.get("workspace"), q.get("path"))
            if not full:
                self._send_json(404, {"error": "file not found"})
                return
            if q.get("info") == "1":
                self._send_json(200, {"path": q.get("path"), "size": os.path.getsize(full), "exists": True})
                return
            self._send_file(full)
            return
        if url.path == "/health":
            q = parse_qs(url.query)
            # features: optional /run fields this version understands (the chatbot refuses MCP profiles without them)
            data = {"status": "ok", "features": FEATURES, "claude_bin": CLAUDE_BIN, "workdir": WORKDIR, "extra_args": EXTRA_ARGS, "cv_app_env": _cv_app_env_status(), "socket": SOCKET_PATH, "model": DEFAULT_MODEL}
            # ?deep=1: zusätzlich die Claude-CLI prüfen (Ergebnis 60 s gecacht, ?fresh=1 erzwingt neu)
            if q.get("deep", ["0"])[0] == "1":
                data["claude"] = check_claude(fresh=q.get("fresh", ["0"])[0] == "1")
            self._send_json(200, data)
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path, q = self._query()
        if path == "/upload":
            if not workspace_path(q.get("workspace")):
                self._send_json(400, {"error": "invalid workspace id"})
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                length = 0
            if length <= 0:
                self._send_json(400, {"error": "empty file"})
                return
            if length > UPLOAD_MAX:
                self._send_json(413, {"error": f"file larger than {UPLOAD_MAX} bytes"})
                return
            try:
                self._send_json(200, save_upload(q["workspace"], q.get("name") or "file", self.rfile.read(length)))
            except (OSError, ValueError) as e:
                log.error("Upload fehlgeschlagen: %s", e)
                self._send_json(500, {"error": str(e)})
            return
        if self.path == "/provision":
            length = int(self.headers.get("Content-Length", 0))
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (json.JSONDecodeError, ValueError) as e:
                self._send_json(400, {"error": f"invalid JSON: {e}"})
                return
            try:
                self._send_json(200, provision(body if isinstance(body, dict) else {}))
            except OSError as e:
                log.error("Provisionierung fehlgeschlagen: %s", e)
                self._send_json(500, {"error": str(e)})
            return
        if self.path != "/run":
            self._send_json(404, {"error": "not found"})
            return

        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, ValueError) as e:
            self._send_json(400, {"error": f"invalid JSON: {e}"})
            return

        prompt = body.get("prompt", "").strip()
        if not prompt:
            self._send_json(400, {"error": "prompt is required"})
            return

        claude_session_id = body.get("claude_session_id") or None
        system_prompt     = body.get("system_prompt") or None
        model             = body.get("model") or None
        try:
            timeout = max(TIMEOUT_LIMIT[0], min(TIMEOUT_LIMIT[1], int(body.get("timeout") or TIMEOUT)))
        except (TypeError, ValueError):
            timeout = TIMEOUT
        # Optional (Chatbot-Profile mit eigenem MCP-Server, z.B. Kanban): fehlen beide, läuft alles wie bisher
        mcp_config = body.get("mcp_config") or None
        tools      = body.get("tools")
        if mcp_config is not None and not (isinstance(mcp_config, dict) and isinstance(mcp_config.get("mcpServers"), dict)):
            self._send_json(400, {"error": "mcp_config must be {\"mcpServers\": {…}}"})
            return
        if tools is not None and not (isinstance(tools, str) or (isinstance(tools, list) and all(isinstance(t, str) for t in tools))):
            self._send_json(400, {"error": "tools must be a string or a list of strings"})
            return
        workspace = body.get("workspace") or None
        if workspace is not None and not workspace_path(workspace):
            self._send_json(400, {"error": "workspace must be a 32 character hex id"})
            return

        try:
            result = run_claude(prompt, claude_session_id, system_prompt, model, timeout, mcp_config, tools,
                                bool(body.get("isolated")), workspace)
            self._send_json(200, result)
        except subprocess.TimeoutExpired:
            log.error("claude timed out after %ds", timeout)
            self._send_json(504, {"error": f"claude timed out after {timeout}s"})
        except RuntimeError as e:
            self._send_json(500, {"error": str(e)})


if __name__ == "__main__":
    import getpass

    sock_dir = os.path.dirname(SOCKET_PATH) or "."
    user = getpass.getuser()

    def _fail(reason: str):
        # Klare Ursache + Abhilfe ins Journal statt nur "PermissionError" (systemd startet neu, bis es behoben ist)
        log.error("Socket %s kann nicht angelegt werden: %s", SOCKET_PATH, reason)
        log.error("Abhilfe: sudo chown %s: %s && systemctl --user restart claude-proxy", user, sock_dir)
        log.error("Dauerhaft (Verzeichnis beim Booten mit richtigem Besitzer anlegen, bevor Docker es als root anlegt): "
                  "echo 'd %s 0755 %s %s -' | sudo tee /etc/tmpfiles.d/claude-proxy.conf", sock_dir, user, user)
        sys.exit(1)

    try:
        os.makedirs(sock_dir, exist_ok=True)
    except PermissionError:
        _fail(f"Verzeichnis {sock_dir} lässt sich nicht anlegen")
    if not os.access(sock_dir, os.W_OK | os.X_OK):
        st = os.stat(sock_dir)
        try:
            import pwd
            owner = pwd.getpwuid(st.st_uid).pw_name
        except (KeyError, ImportError):
            owner = str(st.st_uid)
        _fail(f"Verzeichnis {sock_dir} gehört {owner} (Rechte {oct(st.st_mode & 0o777)}), "
              f"Benutzer {user} darf dort nicht schreiben – meist hat Docker es nach einem Neustart als root angelegt")

    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)

    log.info("Claude-Proxy starting on socket %s", SOCKET_PATH)
    log.info("Claude binary: %s", CLAUDE_BIN)
    log.info("Workdir: %s", WORKDIR)
    log.info("Workspaces: %s", WORKSPACE_DIR)
    for name in sweep_workspaces():
        log.info("Old workspace removed: %s", name)

    server = UnixSocketHttpServer(SOCKET_PATH, Handler)
    # Only the owner (and root, e.g. the chatbot container of a rootful Docker) may connect: whoever can
    # write to the socket runs Claude with --dangerously-skip-permissions (E6, 2026-12-07; was 0666).
    # Rootless Docker / userns-remap: set CLAUDE_SOCKET_MODE=660 and a shared group.
    os.chmod(SOCKET_PATH, int(SOCKET_MODE, 8))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Shutting down.")
    finally:
        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)
