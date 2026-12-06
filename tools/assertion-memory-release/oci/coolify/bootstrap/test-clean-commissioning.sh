#!/usr/bin/env bash
set -euo pipefail
umask 077
kit=$(cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
project="craft-clean-api-$(basename "$scratch" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
cd "$scratch"
cp "$kit/compose.yaml" .
cat > no-ports.yaml <<'YAML'
services:
  coolify:
    ports: !reset []
YAML
python3 - <<'PY'
import base64
from pathlib import Path
import secrets

values = {
    "APP_ID": secrets.token_hex(16), "APP_NAME": "Coolify", "APP_ENV": "production",
    "APP_KEY": "base64:" + base64.b64encode(secrets.token_bytes(32)).decode(),
    "APP_URL": "http://127.0.0.1:18080", "DB_HOST": "postgres",
    "DB_USERNAME": "coolify", "DB_DATABASE": "coolify", "DB_PASSWORD": secrets.token_hex(24),
    "REDIS_HOST": "redis", "REDIS_PASSWORD": secrets.token_hex(24),
    "PUSHER_APP_ID": secrets.token_hex(12), "PUSHER_APP_KEY": secrets.token_hex(16),
    "PUSHER_APP_SECRET": secrets.token_hex(32), "ROOT_USERNAME": "CraftTestAdmin",
    "ROOT_USER_EMAIL": "fixture@example.test", "ROOT_USER_PASSWORD": "Aq7!" + secrets.token_hex(24),
}
Path("platform.env").write_text("".join(f"{key}={value}\n" for key, value in values.items()))
PY
dc() { docker compose --env-file platform.env -f compose.yaml -f no-ports.yaml -p "$project" "$@"; }
cleanup() {
    dc down -v -t 3 >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
}
trap cleanup EXIT
dc config --format json | jq -e '[.services[] | .ports[]?] | length == 0' >/dev/null
if ! dc up -d --wait --wait-timeout 150 >start.log 2>&1; then
    echo "FAIL: isolated Compose startup"
    grep -Ei "no space left|failed to|not permitted|unauthorized|denied|timed out|context canceled" start.log | tail -5 || true
    dc ps -a --format 'table {{.Service}}\t{{.Status}}'
    exit 1
fi
health=$(dc exec -T coolify curl --disable -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/health)
api=$(dc exec -T coolify curl --disable -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/v1/projects)
tokens=$(dc exec -T postgres psql -X -qAt -v ON_ERROR_STOP=1 -U coolify -d coolify -c 'SELECT count(*) FROM personal_access_tokens')
test "$health" = 200
test "$tokens" = 0
case "$api" in 401|403) ;; *) exit 1 ;; esac
printf 'PASS: isolated Coolify healthy (HTTP %s), API without credential HTTP %s, API tokens %s, no published ports\n' "$health" "$api" "$tokens"
