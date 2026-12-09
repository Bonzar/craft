#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$#" != 1 ] || [ "$1" != --approved-start ]; then
  echo "usage: compose-start.sh --approved-start" >&2
  exit 64
fi
checks/preflight.sh
if ! [ -f image/vendor/codex ] || ! [ -f image/vendor/xray ]; then
  ./fetch.sh
fi
docker compose build
image=$(docker compose config --images | awk '/-codex$/ {print; n++} END {if (n!=1) exit 1}')
image_id=$(docker image inspect "$image" --format '{{.Id}}')
if ! checks/container-sandbox.sh "$image_id"; then
  echo "FAIL: stock Codex child sandbox failed; no Compose services were started" >&2
  exit 1
fi
docker compose up -d --wait
checks/accept.sh
printf '%s\n' "READY: local Compose health and offline tool execution passed"
