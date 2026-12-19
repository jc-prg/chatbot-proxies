# Ollama-Backend einrichten

Konzept und Hintergrund: `ollama-concept.md`. Hier nur die Schritte.

## 1. mcp.sicher (Host des Ollama-Proxys)
1. Pro App einen Zugangsschlüssel mit minimalen Rechten anlegen, z. B. `scripts/create-key.sh chatbot-kanban read_write chatbot/kanban`;
   im Admin Tools, URL-Allow-Liste und Dateimodus `session` eingrenzen. `read_write` braucht nur, wer Uploads / `write_file` will.
2. **Kanban als Upstream** (Tools `kanban__*`): im Admin „anderen MCP-Server“ eintragen: URL = Kanban-MCP
   (`…/api/mcp`), vom mcp.sicher-Host aus erreichbar; Header `Authorization: Bearer ${KANBAN_UPSTREAM_KEY}` mit einem
   Kanban-Zugangsschlüssel, der nur die nötigen Boards / Karten sehen darf. Danach dem App-Schlüssel
   `mcp_servers: [kanban]` geben. Der Kanban-Schlüssel, den die App an den Claude-Pfad schickt, spielt für Ollama keine Rolle.
3. Optional: neutralen Guard-Prompt über `GUARD_PROMPT_FILE` setzen.

## 2. Chatbot-Container der App (`.env` / compose)
| Variable | Bedeutung |
|---|---|
| `OLLAMA_PROXY_URL` | Standard-URL des Ollama-Proxys (`http(s)://host:8098`), in den Einstellungen überschreibbar |
| `OLLAMA_PROXY_KEY` | `PROXY_API_KEY` des Ollama-Proxys |
| `OLLAMA_MCP_KEY` | mcp.sicher-Schlüssel dieser App (aus Schritt 1) |
| `CHATBOT_UPLOAD_MAX_BYTES` | optional, Upload-Limit (Standard 20 MB; nginx `client_max_body_size` / Express-Limit der App anpassen) |

Schlüssel stehen nur in der Umgebung, nie in `chatbot-config.json`.

## 3. Aktivieren und prüfen
`PUT /api/chat/config` mit `{"ollama": {"enabled": true, "url": "…"}}` (die Einstellungsseite der App macht das),
dann `POST /api/chat/config/test` mit `{"ollama_url": "…"}`: Stufen *Ollama-Proxy*, *Ollama + Modell*, *mcp.sicher* müssen
grün sein. Danach erscheinen die Ollama-Modelle im Modell-Menü des Widgets (Klick auf das Modell-Label).

## 4. Weitere Endpunkte (für die Einstellungsseiten)
- `GET /api/chat/models` – Modelle beider Backends; `PUT /api/chat/model`, `PUT /api/chat/think`
- `GET /api/chat/sessions`, `PATCH /api/chat/sessions/{id}` (`ttl_days`, `title`), `DELETE /api/chat/sessions/{id}` – Session-Archiv
- `GET /api/chat/export` – Gespräch als Markdown
- Standort: das Widget schickt ihn nur, wenn der Nutzer im Modell-Menü „Standort teilen“ einschaltet (https/localhost);
  er geht als `location` an den Proxy und wird nicht gespeichert oder geloggt.
