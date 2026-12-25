"""
Chatbot-Service: FastAPI-Dienst zwischen Frontend-Widget und Claude-Proxy, für mehrere Apps.

Eine Instanz je App (CV-App, Kanban …), gleiche Codebasis; was sich je App unterscheidet, steht im
Profil `profiles/<CHATBOT_PROFILE>/` (profile.json + system_prompt.md):
- Sprache der Meldungen (de/en), Datensatz-Bezeichnungen der Kontextzeile, Hinweistexte
- provision: Arbeitsverzeichnis des Proxys einrichten (KI-Skills + API-Client, nur CV-App)
- mcp: Claude bekommt den MCP-Server der App (Kanban: POST /api/mcp) mit einem Schlüssel, den die
  App je Anfrage im internen Header X-Chat-Mcp-Key mitschickt (nur im Speicher, nie geloggt)
- tools: Built-in-Werkzeuge für Claude (an den Proxy, ersetzt dort --tools); null = Proxy-Standard
- isolated: Claude läuft in einem leeren Arbeitsverzeichnis des Proxys (kein CLAUDE.md / Settings aus CLAUDE_WORKDIR)

Async Job Queue: POST /message gibt sofort eine job_id zurück — Claude läuft als asyncio.Task im
Hintergrund. Widgets synchronisieren den gemeinsamen Verlauf per GET /history?rev=N.
Das Widget selbst (widget/chat-widget.js + .css) liefert dieser Dienst unter /api/chat/widget.* aus,
das Einstellungsformular (widget/chat-settings.js) unter /api/chat/settings.js.
"""

import asyncio
import hashlib
import json
import re
import os
import sys
import time
import uuid
from urllib.parse import urljoin, urlsplit, urlunsplit
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

HERE = Path(__file__).parent
if str(HERE) not in sys.path:   # `backends` liegt neben main.py (auch wenn main per importlib geladen wird)
    sys.path.insert(0, str(HERE))
from backends import ollama as ollama_backend  # noqa: E402
from backends import ollama_switch  # noqa: E402


def _read_version() -> str:
    """Version aus VERSION (Image: /app/VERSION, Checkout: Repo-Wurzel); wird bei jedem Release hochgezählt."""
    for p in (HERE / "VERSION", HERE.parent / "VERSION"):
        try:
            v = p.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if re.fullmatch(r"\d+\.\d+\.\d+", v):
            return v
    return "0.0.0"


VERSION = _read_version()

# --- Profil ---

PROFILE_NAME = os.environ.get("CHATBOT_PROFILE", "cvapp").strip() or "cvapp"
PROFILES_DIR = Path(os.environ.get("CHATBOT_PROFILES_DIR", str(HERE / "profiles")))
PROFILE_DIR  = PROFILES_DIR / PROFILE_NAME
if not re.fullmatch(r"[a-z0-9_-]+", PROFILE_NAME) or not PROFILE_DIR.is_dir():
    raise SystemExit(f"CHATBOT_PROFILE '{PROFILE_NAME}' unbekannt (Ordner {PROFILE_DIR} fehlt)")
PROFILE: dict = json.loads((PROFILE_DIR / "profile.json").read_text(encoding="utf-8"))
LANG = PROFILE.get("lang", "de") if PROFILE.get("lang") in ("de", "en") else "de"
PROVISION_ENABLED = bool(PROFILE.get("provision"))
MCP_PROFILE: Optional[dict] = PROFILE.get("mcp") or None
RECORD_LABELS: dict = PROFILE.get("record_labels") or {}

# --- Config ---

API_KEY             = os.environ.get("CHATBOT_API_KEY", "")
CLAUDE_PROXY_SOCKET = os.environ.get("CLAUDE_PROXY_SOCKET", "/tmp/claude-proxy.sock")
SESSION_TIMEOUT     = int(os.environ.get("SESSION_TIMEOUT_MINUTES", "30")) * 60
JOB_RETENTION       = 7200  # 2h

DATA_DIR            = Path(os.environ.get("CHATBOT_DATA_DIR", "/data"))
CONFIG_FILE         = DATA_DIR / "chatbot-config.json"

# Widget-Dateien: im Image /app/widget, im Repo ../widget
WIDGET_DIR = Path(os.environ["CHATBOT_WIDGET_DIR"]) if os.environ.get("CHATBOT_WIDGET_DIR") else next(
    (p for p in (HERE / "widget", HERE.parent / "widget") if p.is_dir()), HERE / "widget")

ALLOWED_MODELS = {"sonnet", "opus"}
CLAUDE_DEFAULT_MODEL = os.environ.get("CLAUDE_MODEL", "sonnet")
active_model   = CLAUDE_DEFAULT_MODEL
THINKING_MAX_CHARS = 500_000   # kompletter Denkprozess im Verlaufseintrag (Verlauf liegt nur im Speicher)
no_think_models: set = set()   # Ollama-Modelle, die "think" ablehnen (der Proxy meldet das nicht vorab): ohne Denken laufen

# MCP (Profil mit "mcp"): URL, unter der Claude (auf dem Host!) den MCP-Server der App erreicht,
# und die URL, unter der dieser Container ihn für die Diagnose erreicht (Compose-Netz)
MCP_URL_DEFAULT  = os.environ.get("CHATBOT_MCP_URL", "").strip()
MCP_URL_INTERNAL = os.environ.get("CHATBOT_MCP_URL_INTERNAL", "").strip()
mcp_state: dict = {"key": None}   # zuletzt von der App gemeldeter Schlüssel (nur im Speicher)
MCP_KEY_RE = r"[\w.~+/=-]{16,512}"
# "key_env" im Profil (CV-App → Kanban-MCP): fester Schlüssel aus der Umgebung statt X-Chat-Mcp-Key der App.
# MCP ist dann optional: ohne Schlüssel oder URL läuft Claude ohne den MCP-Server statt mit einem Fehler.
MCP_KEY_ENV: str = (MCP_PROFILE or {}).get("key_env") or ""
if MCP_KEY_ENV:
    _static = os.environ.get(MCP_KEY_ENV, "").strip()
    mcp_state["key"] = _static if re.fullmatch(MCP_KEY_RE, _static) else None
    if _static and not mcp_state["key"]:
        print(f"{MCP_KEY_ENV} hat kein gültiges Schlüsselformat — MCP aus")

# Protokoll-Log
logs: list[dict] = []
MAX_LOGS = 100

# --- Texte (Sprache aus dem Profil) ---

TEXTS = {
    "de": {
        "disabled": "Der Chatbot ist in den Einstellungen deaktiviert.",
        "message_required": "message is required",
        "busy": "Es läuft bereits eine Anfrage (ggf. in einem anderen Browser).",
        "cancelled": "Anfrage wurde abgebrochen.",
        "proxy_unreachable": "Claude-Proxy nicht erreichbar.",
        "timeout": "Claude hat zu lange gebraucht (Timeout nach {s} s).",
        "timeout_settings": "Claude hat zu lange gebraucht (Timeout nach {s} s, einstellbar unter {settings}).",
        "proxy_error": "Claude-Proxy Fehler: {detail}",
        "empty_answer": "Leere Antwort von Claude.",
        "mcp_key_missing": "Kein Zugriffsschlüssel der App für die Werkzeuge (Anfrage nicht über die App gestellt?).",
        "mcp_url_missing": "Keine MCP-URL konfiguriert (CHATBOT_MCP_URL bzw. Einstellungen › Chat-Bot).",
        "unknown_model": "Unbekanntes Modell: {model}",
        "backend_switch": "Ein Wechsel zwischen Claude und Ollama beginnt ein neues Gespräch (zuerst „Neu“).",
        "ollama_off": "Ollama ist in den Einstellungen nicht aktiviert.",
        "session_load_backend": "Frühere Sessions lassen sich nur mit einem Ollama-Modell laden.",
        "file_path_invalid": "Ungültiger Dateipfad.",
        "upload_too_large": "Die Datei ist größer als {mb} MB.",
        "attachments_line": "[Hochgeladene Dateien im Arbeitsbereich des Gesprächs (Werkzeuge des MCP-Servers chat_workspace): {files}]",
        "ollama_url_invalid": "Ollama-URL muss mit http:// oder https:// beginnen",
        "ollama_timeout_range": "Ollama-Timeout muss zwischen {min} und {max} s liegen",
        "ollama_rounds_range": "Tool-Budget (max. Tool-Runden) muss zwischen {min} und {max} liegen",
        "ollama_no_url": "Keine Ollama-Proxy-URL eingetragen (Einstellungen oder OLLAMA_PROXY_URL).",
        "ollama_off": "Ollama ist abgeschaltet",
        "ollama_unreachable": "Ollama-Proxy nicht erreichbar.",
        "ollama_power_off": "Der Ollama-Server ist ausgeschaltet.",
        "c_ollama_power": "Ollama-Schalter", "ollama_power_unset": "nicht eingerichtet (OLLAMA_SWITCH_URL / OLLAMA_SWITCH_KEY)",
        "ollama_power_on": "Ollama-Server ist an", "ollama_power_is_off": "Ollama-Server ist aus",
        "ollama_power_failed": "Schalter nicht erreichbar oder Schlüssel abgelehnt ({detail}).",
        "ollama_timeout": "Ollama hat zu lange gebraucht (Timeout nach {s} s).",
        "ollama_auth": "Ollama-Proxy lehnt den Schlüssel ab (OLLAMA_PROXY_KEY prüfen).",
        "ollama_busy": "Ollama ist gerade belegt, bitte gleich noch einmal versuchen.",
        "ollama_error": "Ollama-Proxy: {detail}",
        "c_ollama_proxy": "Ollama-Proxy", "c_ollama_model": "Ollama + Modell", "c_ollama_mcp": "Ollama-MCP-Server",
        "ollama_proxy_ok": "erreichbar ({url})",
        "ollama_no_key": "OLLAMA_PROXY_KEY ist nicht gesetzt",
        "claude_off": "Claude ist in den Einstellungen abgeschaltet.",
        "one_backend": "Mindestens ein Backend muss aktiv sein (Ollama braucht URL und Aktivierung).",
        "ollama_model_ok": "{n} Modelle mit Werkzeugen, Ollama {version}",
        "ollama_model_bad": "Ollama meldet einen Fehler",
        "ollama_mcp_ok": "erreichbar",
        "ollama_mcp_no_key": "OLLAMA_MCP_KEY nicht gesetzt — Ollama läuft ohne Werkzeuge der App",
        "ollama_failed": "Der Ollama-Proxy ist nicht in Ordnung.",
        "ollama_hint": "Läuft der Ollama-Proxy und stimmt die URL?\n"
                       "- `OLLAMA_PROXY_KEY` muss dem PROXY_API_KEY des Proxys entsprechen",
        "ollama_tls_hint": "Der Schlüssel geht unverschlüsselt über {url}: besser TLS-Reverse-Proxy oder privates Netz.",
        "job_not_found": "Job nicht gefunden",
        "proxy_invalid": "Proxy muss ein Socket-Pfad (/…, unix:/…) oder eine http(s)-URL sein",
        "mcp_url_invalid": "MCP-URL muss eine http(s)-URL sein",
        "timeout_range": "Timeout muss zwischen {min} und {max} s liegen",
        "ollama_live_mode": "Live-Ansicht muss eine von {modes} sein",
        "workdir_fallback": "dein aktuelles Arbeitsverzeichnis",
        "c_container": "Chatbot-Container", "c_proxy": "Claude-Proxy", "c_claude": "Claude", "c_mcp": "MCP-Endpunkt",
        "running": "läuft",
        "socket_missing": "Socket fehlt im Container: {path}",
        "invalid_answer": "Ungültige Antwort: {text}",
        "no_connection": "Keine Verbindung ({e})",
        "timeout_40": "Timeout (40 s)",
        "not_checked_proxy": "nicht geprüft (Proxy fehlt)",
        "proxy_down": "Der Claude-Proxy ist nicht erreichbar.",
        "reachable": "erreichbar ({target})",
        "claude_unverifiable": "nicht prüfbar: Proxy-Version ohne Claude-Prüfung",
        "claude_update_proxy": "Proxy aktualisieren: `proxy-claude/install.sh` im Chatbot-Repo\nDanach: {restart}",
        "logged_in": "angemeldet ({method})",
        "claude_not_logged_in": "Claude ist nicht angemeldet.",
        "claude_not_runnable": "Claude lässt sich nicht ausführen.",
        "mcp_ok": "{n} Werkzeuge ({url})",
        "mcp_no_key": "noch nicht prüfbar: die App hat noch keinen Schlüssel gemeldet",
        "mcp_env_off": "nicht eingerichtet ({env} oder CHATBOT_MCP_URL fehlt) — Claude arbeitet ohne MCP-Werkzeuge",
        "mcp_no_internal": "nicht prüfbar (CHATBOT_MCP_URL_INTERNAL fehlt), Claude nutzt {url}",
        "mcp_failed": "Der MCP-Endpunkt der App antwortet nicht richtig.",
        "mcp_hint": "Läuft die App und ist CHATBOT_MCP_URL_INTERNAL richtig (Compose-Netz)?\n"
                    "Claude selbst ruft {url} auf dem Host auf (CHATBOT_MCP_URL, Port der App).",
        "proxy_log": "Log: `journalctl --user -u claude-proxy -n 50`",
        "http_down": "Läuft der Proxy auf dem Host und lauscht er unter {target}?\nAuf dem Host neu starten: {restart}",
        "sock_down": [
            "Auf dem Host den Proxy starten: {restart}",
            "- Status: `systemctl --user status claude-proxy`",
            "Läuft er bereits, ist das Socket-Verzeichnis nicht (mehr) in den Container eingebunden, "
            "z.B. nach einem Neustart. Im Ordner {compose_dir}: `docker compose up -d --force-recreate chatbot`",
            "Startet der Proxy nicht (Log: PermissionError beim Binden), gehört das Socket-Verzeichnis auf dem Host root, "
            "weil Docker es nach einem Neustart angelegt hat:",
            "- `sudo chown $USER: /tmp/claude-sockets`, danach {restart}",
            "- dauerhaft: `echo \"d /tmp/claude-sockets 0755 $USER $USER -\" | sudo tee /etc/tmpfiles.d/claude-proxy.conf` "
            "(macht auch proxy-claude/install.sh im Chatbot-Repo)",
            "- Host-Verzeichnis = CLAUDE_PROXY_SOCKET_DIR in {compose_dir}/.env, muss zu CLAUDE_SOCKET_PATH in "
            "der .env des Chatbot-Repos passen",
        ],
        "dead_socket": "Der Socket existiert, aber niemand antwortet: Der Proxy ist abgestürzt oder gestoppt.\n"
                       "Auf dem Host neu starten: {restart}",
        "h_bin_not_found": "CLAUDE_BIN in der .env des Chatbot-Repos prüfen, richtiger Pfad auf dem Host: `which claude`\nDanach: {restart}",
        "h_bin_error": "Auf dem Host die Fehlermeldung prüfen: `claude --version`\nClaude Code aktualisieren oder neu installieren\nDanach: {restart}",
        "h_workdir_missing": "CLAUDE_SOCKET_WORKDIR in der .env des Chatbot-Repos prüfen (Ordner vorhanden, Laufwerk eingehängt?)\nDanach: {restart}",
        "h_not_logged_in": "Auf dem Host als Proxy-Benutzer anmelden: `claude auth login`\n- oder `claude` starten und /login ausführen\nEin Neustart des Proxys ist nicht nötig.",
        "h_timeout": "Claude reagiert nicht. Auf dem Host testen: `claude auth status`\nHängt es: Claude Code aktualisieren, dann {restart}",
        "h_default": "Auf dem Host prüfen: `claude --version` und `claude auth status`",
        "prov_no_endpoint": "Proxy-Version ohne /provision (proxy-claude/install.sh ausführen)",
        "prov_src_missing": "Quelle fehlt im Chatbot-Container: {path}",
        "prov_not_placed": "API-Client nicht abgelegt",
        "proxy_outdated": "Der Claude-Proxy ist zu alt für diesen Chatbot (fehlt: {missing}). Auf dem Host aktualisieren: "
                          "`proxy-claude/install.sh` im Chatbot-Repo, danach {restart}",
    },
    "en": {
        "disabled": "The chat bot is switched off in the settings.",
        "message_required": "message is required",
        "busy": "A request is already running (possibly in another browser).",
        "cancelled": "Request cancelled.",
        "proxy_unreachable": "Claude proxy not reachable.",
        "timeout": "Claude took too long (timeout after {s} s).",
        "timeout_settings": "Claude took too long (timeout after {s} s, adjustable in {settings}).",
        "proxy_error": "Claude proxy error: {detail}",
        "empty_answer": "Empty answer from Claude.",
        "mcp_key_missing": "No access key from the app for the tools (request not sent through the app?).",
        "mcp_url_missing": "No MCP URL configured (CHATBOT_MCP_URL or Settings › Chat bot).",
        "unknown_model": "Unknown model: {model}",
        "backend_switch": "Switching between Claude and Ollama starts a new conversation (press “New” first).",
        "ollama_off": "Ollama is not enabled in the settings.",
        "session_load_backend": "Earlier sessions can only be loaded with an Ollama model.",
        "file_path_invalid": "Invalid file path.",
        "upload_too_large": "The file is larger than {mb} MB.",
        "attachments_line": "[Uploaded files in the conversation workspace (tools of the MCP server chat_workspace): {files}]",
        "ollama_url_invalid": "Ollama URL must start with http:// or https://",
        "ollama_timeout_range": "Ollama timeout must be between {min} and {max} s",
        "ollama_rounds_range": "Tool budget (max tool rounds) must be between {min} and {max}",
        "ollama_no_url": "No Ollama proxy URL set (settings or OLLAMA_PROXY_URL).",
        "ollama_off": "Ollama is switched off",
        "ollama_unreachable": "Ollama proxy not reachable.",
        "ollama_power_off": "The Ollama server is switched off.",
        "c_ollama_power": "Ollama switch", "ollama_power_unset": "not set up (OLLAMA_SWITCH_URL / OLLAMA_SWITCH_KEY)",
        "ollama_power_on": "Ollama server is on", "ollama_power_is_off": "Ollama server is off",
        "ollama_power_failed": "Switch not reachable or key rejected ({detail}).",
        "ollama_timeout": "Ollama took too long (timeout after {s} s).",
        "ollama_auth": "The Ollama proxy rejects the key (check OLLAMA_PROXY_KEY).",
        "ollama_busy": "Ollama is busy right now, please try again in a moment.",
        "ollama_error": "Ollama proxy: {detail}",
        "c_ollama_proxy": "Ollama proxy", "c_ollama_model": "Ollama + model", "c_ollama_mcp": "Ollama-MCP-Server",
        "ollama_proxy_ok": "reachable ({url})",
        "ollama_no_key": "OLLAMA_PROXY_KEY is not set",
        "claude_off": "Claude is switched off in the settings.",
        "one_backend": "At least one backend must stay active (Ollama needs a URL and to be enabled).",
        "ollama_model_ok": "{n} models with tools, Ollama {version}",
        "ollama_model_bad": "Ollama reports an error",
        "ollama_mcp_ok": "reachable",
        "ollama_mcp_no_key": "OLLAMA_MCP_KEY not set — Ollama runs without the app's tools",
        "ollama_failed": "The Ollama proxy is not healthy.",
        "ollama_hint": "Is the Ollama proxy running and the URL correct?\n"
                       "- `OLLAMA_PROXY_KEY` must equal the proxy's PROXY_API_KEY",
        "ollama_tls_hint": "The key travels unencrypted over {url}: prefer a TLS reverse proxy or a private network.",
        "job_not_found": "Job not found",
        "proxy_invalid": "Proxy must be a socket path (/…, unix:/…) or an http(s) URL",
        "mcp_url_invalid": "MCP URL must be an http(s) URL",
        "timeout_range": "Timeout must be between {min} and {max} s",
        "ollama_live_mode": "Live view must be one of {modes}",
        "workdir_fallback": "your current working directory",
        "c_container": "Chat bot container", "c_proxy": "Claude proxy", "c_claude": "Claude", "c_mcp": "MCP endpoint",
        "running": "running",
        "socket_missing": "Socket missing in the container: {path}",
        "invalid_answer": "Invalid answer: {text}",
        "no_connection": "No connection ({e})",
        "timeout_40": "Timeout (40 s)",
        "not_checked_proxy": "not checked (proxy missing)",
        "proxy_down": "The Claude proxy is not reachable.",
        "reachable": "reachable ({target})",
        "claude_unverifiable": "cannot be checked: proxy version without Claude check",
        "claude_update_proxy": "Update the proxy: `proxy-claude/install.sh` in the chatbot repo\nThen: {restart}",
        "logged_in": "logged in ({method})",
        "claude_not_logged_in": "Claude is not logged in.",
        "claude_not_runnable": "Claude cannot be run.",
        "mcp_ok": "{n} tools ({url})",
        "mcp_no_key": "not checkable yet: the app has not sent a key",
        "mcp_env_off": "not set up ({env} or CHATBOT_MCP_URL missing) — Claude works without MCP tools",
        "mcp_no_internal": "not checkable (CHATBOT_MCP_URL_INTERNAL missing), Claude uses {url}",
        "mcp_failed": "The app's MCP endpoint does not answer correctly.",
        "mcp_hint": "Is the app running and CHATBOT_MCP_URL_INTERNAL correct (compose network)?\n"
                    "Claude itself calls {url} on the host (CHATBOT_MCP_URL, the app's port).",
        "proxy_log": "Log: `journalctl --user -u claude-proxy -n 50`",
        "http_down": "Is the proxy running on the host and listening on {target}?\nRestart it on the host: {restart}",
        "sock_down": [
            "Start the proxy on the host: {restart}",
            "- Status: `systemctl --user status claude-proxy`",
            "If it is running, the socket directory is not (or no longer) mounted into the container, "
            "e.g. after a reboot. In the {compose_dir} folder: `docker compose up -d --force-recreate chatbot`",
            "If the proxy does not start (log: PermissionError on bind), the socket directory on the host belongs to root "
            "because Docker created it after a reboot:",
            "- `sudo chown $USER: /tmp/claude-sockets`, then {restart}",
            "- permanently: `echo \"d /tmp/claude-sockets 0755 $USER $USER -\" | sudo tee /etc/tmpfiles.d/claude-proxy.conf` "
            "(proxy-claude/install.sh in the chatbot repo does this too)",
            "- host directory = CLAUDE_PROXY_SOCKET_DIR in {compose_dir}/.env, must match CLAUDE_SOCKET_PATH in "
            "the chatbot repo's .env",
        ],
        "dead_socket": "The socket exists but nobody answers: the proxy crashed or was stopped.\n"
                       "Restart it on the host: {restart}",
        "h_bin_not_found": "Check CLAUDE_BIN in the chatbot repo's .env, correct path on the host: `which claude`\nThen: {restart}",
        "h_bin_error": "Check the error on the host: `claude --version`\nUpdate or reinstall Claude Code\nThen: {restart}",
        "h_workdir_missing": "Check CLAUDE_SOCKET_WORKDIR in the chatbot repo's .env (folder present, drive mounted?)\nThen: {restart}",
        "h_not_logged_in": "Log in on the host as the proxy user: `claude auth login`\n- or start `claude` and run /login\nNo proxy restart needed.",
        "h_timeout": "Claude does not respond. Test on the host: `claude auth status`\nIf it hangs: update Claude Code, then {restart}",
        "h_default": "Check on the host: `claude --version` and `claude auth status`",
        "prov_no_endpoint": "Proxy version without /provision (run proxy-claude/install.sh)",
        "prov_src_missing": "Source missing in the chat bot container: {path}",
        "prov_not_placed": "API client not placed",
        "proxy_outdated": "The Claude proxy is too old for this chat bot (missing: {missing}). Update it on the host: "
                          "`proxy-claude/install.sh` in the chatbot repo, then {restart}",
    },
}


def _t(key: str, **kw) -> str:
    text = TEXTS[LANG].get(key, TEXTS["de"].get(key, key))
    if isinstance(text, list):
        text = "\n".join(text)
    return text.format(**kw) if kw else text


SETTINGS_PATH = PROFILE.get("settings_path") or ("Einstellungen › Chat-Bot" if LANG == "de" else "Settings › Chat bot")
COMPOSE_DIR   = PROFILE.get("compose_dir") or PROFILE.get("app_name") or "App"

# Systemprompt-Vorlage des Profils mit Platzhaltern, keine personenbezogenen Angaben:
# {{app_url}}/{{api_url}} = URL der App, über die gechattet wird (vom Widget mitgeschickt, sonst
# Referer, sonst APP_PUBLIC_URL), {{workdir}} aus dem /health des Claude-Proxys, {{api_client}} (CV-App).
SYSTEM_PROMPT_TEMPLATE = (PROFILE_DIR / "system_prompt.md").read_text(encoding="utf-8")
APP_URL_FALLBACK = (os.environ.get("APP_PUBLIC_URL") or os.environ.get("CV_APP_PUBLIC_URL")
                    or PROFILE.get("app_url_fallback") or "http://localhost:3030/")
# Backend der App (KI-Skills für die Einrichtung des Arbeitsverzeichnisses) und API-Key für .cv-app/.env
BACKEND_URL     = os.environ.get("BACKEND_URL", "").rstrip("/")
BACKEND_API_KEY = os.environ.get("BACKEND_API_KEY", "")
# api_client.py: per Volume in den Container gebunden (CV-App: modules/scripts/api_client.py)
API_CLIENT_SRC  = Path(os.environ.get("API_CLIENT_SRC", str(HERE / "api_client.py")))
API_CLIENT_DEFAULT = PROFILE.get("api_client_default") or "CV-App/modules/scripts/api_client.py"
PROMPT_CACHE_TTL = 300
_prompt_cache: dict = {}   # (proxy, app_url) -> (ts, values)

# --- Laufzeit-Konfiguration (Einstellungen der App) ---
# enabled: Chatbot an/aus. proxy: leer = CLAUDE_PROXY_SOCKET aus der Umgebung,
# sonst Socket-Pfad ("/pfad/proxy.sock" oder "unix:/pfad") oder "http(s)://host:port".
# timeout: maximale Laufzeit einer Claude-Anfrage in Sekunden (an den Proxy übergeben)
# mcp_url (nur Profile mit mcp): leer = CHATBOT_MCP_URL
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 180, 90, 600

config: dict = {"enabled": True, "claude_enabled": True, "proxy": "", "timeout": TIMEOUT_DEFAULT}
if MCP_PROFILE:
    config["mcp_url"] = ""

# Ollama (zweites Backend, Ollama-Proxy): nur ohne Schlüssel hier — OLLAMA_PROXY_KEY / OLLAMA_MCP_KEY
# kommen aus der Umgebung. url leer = OLLAMA_PROXY_URL; model leer = Standardmodell des Proxys.
OLLAMA_URL_DEFAULT = os.environ.get("OLLAMA_PROXY_URL", "").strip()
OLLAMA_TIMEOUT_MIN, OLLAMA_TIMEOUT_MAX = 30, 900
OLLAMA_ROUNDS_MIN, OLLAMA_ROUNDS_MAX = 1, 100


def _env_int(name: str, lo: int, hi: int, default=None):
    """Ganzzahl aus der Umgebung (.env), auf lo..hi begrenzt; leer/ungültig → default."""
    try:
        return max(lo, min(hi, int(os.environ.get(name, "").strip())))
    except ValueError:
        return default


# .env: OLLAMA_TIMEOUT (s, ganzer Tool-Loop; Standard 300) und OLLAMA_MAX_TOOL_ROUNDS (Tool-Budget; leer = Standard des
# Proxys). Wert aus den Einstellungen (config["ollama"]) hat Vorrang; leer dort = .env
OLLAMA_TIMEOUT_DEFAULT = _env_int("OLLAMA_TIMEOUT", OLLAMA_TIMEOUT_MIN, OLLAMA_TIMEOUT_MAX, 300)
OLLAMA_ROUNDS_DEFAULT = _env_int("OLLAMA_MAX_TOOL_ROUNDS", OLLAMA_ROUNDS_MIN, OLLAMA_ROUNDS_MAX)
OLLAMA_CFG_DEFAULT = {"enabled": False, "url": "", "model": "", "models_allowed": [],
                      "timeout": None, "max_tool_rounds": None, "tools": True, "skills": True,
                      "file_mode": "session", "think": True, "live": "steps"}
LIVE_MODES = ("steps", "thinking", "off")   # Live-Ansicht einer laufenden Ollama-Anfrage im Widget
config["ollama"] = dict(OLLAMA_CFG_DEFAULT)
_ollama_prompt_file = PROFILE_DIR / ((PROFILE.get("backends") or {}).get("ollama", {}).get("system_prompt")
                                     or "system_prompt.ollama.md")
OLLAMA_PROMPT_TEMPLATE = _ollama_prompt_file.read_text(encoding="utf-8") if _ollama_prompt_file.is_file() else ""


def _clamp_timeout(value) -> int:
    try:
        return max(TIMEOUT_MIN, min(TIMEOUT_MAX, int(value)))
    except (TypeError, ValueError):
        return TIMEOUT_DEFAULT


def _load_config():
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        config["enabled"] = bool(data.get("enabled", True))
        config["claude_enabled"] = bool(data.get("claude_enabled", True))
        config["proxy"]   = str(data.get("proxy") or "").strip()
        config["timeout"] = _clamp_timeout(data.get("timeout", TIMEOUT_DEFAULT))
        if MCP_PROFILE:
            config["mcp_url"] = str(data.get("mcp_url") or "").strip()
        o = data.get("ollama") if isinstance(data.get("ollama"), dict) else {}
        url = str(o.get("url") or "").strip()
        config["ollama"] = {
            "enabled": bool(o.get("enabled", False)),
            "url": url if url.startswith(("http://", "https://")) else "",
            "model": str(o.get("model") or "").strip()[:100],
            "models_allowed": [str(m)[:100] for m in (o.get("models_allowed") or []) if m][:50]
                              if isinstance(o.get("models_allowed"), list) else [],
            "timeout": max(OLLAMA_TIMEOUT_MIN, min(OLLAMA_TIMEOUT_MAX, int(o["timeout"]))) if o.get("timeout") else None,
            "max_tool_rounds": max(OLLAMA_ROUNDS_MIN, min(OLLAMA_ROUNDS_MAX, int(o["max_tool_rounds"])))
                               if o.get("max_tool_rounds") else None,
            "tools": bool(o.get("tools", True)),
            "skills": bool(o.get("skills", True)),
            "file_mode": "directory" if o.get("file_mode") == "directory" else "session",
            "think": bool(o.get("think", True)),   # Denkmodus (Einstellungen › Ollama), Standard an
            "live": o.get("live") if o.get("live") in LIVE_MODES else "steps",
        }
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"chatbot-config.json nicht lesbar: {e}")


def _save_config():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


def _validate_proxy(value: str) -> str:
    value = value.strip()
    if value and not value.startswith(("/", "unix:", "http://", "https://")):
        raise HTTPException(status_code=400, detail=_t("proxy_invalid"))
    return value


def _validate_mcp_url(value: str) -> str:
    value = value.strip()
    if value and not value.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail=_t("mcp_url_invalid"))
    return value


def _mcp_url() -> str:
    return (config.get("mcp_url") or MCP_URL_DEFAULT) if MCP_PROFILE else ""


def _mcp_enabled() -> bool:
    """MCP-Server an Claude übergeben? Profile mit App-Schlüssel immer (fehlt er, scheitert der Lauf sauber),
    Profile mit key_env nur, wenn Schlüssel und URL da sind."""
    if not MCP_PROFILE:
        return False
    return not MCP_KEY_ENV or bool(mcp_state["key"] and _mcp_url())


def _proxy_client(proxy: str, timeout: float) -> httpx.AsyncClient:
    """HTTP-Client für den Claude-Proxy: Unix-Socket oder http(s)-URL."""
    target = proxy or CLAUDE_PROXY_SOCKET
    if target.startswith(("http://", "https://")):
        return httpx.AsyncClient(base_url=target.rstrip("/"), timeout=timeout)
    uds = target[len("unix:"):] if target.startswith("unix:") else target
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=uds), base_url="http://proxy", timeout=timeout)


def _ollama_client(url: str, timeout: float) -> httpx.AsyncClient:
    """Client für den Ollama-Proxy (Tests ersetzen diese Funktion)."""
    return ollama_backend.make_client(url, timeout)


def _switch_client(url: str, timeout: float) -> httpx.AsyncClient:
    """Client für den Stromschalter (Tests ersetzen diese Funktion)."""
    return ollama_switch.make_client(url, timeout)


async def _power_state(fresh: bool = False) -> Optional[dict]:
    """Zustand des Ollama-Hosts oder None (kein Schalter eingerichtet / nicht erreichbar)."""
    if not ollama_switch.configured():
        return None
    try:
        return await ollama_switch.get_state(_switch_client, fresh)
    except ollama_backend.OllamaError:
        return None


SWITCH_HEARTBEAT = _env_int("OLLAMA_SWITCH_HEARTBEAT", 10, 3600, 60)
SWITCH_IDLE = _env_int("OLLAMA_SWITCH_IDLE", 60, 86400, 600)


async def _heartbeat_once() -> bool:
    """Heartbeat senden, wenn Ollama aktiv ist und der Chat gerade benutzt wird; schaltet nie ein."""
    if not (ollama_switch.configured() and _ollama_active() and _backend_of(active_model) == "ollama"):
        return False
    st = await _power_state(fresh=True)   # auch im Leerlauf: der Countdown im Widget braucht den Abschaltzeitpunkt
    recent = chat_state["last_active"] and time.time() - chat_state["last_active"] <= SWITCH_IDLE
    if not (chat_state["pending"] or recent):
        return False
    if not st or not st["on"]:
        return False
    try:
        await ollama_switch.heartbeat(_switch_client)
        await _power_state(fresh=True)   # neuer Abschaltzeitpunkt
        return True
    except ollama_backend.OllamaError as e:
        print(f"Ollama-Schalter Heartbeat: {e.kind}")
        return False


_bg_tasks: set = set()   # Referenzen auf Hintergrundtasks (sonst kann der Event-Loop sie einsammeln)


async def _heartbeat_safe():
    try:
        await _heartbeat_once()
    except Exception as e:
        print(f"Ollama-Schalter Heartbeat: {type(e).__name__}")


async def _heartbeat_loop():
    while True:
        await asyncio.sleep(SWITCH_HEARTBEAT)
        try:
            await _heartbeat_once()
        except Exception as e:
            print(f"Ollama-Schalter Heartbeat: {type(e).__name__}")


def _think_enabled() -> bool:
    """Ollama-Denkmodus aus den Einstellungen (config["ollama"]["think"], Standard an); gilt für alle Browser."""
    return bool(config["ollama"].get("think", True))


def _ollama_cfg() -> dict:
    """config["ollama"] mit den wirksamen Werten: Einstellung, sonst .env (OLLAMA_TIMEOUT / OLLAMA_MAX_TOOL_ROUNDS)."""
    c = dict(config["ollama"])
    c["timeout"] = c["timeout"] or OLLAMA_TIMEOUT_DEFAULT
    c["max_tool_rounds"] = c["max_tool_rounds"] or OLLAMA_ROUNDS_DEFAULT
    return c


def _ollama_url() -> str:
    return config["ollama"]["url"] or OLLAMA_URL_DEFAULT


def _ollama_active() -> bool:
    return bool(config["ollama"]["enabled"] and _ollama_url())


async def _ensure_model() -> None:
    """Ist das aktive Modell eines abgeschalteten Backends, auf ein Modell des anderen wechseln."""
    global active_model
    if _backend_of(active_model) == "claude" and not config.get("claude_enabled", True) and _ollama_active():
        try:
            models = await _ollama_models()
        except ollama_backend.OllamaError:
            return
        want = config["ollama"]["model"]
        pick = next((m["id"] for m in models if m["id"] == want), models[0]["id"] if models else None)
        if pick:
            active_model = "ollama:" + pick


def _model_name(model: str) -> str:
    return model[len("ollama:"):] if str(model).startswith("ollama:") else str(model)


def _backend_of(model: str) -> str:
    return "ollama" if str(model).startswith("ollama:") else "claude"


def _validate_ollama_url(value: str) -> str:
    value = value.strip()
    if value and not value.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail=_t("ollama_url_invalid"))
    return value.rstrip("/")


MODELS_TTL = 60
_models_cache: dict = {"ts": 0.0, "url": None, "models": None}


async def _ollama_models(fresh: bool = False) -> list:
    """Modelle des Ollama-Proxys (60 s gecacht), gefiltert nach models_allowed; Fehler → OllamaError."""
    url, c = _ollama_url(), _models_cache
    if fresh or c["models"] is None or c["url"] != url or time.time() - c["ts"] > MODELS_TTL:
        c.update(models=await ollama_backend.fetch_models(_ollama_client, url), url=url, ts=time.time())
    allowed = config["ollama"]["models_allowed"]
    return [m for m in c["models"] if not allowed or m["id"] in allowed]


def _ollama_error_text(e: "ollama_backend.OllamaError", timeout: int) -> str:
    if e.kind == "unreachable":
        return _t("ollama_unreachable")
    if e.kind == "timeout":
        return _t("ollama_timeout", s=timeout)
    if e.kind == "auth":
        return _t("ollama_auth")
    if e.kind == "busy":
        return _t("ollama_busy")
    return _t("ollama_error", detail=e.detail)


_load_config()

# Optionale /run-Felder, die dieses Profil braucht. Ein älterer Proxy ignoriert unbekannte Felder still — Claude
# liefe dann mit den Standard-Werkzeugen im CLAUDE_WORKDIR statt nur mit den MCP-Tools: darum vorher prüfen.
# Je Aufruf berechnet: bei key_env-Profilen hängt mcp_config an Schlüssel + URL (mcp_url per PUT /api/chat/config).
def _required_features() -> list:
    return [f for f, on in (("mcp_config", _mcp_enabled()), ("tools", PROFILE.get("tools") is not None),
                            ("isolated", bool(PROFILE.get("isolated")))) if on]


FEATURES_TTL = 60
_features_cache: dict = {"ts": 0.0, "proxy": None, "features": None}


async def _proxy_features() -> list:
    """features aus GET /health des Proxys (60 s gecacht je Proxy); [] bei älteren Versionen."""
    now = time.time()
    c = _features_cache
    if c["features"] is not None and c["proxy"] == config["proxy"] and now - c["ts"] < FEATURES_TTL:
        return c["features"]
    async with _proxy_client(config["proxy"], 10) as client:
        r = await client.get("/health")
        r.raise_for_status()
        feats = r.json().get("features") or []
    c.update(ts=now, proxy=config["proxy"], features=list(feats))
    return c["features"]


def _missing_features(features) -> list:
    return [f for f in _required_features() if f not in (features or [])]


def _normalize_app_url(url: Optional[str]) -> str:
    """Basis-URL der App (Schema, Host, Pfad bis zum letzten "/"), ohne Query/Hash; "" wenn ungültig."""
    if not url:
        return ""
    try:
        u = urlsplit(str(url).strip())
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not u.netloc:
        return ""
    path = u.path or "/"
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return urlunsplit((u.scheme, u.netloc, path, "", ""))


async def _fetch_workdir() -> str:
    async with _proxy_client(config["proxy"], 5) as client:
        r = await client.get("/health")
        r.raise_for_status()
        return str(r.json().get("workdir") or "")


async def _prompt_values(app_url: str) -> dict:
    """Werte der Platzhalter (5 min gecacht je Proxy und App-URL); fehlende Werte bekommen Fallbacks."""
    app_url = _normalize_app_url(app_url) or _normalize_app_url(APP_URL_FALLBACK)
    key = (config["proxy"], app_url)
    now = time.time()
    hit = _prompt_cache.get(key)
    if hit and now - hit[0] < PROMPT_CACHE_TTL:
        return hit[1]
    workdir = ""
    if "{{workdir}}" in SYSTEM_PROMPT_TEMPLATE:
        try:
            workdir = await _fetch_workdir()
        except Exception as e:
            print(f"Systemprompt: Arbeitsverzeichnis nicht abrufbar: {e}")
    values = {
        "api_client": API_CLIENT_DEFAULT,
        "app_url": app_url,
        "api_url": app_url + "api",
        "workdir": workdir or _t("workdir_fallback"),
    }
    _prompt_cache[key] = (now, values)
    return values


def _fill(template: str, values: dict) -> str:
    for k, v in values.items():
        template = template.replace("{{" + k + "}}", v)
    return template


async def _current_values(app_url: str) -> dict:
    """Platzhalterwerte inkl. Pfad des API-Clients aus der letzten Einrichtung des Arbeitsverzeichnisses."""
    if PROVISION_ENABLED and not provision_state["ok"] and time.time() - provision_state["ts"] > PROVISION_RETRY:
        await _provision_once()
    values = dict(await _prompt_values(app_url))
    if PROVISION_ENABLED:
        values["api_client"] = (provision_state["result"] or {}).get("api_client") or API_CLIENT_DEFAULT
    return values


_mcp_tools_cache: dict = {}   # sha256(key) -> (ts, [names]); the key itself is never stored


async def _mcp_tool_names() -> Optional[list]:
    """Names of the tools the app's MCP server offers for the current access key (tools/list, 60 s cache);
    None = not checkable (no MCP, no key / internal URL, request failed)."""
    key = mcp_state["key"]
    if not (MCP_PROFILE and key and MCP_URL_INTERNAL and _mcp_enabled()):
        return None
    ck = hashlib.sha256(key.encode()).hexdigest()
    hit = _mcp_tools_cache.get(ck)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(MCP_URL_INTERNAL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                                  headers={"Authorization": f"Bearer {key}",
                                           "Accept": "application/json, text/event-stream"})
        tools = (r.json().get("result") or {}).get("tools") if r.status_code == 200 else None
        names = sorted(str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name")) if isinstance(tools, list) else None
    except Exception:
        return None
    if names is not None:
        _mcp_tools_cache.clear()
        _mcp_tools_cache[ck] = (time.time(), names)
    return names


_key_name_cache: dict = {}   # sha256(key) -> (ts, name); the key itself is never stored


async def _mcp_key_name() -> Optional[str]:
    """Name of the current access key at the app (profile mcp.key_info, a path relative to the MCP URL —
    Kanban: GET /api/auth/key-info → label), 60 s cache; None = not available."""
    key, path = mcp_state["key"], (MCP_PROFILE or {}).get("key_info")
    if not (key and path and MCP_URL_INTERNAL):
        return None
    ck = hashlib.sha256(key.encode()).hexdigest()
    hit = _key_name_cache.get(ck)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(urljoin(MCP_URL_INTERNAL, path), headers={"Authorization": f"Bearer {key}"})
        data = r.json() if r.status_code == 200 else {}
    except Exception:
        return None
    name = data.get("label") or data.get("name") or ({"env": "API_KEY (.env)"}.get(data.get("type")) if data else None)
    name = str(name)[:200] if name else None
    _key_name_cache.clear()
    _key_name_cache[ck] = (time.time(), name)
    return name


async def _claude_mcp_info() -> dict:
    """MCP servers Claude gets (only the app's: the proxy runs with --strict-mcp-config) and the key's name."""
    if not MCP_PROFILE:
        return {"servers": [], "key_name": None}
    if not _mcp_enabled():
        return {"servers": [], "key_name": None, "note": _t("mcp_env_off", env=MCP_KEY_ENV)}
    names = await _mcp_tool_names()
    server = {"name": MCP_PROFILE.get("name") or "app", "url": _mcp_url(), "tools": len(names) if names else None}
    out = {"servers": [server], "key_name": await _mcp_key_name()}
    if not mcp_state["key"]:
        out["note"] = _t("mcp_no_key")
    return out


async def _ollama_mcp_info() -> Optional[dict]:
    """MCP servers and key name of the Ollama proxy's MCP key; None when Ollama is not available here."""
    if not OLLAMA_PROMPT_TEMPLATE:
        return None
    if not config["ollama"].get("enabled"):
        return {"servers": [], "key_name": None, "note": _t("ollama_off")}
    url = _ollama_url()
    if not url:
        return {"servers": [], "key_name": None, "note": _t("ollama_no_url")}
    try:
        return await ollama_backend.fetch_mcp_info(_ollama_client, url)
    except ollama_backend.OllamaError as e:
        if e.status == 400 and "mcp_key" in (e.detail or ""):
            return {"servers": [], "key_name": None, "note": _t("ollama_mcp_no_key")}
        return {"servers": [], "key_name": None, "error": _ollama_error_text(e, 30)}


async def _available_tools_text() -> str:
    """{{available_tools}}: what the access key really allows, so the answers (greeting, "what can you do")
    match it instead of the static tool table. Empty when the list can't be fetched."""
    names = await _mcp_tool_names()
    if not names:
        return ""
    return ("**Enabled for this session** (the access key's rights): " + ", ".join(f"`{n}`" for n in names) + ".\n"
            "Tools of the table above that are missing here are NOT enabled: never offer them, and when the user "
            "greets you or asks what you can do, name only the areas these tools cover.")


async def _render_system_prompt(app_url: str = "") -> str:
    text = _fill(SYSTEM_PROMPT_TEMPLATE, await _current_values(app_url))
    if "{{available_tools}}" in text:
        text = text.replace("{{available_tools}}", await _available_tools_text())
    return text


async def _render_ollama_prompt(app_url: str = "") -> str:
    """Systemprompt für Ollama (wird bei jedem Aufruf mitgeschickt); ohne Shell/Workdir/API-Client."""
    app_url = _normalize_app_url(app_url) or _normalize_app_url(APP_URL_FALLBACK)
    return _fill(OLLAMA_PROMPT_TEMPLATE, {"app_url": app_url, "api_url": app_url + "api"})


# --- Arbeitsverzeichnis des Proxys einrichten: Skills aus der App, API-Client (Profil "provision") ---
# Beim Start (und nach einem Proxy-Wechsel) bis zum Erfolg alle 60 s versucht. Der Proxy legt nur an,
# was fehlt: .claude/skills/ (wenn der Ordner fehlt) und .cv-app/api_client.py (wenn
# CV-App/modules/scripts/api_client.py fehlt). Gibt es .claude/skills/ schon, ersetzt der Proxy
# Skill-Dateien, deren KI-Skill in der App neuer ist (updated_at > mtime), und legt fehlende an.
provision_state: dict = {"ok": False, "result": None, "error": None, "ts": 0.0, "proxy": None}
_provision_lock = asyncio.Lock()
PROVISION_RETRY = 60


def _skill_files(skills: list[dict]) -> list[dict]:
    """KI-Skills der App → Dateien unter .claude/skills/.
    Mit Frontmatter "name:" → <name>/SKILL.md. Ohne (z.B. „job-application – Gemeinsame Regeln (conventions.md)“)
    → <skill>/references/<datei>, wobei <skill> der Skill ist, dessen Text auf .claude/skills/<skill>/references/<datei>
    verweist, sonst der erste Skill, dessen Name mit dem Titelanfang vor „ – “ beginnt."""
    files, docs, names = [], [], []
    for sk in sorted(skills, key=lambda x: (x.get("sort_order") or 0, x.get("title") or "")):
        content = sk.get("content") or ""
        m = re.match(r"\s*---\s*\n(.*?)\n---", content, re.S)
        name = None
        if m:
            nm = re.search(r"^name:\s*['\"]?([\w.-]+)['\"]?\s*$", m.group(1), re.M)
            name = nm.group(1) if nm else None
        if name:
            files.append({"path": f"{name}/SKILL.md", "content": content, "updated_at": sk.get("updated_at")})
            names.append(name)
        else:
            docs.append(sk)
    all_text = "\n".join(f["content"] for f in files)
    for d in docs:
        title = (d.get("title") or "").strip()
        fm = re.search(r"\(([\w.-]+\.md)\)\s*$", title)
        fname = fm.group(1) if fm else (re.sub(r"[^\w.-]+", "-", title).strip("-").lower() or "doc") + ".md"
        ref = re.search(r"\.claude/skills/([\w.-]+)/references/" + re.escape(fname), all_text)
        prefix = title.split(" – ")[0].strip()
        owner = (ref.group(1) if ref else None) \
            or next((n for n in names if n == prefix), None) \
            or next((n for n in names if prefix and n.startswith(prefix)), None) \
            or "shared"
        files.append({"path": f"{owner}/references/{fname}", "content": d.get("content") or "",
                      "updated_at": d.get("updated_at")})
    return files


async def _provision_once() -> bool:
    async with _provision_lock:
        if provision_state["ok"] and provision_state["proxy"] == config["proxy"]:
            return True
        provision_state.update(ts=time.time(), proxy=config["proxy"])
        try:
            skills = []
            if BACKEND_URL:
                headers = {"x-api-key": BACKEND_API_KEY} if BACKEND_API_KEY else {}
                async with httpx.AsyncClient(timeout=15) as client:
                    r = await client.get(f"{BACKEND_URL}/api/ai-skills", headers=headers)
                    r.raise_for_status()
                    skills = r.json()
            try:
                api_client = API_CLIENT_SRC.read_text(encoding="utf-8")
            except OSError:
                api_client = ""
            body = {"skills": _skill_files(skills), "api_client": api_client, "api_key": BACKEND_API_KEY}
            async with _proxy_client(config["proxy"], 30) as client:
                r = await client.post("/provision", json=body)
            if r.status_code == 404:
                provision_state.update(ok=False, error=_t("prov_no_endpoint"))
                return False
            r.raise_for_status()
            result = r.json()
            if not api_client and not result.get("api_client"):
                result["api_client_error"] = _t("prov_src_missing", path=API_CLIENT_SRC)
            if result.get("error"):
                provision_state.update(ok=False, result=result, error=result["error"])
                return False
            if not result.get("api_client"):
                provision_state.update(ok=False, result=result,
                                       error=result.get("api_client_error") or _t("prov_not_placed"))
                return False
            provision_state.update(ok=True, result=result, error=None)
            print(f"Arbeitsverzeichnis eingerichtet: skills={result.get('skills')}, api_client={result.get('api_client')}"
                  + (f", aktualisiert: {', '.join(result['skills_written'])}" if result.get("skills_written") else ""))
            return True
        except Exception as e:
            provision_state.update(ok=False, error=str(e) or type(e).__name__)
            return False


async def _provision_loop():
    while True:
        if config.get("enabled", True) and not (provision_state["ok"] and provision_state["proxy"] == config["proxy"]):
            ok = await _provision_once()
            if not ok:
                print(f"Arbeitsverzeichnis nicht eingerichtet: {provision_state['error']}")
        await asyncio.sleep(PROVISION_RETRY)


# --- Stores ---

# { session_id: { claude_session_id, last_active, pending_job_id } }
sessions: dict[str, dict] = {}

# { job_id: { status, response, error, session_id, created_at } }
jobs: dict[str, dict] = {}

# { job_id: asyncio.Task }  — für server-seitigen Abbruch
tasks: dict[str, asyncio.Task] = {}


def _cleanup():
    now = time.time()
    for sid in [s for s, v in list(sessions.items()) if v["last_active"] < now - SESSION_TIMEOUT]:
        del sessions[sid]
    for jid in [j for j, v in list(jobs.items()) if v["created_at"] < now - JOB_RETENTION]:
        del jobs[jid]
        tasks.pop(jid, None)


# Aktuelles Gespräch, browserübergreifend für alle Widgets gleich (nur im Speicher, ein Neustart
# des Dienstes beginnt leer). history: [{role: user|assistant|error, text, ts, meta?}];
# rev steigt bei jeder Änderung (Widgets synchronisieren per GET /api/chat/history?rev=);
# pending: laufende Anfrage {job_id, started}; last_active: letzte gesendete Nachricht.
CHAT_MAX_HISTORY = 80
chat_state: dict = {"session_id": None, "history": [], "rev": 0, "pending": None,
                    "last_active": 0.0, "usage": None, "ollama_session": None,
                    # Arbeitsbereich des Gesprächs beim Claude-Proxy (Uploads; Id = 32 Hex-Zeichen), None bis zum ersten Bedarf
                    "claude_workspace": None}


def _chat_push(entry: dict) -> None:
    chat_state["history"].append({**entry, "ts": time.time()})
    del chat_state["history"][:-CHAT_MAX_HISTORY]
    chat_state["rev"] += 1


def _power_remaining_ms() -> Optional[int]:
    """Restzeit bis der Schalter den Ollama-Host abschaltet (aus dem zuletzt gelesenen Zustand), sonst None."""
    st = ollama_switch.cached_state() if _backend_of(active_model) == "ollama" else None
    if not st or not st["on"] or not st.get("shutdown_ts"):
        return None
    return max(0, round((st["shutdown_ts"] - time.time()) * 1000))


def _chat_out() -> dict:
    now = time.time()
    pending = chat_state["pending"]
    return {
        "rev":        chat_state["rev"],
        "session_id": chat_state["session_id"],
        "history":    chat_state["history"],
        "usage":      chat_state["usage"],
        # Zeitabstände statt Zeitpunkte, damit die Uhr des Browsers keine Rolle spielt
        "idle_ms":    round((now - chat_state["last_active"]) * 1000) if chat_state["last_active"] else None,
        "pending":    {"job_id": pending["job_id"], "elapsed_ms": round((now - pending["started"]) * 1000),
                       "steps": pending.get("steps") or [], "partial": pending.get("partial") or ""}
                      if pending else None,
        "timeout_s":  0 if _backend_of(active_model) == "ollama" else SESSION_TIMEOUT,   # 0 = läuft nicht ab
        "power_ms":   _power_remaining_ms(),   # Keepalive-Countdown des Ollama-Hosts (None = unbekannt / kein Ablauf)
        "model":      active_model,
        "features":   {"backend": _backend_of(active_model), "ollama": _ollama_active(), "think": _think_enabled(),
                       "think_ok": _model_name(active_model) not in no_think_models,
                       "live": config["ollama"].get("live", "steps"),
                       "attach": (bool(config["ollama"]["tools"]) if _backend_of(active_model) == "ollama"
                                  else _claude_files_known())},
    }


def _chat_finish(job_id: str, session_id: str, elapsed_ms: int) -> None:
    """Ergebnis einer Anfrage in den Verlauf übernehmen (nur, wenn das Gespräch noch dasselbe ist)."""
    pending = chat_state["pending"]
    if not pending or pending["job_id"] != job_id:
        return
    chat_state["pending"] = None
    job = jobs.get(job_id) or {}
    if job.get("status") == "done" and job.get("response"):
        _chat_push({"role": "assistant", "text": job["response"],
                    "meta": {"session_id": session_id, "elapsed_ms": elapsed_ms,
                             "total_tokens": job.get("total_tokens"), **(job.get("meta") or {})}})
        if job.get("session_usage"):
            chat_state["usage"] = job["session_usage"]
    else:
        _chat_push({"role": "error", "text": job.get("error") or _t("empty_answer"),
                    **({"meta": job["error_meta"]} if job.get("error_meta") else {})})


def _get_or_create(session_id: Optional[str]) -> tuple[str, dict]:
    _cleanup()
    if session_id and session_id in sessions:
        sessions[session_id]["last_active"] = time.time()
        return session_id, sessions[session_id]
    new_id = session_id or str(uuid.uuid4())
    sessions[new_id] = {"claude_session_id": None, "last_active": time.time(), "pending_job_id": None,
                        "usage": _empty_usage()}
    return new_id, sessions[new_id]


# --- App ---

app = FastAPI(title="Chatbot Service", version=VERSION)


@app.on_event("startup")
async def _start_provisioning():
    # Arbeitsverzeichnis des Proxys einrichten (Skills, API-Client), bis es klappt — nur Profile mit "provision"
    if PROVISION_ENABLED:
        asyncio.create_task(_provision_loop())
    if ollama_switch.configured():
        asyncio.create_task(_heartbeat_loop())
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["POST", "GET", "PUT", "PATCH", "DELETE"],
    allow_headers=["*"],
)


def _check_auth(x_api_key: Optional[str]):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized")


def _remember_mcp_key(value: Optional[str]) -> None:
    """Schlüssel für den MCP-Server der App (Header X-Chat-Mcp-Key, von der App gesetzt). Nur im Speicher."""
    if MCP_PROFILE and not MCP_KEY_ENV and value and re.fullmatch(MCP_KEY_RE, value):
        mcp_state["key"] = value


# --- Schemas ---

class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = None
    app_url: Optional[str] = None   # Seite, aus der gechattet wird (Basis für {{app_url}}/{{api_url}})
    location: Optional[dict] = None     # Ollama: Standort des Browsers (nur mit Zustimmung; wird nie gespeichert oder geloggt)
    attachments: Optional[list] = None  # Ollama: zuvor per POST /api/chat/upload hochgeladene Dateien [{path, name, size}]
    context: Optional[dict] = None  # geöffnete Ansicht im Frontend: view, area, board, record{type,id,title}, tabs, note, details[], url


def _ctx_text(value, limit: int) -> str:
    # Frontend-Angaben sind Daten: Zeilenumbrüche, eckige Klammern und Steuerzeichen raus, Länge begrenzen
    text = re.sub(r"[\x00-\x1f\x7f\[\]]+", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


CTX_WORDS = {
    "de": {"head": "Ansicht", "area": "Bereich", "record": "Datensatz", "tabs": "Reiter", "note": "offene Notiz",
           "board": "Board", "fallback": "Datensatz", "url": "URL"},
    "en": {"head": "View", "area": "Area", "record": "Record", "tabs": "Tabs", "note": "open note",
           "board": "Board", "fallback": "record", "url": "URL"},
}


CTX_PREFIX_RE = re.compile(r"\A(\[(?:Ansicht|View): [^\]\n]*\])[ \t]*\n+")


def _context_line(ctx: Optional[dict]) -> str:
    """Eine Kopfzeile '[Ansicht: …]' / '[View: …]' aus dem vom Widget gemeldeten Kontext, leer ohne Kontext."""
    if not isinstance(ctx, dict):
        return ""
    w = CTX_WORDS[LANG]
    parts = []
    area = _ctx_text(ctx.get("area"), 60)
    view = _ctx_text(ctx.get("view"), 30)
    if area or view:
        hash_view = PROFILE.get("context_hash_routes", True)
        parts.append(f"{w['area']} {area or view}" + (f" (#/{view})" if hash_view and view and view != "dashboard" else ""))
    board = _ctx_text(ctx.get("board"), 64)
    if board:
        parts.append(f"{w['board']} {board}")
    rec = ctx.get("record") if isinstance(ctx.get("record"), dict) else None
    if rec and rec.get("id"):
        rtype = _ctx_text(rec.get("type"), 20)
        label = RECORD_LABELS.get(rtype, rtype or w["fallback"])
        rid = _ctx_text(rec.get("id"), 64)
        title = _ctx_text(rec.get("title"), 120)
        q = ("„", "“") if LANG == "de" else ("\"", "\"")
        parts.append(f"{w['record']} {label} {rid}" + (f" {q[0]}{title}{q[1]}" if title else ""))
    tabs = ctx.get("tabs") if isinstance(ctx.get("tabs"), list) else []
    tabs = [t for t in (_ctx_text(t, 40) for t in tabs[:3]) if t]
    if tabs:
        parts.append(f"{w['tabs']} " + " › ".join(tabs))
    note = _ctx_text(ctx.get("note"), 200)
    if note:
        parts.append(f"{w['note']} {note}")
    # Freie Zusatzangaben der App (z. B. Mail-Konto / Ordner / markierte UIDs), je ein Teil
    details = ctx.get("details") if isinstance(ctx.get("details"), list) else []
    parts.extend(d for d in (_ctx_text(d, 400) for d in details[:6]) if d)
    # URL der Seite bzw. des offenen Objekts (Deep Link mit dessen ID); nur http(s), ohne Leerzeichen
    # zu lange URLs ganz weglassen statt abschneiden (ein abgeschnittener Link führt ins Leere)
    url = _ctx_text(ctx.get("url"), 301)
    if len(url) <= 300 and re.match(r"https?://\S+$", url):
        parts.append(f"{w['url']} {url}")
    return f"[{w['head']}: {' · '.join(parts)}]" if parts else ""


class JobStarted(BaseModel):
    job_id: str
    session_id: str


class JobStatus(BaseModel):
    status: str             # "pending" | "done" | "error"
    response: Optional[str] = None
    error: Optional[str]    = None
    session_id: str
    created_at: float
    total_tokens: Optional[int] = None
    usage: Optional[dict] = None          # Verbrauch dieses Aufrufs
    session_usage: Optional[dict] = None  # Summe aller Aufrufe der Session


USAGE_KEYS = ("input", "cache_write", "cache_read", "output", "total", "cost_usd", "api_calls", "calls")


def _empty_usage() -> dict:
    return {k: 0 for k in USAGE_KEYS}


def _usage_breakdown(raw: dict | None, prev_cli_cost: float = 0) -> dict | None:
    """Verbrauch eines claude --print-Laufs (alle API-Anfragen des Laufs zusammen).
    Die Token-Werte gelten pro Lauf, total_cost_usd zählt bei --resume dagegen über die ganze
    Claude-Session weiter. Kosten des Laufs = Differenz zum vorherigen Stand (prev_cli_cost)."""
    if not raw or not raw.get("usage"):
        return None
    u = raw["usage"]
    out = {
        "input":       u.get("input_tokens", 0) or 0,
        "cache_write": u.get("cache_creation_input_tokens", 0) or 0,
        "cache_read":  u.get("cache_read_input_tokens", 0) or 0,
        "output":      u.get("output_tokens", 0) or 0,
        "cost_usd":    _run_cost(raw.get("total_cost_usd") or 0, prev_cli_cost),
        "api_calls":   raw.get("num_turns") or len(u.get("iterations") or []),
        "calls":       1,
    }
    out["total"] = out["input"] + out["cache_write"] + out["cache_read"] + out["output"]
    return out


def _run_cost(cli_cost: float, prev_cli_cost: float) -> float:
    # Kleiner als vorher: neue Claude-Session, der Zähler hat neu angefangen
    return round(cli_cost - prev_cli_cost if cli_cost >= prev_cli_cost else cli_cost, 6)


def _add_usage(total: dict, usage: dict) -> None:
    for k in USAGE_KEYS:
        total[k] = total.get(k, 0) + usage.get(k, 0)
    total["cost_usd"] = round(total["cost_usd"], 6)


def _calc_tokens(raw: dict | None) -> int | None:
    if not raw:
        return None
    usage = raw.get("usage") or {}
    total = sum(usage.get(k, 0) or 0 for k in (
        "input_tokens", "output_tokens",
        "cache_creation_input_tokens", "cache_read_input_tokens",
    ))
    return total if total > 0 else None


def _mcp_config(key: str, url: str) -> dict:
    """MCP-Konfiguration für den Proxy (--mcp-config), Schlüssel als Bearer-Header."""
    return {"mcpServers": {MCP_PROFILE.get("name") or "app": {
        "type": "http", "url": url, "headers": {"Authorization": f"Bearer {key}"}}}}


def _run_payload(prompt: str, claude_session_id: Optional[str], system_prompt: Optional[str], model: str,
                 workspace: Optional[str] = None) -> dict:
    """Body für POST /run des Proxys; mcp_config/tools nur bei Profilen, die sie brauchen."""
    payload = {
        "prompt": prompt,
        "claude_session_id": claude_session_id,
        "system_prompt": system_prompt,
        "model": model,
        "timeout": config["timeout"],
    }
    if PROFILE.get("tools") is not None:
        payload["tools"] = PROFILE["tools"]
    if PROFILE.get("isolated"):
        payload["isolated"] = True   # leeres Arbeitsverzeichnis statt CLAUDE_WORKDIR (Proxy)
    if _mcp_enabled():
        payload["mcp_config"] = _mcp_config(mcp_state["key"], _mcp_url())
    if workspace:
        payload["workspace"] = workspace   # Proxy: MCP-Server "chat_workspace" nur für dieses Verzeichnis
    return payload


def _claude_workspace() -> str:
    """Id des Arbeitsbereichs des aktuellen Gesprächs beim Claude-Proxy (beim ersten Bedarf erzeugt)."""
    if not chat_state["claude_workspace"]:
        chat_state["claude_workspace"] = uuid.uuid4().hex
    return chat_state["claude_workspace"]


def _attachments_line(attachments: Optional[list]) -> str:
    if not attachments:
        return ""
    files = ", ".join(_ctx_text(a["path"], 200) + (f" ({_ctx_text(a['name'], 120)})" if a.get("name") else "")
                      for a in attachments)
    return _t("attachments_line", files=files)


# --- Background task ---

async def _run_claude(job_id: str, message: str, session: dict, session_id: str, context_line: str = "",
                      attachments: Optional[list] = None):
    claude_session_id = session["claude_session_id"]
    model_snapshot = active_model
    log_entry: dict = {
        "job_id":          job_id,
        "session_id":      session_id,
        "ts":              time.time(),
        "model":           model_snapshot,
        "request_message": message,
        "request_context": context_line or None,
        "claude_session_id_in": claude_session_id,
        "has_system_prompt":    not bool(claude_session_id),
        "response":        None,
        "raw":             None,
        "error":           None,
        "elapsed_ms":      None,
    }
    logs.append(log_entry)
    if len(logs) > MAX_LOGS:
        logs.pop(0)

    t0 = time.time()
    timeout = config["timeout"]

    def fail(user_msg: str, log_msg: str) -> None:
        jobs[job_id]["status"] = "error"
        jobs[job_id]["error"]  = user_msg
        log_entry["error"]     = log_msg
        log_entry["elapsed_ms"] = round((time.time() - t0) * 1000)

    try:
        if MCP_PROFILE and not MCP_KEY_ENV and not mcp_state["key"]:
            fail(_t("mcp_key_missing"), "MCP key missing")
            return
        if MCP_PROFILE and not MCP_KEY_ENV and not _mcp_url():
            fail(_t("mcp_url_missing"), "MCP URL missing")
            return
        if _required_features():
            missing = _missing_features(await _proxy_features())
            if missing:
                fail(_t("proxy_outdated", missing=", ".join(missing), restart=PROXY_RESTART), "Proxy outdated")
                return
        # Arbeitsbereich (Uploads, MCP-Server chat_workspace), wenn der Proxy ihn kann; ein älterer Proxy läuft ohne
        try:
            workspace = _claude_workspace() if "workspace" in await _proxy_features() else None
        except httpx.HTTPError:
            workspace = None   # Proxy nicht erreichbar: /run unten meldet es
        head = "\n".join(x for x in (context_line, _attachments_line(attachments) if workspace else "") if x)
        payload = _run_payload(
            f"{head}\n\n{message}" if head else message, claude_session_id,
            await _render_system_prompt(session.get("app_url", "")) if not claude_session_id else None,
            model_snapshot, workspace)
        # Etwas Luft über dem Proxy-Timeout, damit dessen 504 mit Meldung ankommt
        async with _proxy_client(config["proxy"], timeout + 30) as client:
            r = await client.post("/run", json=payload)
            r.raise_for_status()
            data = r.json()
        session["claude_session_id"] = data.get("claude_session_id") or claude_session_id
        jobs[job_id]["status"]   = "done"
        jobs[job_id]["response"] = data.get("response", "").strip()
        total_tokens = _calc_tokens(data.get("raw"))
        jobs[job_id]["total_tokens"] = total_tokens
        raw = data.get("raw") or {}
        usage = _usage_breakdown(raw, session.get("cli_cost", 0) if claude_session_id else 0)
        if raw.get("total_cost_usd") is not None:
            session["cli_cost"] = raw["total_cost_usd"]
        if usage:
            session_usage = session.setdefault("usage", _empty_usage())
            _add_usage(session_usage, usage)
            jobs[job_id]["usage"] = usage
            jobs[job_id]["session_usage"] = dict(session_usage)
        log_entry["response"]    = data.get("response", "").strip()
        log_entry["raw"]         = data.get("raw")
        log_entry["cli_command"] = data.get("cli_command")   # vom Proxy maskiert (Prompt, MCP-Konfiguration)
        log_entry["total_tokens"] = total_tokens
        log_entry["elapsed_ms"]  = round((time.time() - t0) * 1000)
    except asyncio.CancelledError:
        fail(_t("cancelled"), "Abgebrochen" if LANG == "de" else "Cancelled")
        raise  # asyncio erwartet re-raise nach CancelledError
    except httpx.ConnectError:
        fail(_t("proxy_unreachable"), "Proxy nicht erreichbar" if LANG == "de" else "Proxy not reachable")
    except httpx.TimeoutException:
        fail(_t("timeout", s=timeout), "Timeout")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 504:
            fail(_t("timeout_settings", s=timeout, settings=SETTINGS_PATH), "Timeout")
            return
        fail(_t("proxy_error", detail=e.response.text[:200]), f"HTTP {e.response.status_code}")
    except Exception as e:
        fail(str(e), str(e))
    finally:
        session["pending_job_id"] = None
        _chat_finish(job_id, session_id, round((time.time() - t0) * 1000))


async def _run_ollama(job_id: str, message: str, session: dict, session_id: str, context_line: str = "",
                      attachments: Optional[list] = None, location: Optional[dict] = None):
    """Anfrage an den Ollama-Proxy (zustandslos: Verlauf + Systemprompt bei jedem Aufruf)."""
    ocfg = _ollama_cfg()
    model = active_model[len("ollama:"):] if active_model.startswith("ollama:") else active_model
    log_entry: dict = {"job_id": job_id, "session_id": session_id, "ts": time.time(), "backend": "ollama",
                       "model": model, "request_message": message, "request_context": context_line or None,
                       "response": None, "raw": None, "error": None, "elapsed_ms": None}
    logs.append(log_entry)
    if len(logs) > MAX_LOGS:
        logs.pop(0)
    t0 = time.time()
    timeout = ocfg["timeout"]

    def fail(user_msg: str, log_msg: str) -> None:
        jobs[job_id]["status"] = "error"
        jobs[job_id]["error"] = user_msg
        log_entry["error"] = log_msg
        log_entry["elapsed_ms"] = round((time.time() - t0) * 1000)

    try:
        if not _ollama_url():
            fail(_t("ollama_no_url"), "Ollama URL missing")
            return
        # Verlauf ohne die gerade gestellte Frage (sie geht als prompt mit)
        history = ollama_backend.build_history(chat_state["history"][:-1])
        first = next((e["text"] for e in chat_state["history"] if e.get("role") == "user"), message)
        payload = ollama_backend.run_payload(
            f"{context_line}\n\n{message}" if context_line else message,
            await _render_ollama_prompt(session.get("app_url", "")), model, history, ocfg,
            f"{PROFILE.get('app_name') or 'Chat'}: {first}", think=_think_enabled() and model not in no_think_models,
            session_id=(chat_state["ollama_session"] or {}).get("id"), attachments=attachments,
            location=location)
        log_entry["request"] = ollama_backend.loggable(payload)
        rec = ollama_backend.StepRecorder()
        last_bump = 0.0

        async def on_event(ev: dict) -> None:
            nonlocal last_bump
            if not rec.feed(ev):
                return
            pend = chat_state["pending"]
            if not pend or pend["job_id"] != job_id:
                return
            pend["steps"], pend["partial"] = rec.steps, rec.partial
            now = time.time()
            if now - last_bump >= 0.5:   # höchstens 2 Änderungen pro Sekunde an die Widgets
                last_bump = now
                chat_state["rev"] += 1

        try:
            data = await ollama_backend.run_stream(_ollama_client, _ollama_url(), payload, on_event)
        except ollama_backend.OllamaError as e:
            # Modell kann nicht denken: merken und einmal ohne Denkmodus wiederholen
            if not (payload.get("think") and e.kind == "http" and "think" in e.detail.lower()):
                raise
            no_think_models.add(model)
            payload["think"] = False
            rec = ollama_backend.StepRecorder()
            log_entry["request"] = ollama_backend.loggable(payload)
            data = await ollama_backend.run_stream(_ollama_client, _ollama_url(), payload, on_event)
        info = data.get("information") if isinstance(data.get("information"), dict) else (
            data.get("_information") if isinstance(data.get("_information"), dict) else {})
        text = ollama_backend.answer_text(data)
        meta = {k: info[k] for k in ("tokens_per_second", "request_not_finished", "unfinished_reason", "tool_calls")
                if info.get(k) is not None}
        meta["backend"] = "ollama"
        if isinstance(info.get("session"), dict) and info["session"].get("id"):
            chat_state["ollama_session"] = {"id": info["session"]["id"], "expires_at": info["session"].get("expires_at")}
            meta["session_expires_at"] = info["session"].get("expires_at")
        if info.get("images"):
            meta["images"] = info["images"]
        if rec.steps:
            meta["steps"] = rec.compact()
        if payload.get("think") and info.get("thinking"):
            meta["thinking"] = str(info["thinking"])[:THINKING_MAX_CHARS]
        tokens = (info.get("tokens") or {}).get("total")
        jobs[job_id].update(status="done", response=text, total_tokens=tokens or None, meta=meta)
        usage = ollama_backend.usage_of(info)
        if usage:
            session_usage = session.setdefault("usage", _empty_usage())
            _add_usage(session_usage, usage)
            jobs[job_id]["usage"] = usage
            jobs[job_id]["session_usage"] = dict(session_usage)
        log_entry.update(response=text, raw=info, total_tokens=tokens or None,
                         elapsed_ms=round((time.time() - t0) * 1000))
    except asyncio.CancelledError:
        fail(_t("cancelled"), "Abgebrochen" if LANG == "de" else "Cancelled")
        raise
    except ollama_backend.OllamaError as e:
        st = await _power_state(fresh=True) if e.kind in ("unreachable", "timeout") else None
        if st and not st["on"]:   # Host ausgeschaltet: Hinweis + Einschalten-Button im Widget
            jobs[job_id]["error_meta"] = {"power_off": True}
            fail(_t("ollama_power_off"), f"{e.kind}: power off")
        else:
            fail(_ollama_error_text(e, timeout), f"{e.kind}: {e.detail}")
    except Exception as e:
        fail(str(e), str(e))
    finally:
        session["pending_job_id"] = None
        _chat_finish(job_id, session_id, round((time.time() - t0) * 1000))


# --- Widget (ohne Auth: statische Dateien ohne Daten; die Apps binden sie same-origin ein) ---

_widget_cache: dict = {}   # name -> (mtime, size, body, etag)
WIDGET_FILES = {"widget.js": ("chat-widget.js", "text/javascript; charset=utf-8"),
                "widget.css": ("chat-widget.css", "text/css; charset=utf-8"),
                "settings.js": ("chat-settings.js", "text/javascript; charset=utf-8")}


def _widget_file(name: str):
    fname, ctype = WIDGET_FILES[name]
    path = WIDGET_DIR / fname
    st = path.stat()
    hit = _widget_cache.get(name)
    if not hit or hit[0] != st.st_mtime or hit[1] != st.st_size:
        body = path.read_bytes()
        hit = (st.st_mtime, st.st_size, body, '"' + hashlib.sha1(body).hexdigest()[:16] + '"')
        _widget_cache[name] = hit
    return hit[2], hit[3], ctype


@app.get("/api/chat/widget.js")
@app.get("/api/chat/widget.css")
@app.get("/api/chat/settings.js")
async def get_widget(request: Request, if_none_match: Optional[str] = Header(default=None)):
    name = request.url.path.rsplit("/", 1)[-1]
    try:
        body, etag, ctype = _widget_file(name)
    except OSError:
        raise HTTPException(status_code=404, detail="not found")
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if if_none_match and etag in [t.strip() for t in if_none_match.split(",")]:
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type=ctype, headers=headers)


# --- Routes ---

@app.get("/health")
def health():
    return {"status": "ok", "version": VERSION, "profile": PROFILE_NAME, "sessions": len(sessions), "jobs": len(jobs)}


@app.get("/api/chat/model")
async def get_model():
    return {"model": active_model}


class ModelRequest(BaseModel):
    model: str


@app.put("/api/chat/model")
async def set_model(req: ModelRequest):
    """Modell wählen: `sonnet`/`opus` (Claude) oder `ollama:<id>`. Ein Backendwechsel bei nicht leerem
    Verlauf wird abgelehnt (409): das Widget fragt nach und ruft zuerst POST /api/chat/reset."""
    global active_model
    if req.model.startswith("ollama:"):
        if not _ollama_active():
            raise HTTPException(status_code=400, detail=_t("ollama_off"))
        try:
            known = [m["id"] for m in await _ollama_models()]
        except ollama_backend.OllamaError as e:
            raise HTTPException(status_code=502, detail=_ollama_error_text(e, _ollama_cfg()["timeout"]))
        if req.model[len("ollama:"):] not in known:
            raise HTTPException(status_code=400, detail=_t("unknown_model", model=req.model))
    elif req.model not in ALLOWED_MODELS:
        raise HTTPException(status_code=400, detail=_t("unknown_model", model=req.model))
    elif not config.get("claude_enabled", True) and _ollama_active():
        raise HTTPException(status_code=400, detail=_t("claude_off"))
    if _backend_of(req.model) != _backend_of(active_model) and chat_state["history"]:
        raise HTTPException(status_code=409, detail=_t("backend_switch"))
    active_model = req.model
    return {"model": active_model}


_claude_diag: dict = {"t": 0.0, "res": None}   # letzte Claude-Diagnose für /api/chat/models


_image_diag: dict = {"t": 0.0, "url": None, "res": None}


async def _ollama_image_ok(fresh: bool = False) -> bool:
    """Läuft die Bildgenerierung des Ollama-Proxys (generate_image)? /health?deep=1 → image_generation.ok, 30 s gecacht.
    Das Tool bietet der Proxy jedem Modell mit Tool-Unterstützung an, solange es konfiguriert und erreichbar ist."""
    url, c = _ollama_url(), _image_diag
    if fresh or c["url"] != url or time.time() - c["t"] > 30:
        res = False
        try:
            ig = (await ollama_backend.fetch_health(_ollama_client, url)).get("image_generation")
            res = isinstance(ig, dict) and ig.get("ok") is True
        except ollama_backend.OllamaError:
            pass
        c.update(t=time.time(), url=url, res=res)
    return bool(c["res"])


@app.get("/api/chat/ollama/power")
async def get_ollama_power():
    if not ollama_switch.configured():
        return {"configured": False}
    try:
        st = await ollama_switch.get_state(_switch_client, fresh=True)
    except ollama_backend.OllamaError as e:
        return {"configured": True, "on": None, "error": _t("ollama_power_failed", detail=e.kind)}
    return {"configured": True, "on": st["on"], "shutdown_at": st["shutdown_at"]}


@app.post("/api/chat/ollama/power")
async def post_ollama_power():
    """Ollama-Host einschalten (nur auf Knopfdruck; die Keepalive-Dauer legt der Schalter fest)."""
    if not ollama_switch.configured():
        raise HTTPException(status_code=400, detail=_t("ollama_power_unset"))
    try:
        await ollama_switch.switch_on(_switch_client)
        st = await ollama_switch.get_state(_switch_client, fresh=True)
    except ollama_backend.OllamaError as e:
        raise HTTPException(status_code=502, detail=_t("ollama_power_failed", detail=e.kind))
    return {"configured": True, "on": st["on"]}


@app.get("/api/chat/models")
async def get_models(fresh: bool = False):
    """Alle Modelle beider Backends, je mit `available`. Ein ausgefallenes Backend bleibt (ausgegraut) in der Liste;
    `claude_error` / `ollama_error` nennen den Grund, `defaults` das Modell, auf das ein Wechsel zielt."""
    await _ensure_model()
    out = {"current": active_model, "models": [], "ollama": _ollama_active(), "ollama_error": None,
           "claude_error": None, "defaults": {}}
    claude_on = config.get("claude_enabled", True)
    if claude_on and _ollama_active():   # nur dann ist ein Ausfall von Claude kein Totalausfall
        now = time.time()
        if fresh or not _claude_diag["res"] or now - _claude_diag["t"] > 30:
            _claude_diag.update(t=now, res=await _diagnose_claude(config["proxy"], fresh))
        if _claude_diag["res"]["ok"] is False:
            out["claude_error"] = _claude_diag["res"].get("message") or _t("proxy_unreachable")
    models = out["models"]
    if claude_on:
        models.extend({"id": m, "backend": "claude", "label": m, "tools": True, "vision": True,
                       "available": not out["claude_error"]} for m in sorted(ALLOWED_MODELS))
        out["defaults"]["claude"] = CLAUDE_DEFAULT_MODEL if CLAUDE_DEFAULT_MODEL in ALLOWED_MODELS else sorted(ALLOWED_MODELS)[0]
    if _ollama_active():
        known, ok = [], True
        try:
            known = await _ollama_models(fresh)
        except ollama_backend.OllamaError as e:
            ok = False
            out["ollama_error"] = _ollama_error_text(e, _ollama_cfg()["timeout"])
            st = await _power_state() if e.kind in ("unreachable", "timeout") else None
            if st is not None:
                out["ollama_power"] = {"configured": True, "on": st["on"]}
                if not st["on"]:
                    out["ollama_error"] = _t("ollama_power_off")
            c = _models_cache   # zuletzt bekannte Liste, ausgegraut
            if c["models"] and c["url"] == _ollama_url():
                allowed = config["ollama"]["models_allowed"]
                known = [m for m in c["models"] if not allowed or m["id"] in allowed]
        images = ok and bool(known) and _ollama_cfg()["tools"] and await _ollama_image_ok(fresh)
        for m in known:
            models.append({"id": "ollama:" + m["id"], "backend": "ollama", "label": m["label"],
                           "tools": m["tools"], "vision": m["vision"], "available": ok,
                           "image": bool(images and m["tools"] is not False)})
        want = config["ollama"]["model"]
        if known:
            out["defaults"]["ollama"] = "ollama:" + next((m["id"] for m in known if m["id"] == want), known[0]["id"])
    return out


class ConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    claude_enabled: Optional[bool] = None
    proxy: Optional[str] = None
    timeout: Optional[int] = None
    mcp_url: Optional[str] = None
    ollama: Optional[dict] = None   # Teilfelder von config["ollama"]


def _config_out() -> dict:
    out = {**config, "default_proxy": CLAUDE_PROXY_SOCKET, "profile": PROFILE_NAME,
           "timeout_default": TIMEOUT_DEFAULT, "timeout_min": TIMEOUT_MIN, "timeout_max": TIMEOUT_MAX,
           "provision": PROVISION_ENABLED, "mcp": bool(MCP_PROFILE), "version": VERSION,
           # nur ob Schlüssel da sind, nie ihr Wert
           "ollama_default_url": OLLAMA_URL_DEFAULT, "ollama_key_set": bool(ollama_backend.proxy_key()),
           "ollama_mcp_key_set": bool(ollama_backend.mcp_key()), "ollama_available": bool(OLLAMA_PROMPT_TEMPLATE),
           "ollama_timeout_min": OLLAMA_TIMEOUT_MIN, "ollama_timeout_max": OLLAMA_TIMEOUT_MAX,
           "ollama_timeout_default": OLLAMA_TIMEOUT_DEFAULT, "ollama_rounds_default": OLLAMA_ROUNDS_DEFAULT,
           "ollama_rounds_min": OLLAMA_ROUNDS_MIN, "ollama_rounds_max": OLLAMA_ROUNDS_MAX,
           "ollama_effective": {k: _ollama_cfg()[k] for k in ("timeout", "max_tool_rounds")},
           "switch_configured": ollama_switch.configured()}
    if MCP_PROFILE:
        out["default_mcp_url"] = MCP_URL_DEFAULT
        out["mcp_key_env"] = MCP_KEY_ENV   # name of the env var only (help text in the settings), never the key
        # the app's .env names (compose maps them to CHATBOT_MCP_URL …), for the settings' (i) help; names only
        out["mcp_env"] = {k: (MCP_PROFILE.get("env") or {}).get(k) for k in ("url", "url_internal", "key")}
    return out


@app.get("/api/chat/config")
async def get_config():
    return _config_out()


def _apply_ollama_config(patch: dict) -> None:
    """Teilfelder in config["ollama"] übernehmen (alles validieren, bevor etwas gesetzt wird)."""
    new = dict(config["ollama"])
    if "url" in patch:
        new["url"] = _validate_ollama_url(str(patch["url"] or ""))
    for key, lo, hi, msg in (("timeout", OLLAMA_TIMEOUT_MIN, OLLAMA_TIMEOUT_MAX, "ollama_timeout_range"),
                             ("max_tool_rounds", OLLAMA_ROUNDS_MIN, OLLAMA_ROUNDS_MAX, "ollama_rounds_range")):
        if key in patch:
            if patch[key] in (None, "", 0):   # leer = Wert aus der .env
                new[key] = None
                continue
            try:
                v = int(patch[key])
            except (TypeError, ValueError):
                v = -1
            if not lo <= v <= hi:
                raise HTTPException(status_code=400, detail=_t(msg, min=lo, max=hi))
            new[key] = v
    for k in ("enabled", "tools", "skills", "think"):
        if k in patch:
            new[k] = bool(patch[k])
    if "live" in patch:
        if patch["live"] not in LIVE_MODES:
            raise HTTPException(status_code=400, detail=_t("ollama_live_mode", modes=", ".join(LIVE_MODES)))
        new["live"] = patch["live"]
    if "file_mode" in patch:
        new["file_mode"] = "directory" if patch["file_mode"] == "directory" else "session"
    if "model" in patch:
        new["model"] = str(patch["model"] or "").strip()[:100]
    if "models_allowed" in patch:
        lst = patch["models_allowed"]
        new["models_allowed"] = [str(m)[:100] for m in lst if m][:50] if isinstance(lst, list) else []
    config["ollama"] = new
    _models_cache["models"] = None
    global active_model
    if _backend_of(active_model) == "ollama" and not _ollama_active():
        active_model = "sonnet"   # Ollama aus: zurück zu Claude (der Verlauf bleibt, das Backend wechselt)


@app.put("/api/chat/config")
async def set_config(req: ConfigRequest, x_api_key: Optional[str] = Header(default=None)):
    global active_model
    _check_auth(x_api_key)
    before = (config.get("claude_enabled", True), dict(config["ollama"]), active_model)
    if req.proxy is not None:
        config["proxy"] = _validate_proxy(req.proxy)
    if req.mcp_url is not None and MCP_PROFILE:
        config["mcp_url"] = _validate_mcp_url(req.mcp_url)
    if req.enabled is not None:
        config["enabled"] = req.enabled
    if req.timeout is not None:
        if not TIMEOUT_MIN <= req.timeout <= TIMEOUT_MAX:
            raise HTTPException(status_code=400, detail=_t("timeout_range", min=TIMEOUT_MIN, max=TIMEOUT_MAX))
        config["timeout"] = req.timeout
    if req.claude_enabled is not None:
        config["claude_enabled"] = req.claude_enabled
    if req.ollama is not None:
        _apply_ollama_config(req.ollama)
    if not config.get("claude_enabled", True) and not _ollama_active():
        config["claude_enabled"], config["ollama"], active_model = before   # mindestens ein Backend bleibt aktiv
        raise HTTPException(status_code=400, detail=_t("one_backend"))
    await _ensure_model()
    _save_config()
    chat_state["rev"] += 1   # open widgets read features (think, live) with the next history poll
    if PROVISION_ENABLED and config["enabled"] and provision_state["proxy"] != config["proxy"]:
        provision_state["ok"] = False
        asyncio.create_task(_provision_once())
    return _config_out()


class ProxyTestRequest(BaseModel):
    proxy: Optional[str] = None
    claude_test: Optional[bool] = None   # Claude-Stufen auch bei abgeschaltetem Claude prüfen
    ollama_url: Optional[str] = None   # Ollama-Proxy mitprüfen (auch wenn noch nicht gespeichert)


@app.post("/api/chat/config/test")
async def test_proxy(req: ProxyTestRequest, x_api_key: Optional[str] = Header(default=None),
                     x_chat_mcp_key: Optional[str] = Header(default=None)):
    """Prüft den (angegebenen oder aktiven) Proxy samt Claude-CLI, immer frisch."""
    _check_auth(x_api_key)
    _remember_mcp_key(x_chat_mcp_key)
    proxy = _validate_proxy(req.proxy) if req.proxy is not None else config["proxy"]
    ollama_url = (_validate_ollama_url(req.ollama_url) or _ollama_url()) if req.ollama_url is not None else None
    return await _diagnose(proxy, fresh=True, ollama_url=ollama_url, proxy_test=req.proxy is not None and bool(req.claude_test))


@app.get("/api/chat/mcp-info")
async def mcp_info(x_chat_mcp_key: Optional[str] = Header(default=None)):
    """Per backend the MCP servers its model gets and the name of the access key (never the key):
    {claude: {servers: [{name, url, tools}], key_name, note?}, ollama: {servers: [{name, description, tools}],
    key_name, note? | error?} | null}."""
    _remember_mcp_key(x_chat_mcp_key)
    claude, ollama = await asyncio.gather(_claude_mcp_info(), _ollama_mcp_info())
    return {"claude": claude, "ollama": ollama}


@app.get("/api/chat/system-prompt")
async def get_system_prompt(app_url: Optional[str] = None, referer: Optional[str] = Header(default=None)):
    """System-Prompt für die erste Nachricht einer Session: Vorlage mit Platzhaltern (template),
    deren aktuelle Werte (values, App-URL aus ?app_url= bzw. Referer) und Länge nach dem Einsetzen."""
    values = await _current_values(_normalize_app_url(app_url) or _normalize_app_url(referer))
    prov = {k: provision_state[k] for k in ("ok", "result", "error")} if PROVISION_ENABLED else None
    return {"template": SYSTEM_PROMPT_TEMPLATE, "values": values, "provision": prov, "profile": PROFILE_NAME,
            "chars": len(_fill(SYSTEM_PROMPT_TEMPLATE, values)), "cache_ttl": PROMPT_CACHE_TTL}


@app.get("/api/chat/status")
async def chat_status(fresh: bool = False, x_chat_mcp_key: Optional[str] = Header(default=None)):
    """Diagnose für Chat-Widget und Einstellungen: Container (= diese Antwort), Proxy, Claude-CLI, MCP.
    Liefert je Stufe ok/detail/hint, damit die UI sagt, was zu tun ist."""
    _remember_mcp_key(x_chat_mcp_key)
    if not config.get("enabled", True):
        return {"enabled": False, "ok": False, "checks": []}
    return {"enabled": True, **await _diagnose(config["proxy"], fresh=fresh)}


# Hinweise: eine Zeile pro Schritt, Zeilen mit "- " sind Unterpunkte, Befehle in `Backticks`
# (das Frontend setzt sie als Code mit Kopier-Icon).
PROXY_RESTART = "`systemctl --user restart claude-proxy`"


def _proxy_down_hint(target: str, socket_missing: bool) -> str:
    if target.startswith(("http://", "https://")):
        return _t("http_down", target=target, restart=PROXY_RESTART) + "\n" + _t("proxy_log")
    if socket_missing:
        return _t("sock_down", restart=PROXY_RESTART, compose_dir=COMPOSE_DIR) + "\n" + _t("proxy_log")
    return _t("dead_socket", restart=PROXY_RESTART) + "\n" + _t("proxy_log")


def _claude_hint(code: Optional[str]) -> str:
    if code in ("bin_not_found", "bin_error", "workdir_missing", "not_logged_in", "timeout"):
        return _t("h_" + code, restart=PROXY_RESTART)
    return _t("h_default") + "\n" + _t("proxy_log")


async def _check_mcp() -> dict:
    """MCP-Stufe: tools/list gegen den MCP-Server der App (aus dem Container, CHATBOT_MCP_URL_INTERNAL)."""
    url = _mcp_url()
    check = {"key": "mcp", "label": _t("c_mcp")}
    if MCP_KEY_ENV and not (mcp_state["key"] and url):   # optional: nicht eingerichtet ist kein Fehler
        return {**check, "ok": None, "detail": _t("mcp_env_off", env=MCP_KEY_ENV)}
    if not url:
        return {**check, "ok": False, "detail": _t("mcp_url_missing"), "hint": _t("mcp_url_missing")}
    if not mcp_state["key"]:
        return {**check, "ok": None, "detail": _t("mcp_no_key")}
    if not MCP_URL_INTERNAL:
        return {**check, "ok": None, "detail": _t("mcp_no_internal", url=url)}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(MCP_URL_INTERNAL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                                  headers={"Authorization": f"Bearer {mcp_state['key']}",
                                           "Accept": "application/json, text/event-stream"})
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if not isinstance(data, dict):
            data = {}
        result = data.get("result")
        tools = result.get("tools") if isinstance(result, dict) else None
        if r.status_code == 200 and isinstance(tools, list):
            return {**check, "ok": True, "detail": _t("mcp_ok", n=len(tools), url=url)}
        err = data.get("error")   # JSON-RPC: {"message": …}; the app's REST errors (401/429): a string
        msg = err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else None
        detail = f"HTTP {r.status_code}" + (f": {msg}" if msg else "")
    except Exception as e:
        detail = str(e) or type(e).__name__
    return {**check, "ok": False, "detail": detail, "hint": _t("mcp_hint", url=url)}


async def _check_ollama(url: str, fresh: bool = False) -> list:
    checks = await _check_ollama_core(url, fresh)
    return checks + [await _check_power()] if ollama_switch.configured() else checks   # ohne Schalter keine Stufe


async def _check_power() -> dict:
    c = {"key": "ollama_power", "label": _t("c_ollama_power")}
    if not ollama_switch.configured():
        return {**c, "ok": None, "detail": _t("ollama_power_unset")}
    try:
        st = await ollama_switch.get_state(_switch_client, fresh=True)
    except ollama_backend.OllamaError as e:
        return {**c, "ok": None, "detail": _t("ollama_power_failed", detail=e.kind)}   # kein Ausfall von Ollama
    return {**c, "ok": True, "detail": _t("ollama_power_on" if st["on"] else "ollama_power_is_off")}


async def _check_ollama_core(url: str, fresh: bool = False) -> list:
    """Stufen ollama_proxy / ollama_model / ollama_mcp (GET /health?deep=1 des Ollama-Proxys)."""
    proxy_c = {"key": "ollama_proxy", "label": _t("c_ollama_proxy")}
    model_c = {"key": "ollama_model", "label": _t("c_ollama_model")}
    mcp_c = {"key": "ollama_mcp", "label": _t("c_ollama_mcp")}
    skipped = _t("not_checked_proxy")
    if not url:
        return [{**proxy_c, "ok": False, "detail": _t("ollama_no_url"), "hint": _t("ollama_hint")},
                {**model_c, "ok": None, "detail": skipped}, {**mcp_c, "ok": None, "detail": skipped}]
    try:
        info = await ollama_backend.fetch_health(_ollama_client, url)
    except ollama_backend.OllamaError as e:
        detail = _ollama_error_text(e, 40)
        hint = _t("ollama_hint")
        return [{**proxy_c, "ok": False, "detail": detail, "hint": hint},
                {**model_c, "ok": None, "detail": skipped}, {**mcp_c, "ok": None, "detail": skipped}]
    hint = ""
    if not ollama_backend.proxy_key():
        hint = _t("ollama_no_key")
    if url.startswith("http://") and not re.match(r"http://(localhost|127\.|\[::1\]|host\.docker\.internal)", url):
        hint = (hint + "\n" if hint else "") + _t("ollama_tls_hint", url=url)
    checks = [{**proxy_c, "ok": True, "detail": _t("ollama_proxy_ok", url=url), **({"hint": hint} if hint else {})}]
    ol = info.get("ollama")
    if not isinstance(ol, dict):   # ohne Schlüssel liefert der Proxy nur {"status": "ok"}
        checks.append({**model_c, "ok": False, "detail": _t("ollama_auth"), "hint": _t("ollama_hint")})
        checks.append({**mcp_c, "ok": None, "detail": skipped})
        return checks
    if ol.get("ok"):
        try:
            n = len(await _ollama_models(fresh=True))
        except ollama_backend.OllamaError:
            n = ol.get("models") or 0
        checks.append({**model_c, "ok": True, "detail": _t("ollama_model_ok", n=n, version=ol.get("version") or "?")})
    else:
        checks.append({**model_c, "ok": False, "detail": ol.get("message") or _t("ollama_model_bad"),
                       "hint": _t("ollama_hint")})
    mc = info.get("mcp")
    if not ollama_backend.mcp_key() and not info.get("mcp_key_configured"):
        checks.append({**mcp_c, "ok": None, "detail": _t("ollama_mcp_no_key")})
    elif isinstance(mc, dict) and mc.get("ok") is False:
        checks.append({**mcp_c, "ok": False, "detail": str(mc.get("message") or mc.get("error") or "?")[:200],
                       "hint": _t("ollama_hint")})
    else:
        checks.append({**mcp_c, "ok": True, "detail": _t("ollama_mcp_ok")})
    return checks


async def _diagnose(proxy: str, fresh: bool = False, ollama_url: Optional[str] = None, proxy_test: bool = False) -> dict:
    """Claude-Stufen plus (wenn Ollama aktiv bzw. eine URL zum Testen übergeben wurde) die Ollama-Stufen."""
    if config.get("claude_enabled", True) or proxy_test:
        result = await _diagnose_claude(proxy, fresh)
    else:   # Claude abgeschaltet: nur der Container, dann die Ollama-Stufen
        result = {"ok": True, "version": VERSION, "target": "", "message": "", "hint": "", "checks": [
            {"key": "container", "label": _t("c_container"), "ok": True, "detail": f"{_t('running')} (v{VERSION})"}]}
    url = ollama_url if ollama_url is not None else (_ollama_url() if config["ollama"]["enabled"] else None)
    if url is None:
        return result
    extra = await _check_ollama(url, fresh)
    bad = next((c for c in extra if c["ok"] is False), None)
    both = ollama_url is None and not proxy_test and config.get("claude_enabled", True)
    if both:   # beide Backends aktiv: fällt nur eines aus, bleibt der Chat benutzbar (der Ausfall wird als Hinweis gemeldet)
        claude_ok = result["ok"]
        ollama_ok = bad is None
        result["backends"] = {"claude": claude_ok, "ollama": ollama_ok}
        if claude_ok != ollama_ok:
            result["degraded"] = {"backend": "claude" if not claude_ok else "ollama",
                                  "message": result.get("message") if not claude_ok else _t("ollama_failed"),
                                  "hint": result.get("hint", "") if not claude_ok else bad.get("hint", "")}
            result.update(ok=True, message="", hint="")
            result["checks"].extend(extra)
            return result
    result["checks"].extend(extra)
    if bad and result["ok"]:
        result.update(ok=False, message=_t("ollama_failed"), hint=bad.get("hint", ""))
    return result


async def _diagnose_claude(proxy: str, fresh: bool = False) -> dict:
    """Stufen: container (immer ok, sonst käme keine Antwort), proxy, claude, bei MCP-Profilen mcp."""
    target = proxy or CLAUDE_PROXY_SOCKET
    checks = [{"key": "container", "label": _t("c_container"), "ok": True, "detail": f"{_t('running')} (v{VERSION})"}]

    def result(message: str = "", hint: str = "") -> dict:
        ok = all(c["ok"] is not False for c in checks)  # None = nicht prüfbar, kein Fehler
        return {"ok": ok, "version": VERSION, "target": target, "checks": checks,
                "message": "" if ok else message, "hint": "" if ok else hint}

    async def with_mcp(message: str = "", hint: str = "") -> dict:
        if MCP_PROFILE:
            mcp = await _check_mcp()
            checks.append(mcp)
            if mcp["ok"] is False and not message:
                message, hint = _t("mcp_failed"), mcp.get("hint", "")
        return result(message, hint)

    is_http = target.startswith(("http://", "https://"))
    uds = target[len("unix:"):] if target.startswith("unix:") else target
    socket_missing = not is_http and not os.path.exists(uds)

    info = None
    if socket_missing:
        detail = _t("socket_missing", path=uds)
    else:
        try:
            async with _proxy_client(proxy, 40) as client:
                r = await client.get("/health", params={"deep": "1", "fresh": "1" if fresh else "0"})
                if r.status_code == 404:
                    # Ältere proxy.py vergleicht den Pfad exakt ("/health") und kennt keine Query:
                    # einfache Abfrage, Claude gilt dann als "nicht prüfbar"
                    r = await client.get("/health")
            if r.status_code == 200:
                try:
                    info = r.json()
                except ValueError:
                    info = None
                detail = "" if isinstance(info, dict) else _t("invalid_answer", text=r.text[:200])
            else:
                detail = f"HTTP {r.status_code}: {r.text[:200]}"
        except httpx.ConnectError as e:
            detail = _t("no_connection", e=e)
        except httpx.TimeoutException:
            detail = _t("timeout_40")
        except Exception as e:
            detail = str(e)

    if not isinstance(info, dict):
        hint = _proxy_down_hint(target, socket_missing)
        checks.append({"key": "proxy", "label": _t("c_proxy"), "ok": False, "detail": detail, "hint": hint})
        checks.append({"key": "claude", "label": _t("c_claude"), "ok": None, "detail": _t("not_checked_proxy")})
        return await with_mcp(_t("proxy_down"), hint)

    missing = _missing_features(info.get("features")) if _required_features() else []
    if missing:
        msg = _t("proxy_outdated", missing=", ".join(missing), restart=PROXY_RESTART)
        hint = _t("claude_update_proxy", restart=PROXY_RESTART)
        checks.append({"key": "proxy", "label": _t("c_proxy"), "ok": False, "detail": msg, "hint": hint})
        checks.append({"key": "claude", "label": _t("c_claude"), "ok": None, "detail": _t("not_checked_proxy")})
        return await with_mcp(msg, hint)
    checks.append({"key": "proxy", "label": _t("c_proxy"), "ok": True, "detail": _t("reachable", target=target)})
    cl = info.get("claude")
    if not isinstance(cl, dict):
        # Proxy ohne Diagnose (alte proxy.py): Claude nicht prüfbar, gilt nicht als Fehler
        checks.append({"key": "claude", "label": _t("c_claude"), "ok": None, "detail": _t("claude_unverifiable"),
                       "hint": _t("claude_update_proxy", restart=PROXY_RESTART)})
        return await with_mcp()
    if cl.get("ok"):
        parts = [cl.get("version") or "claude"]
        if cl.get("logged_in"):
            parts.append(_t("logged_in", method=cl.get("auth_method") or "?"))
        elif cl.get("detail"):
            parts.append(cl["detail"])
        checks.append({"key": "claude", "label": _t("c_claude"), "ok": True, "detail": ", ".join(parts)})
        return await with_mcp()
    hint = _claude_hint(cl.get("error"))
    checks.append({"key": "claude", "label": _t("c_claude"), "ok": False, "detail": cl.get("detail") or cl.get("error"), "hint": hint})
    msg = _t("claude_not_logged_in") if cl.get("error") == "not_logged_in" else _t("claude_not_runnable")
    return await with_mcp(msg, hint)


@app.get("/api/chat/log")
async def get_log():
    return {"entries": logs}


@app.post("/api/chat/message", response_model=JobStarted)
async def chat(req: ChatRequest, x_api_key: Optional[str] = Header(default=None),
               referer: Optional[str] = Header(default=None),
               x_chat_mcp_key: Optional[str] = Header(default=None)):
    _check_auth(x_api_key)
    _remember_mcp_key(x_chat_mcp_key)
    if not config["enabled"]:
        raise HTTPException(status_code=503, detail=_t("disabled"))
    if not req.message.strip():
        raise HTTPException(status_code=400, detail=_t("message_required"))

    await _ensure_model()
    if _backend_of(active_model) == "ollama" and not _ollama_active():
        raise HTTPException(status_code=503, detail=_t("ollama_off"))
    if _backend_of(active_model) == "claude" and not config.get("claude_enabled", True):
        raise HTTPException(status_code=503, detail=_t("claude_off"))
    if chat_state["pending"]:
        raise HTTPException(status_code=409, detail=_t("busy"))

    # Abgelaufenes Gespräch: diese Nachricht beginnt ein neues (Verlauf leer, neue Session)
    # (Ollama-Gespräche laufen nicht ab: zustandslos, der Verlauf liegt im Dienst und im Session-Ordner)
    if (_backend_of(active_model) != "ollama" and chat_state["last_active"]
            and time.time() - chat_state["last_active"] > SESSION_TIMEOUT):
        _chat_reset()
    # Die Session des gemeinsamen Gesprächs gilt für alle Browser; eine neue entsteht erst mit der
    # ersten Nachricht (nach „Neu“ bzw. Ablauf ist session_id None)
    session_id, session = _get_or_create(chat_state["session_id"])
    if not session.get("app_url"):
        session["app_url"] = _normalize_app_url(req.app_url) or _normalize_app_url(referer)
    job_id = str(uuid.uuid4())
    chat_state["session_id"] = session_id
    chat_state["last_active"] = time.time()
    chat_state["pending"] = {"job_id": job_id, "started": time.time()}
    use_ollama = _backend_of(active_model) == "ollama"
    # Anhänge: Ollama → Session-Ordner des Ollama-Proxys; Claude → Arbeitsbereich des Claude-Proxys (nur mit einem)
    attachments = (ollama_backend.clean_attachments(req.attachments)
                   if use_ollama or chat_state["claude_workspace"] else [])
    # Anhänge im Verlaufseintrag: das Widget zeigt sie als Links unter der Frage (in allen Browsern)
    _chat_push({"role": "user", "text": req.message.strip(),
                **({"attachments": [{"path": a["path"], "name": a.get("name") or a["path"].rsplit("/", 1)[-1]}
                                    for a in attachments]} if attachments else {})})
    jobs[job_id] = {
        "status":       "pending",
        "response":     None,
        "error":        None,
        "session_id":   session_id,
        "created_at":   time.time(),
        "total_tokens": None,
    }
    session["pending_job_id"] = job_id
    if _backend_of(active_model) == "ollama":
        task = asyncio.create_task(_run_ollama(job_id, req.message.strip(), session, session_id,
                                               _context_line(req.context),
                                               attachments,
                                               ollama_backend.clean_location(req.location)))
    else:
        task = asyncio.create_task(_run_claude(job_id, req.message.strip(), session, session_id,
                                               _context_line(req.context), attachments))
    tasks[job_id] = task
    if use_ollama and ollama_switch.configured():   # Keepalive sofort verlängern, nicht erst im nächsten Intervall
        beat = asyncio.create_task(_heartbeat_safe())
        _bg_tasks.add(beat)
        beat.add_done_callback(_bg_tasks.discard)
    return JobStarted(job_id=job_id, session_id=session_id)


@app.get("/api/chat/job/{job_id}", response_model=JobStatus)
async def get_job(job_id: str, x_api_key: Optional[str] = Header(default=None)):
    _check_auth(x_api_key)
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=_t("job_not_found"))
    return JobStatus(**job)


@app.delete("/api/chat/job/{job_id}")
async def cancel_job(job_id: str, x_api_key: Optional[str] = Header(default=None)):
    _check_auth(x_api_key)
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=_t("job_not_found"))
    task = tasks.get(job_id)
    if task and not task.done():
        task.cancel()
    return {"cancelled": True}


@app.get("/api/chat/session/{session_id}/pending")
async def get_pending(session_id: str, x_api_key: Optional[str] = Header(default=None)):
    _check_auth(x_api_key)
    session = sessions.get(session_id)
    return {"job_id": session.get("pending_job_id") if session else None}


@app.delete("/api/chat/session/{session_id}")
def clear_session(session_id: str, x_api_key: Optional[str] = Header(default=None)):
    _check_auth(x_api_key)
    sessions.pop(session_id, None)
    if chat_state["session_id"] == session_id:
        _chat_reset()
    return {"cleared": True}


def _chat_reset() -> None:
    """Neues Gespräch („Neu“, Ablauf, Session gelöscht): Verlauf und Protokoll bleiben deckungsgleich,
    beide werden geleert."""
    pending = chat_state["pending"]
    if pending:
        task = tasks.get(pending["job_id"])
        if task and not task.done():
            task.cancel()
    if chat_state["session_id"]:
        sessions.pop(chat_state["session_id"], None)
    logs.clear()   # eine abgebrochene Anfrage schreibt danach nur noch in ihren (entfernten) Eintrag
    workspace = chat_state.get("claude_workspace")
    chat_state.update(session_id=None, history=[], pending=None, last_active=0.0, usage=None,
                      ollama_session=None, claude_workspace=None, rev=chat_state["rev"] + 1)
    if workspace:   # Uploads und Dateien des Gesprächs beim Claude-Proxy löschen (bei jedem Reset)
        try:
            t = asyncio.get_running_loop().create_task(_delete_claude_workspace(workspace))
        except RuntimeError:
            return   # kein Event-Loop (Tests): der Proxy räumt alte Arbeitsbereiche beim Start auf
        _bg_tasks.add(t)
        t.add_done_callback(_bg_tasks.discard)


async def _delete_claude_workspace(workspace: str) -> None:
    try:
        async with _proxy_client(config["proxy"], 10) as client:
            r = await client.delete("/workspace", params={"workspace": workspace})
            r.raise_for_status()
    except httpx.HTTPError as e:
        print(f"[chatbot] Arbeitsbereich {workspace} nicht gelöscht: {e}", flush=True)


UPLOAD_MAX = int(os.environ.get("CHATBOT_UPLOAD_MAX_BYTES", str(20 * 1024 * 1024)))


def _ollama_files_ready() -> None:
    if _backend_of(active_model) != "ollama" or not _ollama_active():
        raise HTTPException(status_code=400, detail=_t("ollama_off"))


def _claude_files_known() -> bool:
    """features.attach für Claude: der (zuletzt abgefragte) Proxy kann Arbeitsbereiche. Synchron aus dem Cache —
    GET /api/chat/history frischt ihn auf (_refresh_proxy_features)."""
    c = _features_cache
    return (config.get("claude_enabled", True) and c["proxy"] == config["proxy"]
            and "workspace" in (c["features"] or []))


async def _refresh_proxy_features() -> None:
    try:
        await _proxy_features()
    except httpx.HTTPError:
        _features_cache.update(ts=time.time(), proxy=config["proxy"], features=[])


async def _claude_files_ready() -> None:
    if not config.get("claude_enabled", True):
        raise HTTPException(status_code=400, detail=_t("claude_off"))
    try:
        feats = await _proxy_features()
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail=_t("proxy_unreachable"))
    if "workspace" not in feats:
        raise HTTPException(status_code=400, detail=_t("proxy_outdated", missing="workspace", restart=PROXY_RESTART))


def _proxy_error(e: Exception) -> HTTPException:
    if isinstance(e, httpx.HTTPStatusError):
        try:
            detail = e.response.json().get("error") or e.response.text[:200]
        except ValueError:
            detail = e.response.text[:200]
        status = e.response.status_code
        return HTTPException(status_code=status if status in (400, 404, 413) else 502, detail=detail)
    return HTTPException(status_code=502, detail=_t("proxy_unreachable"))


async def _claude_file(path: str, info: bool):
    """Datei des Claude-Arbeitsbereichs (Proxy GET /file); ohne Arbeitsbereich gibt es keine Datei."""
    await _claude_files_ready()
    try:
        clean = ollama_backend.clean_path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail=_t("file_path_invalid"))
    if not chat_state["claude_workspace"]:
        raise HTTPException(status_code=404, detail="not found")
    params = {"workspace": chat_state["claude_workspace"], "path": clean, **({"info": "1"} if info else {})}
    try:
        async with _proxy_client(config["proxy"], 60) as client:
            r = await client.get("/file", params=params)
            r.raise_for_status()
    except httpx.HTTPError as e:
        raise _proxy_error(e)
    return r


@app.get("/api/chat/file")
async def get_file(path: str, x_api_key: Optional[str] = Header(default=None)):
    """Workspace-Datei des Ollama-Gesprächs (Download/Vorschau); der Proxy prüft die Rechte des MCP-Schlüssels.
    Pfad relativ ohne `..`; Antwort immer als Anhang, nosniff, ohne Skripte."""
    _check_auth(x_api_key)
    if _backend_of(active_model) == "claude":
        r = await _claude_file(path, info=False)
        return _file_response(r)
    _ollama_files_ready()
    try:
        clean = ollama_backend.clean_path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail=_t("file_path_invalid"))
    try:
        r = await ollama_backend.fetch_file(_ollama_client, _ollama_url(), clean,
                                            (chat_state["ollama_session"] or {}).get("id"))
    except ollama_backend.OllamaError as e:
        raise HTTPException(status_code=404 if e.status == 404 else 502, detail=_ollama_error_text(e, 60))
    return _file_response(r)


def _file_response(r) -> Response:
    ctype = r.headers.get("content-type", "application/octet-stream")
    return Response(content=r.content, media_type=ctype, headers={
        "Content-Disposition": r.headers.get("content-disposition") or 'attachment; filename="file"',
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"})


@app.get("/api/chat/file/info")
async def get_file_info(path: str, x_api_key: Optional[str] = Header(default=None)):
    """Ob eine Workspace-Datei des Ollama-Gesprächs existiert (ohne Download): das Widget markiert Links auf fehlende
    Dateien. 404 = nicht vorhanden."""
    _check_auth(x_api_key)
    if _backend_of(active_model) == "claude":
        r = await _claude_file(path, info=True)
        return JSONResponse(r.json(), headers={"Cache-Control": "no-store"})
    _ollama_files_ready()
    try:
        clean = ollama_backend.clean_path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail=_t("file_path_invalid"))
    try:
        info = await ollama_backend.fetch_file_info(_ollama_client, _ollama_url(), clean,
                                                    (chat_state["ollama_session"] or {}).get("id"))
    except ollama_backend.OllamaError as e:
        raise HTTPException(status_code=404 if e.status == 404 else 502, detail=_ollama_error_text(e, 60))
    return JSONResponse(info, headers={"Cache-Control": "no-store"})


@app.post("/api/chat/upload")
async def upload_file(request: Request, name: str = "file", x_api_key: Optional[str] = Header(default=None)):
    """Datei (Rohbody) in den Session-Ordner des Gesprächs laden; die Antwort {path, name, size} gehört als
    `attachments` in die nächste Nachricht. Der Ordner entsteht hier, falls das Gespräch noch keinen hat."""
    _check_auth(x_api_key)
    claude = _backend_of(active_model) == "claude"
    if claude:
        await _claude_files_ready()
    else:
        _ollama_files_ready()
    if int(request.headers.get("content-length") or 0) > UPLOAD_MAX:
        raise HTTPException(status_code=413, detail=_t("upload_too_large", mb=UPLOAD_MAX // (1024 * 1024)))
    body = await request.body()
    if not body or len(body) > UPLOAD_MAX:
        raise HTTPException(status_code=413 if body else 400, detail=_t("upload_too_large", mb=UPLOAD_MAX // (1024 * 1024)))
    name = re.sub(r"[\x00-\x1f\x7f/\\]+", "_", name).strip()[:150] or "file"
    if claude:   # Arbeitsbereich des Gesprächs beim Claude-Proxy (entsteht hier, falls noch keiner da ist)
        try:
            async with _proxy_client(config["proxy"], 120) as client:
                r = await client.post("/upload", params={"workspace": _claude_workspace(), "name": name}, content=body)
                r.raise_for_status()
        except httpx.HTTPError as e:
            raise _proxy_error(e)
        return r.json()
    try:
        if config["ollama"].get("file_mode", "session") == "session" and not chat_state["ollama_session"]:
            chat_state["ollama_session"] = await ollama_backend.create_session(
                _ollama_client, _ollama_url(), f"{PROFILE.get('app_name') or 'Chat'}: {name}")
        return await ollama_backend.upload_file(_ollama_client, _ollama_url(), name, body,
                                                (chat_state["ollama_session"] or {}).get("id"))
    except ollama_backend.OllamaError as e:
        raise HTTPException(status_code=502, detail=e.detail if e.kind == "http" and e.detail else _ollama_error_text(e, 60))


def _sessions_ready() -> None:
    if not _ollama_active():
        raise HTTPException(status_code=400, detail=_t("ollama_off"))


def _session_id_ok(session_id: str) -> str:
    if not re.fullmatch(ollama_backend.SESSION_ID_RE, session_id):
        raise HTTPException(status_code=400, detail=_t("file_path_invalid"))
    return session_id


class SessionPatch(BaseModel):
    ttl_days: Optional[int] = None
    title: Optional[str] = None


async def _sessions(method: str, session_id: Optional[str] = None, body: Optional[dict] = None,
                    query: Optional[str] = None):
    try:
        return await ollama_backend.sessions_call(_ollama_client, _ollama_url(), method, session_id, body, query)
    except ollama_backend.OllamaError as e:
        raise HTTPException(status_code=404 if e.status == 404 else 502, detail=_ollama_error_text(e, 20))


@app.get("/api/chat/sessions")
async def list_sessions(q: str = "", x_api_key: Optional[str] = Header(default=None)):
    """Session-Ordner des Ollama-Schlüssels (Archiv für die Einstellungsseite); `current` = Ordner des Gesprächs.
    `?q=` durchsucht Titel und Gespräche (Suche im MCP-Server), Treffer mit `matches` (Snippets)."""
    _check_auth(x_api_key)
    _sessions_ready()
    data = await _sessions("GET", query=" ".join(q.split())[:200] or None)
    return {**(data if isinstance(data, dict) else {"sessions": data}),
            "current": (chat_state["ollama_session"] or {}).get("id")}


def _answer_text(a) -> str:
    return a if isinstance(a, str) else json.dumps(a, ensure_ascii=False, indent=2)


@app.post("/api/chat/sessions/{session_id}/load")
async def load_session(session_id: str, x_api_key: Optional[str] = Header(default=None)):
    """Frühere Session als aktuelles Gespräch laden: Verlauf aus dem Transcript des Archivs, die Session wird
    fortgesetzt (neue Nachrichten landen wieder in ihrem Ordner)."""
    _check_auth(x_api_key)
    _sessions_ready()
    if _backend_of(active_model) != "ollama":
        raise HTTPException(status_code=400, detail=_t("session_load_backend"))
    if chat_state["pending"]:
        raise HTTPException(status_code=409, detail=_t("busy"))
    data = await _sessions("GET", _session_id_ok(session_id))
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail=_t("empty_answer"))
    _chat_reset()
    for turn in data.get("transcript") or []:
        if not isinstance(turn, dict):
            continue
        ts = turn.get("ts") if isinstance(turn.get("ts"), (int, float)) else time.time()
        if isinstance(turn.get("prompt"), str):
            # Der Archiv-Prompt enthält die Kontextzeile ([Ansicht: …]); sie bleibt unsichtbar (`ctx`) und geht
            # bei weiteren Anfragen im Verlauf wieder mit (build_history)
            m = CTX_PREFIX_RE.match(turn["prompt"])
            entry = {"role": "user", "text": turn["prompt"][m.end():] if m else turn["prompt"], "ts": ts}
            if m:
                entry["ctx"] = m.group(1)
            chat_state["history"].append(entry)
        if turn.get("answer") not in (None, ""):
            meta = {"elapsed_ms": turn.get("duration_ms") or 0}
            if turn.get("tool_calls"):
                meta["tool_calls"] = turn["tool_calls"]
            if turn.get("request_not_finished"):
                meta["request_not_finished"] = True
            chat_state["history"].append({"role": "assistant", "text": _answer_text(turn["answer"]), "meta": meta, "ts": ts})
        elif turn.get("error"):
            chat_state["history"].append({"role": "error", "text": str(turn["error"]), "ts": ts})
        # Protokoll: so viel das Archiv hergibt (kein Payload, keine Tokens, kein Denken); `raw.restored` kennzeichnet es
        if isinstance(turn.get("prompt"), str):
            m = CTX_PREFIX_RE.match(turn["prompt"])
            raw = {"restored": "session archive"}
            for k in ("tool_calls", "request_not_finished", "attachments"):
                if turn.get(k):
                    raw[k] = turn[k]
            logs.append({"job_id": f"restored-{len(logs) + 1}", "session_id": session_id, "ts": ts, "backend": "ollama",
                         "model": str(turn.get("model") or "") or None,
                         "request_message": turn["prompt"][m.end():] if m else turn["prompt"],
                         "request_context": m.group(1) if m else None,
                         "response": _answer_text(turn["answer"]) if turn.get("answer") not in (None, "") else None,
                         "raw": raw, "error": str(turn["error"]) if turn.get("error") else None,
                         "elapsed_ms": turn.get("duration_ms") if isinstance(turn.get("duration_ms"), (int, float)) else None})
    del logs[:-MAX_LOGS]
    del chat_state["history"][:-CHAT_MAX_HISTORY]
    chat_state["ollama_session"] = {"id": session_id, "expires_at": data.get("expires_at")}
    chat_state["last_active"] = time.time()
    chat_state["rev"] += 1
    return _chat_out()


@app.patch("/api/chat/sessions/{session_id}")
async def patch_session(session_id: str, req: SessionPatch, x_api_key: Optional[str] = Header(default=None)):
    """Aufbewahrung verlängern (ttl_days) oder umbenennen (title)."""
    _check_auth(x_api_key)
    _sessions_ready()
    body = {k: v for k, v in req.dict().items() if v is not None}
    return await _sessions("PATCH", _session_id_ok(session_id), body)


@app.delete("/api/chat/sessions/{session_id}")
async def delete_session(session_id: str, x_api_key: Optional[str] = Header(default=None)):
    _check_auth(x_api_key)
    _sessions_ready()
    data = await _sessions("DELETE", _session_id_ok(session_id))
    cur = chat_state["ollama_session"]
    if cur and cur.get("id") == session_id:
        chat_state["ollama_session"] = None   # der nächste Lauf legt einen neuen Ordner an
    return data


@app.get("/api/chat/export")
async def export_chat(x_api_key: Optional[str] = Header(default=None)):
    """Gespräch als Markdown-Datei (Anfragen und Antworten, ohne Kontextzeilen und Schritte)."""
    _check_auth(x_api_key)
    names = {"user": "**Du**" if LANG == "de" else "**You**", "assistant": "**" + (PROFILE.get("app_name") or "Chat") + "**",
             "error": "_Fehler_" if LANG == "de" else "_Error_"}
    lines = [f"# {PROFILE.get('app_name') or 'Chat'}", ""]
    for e in chat_state["history"]:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("ts") or 0))
        lines += [f"{names.get(e.get('role'), e.get('role'))} · {when}", "", str(e.get("text") or ""), ""]
    stamp = time.strftime("%Y%m%d-%H%M")
    return Response(content="\n".join(lines), media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="chat-{stamp}.md"', "X-Content-Type-Options": "nosniff"})


@app.get("/api/chat/history")
async def get_history(rev: Optional[int] = None, x_api_key: Optional[str] = Header(default=None)):
    """Gemeinsamer Chatverlauf. Mit ?rev=N nur {rev, unchanged} solange sich nichts geändert hat."""
    _check_auth(x_api_key)
    _cleanup()
    c = _features_cache
    if (_backend_of(active_model) == "claude" and config.get("claude_enabled", True)
            and (c["proxy"] != config["proxy"] or time.time() - c["ts"] >= FEATURES_TTL)):
        before = _claude_files_known()
        await _refresh_proxy_features()   # features.attach (📎) folgt dem Proxy, höchstens einmal je Minute abgefragt
        if _claude_files_known() != before:
            chat_state["rev"] += 1
    if _backend_of(active_model) == "ollama" and ollama_switch.configured():
        await _power_state()   # Zustand höchstens alle 5 s lesen: Countdown auch nach Neustart / Reload ohne neue Nachricht
    if rev is not None and rev == chat_state["rev"]:
        return {"rev": rev, "unchanged": True, "power_ms": _power_remaining_ms()}
    return _chat_out()


@app.post("/api/chat/reset")
async def reset_chat(x_api_key: Optional[str] = Header(default=None)):
    """„Neu“: Verlauf leeren (bricht eine laufende Anfrage ab); die neue Session beginnt erst mit der ersten Nachricht."""
    _check_auth(x_api_key)
    _chat_reset()
    return _chat_out()


@app.delete("/api/chat/session")
async def delete_current_session(x_api_key: Optional[str] = Header(default=None)):
    """Aktuelle Session löschen (Widget-Header / Burger-Menü): erst den archivierten Ollama-Ordner des Gesprächs
    (falls vorhanden; schon weg = ok), dann wie „Neu“ Verlauf und Protokoll. Schlägt das Löschen im Archiv fehl,
    bleibt das Gespräch unverändert (kein halbes Löschen)."""
    _check_auth(x_api_key)
    cur = (chat_state["ollama_session"] or {}).get("id")
    if cur:
        _sessions_ready()
        try:
            await _sessions("DELETE", _session_id_ok(cur))
        except HTTPException as e:
            if e.status_code != 404:
                raise
    _chat_reset()
    return _chat_out()
