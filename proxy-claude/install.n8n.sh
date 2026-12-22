#!/usr/bin/env bash
# Installiert den n8n-Claude-Proxy als systemd --user Service
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$HOME/.config/n8n-claude-proxy"
WORK_DIR="$HOME/.local/share/n8n-claude-proxy/work"
SYSTEMD_DIR="$HOME/.config/systemd/user"
UNIT=n8n-claude-proxy.service

echo "Installiere n8n-Claude-Proxy..."
mkdir -p "$CONFIG_DIR" "$WORK_DIR" "$SYSTEMD_DIR"

cp "$SCRIPT_DIR/proxy.py" "$CONFIG_DIR/proxy.py"
chmod +x "$CONFIG_DIR/proxy.py"
cp "$SCRIPT_DIR/client.html" "$CONFIG_DIR/client.html"
if [ ! -f "$CONFIG_DIR/guard_prompt.md" ]; then
    cp "$SCRIPT_DIR/guard_prompt.md" "$CONFIG_DIR/guard_prompt.md"
else
    echo "-> $CONFIG_DIR/guard_prompt.md existiert bereits, wird nicht überschrieben"
fi

PYTHON_BIN="$(command -v python3)"
CLAUDE_BIN="$(command -v claude || echo /run/current-system/sw/bin/claude)"

if [ ! -f "$CONFIG_DIR/env" ]; then
    KEY="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(32))')"
    sed -e "s|^CLAUDE_BIN=.*|CLAUDE_BIN=$CLAUDE_BIN|" \
        -e "s|^PROXY_API_KEY=.*|PROXY_API_KEY=$KEY|" \
        -e "s|^CLAUDE_WORKDIR=.*|CLAUDE_WORKDIR=$WORK_DIR|" \
        -e "s|^GUARD_PROMPT_FILE=.*|GUARD_PROMPT_FILE=$CONFIG_DIR/guard_prompt.md|" \
        -e "s|^CLIENT_FILE=.*|CLIENT_FILE=$CONFIG_DIR/client.html|" \
        "$SCRIPT_DIR/env.example" > "$CONFIG_DIR/env"
    chmod 600 "$CONFIG_DIR/env"
    echo "-> $CONFIG_DIR/env angelegt, API-Key generiert:"
    echo "   $KEY"
else
    echo "-> $CONFIG_DIR/env existiert bereits, wird nicht überschrieben"
fi

sed "s|^ExecStart=[^ ]*|ExecStart=$PYTHON_BIN|" "$SCRIPT_DIR/$UNIT" > "$SYSTEMD_DIR/$UNIT"

systemctl --user daemon-reload
systemctl --user enable "$UNIT"
echo "-> Starte $UNIT neu ..."
systemctl --user restart "$UNIT"

# Warten, bis der Proxy wirklich antwortet (ein Fehler in env o.ä. beendet ihn erst nach dem Start)
PORT="$(grep -oP '^PROXY_PORT=\K.*' "$CONFIG_DIR/env" || echo 8098)"
OK=0
for _ in $(seq 1 20); do
    if ! systemctl --user is-active --quiet "$UNIT"; then
        break
    fi
    if curl -fsS -m 2 "http://localhost:$PORT/health" >/dev/null 2>&1; then
        OK=1
        break
    fi
    sleep 0.5
done

echo ""
systemctl --user status "$UNIT" --no-pager || true
echo ""
if [ "$OK" != 1 ]; then
    echo "FEHLER: $UNIT antwortet nach dem Neustart nicht auf Port $PORT. Letzte Log-Zeilen:"
    journalctl --user -u "$UNIT" -n 20 --no-pager || true
    exit 1
fi
echo "OK: $UNIT neu gestartet und erreichbar."
echo "Prüfen mit:  curl http://localhost:$PORT/health"
echo "Test-Client: http://localhost:$PORT/"
echo "Hinweis: Damit der Dienst ohne Login weiterläuft: loginctl enable-linger $USER"
