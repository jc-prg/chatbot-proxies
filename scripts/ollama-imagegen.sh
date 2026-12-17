#!/usr/bin/env bash
# A second Ollama server for image generation (macOS / Apple Silicon only), next to the main Ollama on 11434:
# a fixed Ollama version from the GitHub releases, its own port and its own models directory, so it never touches
# the main installation. Image generation needs MLX on the Metal GPU, so this cannot run in Docker.
#
# Usage: scripts/ollama-imagegen.sh <command>
#   install [version]   download the release (default 0.32.5), verify its SHA-256, make it the current one
#   link-model [model]  clone an image model (default x/z-image-turbo) from the main models directory
#                       (APFS clones: no extra disk space; only this model becomes visible to the second server)
#   pull [model]        download a model with the second server instead
#   start | stop | restart | status | logs
#   test [prompt]       generate a test image into ~/ollama-imagegen/test-output
#
# Settings (environment): IMAGEGEN_PORT (11435), IMAGEGEN_DIR (~/ollama-imagegen),
# IMAGEGEN_MODELS (~/.ollama/models-imagegen), MAIN_MODELS (~/.ollama/models)
set -euo pipefail

DEFAULT_VERSION=0.32.5
DEFAULT_MODEL=x/z-image-turbo
PORT="${IMAGEGEN_PORT:-11435}"
BASE="${IMAGEGEN_DIR:-$HOME/ollama-imagegen}"
MODELS="${IMAGEGEN_MODELS:-$HOME/.ollama/models-imagegen}"
MAIN_MODELS="${MAIN_MODELS:-$HOME/.ollama/models}"
LOG="$HOME/Library/Logs/ollama-imagegen.log"
PIDFILE="$BASE/ollama.pid"
BIN="$BASE/current/ollama"
URL="http://127.0.0.1:$PORT"

die() { echo "error: $*" >&2; exit 1; }
[[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]] || die "only for macOS on Apple Silicon"

running_pid() {
  [[ -f "$PIDFILE" ]] || return 1
  local pid; pid=$(cat "$PIDFILE")
  kill -0 "$pid" 2>/dev/null && ps -o command= -p "$pid" | grep -q "ollama serve" && echo "$pid"
}

# runs the second server's CLI against port $PORT
ollama2() { OLLAMA_HOST="127.0.0.1:$PORT" "$BIN" "$@"; }

model_path() {   # x/z-image-turbo[:tag] -> manifests/registry.ollama.ai/x/z-image-turbo/<tag>
  local name="${1%%:*}" tag="latest"
  [[ "$1" == *:* ]] && tag="${1##*:}"
  [[ "$name" == */* ]] || name="library/$name"
  echo "manifests/registry.ollama.ai/$name/$tag"
}

cmd_install() {
  local version="${1:-$DEFAULT_VERSION}" tmp
  local rel="https://github.com/ollama/ollama/releases/download/v$version"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  echo "Downloading Ollama $version …"
  curl -fL --progress-bar -o "$tmp/ollama-darwin.tgz" "$rel/ollama-darwin.tgz" || die "release v$version not found"
  local want got
  want=$(curl -fsL "$rel/sha256sum.txt" | awk '$2 ~ /ollama-darwin\.tgz$/ {print $1}')
  got=$(shasum -a 256 "$tmp/ollama-darwin.tgz" | awk '{print $1}')
  [[ -n "$want" && "$want" == "$got" ]] || die "SHA-256 mismatch (expected ${want:-?}, got $got)"
  echo "SHA-256 ok."
  mkdir -p "$BASE/$version"
  tar -xzf "$tmp/ollama-darwin.tgz" -C "$BASE/$version"
  xattr -dr com.apple.quarantine "$BASE/$version" 2>/dev/null || true
  ln -sfn "$version" "$BASE/current"
  echo "Installed Ollama $version to $BASE/$version."
  if running_pid >/dev/null; then echo "The server is running – restart it to use this version."; fi
}

cmd_link_model() {
  local model="${1:-$DEFAULT_MODEL}" rel
  rel=$(model_path "$model")
  [[ -f "$MAIN_MODELS/$rel" ]] || die "$model is not in $MAIN_MODELS (pull it with the main Ollama first)"
  mkdir -p "$MODELS/blobs" "$(dirname "$MODELS/$rel")"
  local n=0 digest
  # the manifest names its config and layers by digest (sha256:<hex> -> blobs/sha256-<hex>)
  for digest in $(python3 -c 'import json,sys; m=json.load(open(sys.argv[1]))
print("\n".join([m["config"]["digest"]] + [l["digest"] for l in m["layers"]]))' "$MAIN_MODELS/$rel"); do
    local blob="blobs/${digest/:/-}"
    if [[ ! -e "$MODELS/$blob" ]]; then cp -c "$MAIN_MODELS/$blob" "$MODELS/$blob"; n=$((n + 1)); fi
  done
  cp "$MAIN_MODELS/$rel" "$MODELS/$rel"
  echo "Cloned $model into $MODELS ($n new files; APFS clones use no extra space)."
}

cmd_pull() { [[ -x "$BIN" ]] || die "run '$0 install' first"; running_pid >/dev/null || die "start the server first"; ollama2 pull "${1:-$DEFAULT_MODEL}"; }

cmd_start() {
  [[ -x "$BIN" ]] || die "run '$0 install' first"
  if pid=$(running_pid); then echo "Already running (pid $pid) on $URL."; return; fi
  if curl -fs "$URL/api/version" >/dev/null 2>&1; then die "port $PORT is used by another program"; fi
  mkdir -p "$MODELS" "$(dirname "$LOG")"
  OLLAMA_HOST="127.0.0.1:$PORT" OLLAMA_MODELS="$MODELS" nohup "$BIN" serve >>"$LOG" 2>&1 &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 30); do
    if curl -fs "$URL/api/version" >/dev/null 2>&1; then
      echo "Started Ollama $(curl -fs "$URL/api/version" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])') on $URL (pid $(cat "$PIDFILE"), log $LOG)."
      return
    fi
    sleep 0.5
  done
  die "the server did not answer within 15 s – see $LOG"
}

cmd_stop() {
  local pid
  if ! pid=$(running_pid); then echo "Not running."; rm -f "$PIDFILE"; return; fi
  kill "$pid"
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  kill -0 "$pid" 2>/dev/null && kill -9 "$pid"
  rm -f "$PIDFILE"
  echo "Stopped."
}

cmd_status() {
  local pid
  if pid=$(running_pid); then
    echo "Running: pid $pid, $URL, version $(curl -fs "$URL/api/version" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])' 2>/dev/null || echo '?')"
    echo "Models in $MODELS:"
    curl -fs "$URL/api/tags" | python3 -c 'import json,sys; [print("  " + m["name"]) for m in json.load(sys.stdin)["models"]]' || true
  else
    echo "Not running (installed: $(readlink "$BASE/current" 2>/dev/null || echo none))."
  fi
}

cmd_test() {
  running_pid >/dev/null || die "start the server first"
  local out="$BASE/test-output"
  mkdir -p "$out"
  echo "Generating a test image with $DEFAULT_MODEL into $out …"
  (cd "$out" && ollama2 run "$DEFAULT_MODEL" "${1:-a photorealistic red apple on a wooden table, soft daylight}")
  ls -lt "$out" | head -5
}

case "${1:-}" in
  install) cmd_install "${2:-}" ;;
  link-model) cmd_link_model "${2:-}" ;;
  pull) cmd_pull "${2:-}" ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status) cmd_status ;;
  logs) tail -n 50 "$LOG" ;;
  test) cmd_test "${2:-}" ;;
  *) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
