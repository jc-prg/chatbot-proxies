#!/usr/bin/env bash
# Installs the Claude proxies as systemd --user services (they need the host's `claude` login, so no Docker):
#   proxy-claude/install.sh [socket|n8n|all]     (default: socket)
#     socket – claude-proxy.service:     Unix socket for the chatbot containers (CLAUDE_SOCKET_* in .env)
#     n8n    – n8n-claude-proxy.service: HTTP with API key for n8n, no tools (CLAUDE_N8N_* in .env)
# Settings live in the repo's .env (created from .env.example if missing). Values of an old per-proxy file
# (~/.config/claude-proxy/env, ~/.config/n8n-claude-proxy/env) are moved into .env once, the file is renamed
# to env.migrated. Run again after a change in proxy-claude/ or .env (copies the code, restarts the service).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$REPO_DIR/.env"
SYSTEMD_DIR="$HOME/.config/systemd/user"
WHAT="${1:-socket}"
case "$WHAT" in socket|n8n|all) ;; *) echo "usage: $0 [socket|n8n|all]" >&2; exit 2 ;; esac

# --- .env helpers (values are taken literally: KEY=rest of the line, as systemd and docker compose read it) ---
get_var() { NAME="$1" awk 'index($0, ENVIRON["NAME"] "=") == 1 { sub(/^[^=]*=/, ""); print; exit }' "${2:-$ENV_FILE}"; }
set_var() {   # replaces the line NAME=… in place, or appends it
    NAME="$1" VALUE="$2" awk 'BEGIN { n = ENVIRON["NAME"]; v = ENVIRON["VALUE"] }
        index($0, n "=") == 1 { if (!done) print n "=" v; done = 1; next } { print }
        END { if (!done) print n "=" v }' "$ENV_FILE" > "$ENV_FILE.tmp"
    cat "$ENV_FILE.tmp" > "$ENV_FILE" && rm -f "$ENV_FILE.tmp"
}
set_default() { [ -n "$(get_var "$1")" ] || set_var "$1" "$2"; }

# migrate OLD_FILE OLD=NEW …: copy values of the old file into .env – unless .env already has a value of its own
# (one that differs from the default in .env.example, i.e. somebody set it there)
migrate() {
    local old_file="$1"; shift
    [ -f "$old_file" ] || return 0
    echo "-> Moving the settings of $old_file into $ENV_FILE"
    local pair old new value current
    for pair in "$@"; do
        old="${pair%%=*}"; new="${pair#*=}"
        value="$(get_var "$old" "$old_file")"
        current="$(get_var "$new")"
        [ -n "$value" ] && [ "$value" != "$current" ] || continue
        if [ -z "$current" ] || [ "$current" = "$(get_var "$new" "$REPO_DIR/.env.example")" ]; then
            set_var "$new" "$value"
            echo "   $old → $new"
        else
            echo "   $old: kept $new from .env (old file: other value)"
        fi
    done
    mv "$old_file" "$old_file.migrated"
    echo "   (old file kept as $old_file.migrated – delete it when everything works)"
}

if [ ! -f "$ENV_FILE" ]; then
    cp "$REPO_DIR/.env.example" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    echo "-> $ENV_FILE created from .env.example"
fi

PYTHON_BIN="$(command -v python3)"
mkdir -p "$SYSTEMD_DIR"
# after the migration (an old env file may name another claude)
default_claude_bin() { set_default CLAUDE_BIN "$(command -v claude || echo /run/current-system/sw/bin/claude)"; }

# install_unit UNIT CONFIG_DIR ENTRY [EXTRA…]: copy the code, write the unit (python path, .env path), (re)start it
install_unit() {
    local unit="$1" config_dir="$2" entry="$3"; shift 3
    mkdir -p "$config_dir"
    cp "$SCRIPT_DIR/claude_cli.py" "$SCRIPT_DIR/$entry" "${@/#/$SCRIPT_DIR/}" "$config_dir/"
    chmod +x "$config_dir/$entry"
    rm -f "$config_dir/proxy.py"   # the single-file proxy before the merge
    sed -e "s|^ExecStart=[^ ]*|ExecStart=$PYTHON_BIN|" -e "s|@REPO_ENV@|$ENV_FILE|" \
        "$SCRIPT_DIR/$unit" > "$SYSTEMD_DIR/$unit"
    systemctl --user daemon-reload
    systemctl --user enable "$unit"
    echo "-> Restarting $unit ..."
    systemctl --user restart "$unit"
}

# wait_ok UNIT CURL-ARGS…: until the proxy answers /health (an error in .env stops it only after the start)
wait_ok() {
    local unit="$1"; shift
    for _ in $(seq 1 20); do
        systemctl --user is-active --quiet "$unit" || break
        if curl -fsS -m 2 "$@" >/dev/null 2>&1; then
            echo "OK: $unit is running and answers."
            return 0
        fi
        sleep 0.5
    done
    echo "ERROR: $unit does not answer after the restart. Last log lines:"
    journalctl --user -u "$unit" -n 20 --no-pager || true
    return 1
}

install_socket() {
    echo "== Claude socket proxy (chatbot)"
    migrate "$HOME/.config/claude-proxy/env" \
        CLAUDE_BIN=CLAUDE_BIN CLAUDE_PROXY_SOCKET=CLAUDE_SOCKET_PATH CLAUDE_PROXY_SOCKET_MODE=CLAUDE_SOCKET_MODE \
        CLAUDE_WORKDIR=CLAUDE_SOCKET_WORKDIR CLAUDE_TIMEOUT=CLAUDE_SOCKET_TIMEOUT CLAUDE_MODEL=CLAUDE_SOCKET_MODEL \
        CLAUDE_EXTRA_ARGS=CLAUDE_SOCKET_EXTRA_ARGS CLAUDE_EXTRA_PATH=CLAUDE_SOCKET_EXTRA_PATH \
        CV_APP_DIR=CLAUDE_SOCKET_CV_APP_DIR CLAUDE_ISOLATED_WORKDIR=CLAUDE_SOCKET_ISOLATED_WORKDIR
    default_claude_bin
    set_default CLAUDE_SOCKET_PATH /tmp/claude-sockets/proxy.sock
    local workdir; workdir="$(get_var CLAUDE_SOCKET_WORKDIR)"
    if [ -z "$workdir" ] || [ ! -d "${workdir/#\~/$HOME}" ]; then
        echo "-> Please set CLAUDE_SOCKET_WORKDIR in $ENV_FILE (Claude's working directory, now: '${workdir}')"
    fi

    # socket directory (mounted into the chatbot containers, CLAUDE_PROXY_SOCKET_DIR of the apps)
    local socket_path socket_dir user_name group_name
    socket_path="$(get_var CLAUDE_SOCKET_PATH)"
    socket_dir="$(dirname "$socket_path")"
    mkdir -p "$socket_dir" 2>/dev/null || true
    user_name="$(id -un)"; group_name="$(id -gn)"
    if [ ! -w "$socket_dir" ]; then
        # typical after a reboot: Docker created the mounted directory as root before the proxy
        echo "-> $socket_dir is not writable (owner: $(stat -c %U "$socket_dir")), fixing with sudo ..."
        sudo chown "$user_name:$group_name" "$socket_dir"
    fi
    # Under /tmp the directory is gone after a reboot; Docker then creates it as root and the proxy cannot bind
    # its socket. tmpfiles creates it at boot (before Docker) with the right owner.
    case "$socket_dir" in
      /tmp/*|/run/*)
        if [ -d /etc/tmpfiles.d ] && [ ! -e /etc/tmpfiles.d/claude-proxy.conf ]; then
            echo "-> Creating /etc/tmpfiles.d/claude-proxy.conf (socket directory at boot, owner $user_name)"
            echo "d $socket_dir 0755 $user_name $group_name -" | sudo tee /etc/tmpfiles.d/claude-proxy.conf >/dev/null \
                || echo "   (failed – NixOS: systemd.tmpfiles.rules = [ \"d $socket_dir 0755 $user_name $group_name -\" ];)"
        fi
        ;;
    esac

    install_unit claude-proxy.service "$HOME/.config/claude-proxy" socket_proxy.py workspace_mcp.py   # MCP server of the chat workspaces
    wait_ok claude-proxy.service --unix-socket "$socket_path" "http://proxy/health"
    echo "Check: curl --unix-socket $socket_path 'http://proxy/health?deep=1'"
}

install_n8n() {
    echo "== n8n Claude proxy"
    migrate "$HOME/.config/n8n-claude-proxy/env" \
        CLAUDE_BIN=CLAUDE_BIN PROXY_HOST=CLAUDE_N8N_HOST PROXY_PORT=CLAUDE_N8N_PORT PROXY_API_KEY=CLAUDE_N8N_API_KEY \
        CLAUDE_WORKDIR=CLAUDE_N8N_WORKDIR CLAUDE_MODEL=CLAUDE_N8N_MODEL ALLOWED_MODELS=CLAUDE_N8N_ALLOWED_MODELS \
        MODELS=CLAUDE_N8N_MODELS MODEL_CHECK_TTL=CLAUDE_N8N_MODEL_CHECK_TTL MODELS_API_KEY=CLAUDE_N8N_MODELS_API_KEY \
        MODELS_API_URL=CLAUDE_N8N_MODELS_API_URL ANTHROPIC_VERSION=CLAUDE_N8N_ANTHROPIC_VERSION \
        MODELS_LIST_TTL=CLAUDE_N8N_MODELS_LIST_TTL CLAUDE_TIMEOUT=CLAUDE_N8N_TIMEOUT \
        MAX_CONCURRENT=CLAUDE_N8N_MAX_CONCURRENT MAX_BODY_BYTES=CLAUDE_N8N_MAX_BODY_BYTES \
        GUARD_PROMPT_FILE=CLAUDE_N8N_GUARD_PROMPT_FILE CLIENT_FILE=CLAUDE_N8N_CLIENT_FILE CORS_ORIGINS=CLAUDE_N8N_CORS_ORIGINS
    default_claude_bin
    local config_dir="$HOME/.config/n8n-claude-proxy"
    if [ -z "$(get_var CLAUDE_N8N_API_KEY)" ]; then
        local key; key="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(32))')"
        set_var CLAUDE_N8N_API_KEY "$key"
        echo "-> CLAUDE_N8N_API_KEY generated (in $ENV_FILE; n8n sends it as X-API-Key)"
    fi
    set_default CLAUDE_N8N_WORKDIR "$HOME/.local/share/n8n-claude-proxy/work"
    local workdir; workdir="$(get_var CLAUDE_N8N_WORKDIR)"
    mkdir -p "${workdir/#\~/$HOME}"
    mkdir -p "$config_dir"
    cp "$SCRIPT_DIR/client.html" "$config_dir/client.html"
    if [ ! -f "$config_dir/guard_prompt.md" ]; then
        cp "$SCRIPT_DIR/guard_prompt.md" "$config_dir/guard_prompt.md"
    else
        echo "-> $config_dir/guard_prompt.md exists, not overwritten"
    fi

    install_unit n8n-claude-proxy.service "$config_dir" http_proxy.py
    local port; port="$(get_var CLAUDE_N8N_PORT)"; port="${port:-8098}"
    wait_ok n8n-claude-proxy.service "http://localhost:$port/health"
    echo "Check: curl http://localhost:$port/health    Test client: http://localhost:$port/"
}

if [ "$WHAT" != n8n ]; then install_socket; fi
if [ "$WHAT" != socket ]; then install_n8n; fi
echo "Note: to keep the services running without a login: loginctl enable-linger $USER"
