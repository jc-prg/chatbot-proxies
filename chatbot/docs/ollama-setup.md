# Ollama-Backend einrichten

Konzept und Hintergrund: `ollama-concept.md`. Hier nur die Schritte.

## 1. MCP-Server (Host des Ollama-Proxys)
1. Pro App einen Zugangsschlüssel mit minimalen Rechten anlegen, z. B. `scripts/create-key.sh chatbot-kanban read_write chatbot/kanban`;
   im Admin Tools, URL-Allow-Liste und Dateimodus `session` eingrenzen. `read_write` braucht nur, wer Uploads / `write_file` will.
2. **Kanban als Upstream** (Tools `kanban__*`): im Admin „anderen MCP-Server“ eintragen: URL = Kanban-MCP
   (`…/api/mcp`), vom MCP-Server-Host aus erreichbar; Header `Authorization: Bearer ${KANBAN_UPSTREAM_KEY}` mit einem
   Kanban-Zugangsschlüssel, der nur die nötigen Boards / Karten sehen darf. Danach dem App-Schlüssel
   `mcp_servers: [kanban]` geben. Der Kanban-Schlüssel, den die App an den Claude-Pfad schickt, spielt für Ollama keine Rolle.
3. Optional: neutralen Guard-Prompt über `GUARD_PROMPT_FILE` setzen.

## 2. Chatbot-Container der App (`.env` / compose)
| Variable | Bedeutung |
|---|---|
| `OLLAMA_PROXY_URL` | Standard-URL des Ollama-Proxys (`http(s)://host:8098`), in den Einstellungen überschreibbar |
| `OLLAMA_PROXY_KEY` | `PROXY_API_KEY` des Ollama-Proxys |
| `OLLAMA_MCP_KEY` | MCP-Schlüssel dieser App (aus Schritt 1) |
| `OLLAMA_TIMEOUT` | optional, Timeout in Sekunden für die ganze Anfrage inkl. Tool-Runden (30–900, Standard 300) |
| `OLLAMA_MAX_TOOL_ROUNDS` | optional, Tool-Budget: maximale Tool-Runden je Anfrage (1–100; leer = Standard des Proxys, der es auf sein eigenes `MAX_TOOL_ROUNDS` begrenzt) |
| `OLLAMA_SWITCH_URL` | optional, Basis-URL des Stromschalters des Ollama-Hosts (Webhooks `POST …/keepalive` = einschalten, `GET …` = Zustand, `POST …/heartbeat`) |
| `OLLAMA_SWITCH_KEY` | Schlüssel des Schalters, geht nur im Header `X-API-Key` hinaus |
| `OLLAMA_SWITCH_HEARTBEAT` / `OLLAMA_SWITCH_IDLE` | optional: Heartbeat-Intervall (Standard 60 s) / so lange nach der letzten Chat-Nutzung weiter Heartbeats (Standard 600 s) |
| `CHATBOT_UPLOAD_MAX_BYTES` | optional, Upload-Limit (Standard 20 MB; nginx `client_max_body_size` / Express-Limit der App anpassen) |

Schlüssel stehen nur in der Umgebung, nie in `chatbot-config.json`. `OLLAMA_TIMEOUT` und `OLLAMA_MAX_TOOL_ROUNDS` sind Standardwerte: ein in den Einstellungen gesetzter Wert (`ollama.timeout` / `ollama.max_tool_rounds`) hat Vorrang, leer lassen heißt „Wert aus der .env“. `GET /api/chat/config` zeigt die wirksamen Werte in `ollama_effective`.

## 3. Aktivieren und prüfen
`PUT /api/chat/config` mit `{"ollama": {"enabled": true, "url": "…"}}` (die Einstellungsseite der App macht das),
dann `POST /api/chat/config/test` mit `{"ollama_url": "…"}`: Stufen *Ollama-Proxy*, *Ollama + Modell*, *Ollama-MCP-Server* müssen
grün sein. Danach erscheinen die Ollama-Modelle im Modell-Menü des Widgets (Klick auf das Modell-Label).

**Stromschalter**: Der Dienst schaltet nie von selbst ein. Ist Ollama aus, zeigt der Fehler im Chat einen Knopf „Einschalten“, das Modellmenü „Ollama starten“ (`GET/POST /api/chat/ollama/power`). Solange Ollama das aktive Backend ist und der Chat benutzt wird, sendet ein Hintergrundtask Heartbeats; danach läuft die Keepalive-Zeit des Schalters ab.

## 4. Weitere Endpunkte (für die Einstellungsseiten)
- `GET /api/chat/models` – Modelle beider Backends; `PUT /api/chat/model`; Denkmodus = Einstellung `ollama.think`
- `GET /api/chat/sessions`, `PATCH /api/chat/sessions/{id}` (`ttl_days`, `title`), `DELETE /api/chat/sessions/{id}` – Session-Archiv
- `GET /api/chat/export` – Gespräch als Markdown
- Standort: das Widget schickt ihn nur, wenn der Nutzer im Modell-Menü „Standort teilen“ einschaltet (https/localhost);
  er geht als `location` an den Proxy und wird nicht gespeichert oder geloggt.
