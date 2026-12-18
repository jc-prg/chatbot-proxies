#!/usr/bin/env bash
# Installiert claude-proxy als systemd --user Service
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$HOME/.config/claude-proxy"
SYSTEMD_DIR="$HOME/.config/systemd/user"

echo "Installiere Claude-Proxy..."

mkdir -p "$CONFIG_DIR" "$SYSTEMD_DIR"

cp "$SCRIPT_DIR/proxy.py" "$CONFIG_DIR/proxy.py"
chmod +x "$CONFIG_DIR/proxy.py"

# Pfade zu python3 und claude ermitteln (NixOS, Debian/Raspberry Pi OS, ~/.local/bin)
PYTHON_BIN="$(command -v python3)"
CLAUDE_BIN="$(command -v claude || echo /run/current-system/sw/bin/claude)"

if [ ! -f "$CONFIG_DIR/env" ]; then
    sed "s|^CLAUDE_BIN=.*|CLAUDE_BIN=$CLAUDE_BIN|" "$SCRIPT_DIR/env.example" > "$CONFIG_DIR/env"
    echo "-> Bitte $CONFIG_DIR/env anpassen (Pfade prüfen)"
else
    echo "-> $CONFIG_DIR/env existiert bereits, wird nicht überschrieben"
fi

sed "s|^ExecStart=[^ ]*|ExecStart=$PYTHON_BIN|" "$SCRIPT_DIR/claude-proxy.service" > "$SYSTEMD_DIR/claude-proxy.service"

# Socket-Verzeichnis anlegen (wird in den Chatbot-Container gemountet)
SOCKET_PATH="$(grep -oP '^CLAUDE_PROXY_SOCKET=\K.*' "$CONFIG_DIR/env" || echo /tmp/claude-proxy.sock)"
SOCKET_DIR="$(dirname "$SOCKET_PATH")"
mkdir -p "$SOCKET_DIR" 2>/dev/null || true
USER_NAME="$(id -un)"; GROUP_NAME="$(id -gn)"
if [ ! -w "$SOCKET_DIR" ]; then
    # Typisch nach einem Neustart: Docker hat das gemountete Verzeichnis vor dem Proxy als root angelegt
    echo "-> $SOCKET_DIR ist nicht beschreibbar (Besitzer: $(stat -c %U "$SOCKET_DIR")), korrigiere mit sudo ..."
    sudo chown "$USER_NAME:$GROUP_NAME" "$SOCKET_DIR"
fi
# Unter /tmp verschwindet das Verzeichnis beim Neustart; Docker legt es dann als root an und der Proxy
# kann seinen Socket nicht mehr binden. tmpfiles legt es beim Booten (vor Docker) mit dem richtigen Besitzer an.
case "$SOCKET_DIR" in
  /tmp/*|/run/*)
    if [ -d /etc/tmpfiles.d ] && [ ! -e /etc/tmpfiles.d/claude-proxy.conf ]; then
        echo "-> Lege /etc/tmpfiles.d/claude-proxy.conf an (Socket-Verzeichnis beim Booten mit Besitzer $USER_NAME)"
        echo "d $SOCKET_DIR 0755 $USER_NAME $GROUP_NAME -" | sudo tee /etc/tmpfiles.d/claude-proxy.conf >/dev/null \
            || echo "   (fehlgeschlagen – NixOS: systemd.tmpfiles.rules = [ \"d $SOCKET_DIR 0755 $USER_NAME $GROUP_NAME -\" ];)"
    fi
    ;;
esac

systemctl --user daemon-reload
systemctl --user enable claude-proxy.service
systemctl --user start claude-proxy.service

echo ""
echo "Status:"
systemctl --user status claude-proxy.service --no-pager
echo ""
echo "Prüfen mit: curl --unix-socket $SOCKET_PATH http://localhost/health"
