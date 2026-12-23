# Konzept: Ollama-Proxy (mit MCP-Server) als zweites Backend des Chatbots

## Ausgangslage

Der Chatbot spricht heute nur mit dem lokalen Claude-Proxy (Unix-Socket → `claude --print`). Auf einem anderen
Server im LAN läuft der Ollama-Proxy aus dem Ollama-Proxy-Projekt (Port 8098, `POST /run`, Tool-Loop über den
MCP-Server: Workspace, Web, Code-Sandbox, Skills, Bildgenerierung, Vision, Session-Ordner, Streaming).
Sein Testclient (`proxy/static/client.html`) zeigt, was dieser Proxy kann. Das Ziel: Der Chatbot kann zusätzlich
Ollama nutzen, und wenn Ollama aktiv ist, zeigt das Widget den größeren Funktionsumfang. Vorbild ist der
Testclient, aber im Look des Widgets und an das gemeinsame Gespräch angepasst.

**Entschieden:** (1) Beide Backends sind gleichzeitig konfiguriert, die Auswahl erfolgt im Widget über die
Modellwahl; ein Backendwechsel startet ein neues Gespräch. (2) App-Daten (Kanban) erreicht Ollama über einen
**Upstream-MCP-Server im MCP-Server** (Tools `kanban__*`); am Ollama-Proxy ändert sich dafür nichts.

Stand: 2026-12-19 – Phase 1 (Basis) im Chatbot-Repo umgesetzt: `service/backends/ollama.py` (Client, Verlauf,
Payload), Config `ollama`, `/api/chat/models`, Modellwechsel mit Backend-Prüfung, Diagnose-Stufen,
`system_prompt.ollama.md`, Modell-Menü im Widget. Abweichung: `backends/claude.py` wurde nicht herausgezogen (der
Claude-Pfad bleibt unverändert in `main.py`, `_run_ollama` steht daneben). Offen aus Phase 1: Einstellungsseiten in
CV-App und Kanban (andere Repos). Phase 2 (Live) ebenfalls umgesetzt: NDJSON-Stream → `pending.steps`/`partial`,
Zeitleiste, Denkmodus, Unfinished-Box, Erneut/Fortsetzen. Phase 3 (Dateien) umgesetzt: `rich_output`, SVG als
`<img>`, Workspace-Links mit `/api/chat/file`, Session-Ordner je Gespräch, Uploads (`/api/chat/upload`),
Bildvorschau und Overlay. Phase 4 umgesetzt: Standort, Session-Archiv-API, Markdown-Export, Einrichtungsanleitung
(`ollama-setup.md`, inkl. Kanban-Upstream). Das Archiv hat im Widget keine Oberfläche (Einstellungsseiten der Apps).

---

## 1. Unterschiede Claude-Proxy ↔ Ollama-Proxy (und was daraus folgt)

| Thema | Claude-Proxy (heute) | Ollama-Proxy / Testclient | Integration |
|---|---|---|---|
| Transport | Unix-Socket oder http, ohne Auth | http(s) im LAN, `X-API-Key: PROXY_API_KEY` | Neuer Client in `service/`, Schlüssel nur aus env `OLLAMA_PROXY_KEY` (nie in config.json, nie zum Browser) |
| Gesprächszustand | serverseitig in Claude (`claude_session_id` → `--resume`), System-Prompt nur beim 1. Aufruf | zustandslos: Client sendet `history` (max. 100 Nachr./200k Zeichen) + `systemprompt` **bei jedem** Aufruf | Service baut `history` aus `chat_state.history` (user/assistant, Fehler weglassen) und hängt wie der Testclient `[Tools used in this turn: …]` an Assistant-Einträge an (aus `information.tool_calls`) |
| Zugriffskontrolle | System-Prompt + `--tools ""` + MCP-Key der App | Guard-Prompt des Proxys + **Rechte des MCP-Zugangsschlüssels** | Pro App ein eigener MCP-Schlüssel (env `OLLAMA_MCP_KEY`, per `mcp_key` gesendet) mit minimalen Rechten |
| App-Daten | Kanban-MCP per `mcp_config` pro Anfrage (Kanban: dynamischer Key, CV-App: `KANBAN_MCP_KEY`) | nur der MCP-Server; Fremdserver als Upstream (`<server>__<tool>`) mit gespeicherten Zugangsdaten | Kanban im MCP-Server-Admin als Upstream mit eigenem, eingeschränktem Kanban-Schlüssel eintragen und dem App-Schlüssel das Recht `mcp_servers` geben. Der per Header gesendete Kanban-Key spielt für Ollama keine Rolle. |
| CV-App-Daten | Shell + `api_client.py` + KI-Skills im Workdir (`provision`) | keine Shell. Skills kommen aus `.claude/skills` im Key-Root auf dem MCP-Server-Host (für Datei-Tools gesperrt, nicht per `write_file` provisionierbar) | Für Ollama vorerst **kein** Zugriff auf die CV-App-REST-API (es gibt dafür keinen MCP-Server). Kandidat für später: ein CV-App-MCP-Server, dann als Upstream. Skills bei Bedarf manuell bzw. per Skript auf dem MCP-Server-Host ablegen. |
| System-Prompt | `profiles/<app>/system_prompt.md` (CV-App: Shell, Workdir, api_client) | Guard-Prompt hat Vorrang, der eigene Prompt landet in `<n8n_systemprompt>` | Je Profil eine zweite Datei `system_prompt.ollama.md` (ohne Shell-/Workdir-Anweisungen, mit App-URL, Kontextzeile und Kanban-Tools) |
| Modelle | `sonnet`/`opus` (fest, `ALLOWED_MODELS`) | `GET /models` mit `tools`/`vision`-Flags, `ALLOWED_MODELS` am Proxy | Service liefert eine gemeinsame Modellliste `[{id, backend, label, tools, vision}]`; Ollama-Modelle ohne Tool-Support ausblenden oder markieren |
| Laufzeit | `timeout` 90–600 s | 30–900 s für den ganzen Tool-Loop; `MAX_CONCURRENT` (Standard 1) → 429 `busy` (geteilt mit n8n!) | Timeout je Backend; 429 als eigene Meldung „Ollama ist gerade belegt“ |
| Fortschritt | keiner (Polling auf Ergebnis) | NDJSON-Stream: `start`/`call`/`thinking`/`content`/`tool_call`/`tool_result`/`note`/`final`/`error`; Verbindungsabbruch = Abbruch | Service liest den Stream und legt Schritte in `chat_state.pending.steps` ab; die Widgets bekommen sie über das bestehende `rev`-Polling (siehe 3.2) |
| Ergebnis | `response` + `raw.usage` + Kosten | `answer` (oder JSON) + `information` (Tokens, Zeiten, tool_calls, thinking, request_not_finished, images, session, link_check) | Ollama-Ergebnis auf `meta` des Verlaufseintrags abbilden: Tokens in/out, Token/s, Tool-Aufrufe, unfinished, Bilder, Session. Kosten entfallen. |
| Abbruch | Task-Cancel → httpx schließt | Stream-Abbruch gibt den Ollama-Slot frei | gleiches Muster (`cancel_job` / `_chat_reset`) |
| Diagnose | Stufen container/proxy/claude/mcp | `GET /health?deep=1` (Ollama + MCP), `/models/check`, `/mcp/tools` | Stufen für Ollama: container / ollama-proxy / ollama+modell / MCP-Server (Tools, Dateimodi, Skills) |
| Dateien/Bilder | keine | `rich_output`: SVG-Blöcke, `[name](workspace:pfad)`-Links, `GET /file`, `POST /upload`, `attachments`, Vision, `generate_image` | Der Service reicht `/file` und `/upload` durch (die Schlüssel bleiben im Service); das Widget rendert SVG sicher als `<img>`, Workspace-Links werden zu Download-Chips mit Vorschau |
| Ablage | keine | Session-Ordner (`file_mode: session`, TTL 1–30 Tage, Transcript, Archiv) | **Ein Session-Ordner je gemeinsamem Gespräch**; „Neu“ startet einen neuen Ordner |

Wichtig: Der Ollama-Proxy darf an seiner `/run`-API nur optionale Felder ergänzen (Regel im Ollama-Proxy-Projekt). Das
Konzept braucht **keine** Proxy-Änderung. Optional und nur kosmetisch: Den Guard-Prompt neutral formulieren
(„automated interface“ statt „n8n workflow“), z. B. über `GUARD_PROMPT_FILE` des Proxys.

---

## 2. Architektur

```
Browser (Widget) → App (/api/chat/*, Login der App) → Chatbot-Service ─┬─ Unix-Socket → Claude-Proxy → claude --print
                                                                        └─ http(s) LAN  → Ollama-Proxy :8098 ─┬→ Ollama
                                                                           X-API-Key, mcp_key                  └→ MCP-Server ─┬→ Workspace/Web/Code
                                                                                                                                   └→ Upstream kanban__*
```

### 2.1 Backend-Abstraktion im Service
`service/main.py` (1262 Zeilen) bekommt kein zweites Backend inline. Stattdessen:

- `service/backends/claude.py`: der heutige Aufruf (`_run_payload`, `/run`, `_usage_breakdown`, Feature-Check)
  wird unverändert herausgezogen.
- `service/backends/ollama.py`: Client (`base_url`, `X-API-Key`, Timeout), `run_stream(payload) -> async
  iterator[event]`, `models()`, `health(deep)`, `file(path, session)`, `upload(name, body, session)`,
  `system_prompt(payload)` (→ `POST /system-prompt`), `build_history(chat_history)`, `usage(information)`.
- Gemeinsame Schnittstelle: `async run(job, prompt, session, on_event) -> Result{text, meta, usage, error}`.
  `_run_claude()` wird zu `_run_job()` und wählt anhand des Modells das Backend.
- Profile bekommen `backends`: `{"claude": {...heutige Felder...}, "ollama": {"system_prompt":
  "system_prompt.ollama.md", "tools": true, "skills": true, "file_mode": "session"}}`. Fehlt `ollama`, bleibt
  alles wie heute (Rückwärtskompatibilität).

### 2.2 Gesprächsmodell
- `chat_state` bekommt `backend` und, bei Ollama, `ollama_session` (`{id, expires_at}` aus `information.session`
  bzw. aus dem `start`-Event). Bei Claude gilt weiter `claude_session_id`.
- Modellwechsel innerhalb desselben Backends ändert nur das Modell. Bei Claude wie heute, bei Ollama ohne Bruch
  (der Verlauf wird ohnehin mitgeschickt). Ein **Backendwechsel** bei nicht leerem Verlauf fragt im Widget nach
  (Dialog im Panel, `askConfirm()`) und ruft dann `_chat_reset()` auf.
- Verlauf → `history`: die letzten N Einträge innerhalb der Proxy-Limits (100 Nachrichten / 200k Zeichen, älteste
  zuerst kürzen), ohne die Kontextzeile früherer Fragen, mit Tool-Notizzeile. Die Kontextzeile `[Ansicht: …]` geht
  wie heute nur vor den aktuellen `prompt`.
- `CHAT_MAX_HISTORY = 80` bleibt; das Proxy-Limit von 100 wird damit nie erreicht.

### 2.3 `/run`-Payload (Ollama)
```json
{ "prompt": "[Ansicht: …]\n\n<Frage>", "systemprompt": "<system_prompt.ollama.md gefüllt>",
  "model": "qwen4:35b-a3b", "history": [...], "stream": true, "timeout": 300,
  "tools": true, "skills": true, "rich_output": true, "mark_unfinished": true,
  "think": false, "temperature": null, "mcp_key": "<OLLAMA_MCP_KEY>",
  "file_mode": "session", "session_id": "<falls vorhanden>", "session_title": "<App>: <erste Frage>",
  "attachments": [...], "location": {...} }
```
`mcp_key` stammt nur aus env. Er wird nie geloggt und erscheint nicht in `/api/chat/log`: Das Log speichert den
Payload ohne `mcp_key` und `location`.

### 2.4 Sicherheit
- Neue env-Variablen je App-Container: `OLLAMA_PROXY_URL` (Default, per Einstellung überschreibbar),
  `OLLAMA_PROXY_KEY`, `OLLAMA_MCP_KEY`. Schlüssel nur im Speicher und im Header; `/api/chat/config` meldet nur
  `key_set: true/false`.
- Datei-Endpunkte des Service (`GET /api/chat/file`, `GET /api/chat/file/info` — nur ob die Datei existiert, das
  Widget zeigt Links auf fehlende Dateien rot und durchgestrichen —, `POST /api/chat/upload`) laufen hinter dem App-Login, prüfen
  den Pfad (relativ, kein `..`) und leiten mit Content-Disposition `attachment` + `nosniff` weiter, wie der Proxy
  selbst. Die eigentliche Rechteprüfung leistet der MCP-Key.
- SVG wird nur als `<img src="data:image/svg+xml…">` angezeigt (keine Skripte, keine externen Loads), so wie im
  Testclient.
- Transport im LAN: Der Proxy-Key reist im Header. Empfehlung: TLS-Reverse-Proxy (vorhanden: `../proxy.sicher`)
  oder ein privates Netz; der Diagnosehinweis nennt das, wenn die URL `http://` und nicht lokal ist.
- Die Rechte des MCP-Schlüssels sind die eigentliche Grenze (Prompt-Injection). Empfehlung je App:
  Kanban-Schlüssel mit `read_write` in eigenem `subdir`, Web-Tools mit Allow-Liste nach Bedarf, `run_code` ohne
  Netz/Workspace-Grant, `mcp_servers` nur mit dem eingeschränkten Kanban-Upstream.

---

## 3. Funktionsumfang bei Ollama (Vorbild Testclient → Widget)

### 3.1 Übernahme-Matrix
| Testclient-Funktion | Widget | Bemerkung |
|---|---|---|
| Modellliste mit tools/vision | **ja** | Dropdown statt sonnet/opus-Toggle (Gruppen „Claude“ / „Ollama (Server)“) |
| Live-Ansicht Schritte / nur Denken / aus | **ja** | Zeitleiste kompakt und eingeklappt, pro Browser wählbar |
| Thinking (`think`) | **ja** | Schalter, Denkblöcke zum Aufklappen |
| Unfinished-Warnung + „Offenes fertigstellen“ | **ja** | Gelbe Box unter der Antwort, Button sendet die Folgefrage |
| SVG-Bilder | **ja** | sicher als `<img>`, Klick → Overlay |
| Workspace-Links → Download + Bildvorschau | **ja** | über `/api/chat/file` |
| Bilder generiert / angesehen | **ja** | Thumbnails unter der Antwort |
| Dateien anhängen (Upload, Drag&Drop) | **ja** | Büroklammer im Eingabefeld, nur wenn `write_file` erlaubt ist |
| Session-Ordner | **ja (automatisch)** | ein Ordner je Gespräch, Ablauf im Info-Tooltip |
| Session-Archiv (öffnen/verlängern/löschen) | später | eher Einstellungsseite als Widget |
| Standort teilen | optional | nur im sicheren Kontext (https/localhost), pro Browser, Standard aus |
| Retry / Proceed bei Abbruch | **ja** | Fehlereintrag mit „Erneut“ / „Fortsetzen“ |
| Temperatur | Einstellungsseite | im Widget zu selten gebraucht |
| Max. Tool-Runden, Tools-/Skill-Listen | Einstellungsseite | Admin-Sache |
| System-Prompt-Ansicht | Einstellungsseite | vorhanden; bei Ollama der komplette Prompt über `POST /system-prompt` (inkl. Guard/Tools/Skills) |
| Markdown-/Protokoll-Export | später | Download-Icon im Header (optional) |
| Roh-JSON-Baum | nein | Protokoll-Ansicht (`/api/chat/log`) reicht |
| Test-Sessions, Schlüsselfelder | nein | Schlüssel liegen serverseitig |

### 3.2 Live-Schritte im gemeinsamen Gespräch
- Der Service konsumiert den NDJSON-Stream und schreibt verdichtet in `chat_state.pending`: `steps: [{call, kind:
  thinking|content|tool, name?, args_short?, ok?, ms?, excerpt?(≤300)}]` und `partial` (Antworttext im Aufbau).
  Jede Änderung erhöht `rev`, gedrosselt auf höchstens 2 pro Sekunde.
- Die Widgets pollen weiter `GET /api/chat/history?rev=N` (läuft bereits alle 2 s bei laufender Anfrage). So
  sehen alle Browser denselben Fortschritt, und die App-Proxies (nginx, Express) brauchen kein SSE bzw. keine
  Pufferung abzuschalten. Später ließe sich auf 1 s verkürzen; SSE bleibt eine mögliche Ausbaustufe.
- Mit dem Ende des Laufs landen die Schritte (ohne Excerpts) in `meta.steps` des Assistant-Eintrags, damit die
  Zeitleiste nach dem Neuladen eingeklappt verfügbar bleibt.
- Der `ping` erneuert nur den Zeitstempel „zuletzt aktiv“. Der Slow-Request-Hinweis (120 s) wird bei Ollama
  erst nach 20 s Stille angezeigt, wie im Testclient.

### 3.3 Widget-Anpassungen (`widget/chat-widget.js`, `.css`)
- `features` aus `/api/chat/history` bzw. `/api/chat/config` (`{backend, models, think, attachments, location,
  rich_output}`) schaltet die Elemente ein. Bei Claude sieht alles aus wie heute.
- Neue Renderer: `renderSteps()`, `renderSvgBlocks()`, `workspaceLinks()` (Chip + Vorschau, Klick → Overlay),
  `renderUnfinished()`. Alles mit `--chat-*`-Tokens, damit die Kanban-Skins greifen.
- `extractModelHint()` (`CMD_HINT_MODEL_CHANGE`) gilt bei Ollama nicht, weil der Guard-Prompt solche Zeilen
  nicht kennt.
- Neue Strings in `STRINGS` (de/en), neue Service-Texte in `TEXTS` (de/en), wie es die Regel verlangt.

---

## 4. Einstellungen: was wo angeboten wird

### 4.1 Einstellungsseite der App (Admin, gespeichert im Service: `data/chatbot-config.json`)
CV-App: `Einstellungen › Zugangsdaten › Chat-Bot` (`cvapp/frontend/src/js/views/assets.js`), Kanban:
`Settings › Chat bot` (`kanban/app/frontend/chatbot-host.js`). Die Seite bekommt zwei Unterabschnitte:

**Claude (lokal)**: wie heute (aktiv, Proxy-Socket/URL, Timeout, Verbindung testen, System-Prompt).

**Ollama (Server)**
- aktiv (ja/nein); nur wenn aktiv, erscheinen Ollama-Modelle im Widget
- Proxy-URL (`http(s)://host:8098`) + „Verbindung testen“ (Stufen Proxy / Ollama + Modell / MCP-Server)
- Schlüsselstatus (nur Anzeige): Proxy-Key gesetzt, MCP-Key gesetzt (Quelle env)
- Standardmodell (Dropdown aus `/models`, markiert tools/vision) und optional eine Auswahl, welche Modelle das
  Widget anbietet
- Timeout (30–900 s), max. Tool-Runden (≤ Proxy-Maximum, Anzeige aus `/health`)
- Tools an/aus, Skills an/aus (+ optional Liste), Temperatur (Presets wie im Testclient)
- Ablage: „Session-Ordner je Gespräch“ / „Verzeichnis des Schlüssels“ (nur die vom Key erlaubten Modi, aus
  `/mcp/tools`) + Aufbewahrung (Key-Standard oder 1–30 Tage)
- System-Prompt-Ansicht: der komplette Prompt über `POST /system-prompt`
- später: Session-Archiv (Liste mit öffnen/verlängern/löschen)

Gespeichert wird in `config.ollama = {enabled, url, model, models_allowed, timeout, max_tool_rounds, tools,
skills, temperature, file_mode, session_ttl_days}`. Schlüssel werden dort nie abgelegt.

### 4.2 Im Widget (alle Nutzer, wirkt auf das gemeinsame Gespräch)
- Modell-Dropdown (ersetzt den Klick-Toggle; Wechsel des Backends mit Rückfrage → neues Gespräch). Global
  gespeichert wie heute `active_model`.
- Denken an/aus (nur Ollama, nur wenn das Modell es kann), global wie das Modell.
- Dateien anhängen (pro Nachricht).

### 4.3 Im Widget pro Browser (`<prefix>_ui`, localStorage)
- Live-Ansicht: Schritte / nur Denken / aus
- Standort teilen (Standard aus, nur im sicheren Kontext)
- Zeitleiste standardmäßig auf- oder zugeklappt
- (bestehend) Schriftgröße, Seite, Dock

Platzierung: ein kleines ⚙-Menü im Panel-Header, analog zum Rechtsklick-Menü der Schriftgröße, mit den
Einträgen aus 4.2 (außer Anhängen) und 4.3. Das Modell-Label bleibt als Kurzanzeige und öffnet das Dropdown.

---

## 5. Einrichtung auf der MCP-Server-Seite (ohne Code-Änderung)
1. Pro App einen Zugangsschlüssel anlegen (`scripts/create-key.sh chatbot-kanban read_write chatbot/kanban`), Rechte
   im Admin eingrenzen (Tools, URL-Allow-Liste, Dateimodus `session`, ggf. Skills).
2. Kanban als „anderen MCP-Server“ eintragen: URL = Kanban-MCP vom MCP-Server-Host aus erreichbar, Header
   `Authorization: Bearer ${KANBAN_UPSTREAM_KEY}` (Kanban-Schlüssel nur für die benötigten Boards/Karten).
   Danach dem App-Schlüssel `mcp_servers: [kanban]` geben.
3. `CORS_ORIGINS` bleibt leer, weil der Service serverseitig zugreift.
4. Optional einen neutralen Guard-Prompt über `GUARD_PROMPT_FILE` setzen.

---

## 6. Umsetzungsphasen (jeweils mit Tests, getrennt freigeben)
1. **Basis**: Backend-Abstraktion (`service/backends/`), Ollama ohne Stream: history, systemprompt,
   Modellliste, Diagnose-Stufen, Config `ollama`, Einstellungsseite (beide Apps), Modell-Dropdown im Widget,
   `system_prompt.ollama.md` für beide Profile.
2. **Live**: Stream-Verarbeitung, `pending.steps`/`partial`, Zeitleiste, Thinking, Unfinished + Fertigstellen,
   Retry/Proceed.
3. **Dateien**: `rich_output`, SVG, Workspace-Links mit `/api/chat/file`, Session-Ordner je Gespräch, Uploads
   (`/api/chat/upload`; Body-Limit der App-Proxies anpassen: CV-App nginx `client_max_body_size`, Kanban Express),
   Bildvorschau und Overlay.
4. **Extras**: Kanban-Upstream dokumentieren und testen, Standort, Session-Archiv, Export.

## 7. Betroffene Dateien
- `service/main.py`: Routing auf Backends, Config `ollama`, `_diagnose`, `_chat_out` (features, pending.steps),
  neue Routen `/api/chat/models`, `/api/chat/file`, `/api/chat/upload`
- `service/backends/{claude,ollama}.py` (neu), `service/profiles/*/profile.json` (`backends`),
  `service/profiles/*/system_prompt.ollama.md` (neu)
- `widget/chat-widget.js`, `widget/chat-widget.css`
- Apps: `cvapp/frontend/src/js/views/assets.js` (+ `api.js`), `kanban/app/frontend/chatbot-host.js` + Theme
  `app/frontend/styles/chatbot.css`; docker-compose/.env der Apps (`OLLAMA_*`)
- Tests: `service/tests/test_ollama_backend.py` (neu: history-Aufbau, Payload ohne Key im Log, Stream →
  steps, Fehler 401/429/502, Datei-Proxy-Pfadprüfung), bestehende Tests müssen grün bleiben
- Doku: dieses Konzept fortschreiben, `CLAUDE.md` (Architektur-Abschnitt)

## 8. Verifikation (für die Umsetzung)
- Unit-Tests im Docker-Befehl aus `CLAUDE.md`. Den Ollama-Proxy mit `httpx.MockTransport` simulieren, inklusive
  NDJSON-Stream.
- End-to-End: Ollama-Proxy im LAN, `POST /api/chat/config/test` → alle Stufen grün; Gespräch in Kanban
  mit Ollama-Modell (`kanban__*`-Tool sichtbar in der Zeitleiste), Bild generieren → Vorschau + Download,
  Upload eines Bildes an ein Vision-Modell, Backendwechsel → Rückfrage + neues Gespräch, Abbruch per ESC gibt
  den Slot frei (zweite Anfrage bekommt kein 429).
