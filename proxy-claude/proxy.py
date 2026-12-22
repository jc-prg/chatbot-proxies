#!/usr/bin/env python3
"""
Claude-Proxy: Host-seitiger HTTP-Server, der claude --print aufruft.
Läuft als systemd --user Service auf dem Host.
Kommunikation via Unix-Socket (umgeht Docker/NixOS-Firewall).

Nutzt Claude's eingebautes Session-Management via --resume <session_id>.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import socketserver
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

SOCKET_PATH   = os.environ.get("CLAUDE_PROXY_SOCKET", "/tmp/claude-proxy.sock")
CLAUDE_BIN    = os.environ.get("CLAUDE_BIN", "/run/current-system/sw/bin/claude")
WORKDIR       = os.environ.get("CLAUDE_WORKDIR", "/mnt/Daten/Daten/Christoph/Karriere/Lebenslauf")
# Standard-Timeout; der Chatbot schickt seinen Wert (Einstellungen der CV-App) je /run mit
TIMEOUT       = int(os.environ.get("CLAUDE_TIMEOUT", "180"))
TIMEOUT_LIMIT = (30, 900)
DEFAULT_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6")
# Zusätzliche CLI-Optionen, z.B. um den Grundkontext je Anfrage zu verkleinern:
# --strict-mcp-config --tools Bash,Read,Write,Edit,Skill --setting-sources project,local
EXTRA_ARGS    = shlex.split(os.environ.get("CLAUDE_EXTRA_ARGS", ""))
# Ordner der CV-App auf dem Host (z.B. /projects/prod/cvapp): api_client.py liest die Schlüssel
# (CV_APP_API_KEY/API_KEY, KANBAN_API_KEY) aus <CV_APP_DIR>/.env. Claude erbt die Variable.
CV_APP_DIR    = os.environ.get("CV_APP_DIR", "").rstrip("/")
# Leeres Arbeitsverzeichnis für Läufe mit "isolated" (z.B. Kanban-Chatbot: nur MCP-Werkzeuge, kein CLAUDE.md
# und keine Projekt-Settings aus CLAUDE_WORKDIR). Claude legt seine Sessions je Verzeichnis ab, --resume passt dazu.
ISOLATED_WORKDIR = os.environ.get("CLAUDE_ISOLATED_WORKDIR") or os.path.join(
    os.path.expanduser("~"), ".local", "state", "claude-proxy", "isolated")
CV_APP_ENV    = os.path.join(CV_APP_DIR, ".env") if CV_APP_DIR else ""

# systemd --user startet mit minimalem PATH (NixOS: nur systemd/bin). Claudes Shell braucht aber
# python3 (api_client.py) und Standardwerkzeuge: Verzeichnis von CLAUDE_BIN und CLAUDE_EXTRA_PATH voranstellen.
CLAUDE_ENV = dict(os.environ)
CLAUDE_ENV["PATH"] = os.pathsep.join(p for p in (
    os.environ.get("CLAUDE_EXTRA_PATH", ""),
    os.path.dirname(CLAUDE_BIN),
    os.environ.get("PATH", ""),
) if p)

FEATURES = ["mcp_config", "tools", "isolated"]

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


def run_claude(prompt: str, claude_session_id: str | None, system_prompt: str | None, model: str | None = None,
               timeout: int = TIMEOUT, mcp_config: dict | None = None, tools: str | list | None = None,
               isolated: bool = False) -> dict:
    """
    Ruft claude --print --output-format json auf.
    Erste Nachricht: optionaler --append-system-prompt.
    Folgenachrichten: --resume <claude_session_id>.
    mcp_config: MCP-Server der aufrufenden App (--mcp-config <Datei>, nach dem Lauf gelöscht).
    tools: ersetzt --tools aus CLAUDE_EXTRA_ARGS ("" = keine eingebauten Werkzeuge).
    isolated: Lauf im leeren ISOLATED_WORKDIR statt in CLAUDE_WORKDIR.
    Gibt { "response": str, "claude_session_id": str } zurück.
    """
    cmd = [CLAUDE_BIN, "--print", "--dangerously-skip-permissions", "--output-format", "json", *_extra_args(tools)]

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

    if result.returncode != 0:
        log.error("claude exited with code %d: %s", result.returncode, result.stderr)
        raise RuntimeError(f"claude error (code {result.returncode}): {result.stderr.strip()}")

    try:
        data = json.loads(result.stdout.strip())
    except json.JSONDecodeError as e:
        raise RuntimeError(f"claude output not valid JSON: {e}\nOutput: {result.stdout[:500]}")

    if data.get("is_error"):
        raise RuntimeError(f"claude returned error: {data.get('result', 'unknown')}")

    return {
        "response": data.get("result", "").strip(),
        "claude_session_id": data.get("session_id", ""),
        "raw": data,
        "cli_command": cli_command,
    }


# --- Diagnose: läuft die Claude-CLI und ist sie angemeldet? (ohne Tokenverbrauch) ---
_claude_check_cache = {"ts": 0.0, "result": None}
_claude_check_lock = threading.Lock()
CLAUDE_CHECK_TTL = 60


def _check_claude() -> dict:
    """Prüft CLAUDE_BIN, CLAUDE_WORKDIR, `claude --version` und `claude auth status`.
    Ergebnis: {ok, error (Code), detail, version, logged_in, auth_method, login_expires_at}."""
    res = {"ok": False, "bin": CLAUDE_BIN, "workdir": WORKDIR}
    if not (os.path.isfile(CLAUDE_BIN) and os.access(CLAUDE_BIN, os.X_OK)):
        return {**res, "error": "bin_not_found", "detail": f"Programm nicht gefunden oder nicht ausführbar: {CLAUDE_BIN}"}
    if not os.path.isdir(WORKDIR):
        return {**res, "error": "workdir_missing", "detail": f"Arbeitsverzeichnis fehlt: {WORKDIR}"}
    try:
        v = subprocess.run([CLAUDE_BIN, "--version"], cwd=WORKDIR, env=CLAUDE_ENV,
                           capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {**res, "error": "timeout", "detail": "claude --version antwortet nicht (Timeout 20 s)"}
    except OSError as e:
        return {**res, "error": "bin_error", "detail": f"claude lässt sich nicht starten: {e}"}
    if v.returncode != 0:
        return {**res, "error": "bin_error", "detail": f"claude --version: Code {v.returncode}: {(v.stderr or v.stdout).strip()[:300]}"}
    res["version"] = v.stdout.strip()
    try:
        a = subprocess.run([CLAUDE_BIN, "auth", "status"], cwd=WORKDIR, env=CLAUDE_ENV,
                           capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {**res, "error": "timeout", "detail": "claude auth status antwortet nicht (Timeout 30 s)"}
    try:
        info = json.loads(a.stdout.strip() or "{}")
    except json.JSONDecodeError:
        info = None
    if not isinstance(info, dict):
        # Ältere CLI ohne `auth status`: Login lässt sich nicht prüfen, Programm läuft aber
        return {**res, "ok": True, "logged_in": None,
                "detail": "Anmeldestatus nicht prüfbar (claude auth status nicht verfügbar)"}
    # Nur unkritische Felder weitergeben (keine E-Mail/Organisation)
    res.update(logged_in=bool(info.get("loggedIn")), auth_method=info.get("authMethod"),
               login_expires_at=info.get("loginExpiresAt"))
    if not res["logged_in"]:
        return {**res, "error": "not_logged_in", "detail": "Claude ist auf dem Host nicht angemeldet"}
    return {**res, "ok": True}


def check_claude(fresh: bool = False) -> dict:
    with _claude_check_lock:
        now = time.time()
        if fresh or not _claude_check_cache["result"] or now - _claude_check_cache["ts"] > CLAUDE_CHECK_TTL:
            _claude_check_cache.update(ts=now, result=_check_claude())
        return {**_claude_check_cache["result"], "checked_at": _claude_check_cache["ts"]}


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

    def do_GET(self):
        url = urlsplit(self.path)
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

        try:
            result = run_claude(prompt, claude_session_id, system_prompt, model, timeout, mcp_config, tools,
                                bool(body.get("isolated")))
            self._send_json(200, result)
        except subprocess.TimeoutExpired:
            log.error("claude timed out after %ds", timeout)
            self._send_json(504, {"error": f"claude timed out after {timeout}s"})
        except RuntimeError as e:
            self._send_json(500, {"error": str(e)})


if __name__ == "__main__":
    import getpass
    import sys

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

    server = UnixSocketHttpServer(SOCKET_PATH, Handler)
    # Only the owner (and root, e.g. the chatbot container of a rootful Docker) may connect: whoever can
    # write to the socket runs Claude with --dangerously-skip-permissions (E6, 2026-12-07; was 0666).
    # Rootless Docker / userns-remap: set CLAUDE_PROXY_SOCKET_MODE=660 and a shared group.
    os.chmod(SOCKET_PATH, int(os.environ.get("CLAUDE_PROXY_SOCKET_MODE") or "600", 8))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Shutting down.")
    finally:
        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)
