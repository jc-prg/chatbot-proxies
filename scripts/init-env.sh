#!/usr/bin/env bash
# Creates .env from .env.example with generated secrets, plus the data/ and workspace/ directories.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -f .env ]]; then
  echo ".env already exists – not touching it."
else
  cp .env.example .env
  admin=$(openssl rand -hex 24)
  proxy=$(openssl rand -hex 24)
  sed -i.bak -e "s/^ADMIN_TOKEN=.*/ADMIN_TOKEN=${admin}/" -e "s/^PROXY_API_KEY=.*/PROXY_API_KEY=${proxy}/" \
    -e "s/^RUN_UID=.*/RUN_UID=$(id -u)/" -e "s/^RUN_GID=.*/RUN_GID=$(id -g)/" .env
  rm -f .env.bak
  chmod 600 .env
  echo "Created .env (admin token and proxy API key generated)."
fi
mkdir -p data workspace
