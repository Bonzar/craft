#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
checks/preflight.sh
set +x
c=(docker compose)
rpc(){ "${c[@]}" exec -T codex python3 - "$1" < checks/rpc.py; }
"${c[@]}" exec -T codex sh -ec '
 test "$(id -u)" = 10000
 test -z "$(ip -4 route show default)"
 test -z "$(ip -6 route show default)"
 test ! -e /run/docker.sock
'
rpc sandbox
if [ "${1:-}" = --live-approved ]; then
  rpc on
  trap '"${c[@]}" start xray >/dev/null' EXIT
  "${c[@]}" stop xray
  rpc off
  "${c[@]}" start xray
  trap - EXIT
  rpc on
fi
