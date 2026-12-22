#!/usr/bin/env bash
# Usage: scripts/set-version.sh [X.Y.Z]
# Sets the version in /VERSION and copies it into server/app and proxy/app (the Docker build contexts);
# without argument it only syncs the copies. Tag a release afterwards: git tag -a proxy-ollama-vX.Y.Z
set -euo pipefail
cd "$(dirname "$0")/.."
if [ $# -ge 1 ]; then
  [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "version must look like 1.2.3" >&2; exit 1; }
  echo "$1" > VERSION
fi
cp VERSION server/app/VERSION
cp VERSION proxy/app/VERSION
echo "version $(cat VERSION)"
