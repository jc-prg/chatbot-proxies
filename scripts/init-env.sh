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
  runner=$(openssl rand -hex 24)
  sed -i.bak -e "s/^ADMIN_TOKEN=.*/ADMIN_TOKEN=${admin}/" -e "s/^PROXY_API_KEY=.*/PROXY_API_KEY=${proxy}/" \
    -e "s/^RUNNER_TOKEN=.*/RUNNER_TOKEN=${runner}/" \
    -e "s/^RUN_UID=.*/RUN_UID=$(id -u)/" -e "s/^RUN_GID=.*/RUN_GID=$(id -g)/" .env
  rm -f .env.bak
  chmod 600 .env
  echo "Created .env (admin token, proxy API key and runner token generated)."
fi
# older .env files: add a runner token if there is none
if ! grep -q '^RUNNER_TOKEN=.' .env; then
  sed -i.bak '/^RUNNER_TOKEN=/d' .env && rm -f .env.bak
  printf '\n# run_js runner (added by init-env.sh)\nRUNNER_TOKEN=%s\n' "$(openssl rand -hex 24)" >> .env
  echo "Added RUNNER_TOKEN to .env."
fi
# older .env files: add a test session secret if there is none
if ! grep -q '^TEST_SESSION_SECRET=.' .env; then
  sed -i.bak '/^TEST_SESSION_SECRET=/d' .env && rm -f .env.bak
  printf '\n# test sessions of the admin frontend (added by init-env.sh)\nTEST_SESSION_SECRET=%s\n' "$(openssl rand -hex 32)" >> .env
  echo "Added TEST_SESSION_SECRET to .env."
fi
mkdir -p data/runs workspace
