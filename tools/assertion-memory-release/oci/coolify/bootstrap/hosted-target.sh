#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$1
origin=$2
coolify=$3
image=docker.io/library/nginx@sha256:7fc0fb4af7bf006aeb31aea88069976060f8f0a0a86b667126742cc17f4e31ae
test "${GITHUB_ACTIONS:-}" = true && test "${RUNNER_ENVIRONMENT:-}" = github-hosted
target=coolify-smoke-target-ssh-target-1
ip=172.29.211.11
test -z "$(docker port "$target")"
test "$(docker inspect "$target" --format '{{len .NetworkSettings.Networks}}')" = 1
test "$(docker network inspect coolify-smoke-target_fixture-target --format '{{.Internal}}')" = true
docker exec "$target" docker version --format 'Sidecar Docker API version={{.Server.APIVersion}}'
docker exec "$target" docker compose version
mkdir -p ssh
docker exec "$target" cat /identity/host.pub > ssh/host.pub
docker exec "$target" cat /identity/client > ssh/client
expected_pin=$(ssh-keygen -lf ssh/host.pub -E sha256 | awk '{print $2}')
source_ip=$(docker inspect "$coolify" --format '{{(index .NetworkSettings.Networks "coolify-smoke-target_fixture-target").IPAddress}}')
target_ip=$(docker inspect "$target" --format '{{(index .NetworkSettings.Networks "coolify-smoke-target_fixture-target").IPAddress}}')
test "$source_ip" = 172.29.211.10 && test "$target_ip" = "$ip"
for attempt in 1 2 3; do
  tcp=$(docker exec "$coolify" php -r '$s=@fsockopen("172.29.211.11",22225,$n,$e,3);echo $s?"connected":"failed:".$n;')
  printf 'Sidecar TCP from Coolify %s (attempt %s)\n' "$tcp" "$attempt"
  if test "$tcp" = connected; then
    if docker exec "$coolify" ssh-keyscan -T 4 -p 22225 -t ed25519 "$ip" > ssh/observed 2> ssh/scan-status; then
      awk '$2=="ssh-ed25519" {print $2,$3}' ssh/observed | sort -u > ssh/observed.pub
      test "$(wc -l < ssh/observed.pub)" = 1 || { echo 'Expected exactly one observed ED25519 host key' >&2; exit 1; }
      observed_pin=$(ssh-keygen -lf ssh/observed.pub -E sha256 | awk '{print $2}')
      if test "$expected_pin" != "$observed_pin"; then
        printf 'SSH pin mismatch: expected fingerprint %s, observed %s\n' "$expected_pin" "$observed_pin" >&2
        exit 1
      fi
      break
    fi
    echo 'TCP connected, SSH key scan failed' >&2
  fi
  if test "$attempt" -eq 3; then exit 1; fi
  sleep 3
done
echo 'Private sidecar SSH host key matches; socket stays inside the runner'
python3 - "$ip" "$image" <<'PY'
import json,sys
from pathlib import Path
Path('target.json').write_text(json.dumps(dict(ip=sys.argv[1],image=sys.argv[2])))
PY
"$PWD/browser/bin/python" "$here/hosted-fixture.py" deploy "$origin"
rm -f ssh/client
container="proof-$(cat deploy.uuid)"
for attempt in $(seq 1 45); do
  if [ "$(docker inspect "$container" --format '{{.State.Running}}' 2>/dev/null || :)" = true ]; then break; fi
  sleep 2
done
test "$(docker inspect "$container" --format '{{.State.Running}}')" = true
actual=$(docker inspect "$container" --format '{{.Image}}')
expected=$(docker image inspect "$image" --format '{{.Id}}')
test "$actual" = "$expected"
test "$(docker inspect "$container" --format '{{.Config.Image}}')" = "$image"
test -z "$(docker port "$container")"
endpoint=$(docker inspect "$container" --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}' | head -1)
[[ "$endpoint" =~ ^[0-9.]+$ ]]
status=$(curl --noproxy '*' -sS --retry 3 --retry-connrefused --max-time 5 -o /dev/null -w '%{http_code}' "http://$endpoint")
test "$status" = 200
printf 'Sidecar-deployed pinned fixture: image identity matches, private HTTP %s, published ports none\n' "$status"
