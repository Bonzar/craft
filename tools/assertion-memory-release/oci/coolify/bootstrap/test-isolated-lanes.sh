#!/usr/bin/env bash
set -euo pipefail
umask 077
kit=$(cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
project="craft-commissioning-$(basename "$scratch" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
cd "$scratch"
cp "$kit/compose.yaml" "$kit/compose.commissioning.yaml" .
cp -r "$kit/commissioning" .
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
    "APP_URL": "http://coolify:8080", "DB_HOST": "postgres",
    "DB_USERNAME": "coolify", "DB_DATABASE": "coolify", "DB_PASSWORD": secrets.token_hex(24),
    "REDIS_HOST": "redis", "REDIS_PASSWORD": secrets.token_hex(24),
    "PUSHER_APP_ID": secrets.token_hex(12), "PUSHER_APP_KEY": secrets.token_hex(16),
    "PUSHER_APP_SECRET": secrets.token_hex(32), "ROOT_USERNAME": "CraftTestAdmin",
    "ROOT_USER_EMAIL": "fixture@example.invalid", "ROOT_USER_PASSWORD": "Aq7!" + secrets.token_hex(24),
}
Path("platform.env").write_text("".join(f"{key}={value}\n" for key, value in values.items()))
PY
dc() { docker compose --env-file platform.env -f compose.yaml -f compose.commissioning.yaml -p "$project" "$@"; }
cleanup() {
    dc down -v -t 3 >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
}
trap cleanup EXIT
dc config --format json | jq -e '[.services[] | .ports[]?] | length == 0' >/dev/null
snapshot() {
    dc exec -T postgres psql -X -qAt -v ON_ERROR_STOP=1 -U coolify -d coolify <<'SQL'
BEGIN READ ONLY;
SELECT p.name, e.name, s.name, s.uuid,
       CASE WHEN s.docker_compose_raw LIKE '%' || split_part(s.name, '-', 3) || '-' || e.name || '-state%'
                  AND s.docker_compose_raw NOT LIKE '%' ||
                    CASE split_part(s.name, '-', 3) WHEN 'base' THEN 'visual' ELSE 'base' END || '-' || e.name || '-state%'
             THEN 'volumes' ELSE 'missing' END
FROM services s JOIN environments e ON s.environment_id=e.id
JOIN projects p ON e.project_id=p.id
WHERE s.deleted_at IS NULL
ORDER BY p.name, s.uuid;
ROLLBACK;
SQL
}
up() {
    if ! dc up -d --build >start.log 2>&1; then
        echo "FAIL: isolated Compose start"
        dc ps -a --format 'table {{.Service}}\t{{.Status}}'
        grep -Ei 'failed to|not permitted|denied|timed out|no space' start.log | tail -3 || true
        exit 1
    fi
    local commission
    commission=$(dc ps -aq commission)
    dc logs --no-color --tail 15 commission
    test -n "$commission"
    if [ "$(timeout 160 docker wait "$commission")" != 0 ]; then
        dc logs --no-color --tail 15 commission
        exit 1
    fi
    dc logs --no-color --tail 8 commission

}
up
snapshot > first
if [ "$(wc -l < first)" != 4 ]; then
    printf 'Unexpected synthetic Service count: %s\n' "$(wc -l < first)"
    exit 1
fi
for product in base visual; do
    for lane in test prod; do
        name="craft-fixture-$product-$lane"
        grep -Eq "^$name[|]$lane[|]$name[|][a-z0-9]+[|]volumes$" first
    done
done
printf 'PASS: four independent product/environment Services with separate volume declarations\n'

up
snapshot > second
cmp first second
test "$(dc exec -T postgres psql -X -qAt -v ON_ERROR_STOP=1 -U coolify -d coolify -c 'SELECT count(*) FROM personal_access_tokens WHERE paused_at IS NULL')" = 0
printf 'PASS: identical second Compose invocation retained Service IDs; no active setup token or published ports\n'
