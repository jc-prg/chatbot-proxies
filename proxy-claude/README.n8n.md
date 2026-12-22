# n8n-Claude-Proxy

HTTP-Proxy für n8n: ruft die lokale `claude`-CLI (Abo-Login) **ohne jeden Systemzugriff** auf und antwortet immer mit JSON.
Vorbild: der Claude-Proxy der CV-App. Dieser hier ist aber abgeschottet: keine Werkzeuge, kein MCP, kein CLAUDE.md, leeres Arbeitsverzeichnis.

## Installation

```bash
./install.sh            # systemd --user Service "n8n-claude-proxy", generiert den API-Key
loginctl enable-linger $USER   # optional: läuft auch ohne Login weiter
```
Konfiguration: `~/.config/n8n-claude-proxy/env` (siehe `env.example`). Der übergeordnete Systemprompt liegt in
`~/.config/n8n-claude-proxy/guard_prompt.md` (wird bei jeder Anfrage neu gelesen, also ohne Neustart änderbar).

Läuft n8n in Docker, erreicht es den Host über `http://host.docker.internal:8098` (Compose: `extra_hosts: ["host.docker.internal:host-gateway"]`)
oder über die Host-IP. Unter NixOS ggf. den Port in der Firewall öffnen (`networking.firewall.allowedTCPPorts = [ 8098 ];`
bzw. nur für die Docker-Bridge: `networking.firewall.interfaces."docker0".allowedTCPPorts`).

## API

`POST /run`. Header `X-API-Key: <PROXY_API_KEY>` (alternativ `Authorization: Bearer <key>`)

```json
{ "model": "claude-haiku-5-5", "systemprompt": "Du extrahierst Daten als JSON.", "prompt": "…" }
```
| Feld | Pflicht | Bedeutung |
|---|---|---|
| `prompt` | ja | individueller Prompt |
| `systemprompt` | nein | n8n-seitiger Systemprompt (dem serverseitigen Guard untergeordnet) |
| `model` | nein | sonst `CLAUDE_MODEL`; optional eingeschränkt durch `ALLOWED_MODELS` |
| `timeout` | nein | Sekunden, 30–900 |

Antwort (immer `application/json`):
- Claude liefert ein JSON-Objekt (auch in ```` ```json ````-Blöcken, mit Begleittext, trailing commas, Single-Quotes …): das reparierte Objekt
- Claude liefert ein JSON-Array: `{"data": […]}`
- sonst: `{"answer": "…"}`
- Fehler: `{"error": "…", "code": "…"}` mit HTTP 400/401/404/413/429/500/504

Erfolgreiche Antworten enthalten zusätzlich `information` (verwendet Claude den Key selbst, heißt er `_information`):
```json
"information": {
  "model": "claude-haiku-5-5", "models_used": ["claude-haiku-5-5"],
  "duration_ms": 2776, "claude_duration_ms": 1588, "api_duration_ms": 1438,
  "tokens": {"input": 2, "output": 46, "cache_creation": 567, "cache_read": 747, "total": 1362},
  "cost_usd": 0.00014407, "stop_reason": "end_turn"
}
```
`duration_ms` ist die Gesamtzeit im Proxy, `cost_usd` der Listenpreis-Gegenwert (beim Abo nicht tatsächlich abgerechnet).

`GET /health` liefert `{"status":"ok"}`, mit Key zusätzlich die Konfiguration, mit `?deep=1` den CLI-/Login-Check.
`GET /` liefert den Test-Client (`client.html`).

`GET /models` (mit Key) liefert die Modellliste. Quelle (`source`), in dieser Reihenfolge:
1. `allowed_models`: `ALLOWED_MODELS`, falls gesetzt
2. `api`: die Anthropic Models-API (`GET /v1/models`), falls `MODELS_API_KEY` gesetzt ist (1 h gecacht, `&fresh=1` lädt neu).
   Der Key dient nur dazu; claude selbst läuft weiter über den Abo-Login.
3. `config`: `MODELS` (auch als Rückfall, wenn die API nicht antwortet; dann stehen Meldung und Code in `api_error` / `api_error_code`)

Ist der Key abgelaufen, widerrufen oder ungültig (HTTP 401), liefert `/models` die `MODELS`-Liste mit
`api_error_code: "key_invalid_or_expired"` und einer Meldung, die die Abhilfe nennt (neuen Key in `env` eintragen, Dienst neu starten).
Weitere Codes: `key_permission_denied` (403), `rate_limited`, `api_unavailable`, `api_unreachable`. Der Status steht auch in
`GET /health` unter `models_api`; der Test-Client zeigt die Meldung rot unter dem Dropdown, das Journal einmal als WARNING.
```json
{"default": "claude-sonnet-5-5", "restricted": false, "source": "api",
 "models": [{"id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5", "default": false,
             "available": true, "checked_at": 1796371234.5}, …]}
```
`GET /models/check?model=<id>` (mit Key) prüft genau ein Modell per Mini-Anfrage an Claude:
`{"id": "claude-haiku-5-5", "available": true, "checked_at": …}` bzw. `"available": false` mit `error`.
Der Test-Client nutzt das für die Texteingabe: Kann er die Liste nicht laden (oder ist „Andere Modell-ID …“ gewählt),
zeigt er statt des Dropdowns ein Textfeld, vorbelegt mit `DEFAULT_MODEL` (oben im Skript von `client.html`, Standard
`claude-sonnet-5-5`), und daneben „Verfügbarkeit prüfen“.

Mit `?check=1` auf `/models` schickt der Proxy je Modell eine Mini-Anfrage an Claude und merkt sich das Ergebnis `MODEL_CHECK_TTL` Sekunden
(`&fresh=1` prüft neu). `available` ist `null`, solange nicht geprüft wurde.

## n8n: HTTP-Request-Node
- Method `POST`, URL `http://host.docker.internal:8098/run`
- Authentication: *Generic Credential Type → Header Auth*, Name `X-API-Key`, Value = Key
- Body: JSON, z.B. `{"systemprompt": "...", "prompt": "{{ $json.text }}"}`
- Timeout in den Node-Optionen ≥ `CLAUDE_TIMEOUT` setzen

Arrays kommen als `data` zurück; für ein Item je Eintrag danach eine *Split Out*-Node auf `data` setzen.

## Absicherung
- Guard-Systemprompt zuerst, n8n-Systemprompt abgegrenzt in `<n8n_systemprompt>`, Erinnerung am Ende (`--system-prompt` ersetzt den Claude-Code-Standardprompt)
- `--tools ""` + `--disallowedTools …`, kein `--dangerously-skip-permissions`, `--strict-mcp-config`, `--safe-mode`,
  `--disable-slash-commands`, `--no-session-persistence`
- leeres Arbeitsverzeichnis, reduzierte Umgebung (der API-Key wird nicht an claude vererbt), Prompt über stdin
- Concurrency-Limit (`MAX_CONCURRENT`, sonst 429), Body-Limit (`MAX_BODY_BYTES`)

## Tests
```bash
python3 -m unittest -v test_proxy          # ohne Claude-Aufruf
PROXY_API_KEY=test-key-123456 PROXY_PORT=18098 python3 proxy.py   # lokal, dann http://localhost:18098/
```
