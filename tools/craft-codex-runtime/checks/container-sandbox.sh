#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
image=${1:?pass locally built Codex image ID}
cid=$(docker run -d --network none --user 10000:10000 --cap-drop ALL \
  --security-opt no-new-privileges --read-only --tmpfs /tmp:mode=1777 \
  --tmpfs /state:uid=10000,gid=10000,mode=0700 \
  --tmpfs /client:uid=10000,gid=10000,mode=0700 \
  --tmpfs /work:uid=10000,gid=10000,mode=0700 \
  -e HTTPS_PROXY=http://172.31.249.2:18483 "$image")
trap 'docker rm -f "$cid" >/dev/null' EXIT
for _ in $(seq 1 30); do
  if docker exec "$cid" test -S /client/app-server.sock; then break; fi
  sleep .25
done
docker exec "$cid" test -S /client/app-server.sock
docker exec -i "$cid" python3 - sandbox < checks/rpc.py
