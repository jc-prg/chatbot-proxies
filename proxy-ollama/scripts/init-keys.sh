#!/usr/bin/env bash
# Creates the access keys a fresh installation needs – run once after proxy-ollama/scripts/init-env.sh and "docker compose up":
#   MCP_ACCESS_KEY: the key the proxy uses when a request sends no mcp_key (written to .env, proxy restarted)
# Keys that are already set are left alone. More keys: admin frontend or proxy-ollama/scripts/create-key.sh.
# Usage: scripts/init-keys.sh [read_only|read_write] [folder]       (default: read_write, the key's own folder)
# Split hosts: run it on the MCP host (COMPOSE_FILE=docker-compose-proxy-ollama-mcp.yml in .env),
# then copy MCP_ACCESS_KEY to the proxy host's .env.
set -euo pipefail
cd "$(dirname "$0")/../.."     # the repo root: .env and the docker-compose-*.yml files
mode="${1:-read_write}"
folder="${2:-}"

[[ -f .env ]] || { echo "No .env – run proxy-ollama/scripts/init-env.sh first." >&2; exit 1; }
if grep -q '^MCP_ACCESS_KEY=.' .env; then
  echo "MCP_ACCESS_KEY is already set in .env – nothing to do."
  exit 0
fi
if ! docker compose ps --status running --services 2>/dev/null | grep -qx mcp-server; then
  echo "mcp-server is not running – start it first (docker compose up -d --build in the repo root; COMPOSE_FILE in .env)." >&2
  exit 1
fi

out=$(docker compose exec -T mcp-server python -m app.cli create-key --name proxy --mode "$mode" --folder "$folder")
key=$(printf '%s\n' "$out" | tail -n 1)
[[ "$key" =~ ^mcpk_[A-Za-z0-9_-]+$ ]] || { echo "Could not create the key: $out" >&2; exit 1; }

if grep -q '^MCP_ACCESS_KEY=' .env; then
  sed -i.bak "s|^MCP_ACCESS_KEY=.*|MCP_ACCESS_KEY=$key|" .env && rm -f .env.bak
else
  printf '\n# MCP access key of the proxy (added by init-keys.sh)\nMCP_ACCESS_KEY=%s\n' "$key" >> .env
fi
echo "Created the access key \"proxy\" ($mode, folder '${folder:-own mcpk_… folder}') and wrote it to .env as MCP_ACCESS_KEY."
echo "Change its rights in the admin frontend (Access keys → proxy → Edit)."

if docker compose config --services 2>/dev/null | grep -qx proxy; then
  docker compose up -d proxy >/dev/null 2>&1 && echo "Restarted the proxy, it now uses the key."
else
  echo "The proxy is not part of this stack: copy MCP_ACCESS_KEY to the proxy host's .env and restart the proxy there."
fi
