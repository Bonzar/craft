#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$1
origin=$2
coolify=$3
mode=$4
image=$FIXTURE_IMAGE
test "${GITHUB_ACTIONS:-}" = true && test "${RUNNER_ENVIRONMENT:-}" = github-hosted
target=coolify-smoke-target-ssh-target-1
test -z "$(docker port "$target")"
test "$(docker inspect "$target" --format '{{len .NetworkSettings.Networks}}')" = 1
test "$(docker network inspect coolify-smoke-target_fixture-target --format '{{.Internal}}')" = true
test "$(docker inspect "$target" --format '{{(index .NetworkSettings.Networks "coolify-smoke-target_fixture-target").IPAddress}}')" = 172.29.211.12
test "$(docker exec "$coolify" getent hosts ssh-target | awk '{print $1}')" = 172.29.211.12
docker exec "$coolify" ssh-keyscan -T 5 -p 22225 -t ed25519 ssh-target 2>/dev/null |
  awk '$2=="ssh-ed25519" {print $2,$3}' | sort -u > ssh/observed.pub
test "$(wc -l < ssh/observed.pub)" = 1
observed_pin=$(ssh-keygen -lf ssh/observed.pub -E sha256 | awk '{print $2}')
expected_pin=$(python3 -c 'import json;print(json.load(open("receipt.json"))["pin"])')
test "$expected_pin" = "$observed_pin"
echo 'Receiver DNS resolves the relocated sidecar; fingerprint matches the source pin'
if test "${FIXTURE_GIT_APP:-}" = 1; then
  # The Git Compose loader also executes git over SSH on the target itself.
  docker network connect coolify "$target"
  echo "Disposable Git target attached to its egress bridge, no ports published"
fi
"$PWD/browser/bin/python" "$here/hosted-fixture.py" "$mode" "$origin"
if test "${FIXTURE_WEBHOOK:-}" = 1; then
  denied=$(python3 -c 'import json;print(json.load(open("receipt.json"))["denied"])')
  test -z "$(docker ps -aq --filter "name=^/proof-base-$denied$" --filter "name=^/proof-visual-$denied$")"
  uuid=$(cat deploy.uuid)
  for name in base visual; do
    container="proof-$name-$uuid"
    ref=$(jq -er --arg name "$name" '.[$name]' release.json)
    for attempt in $(seq 1 45); do
      if test "$(docker inspect "$container" --format '{{.State.Running}}' 2>/dev/null || :)" = true; then break; fi
      sleep 2
    done
    test "$(docker inspect "$container" --format '{{.State.Running}}')" = true
    actual=$(docker inspect "$container" --format '{{.Image}}')
    test "$actual" = "$(docker image inspect "$ref" --format '{{.Id}}')"
    test "$(docker inspect "$container" --format '{{.Config.Image}}')" = "$ref"
    test -z "$(docker port "$container")"
    endpoint=$(docker inspect "$container" --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}' | head -1)
    [[ "$endpoint" =~ ^[0-9.]+$ ]]
    status=$(curl --noproxy '*' -sS --retry 3 --retry-connrefused --max-time 5 -o /dev/null -w '%{http_code}' "http://$endpoint")
    test "$status" = 200
    printf 'Webhook %s %s: %s image_id=%s private HTTP %s\n' "$mode" "$name" "$ref" "$actual" "$status"
  done
  exit
fi
if test "${FIXTURE_GIT_APP:-}" = 1; then exit 0; fi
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
if test "$mode" = start; then
  docker inspect "$container" --format '{{.Id}}' > deployed.container
else
  test "$(cat deployed.container)" = "$(docker inspect "$container" --format '{{.Id}}')"
fi
endpoint=$(docker inspect "$container" --format '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}' | head -1)
[[ "$endpoint" =~ ^[0-9.]+$ ]]
status=$(curl --noproxy '*' -sS --retry 3 --retry-connrefused --max-time 5 -o /dev/null -w '%{http_code}' "http://$endpoint")
test "$status" = 200
printf 'Restored target phase %s: pinned image matches, private HTTP %s, published ports none\n' "$mode" "$status"
