#!/bin/sh
set -eu
cd "$(dirname "$0")"
stage=$(mktemp -d)
trap 'rm -f "$stage/console_server.py" "$stage/tty_exec.py" "$stage/codex"; rmdir "$stage"' EXIT
install -m 0444 console_server.py tty_exec.py codex "$stage/"
docker run --rm -i --network none --pull=never --read-only --cap-drop ALL \
  --cap-add SETUID --cap-add SETGID --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777 \
  --tmpfs /home/codex:rw,noexec,nosuid,nodev,uid=1002,gid=1003,mode=0700 \
  --tmpfs /console:rw,noexec,nosuid,nodev,mode=0711 \
  -v "$stage/console_server.py:/opt/console_server.py:ro" \
  -v "$stage/tty_exec.py:/opt/tty_exec.py:ro" -v "$stage/codex:/console/codex:ro" \
  "${CRAFT_CODEX_IMAGE:?build.py image required}" python3 -IB - < check_parallel.py
