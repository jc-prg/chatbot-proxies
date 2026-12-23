#!/usr/bin/env bash
# Creates the repo's .env from .env.example with generated secrets of proxy-ollama, plus its data/ and workspace/
# directories. On an existing .env it only fills in secrets that are missing.
#   proxy-ollama/scripts/init-env.sh                      # new installation
#   proxy-ollama/scripts/init-env.sh --from <old .env>    # take over an mcp.sicher .env (names before the merge are
#                                                         # renamed, e.g. ADMIN_TOKEN → MCP_ADMIN_TOKEN)
set -euo pipefail
cd "$(dirname "$0")/../.."     # the repo root: .env and the docker-compose-*.yml files live there

FROM=""
if [[ "${1:-}" == "--from" ]]; then FROM="${2:?--from needs the path of the old .env}"; fi

# values are taken literally (KEY=rest of the line, as docker compose and systemd read .env)
get_var() { NAME="$1" awk 'index($0, ENVIRON["NAME"] "=") == 1 { sub(/^[^=]*=/, ""); print; exit }' "${2:-.env}"; }
set_var() {   # replaces the line NAME=… in place, or appends it
  NAME="$1" VALUE="$2" awk 'BEGIN { n = ENVIRON["NAME"]; v = ENVIRON["VALUE"] }
      index($0, n "=") == 1 { if (!done) print n "=" v; done = 1; next } { print }
      END { if (!done) print n "=" v }' .env > .env.tmp
  cat .env.tmp > .env && rm -f .env.tmp
}

# ensure_secret NAME BYTES: generate NAME if it has no value yet
ensure_secret() {
  if [[ -n "$(get_var "$1")" ]]; then return; fi
  local value
  if command -v openssl >/dev/null; then
    value=$(openssl rand -hex "$2")
  else
    value=$(python3 -c "import secrets, sys; print(secrets.token_hex(int(sys.argv[1])))" "$2")
  fi
  [[ -n "$value" ]] || { echo "Could not generate $1" >&2; exit 1; }
  set_var "$1" "$value"
  echo "Generated $1."
}

if [[ -f .env ]]; then
  echo ".env already exists – only missing values are added."
else
  cp .env.example .env
  chmod 600 .env
  set_var MCP_RUN_UID "$(id -u)"
  set_var MCP_RUN_GID "$(id -g)"
  echo "Created .env from .env.example."
fi

# old name=new name (mcp.sicher .env → combined repo); names not listed are the same in both
RENAMES=(ADMIN_TOKEN=MCP_ADMIN_TOKEN RUNNER_TOKEN=MCP_RUNNER_TOKEN TEST_SESSION_SECRET=MCP_TEST_SESSION_SECRET
  TEST_SESSION_TTL=MCP_TEST_SESSION_TTL ADMIN_BIND=MCP_ADMIN_BIND ADMIN_PUBLISHED_PORT=MCP_ADMIN_PUBLISHED_PORT
  WORKSPACE_DIR=MCP_DATA_ROOT MCP_WORKSPACE_DIR=MCP_DATA_ROOT RUN_UID=MCP_RUN_UID RUN_GID=MCP_RUN_GID SERVER_MODE=MCP_SERVER_MODE
  EXCLUDE_NAMES=MCP_EXCLUDE_NAMES FOLLOW_SYMLINKS=MCP_FOLLOW_SYMLINKS MAX_READ_BYTES=MCP_MAX_READ_BYTES
  MAX_WRITE_BYTES=MCP_MAX_WRITE_BYTES MAX_DOWNLOAD_BYTES=MCP_MAX_DOWNLOAD_BYTES
  MAX_LIST_ENTRIES=MCP_MAX_LIST_ENTRIES FETCH_TIMEOUT=MCP_FETCH_TIMEOUT
  ALLOW_PRIVATE_URLS=MCP_ALLOW_PRIVATE_URLS LOG_RETENTION_DAYS=MCP_LOG_RETENTION_DAYS
  UPSTREAM_TOOLS_TTL=MCP_UPSTREAM_TOOLS_TTL SESSION_TTL_DAYS=MCP_SESSION_TTL_DAYS
  SESSION_TRANSCRIPT_MAX_BYTES=MCP_SESSION_TRANSCRIPT_MAX_BYTES RUN_TIMEOUT=MCP_RUN_TIMEOUT
  RUN_MAX_TIMEOUT=MCP_RUN_MAX_TIMEOUT RUN_MAX_FILES=MCP_RUN_MAX_FILES RUN_MAX_BYTES=MCP_RUN_MAX_BYTES
  RUN_MAX_CONCURRENT=MCP_RUN_MAX_CONCURRENT RUN_MAX_MEMORY_MB=MCP_RUN_MAX_MEMORY_MB
  RUN_PY_MAX_MEMORY_MB=MCP_RUN_PY_MAX_MEMORY_MB RUN_TMP_MB=MCP_RUN_TMP_MB PROXY_URL=MCP_OLLAMA_PROXY_URL
  PROXY_API_KEY=OLLAMA_PROXY_API_KEY PROXY_BIND=OLLAMA_PROXY_BIND
  PROXY_PUBLISHED_PORT=OLLAMA_PROXY_PUBLISHED_PORT PROXY_PUBLIC_URL=OLLAMA_PROXY_PUBLIC_URL
  PROXY_DATA_DIR=OLLAMA_PROXY_DATA_DIR ALLOWED_MODELS=OLLAMA_ALLOWED_MODELS
  MODEL_CHECK_TTL=OLLAMA_MODEL_CHECK_TTL MODELS_LIST_TTL=OLLAMA_MODELS_LIST_TTL
  MAX_CONCURRENT=OLLAMA_MAX_CONCURRENT MAX_BODY_BYTES=OLLAMA_PROXY_MAX_BODY_BYTES
  CORS_ORIGINS=OLLAMA_PROXY_CORS_ORIGINS TOOLS_DEFAULT=OLLAMA_TOOLS_DEFAULT
  MAX_TOOL_ROUNDS=OLLAMA_MAX_TOOL_ROUNDS MAX_TOOL_RESULT_CHARS=OLLAMA_MAX_TOOL_RESULT_CHARS
  MARK_UNFINISHED=OLLAMA_MARK_UNFINISHED PROXY_FILE_MAX_BYTES=OLLAMA_PROXY_FILE_MAX_BYTES
  PROXY_UPLOAD_MAX_BYTES=OLLAMA_PROXY_UPLOAD_MAX_BYTES PROXY_IMAGE_MAX_BYTES=OLLAMA_PROXY_IMAGE_MAX_BYTES
  PROXY_MAX_IMAGES=OLLAMA_PROXY_MAX_IMAGES IMAGE_OLLAMA_URL=OLLAMA_IMAGE_URL IMAGE_MODEL=OLLAMA_IMAGE_MODEL
  IMAGE_TIMEOUT=OLLAMA_IMAGE_TIMEOUT PROMPT_TIMEZONE=OLLAMA_PROMPT_TIMEZONE)

if [[ -n "$FROM" ]]; then
  [[ -f "$FROM" ]] || { echo "$FROM not found" >&2; exit 1; }
  echo "Taking over the values of $FROM:"
  new_name() {   # bash 3.2 (macOS) has no associative arrays
    local pair
    for pair in "${RENAMES[@]}"; do [[ "${pair%%=*}" == "$1" ]] && { echo "${pair#*=}"; return; }; done
    echo "$1"
  }
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
    old="${BASH_REMATCH[1]}"; value="${BASH_REMATCH[2]}"
    [[ -n "$value" ]] || continue
    new="$(new_name "$old")"
    # paths relative to the old project (./workspace, ./data/proxy) now live under proxy-ollama/
    if [[ "$value" == ./* ]]; then value="./proxy-ollama/${value#./}"; fi
    set_var "$new" "$value"
    if [[ "$new" == "$old" ]]; then echo "  $new"; else echo "  $old → $new"; fi
  done < "$FROM"
fi

ensure_secret MCP_ADMIN_TOKEN 24
ensure_secret OLLAMA_PROXY_API_KEY 24
ensure_secret MCP_RUNNER_TOKEN 24
ensure_secret MCP_TEST_SESSION_SECRET 32
data="$(get_var MCP_DATA_DIR)"; data="${data:-./proxy-ollama/data}"
ws="$(get_var MCP_DATA_ROOT)"; ws="${ws:-./proxy-ollama/workspace}"
mkdir -p "$data/runs" "$data/proxy" "$ws"
