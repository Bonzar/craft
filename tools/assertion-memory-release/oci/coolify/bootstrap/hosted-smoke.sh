#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "$0")" && pwd)
test "${GITHUB_ACTIONS:-}" = true && test "${RUNNER_ENVIRONMENT:-}" = github-hosted
temp=$(mktemp -d)
cd "$temp"
src=(docker compose -p coolify-smoke-source -f compose.yaml -f source.no-ports.yaml)
dst=(docker compose -p coolify-smoke-target -f compose.import.yaml -f compose.import.no-ports.yaml -f compose.hosted-sidecar.yaml)
cleanup() {
  result=$?
  trap - EXIT
  if "${src[@]}" --env-file platform.env down -v --timeout 5 >/dev/null 2>&1 &&
     "${dst[@]}" down -v --timeout 5 >/dev/null 2>&1; then
    echo "Synthetic Compose projects cleaned up"
  else
    echo "Synthetic cleanup incomplete" >&2
    result=1
  fi
  if test -f deploy.uuid; then
    uuid=$(cat deploy.uuid)
    if [[ "$uuid" =~ ^[a-z0-9]{20,32}$ ]]; then
      docker rm -f "proof-$uuid" >/dev/null 2>&1 || :
      docker network rm "$uuid" >/dev/null 2>&1 || :
    fi
  fi
  rm -rf -- "$temp"
  exit "$result"
}
trap cleanup EXIT
cp "$here"/{compose.yaml,compose.import.yaml,compose.import.no-ports.yaml,compose.hosted-sidecar.yaml} .
cp -r "$here/hosted-sidecar" .
chmod 0644 hosted-sidecar/startup.sh
cp -r "$here/import" .
# The bind-mounted launcher runs as www-data. It contains no credentials.
chmod 0644 import/start-coolify.sh
cat > source.no-ports.yaml <<'YAML'
services:
  coolify:
    ports: !reset []
    networks:
      default:
        ipv4_address: 172.29.210.10
networks:
  default:
    ipam:
      config:
        - subnet: 172.29.210.0/24
YAML
python3 - <<'PY'
from pathlib import Path
import base64,secrets
def value(): return secrets.token_hex(24)
settings=dict(APP_ID=value(),APP_KEY='base64:'+base64.b64encode(secrets.token_bytes(32)).decode(),
              DB_PASSWORD=value(),REDIS_PASSWORD=value(),PUSHER_APP_ID=value(),
              PUSHER_APP_KEY=value(),PUSHER_APP_SECRET=value())
def env(path, values):
    path.write_text(''.join(f'{k}={v}\n' for k,v in values.items()))
env(Path('platform.env'),settings|dict(APP_URL='http://172.29.210.10:8080',ROOT_USERNAME='Synthetic',
    ROOT_USER_EMAIL='synthetic@example.invalid',ROOT_USER_PASSWORD='Aa1!'+value(),DB_HOST='postgres',
    DB_USERNAME='coolify',DB_DATABASE='coolify',REDIS_HOST='redis'))
bundle=Path('bundle'); bundle.mkdir(mode=0o700)
env(bundle/'platform.env',settings|dict(APP_URL='http://127.0.0.1:18080',DB_PASSWORD=value(),REDIS_PASSWORD=value()))
PY
python3 -m venv "$temp/browser"
"$temp/browser/bin/pip" -q --disable-pip-version-check install playwright==1.56.0
export HOSTED_CHROME
HOSTED_CHROME=$(command -v google-chrome || command -v chromium)
"${src[@]}" --env-file platform.env up -d --wait --wait-timeout 180
for container in $("${src[@]}" --env-file platform.env ps -q); do test -z "$(docker port "$container")"; done
"$temp/browser/bin/python" "$here/hosted-fixture.py" prepare http://172.29.210.10:8080
"${src[@]}" --env-file platform.env exec -T postgres pg_dump -Fc -U coolify -d coolify > bundle/instance.dmp
test -s bundle/instance.dmp
tar -C bundle -cf restore.tar instance.dmp platform.env
test "$(stat -c %a restore.tar)" = 600
# Remove source containers and their secrets before starting the receiver.
"${src[@]}" --env-file platform.env down -v --timeout 5 >/dev/null 2>&1
rm -f bundle/instance.dmp bundle/platform.env
if ! "${dst[@]}" up -d --wait --wait-timeout 180; then
  c=$("${dst[@]}" ps -aq coolify)
  if test -n "$c"; then
    docker inspect "$c" --format 'Recipient process exit={{.State.ExitCode}}'
    docker logs --tail 100 "$c" 2>&1 | python3 -c '
import sys
s=sys.stdin.read().lower()
for tag in ("permission denied", "no such file", "sqlstate", "connection refused", "could not open", "not found", "error"):
    if tag in s: print("Recipient log category:", tag)
' || :
  fi
  exit 1
fi
for container in $("${dst[@]}" ps -q); do test -z "$(docker port "$container")"; done
c=$("${dst[@]}" ps -q coolify)
ip=$(docker inspect "$c" --format '{{range $k,$v := .NetworkSettings.Networks}}{{if eq $k "coolify-smoke-target_front"}}{{$v.IPAddress}}{{end}}{{end}}')
[[ "$ip" =~ ^[0-9.]+$ ]]
"$temp/browser/bin/python" "$here/hosted-fixture.py" verify "http://$ip:8080"
"${dst[@]}" up -d --wait --wait-timeout 90
"$temp/browser/bin/python" "$here/hosted-fixture.py" verify "http://$ip:8080"
test "$c" = "$("${dst[@]}" ps -q coolify)"
echo "Repeated Compose start preserved the restored resource; no published ports"

bash "$here/hosted-target.sh" "$here" "http://$ip:8080" "$c"
"${dst[@]}" up -d --wait --wait-timeout 90
bash "$here/hosted-target.sh" "$here" "http://$ip:8080" "$c"
test "$c" = "$("${dst[@]}" ps -q coolify)"
