#!/usr/bin/env bash
# Creates an access key from the command line (the server container must be running).
# Usage: scripts/create-key.sh <name> [read_only|read_write] [folder] [workspace|session]
#   folder: custom key folder relative to MCP_DATA_ROOT (default: the key's own folder mcpk_…/)
set -euo pipefail
cd "$(dirname "$0")/../.."     # the repo root: .env and the docker-compose-*.yml files
docker compose exec -T mcp-server python -m app.cli create-key --name "${1:?name}" --mode "${2:-read_only}" \
  --folder "${3:-}" --file-mode "${4:-workspace}"
