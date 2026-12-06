#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
secret=$(openssl rand -hex 16)
password="A!a9${secret}"
echo "::add-mask::$secret"
echo "::add-mask::$password"
app_key=$(openssl rand -base64 32)
echo "::add-mask::$app_key"
cat > platform.env <<ENV
APP_ID=$secret
APP_NAME=Coolify
APP_KEY=base64:$app_key
APP_URL=http://coolify:8080
DB_HOST=postgres
DB_USERNAME=coolify
DB_DATABASE=coolify
DB_PASSWORD=$secret
REDIS_HOST=redis
REDIS_PASSWORD=$secret
PUSHER_APP_ID=$secret
PUSHER_APP_KEY=$secret
PUSHER_APP_SECRET=$secret
ROOT_USERNAME=CraftTestAdmin
ROOT_USER_EMAIL=owner@example.invalid
ROOT_USER_PASSWORD=$password
ENV
compose=(docker compose -p craft-nested-coolify --env-file platform.env -f compose.yaml -f compose.commissioning.yaml -f compose.nested.yaml)
cleanup() {
  "${compose[@]}" down -v
  rm -f platform.env
}
trap cleanup EXIT
cfg=$("${compose[@]}" config --format json | jq -e '[.services | to_entries[] | select(.value.privileged==true) | .key] == ["engine"] and all(.services[]; ((.ports // []) | length) == 0 and .network_mode != "host" and all((.volumes // [])[]; .type != "bind"))')
test "$cfg" = true
"${compose[@]}" up -d --build
check_commission() {
  local id exit_code
  id=$("${compose[@]}" ps -aq commission)
  exit_code=$(timeout 240 docker wait "$id")
  "${compose[@]}" logs --no-log-prefix commission
  test "$exit_code" = 0
}
check_commission
first=$("${compose[@]}" logs --no-log-prefix commission | grep '^resource ' | sort -u)
test "$(wc -l <<< "$first")" -eq 4
expected=$(jq -r .base commissioning/hosted-webhook-release.json)
inner() { "${compose[@]}" exec -T engine docker "$@"; }
for iteration in {1..30}; do
  container=$(inner ps -q --filter label=com.docker.compose.service=base)
  if [[ -n "$container" ]]; then
    break
  fi
  sleep 2
done
if [[ -z "$container" ]]; then
  echo 'No running synthetic Base container found on nested daemon'
  inner ps -a --format '{{.Names}} {{.Status}} {{.Image}}'
  exit 1
fi
expected_id=$(inner image inspect "$expected" --format '{{.Id}}')
actual_id=$(inner inspect "$container" --format '{{.Image}}')
test "$actual_id" = "$expected_id"
if docker container inspect "$container" >/dev/null 2>&1 ||
   [[ -n "$(docker ps -aq --filter label=com.docker.compose.service=base)" ]]; then
  echo 'Unexpected synthetic application container on outer daemon'
  exit 1
fi
ip=$(inner inspect "$container" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
"${compose[@]}" exec -T engine wget -q -O /dev/null -T 5 "http://$ip/"
echo "Nested Base TEST health HTTP 200, image $actual_id, absent from outer daemon"

"${compose[@]}" up -d
check_commission
second=$("${compose[@]}" logs --no-log-prefix commission | grep '^resource ' | sort -u)
test "$first" = "$second"
echo 'Four stable Coolify resources and observed nested image'
