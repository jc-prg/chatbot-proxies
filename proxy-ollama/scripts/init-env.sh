#!/usr/bin/env bash
# Creates .env from .env.example with generated secrets, plus the data/ and workspace/ directories.
# On an existing .env it only fills in secrets that are missing (in place, or appended for very old files).
set -euo pipefail
cd "$(dirname "$0")/.."

# set_var NAME VALUE: replace the line "NAME=..." (keeps its place in the file)
set_var() { sed -i.bak "s|^$1=.*|$1=$2|" .env && rm -f .env.bak; }

# ensure_secret NAME BYTES COMMENT: generate NAME if it has no value yet
ensure_secret() {
  if grep -q "^$1=." .env; then return; fi
  local value; value=$(openssl rand -hex "$2")
  if grep -q "^$1=" .env; then
    set_var "$1" "$value"
  else
    printf '\n# %s (added by init-env.sh)\n%s=%s\n' "$3" "$1" "$value" >> .env
  fi
  echo "Generated $1."
}

if [[ -f .env ]]; then
  echo ".env already exists – only missing secrets are added."
else
  cp .env.example .env
  chmod 600 .env
  set_var RUN_UID "$(id -u)"
  set_var RUN_GID "$(id -g)"
  echo "Created .env from .env.example."
fi
ensure_secret ADMIN_TOKEN 24 "admin frontend login"
ensure_secret PROXY_API_KEY 24 "key callers of the proxy send as X-API-Key"
ensure_secret RUNNER_TOKEN 24 "shared secret between mcp-server and code-runner"
ensure_secret TEST_SESSION_SECRET 32 "signs the test sessions of the admin frontend"
mkdir -p data/runs data/proxy workspace
