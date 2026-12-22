# Konzept: Chatbot-Integration (Claude Code Headless)

## Kernherausforderungen & Lösungen

### 1. NixOS-Binary nicht in Docker nutzbar
`/run/current-system/sw/bin/claude` ist ein NixOS-spezifisches Binary mit Store-Closure — es lässt sich nicht in einen Container mounten.

**Lösung: Host-Proxy-Pattern** — Ein Python-HTTP-Server läuft als `systemd --user`-Service auf dem Host und ruft Claude direkt auf. Der Docker-Container kommuniziert mit ihm.

### 2. Docker-Container kann Host-Port nicht erreichen (NixOS-Firewall)
`host.docker.internal` und TCP auf Port 8099 werden von der NixOS-Firewall geblockt — auch nach `extra_hosts: host-gateway`.

**Lösung: Unix-Socket statt TCP** — Der Proxy erstellt eine Socket-Datei (`/tmp/claude-proxy.sock`), die per Docker-Volume in den Container gemountet wird. Keine Netzwerkverbindung, keine Firewall-Probleme.

### 3. Claude-Flag `--headless` existiert nicht
Die installierte Claude-Version kennt `--headless` nicht.

**Lösung:** `claude --print --dangerously-skip-permissions "<prompt>"` — `--print` aktiviert den nicht-interaktiven Modus.

---

## Architektur

```
Browser
  │
  ▼  Chat-Widget (JS Overlay, unten rechts)
Frontend (nginx :3030)
  │
  ▼  POST /api/chat/message  [X-Api-Key: nginx-internal via nginx]
Chatbot-Service (Docker :8001)
  │  – Session-Verwaltung (In-Memory, TTL-basiert)
  │  – Prompt-Aufbau (System-Prompt + Verlauf + neue Nachricht)
  ▼  httpx via Unix-Socket
/tmp/claude-proxy.sock  ← Volume-Mount ──────────────┐
                                                       │ (Host-Dateisystem)
Claude-Proxy (Host, systemd --user Service)  ──────────┘
  │
  ▼  subprocess
claude --print --dangerously-skip-permissions "<prompt>"
  │  cwd: /mnt/Daten/Daten/Christoph/Karriere/Lebenslauf
  ▼
Dateisystem (Baukasten/, Bewerbungen/ …)
  +  REST-API Backend (:8000) bei Bedarf
```

---

## Komponenten

### 1. Claude-Proxy (Host-seitig)
`claude-proxy/proxy.py`, läuft als `systemd --user`-Service.

- Lauscht auf Unix-Socket `/tmp/claude-proxy.sock` (permissions `0o666`)
- Nimmt `POST /run` mit `{ "prompt": "..." }` entgegen
- Führt `claude --print --dangerously-skip-permissions "<prompt>"` aus (cwd = Lebenslauf-Verzeichnis)
- Gibt `{ "response": "..." }` zurück
- `GET /health` für Statusprüfung
- Installation via `claude-proxy/install.sh` → kopiert nach `~/.config/claude-proxy/`

### 2. Chatbot-Service (Docker-Container)
`chatbot/main.py` — FastAPI, Port 8001.

- API-Key-Prüfung via `X-Api-Key` Header (nginx injiziert `nginx-internal` automatisch)
- Session-Map im Speicher: `session_id → messages[]` mit TTL
- Prompt-Aufbau: `system_prompt.md` + akkumulierter Verlauf + neue Nachricht
- Verbindet zum Proxy via `httpx.AsyncHTTPTransport(uds="/tmp/claude-proxy.sock")`
- Socket-Datei per Docker-Volume gemountet

### 3. Chat-Widget (Frontend)
`frontend/src/js/chat-widget.js` — eingebunden in alle 5 HTML-Seiten.

- Chat-Bubble unten rechts (Navy `#1B3A5C`)
- `POST /api/chat/message` — über nginx-Proxy, kein direkter Auth-Header nötig
- `session_id` aus `sessionStorage` (bleibt für Browser-Sitzung erhalten, danach neu)
- "Neu"-Button setzt Session zurück

---

## Konfiguration

### `claude-proxy/env` (auf dem Host: `~/.config/claude-proxy/env`)
```env
CLAUDE_BIN=/run/current-system/sw/bin/claude
CLAUDE_PROXY_SOCKET=/tmp/claude-proxy.sock
CLAUDE_WORKDIR=/mnt/Daten/Daten/Christoph/Karriere/Lebenslauf
CLAUDE_TIMEOUT=120
```

### `.env` (docker-compose)
```env
CHATBOT_PORT=8001
CHATBOT_API_KEY=nginx-internal
CLAUDE_PROXY_SOCKET=/tmp/claude-proxy.sock
SESSION_TIMEOUT_MINUTES=30
```

### nginx: API-Key-Injection
```nginx
location /api/chat/ {
    proxy_pass http://chatbot:8001/api/chat/;
    proxy_set_header X-Api-Key "nginx-internal";
    proxy_read_timeout 150s;
}
```
→ Frontend-Widget sendet keine Auth-Header; nginx ergänzt sie intern.

---

## Dateien

```
CV-App/
├── chatbot/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py            # FastAPI: /api/chat/message, Session-Mgmt
│   └── system_prompt.md   # Kontext & Regeln für Claude
├── claude-proxy/
│   ├── proxy.py           # Unix-Socket HTTP-Server auf dem Host
│   ├── claude-proxy.service  # systemd --user service
│   ├── env.example        # Vorlage für ~/.config/claude-proxy/env
│   └── install.sh         # Installations-Script
└── frontend/src/js/
    └── chat-widget.js     # Chat-Overlay, eingebunden in alle HTML-Seiten
```

---

## Setup (Einmalig)

```bash
# 1. Claude-Proxy auf dem Host installieren
bash CV-App/claude-proxy/install.sh

# Prüfen:
curl --unix-socket /tmp/claude-proxy.sock http://proxy/health

# 2. App starten
cd CV-App
docker-compose up --build
```
