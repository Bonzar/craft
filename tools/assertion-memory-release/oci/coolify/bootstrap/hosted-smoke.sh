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
  if { test -f source-stopped || "${src[@]}" --env-file platform.env down -v --timeout 5 >/dev/null 2>&1; } &&
     "${dst[@]}" down -v --timeout 5 >/dev/null 2>&1; then
    echo "Synthetic Compose projects cleaned up"
  else
    echo "Synthetic cleanup incomplete" >&2
    result=1
  fi
  if test -f deploy.uuid; then
    uuid=$(cat deploy.uuid)
    if [[ "$uuid" =~ ^[a-z0-9]{20,32}$ ]]; then
      docker rm -f "proof-$uuid" "proof-base-$uuid" "proof-visual-$uuid" >/dev/null 2>&1 || :
      docker network rm "$uuid" >/dev/null 2>&1 || :
    fi
  fi
  if test "${FIXTURE_GIT_APP:-}" = 1; then
    for component in base visual b-base b-visual; do
      mapfile -t containers < <(docker ps -aq --filter "label=com.docker.compose.service=craft-git-$component")
      if (("${#containers[@]}" > 0)); then docker rm -f "${containers[@]}" >/dev/null || result=1; fi
    done
  fi
  if test -f owns-coolify-network; then
    docker network rm coolify >/dev/null || result=1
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
      fixture-target:
        ipv4_address: 172.29.211.10
  ssh-target:
    build: ./hosted-sidecar
    networks:
      fixture-target:
        ipv4_address: 172.29.211.11
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - fixture-identity:/identity
    healthcheck:
      test: ["CMD-SHELL", "ssh-keyscan -T 2 -t ed25519 -p 22225 127.0.0.1 2>/dev/null | grep -q ssh-ed25519"]
      interval: 3s
      timeout: 3s
      retries: 15
networks:
  default:
    ipam:
      config:
        - subnet: 172.29.210.0/24
  fixture-target:
    internal: true
    ipam:
      config:
        - subnet: 172.29.211.0/24
volumes:
  fixture-identity:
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
if test "${FIXTURE_WEBHOOK:-}" = 1; then
  cp "$here/hosted-webhook-release.json" release.json
  chmod 0400 release.json
fi
export FIXTURE_IMAGE=docker.io/library/nginx@sha256:7fc0fb4af7bf006aeb31aea88069976060f8f0a0a86b667126742cc17f4e31ae
mkdir -m 700 ssh
"${src[@]}" --env-file platform.env exec -T ssh-target cat /identity/host.pub > ssh/host.pub
"${src[@]}" --env-file platform.env exec -T ssh-target cat /identity/client > ssh/client
"$temp/browser/bin/python" "$here/hosted-fixture.py" prepare http://172.29.210.10:8080
rm -f ssh/client
expected_token_count=1
if test "${FIXTURE_GIT_APP:-}" = 1; then expected_token_count=2; fi
test "$("${src[@]}" --env-file platform.env exec -T postgres psql -X -At -U coolify -d coolify   -c 'SELECT count(*) FROM personal_access_tokens')" = "$expected_token_count"
"${src[@]}" --env-file platform.env exec -T ssh-target cat /identity/host > bundle/target-host
"${src[@]}" --env-file platform.env exec -T ssh-target cat /identity/client.pub > bundle/target-client.pub
"${src[@]}" --env-file platform.env exec -T postgres pg_dump -Fc -U coolify -d coolify > bundle/instance.dmp
test -s bundle/instance.dmp
tar -C bundle -cf restore.tar instance.dmp platform.env target-client.pub target-host
test "$(stat -c %a restore.tar)" = 600
"${src[@]}" --env-file platform.env down -v --timeout 5 >/dev/null 2>&1
rm -rf bundle
# Keep an empty Compose input solely so cleanup never reuses the source credentials.
touch source-stopped
rm -f platform.env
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
verify_fixed_source() {
  local uuid expected observed
  uuid=$(python3 -c 'import json;print(json.load(open("receipt.json"))["allowed"])')
  [[ "$uuid" =~ ^[a-z0-9]{20,32}$ ]]
  expected=$(python3 "$here/hosted-fixture.py" compose unused | sha256sum | cut -d ' ' -f1)
  observed=$("${dst[@]}" exec -T postgres psql -X -At -U coolify -d coolify \
    -c "SELECT encode(sha256(convert_to(docker_compose_raw, 'UTF8')), 'hex') FROM services WHERE uuid='$uuid'")
  test "$expected" = "$observed"
  echo "Stored Compose SHA256 matches the pinned release manifest"
}
verify_target() {
  local expected_server identity
  expected_server=$(python3 -c 'import json;print(json.load(open("receipt.json"))["server"])')
  identity=$("${dst[@]}" exec -T postgres psql -X -At -U coolify -d coolify     -c "SELECT uuid || '|' || ip FROM servers WHERE name='Portable synthetic sidecar'")
  test "$identity" = "$expected_server|ssh-target"
  test "$("${dst[@]}" exec -T postgres psql -X -At -U coolify -d coolify     -c 'SELECT count(*) FROM personal_access_tokens')" = "$expected_token_count"
  if test "${FIXTURE_WEBHOOK:-}" = 1; then verify_fixed_source; fi
  bash "$here/hosted-target.sh" "$here" "http://$ip:8080" "$c" "$1"
  if test "${FIXTURE_WEBHOOK:-}" = 1; then verify_fixed_source; fi
}
if test "${FIXTURE_GIT_APP:-}" = 1; then
  # A normal Coolify deployment target has this private Docker bridge.
  # The disposable SSH target deliberately skipped the host installer.
  if ! docker network inspect coolify >/dev/null 2>&1; then
    docker network create coolify >/dev/null
    touch owns-coolify-network
    echo 'Prepared standard Coolify Docker network on the disposable runner'
  fi
  exec 9>release-lane.lock
  flock -n 9
  if flock -n release-lane.lock true; then
    echo "Concurrent lane request unexpectedly acquired lock" >&2
    exit 1
  fi
  echo "Concurrent real-fixture lane lock rejected"
  python3 "$here/hosted-release-receipt.py" self-test
  export FIXTURE_TAG FIXTURE_DEPLOY_REV FIXTURE_EXPECTED_IMAGES
  uuid=$(python3 -c 'import json; print(json.load(open("receipt.json"))["allowed"])')
  [[ "$uuid" =~ ^[a-z0-9]{20,32}$ ]]
  read_pin() {
    "${dst[@]}" exec -T postgres psql -X -At -U coolify -d coolify \
      -c "SELECT git_commit_sha FROM applications WHERE uuid='$uuid'"
  }
  compare_pin() {
    if test "$(read_pin)" != "$1"; then
      echo "Rejected stale expected Git pin before PATCH"
      return 1
    fi
  }
  history() {
    "$temp/browser/bin/python" "$here/hosted-fixture.py" deployments "http://$ip:8080"
  }
  history_ids() {
    jq -ce 'map(.deployment_uuid) | sort'
  }
  claim_deployment() {
    local candidate
    candidate=$(history | jq -ce --argjson baseline "$1" --arg revision "$2" '
      map(select(.deployment_uuid as $id | ($baseline | index($id)) == null))
      | select(length == 1) | .[0]
      | select(.commit == $revision and (.status | IN("queued", "in_progress", "finished")))
    ') || { echo "Ambiguous webhook state: refusing another POST" >&2; return 1; }
    printf '%s\n' "$candidate"
  }
  expected_previous=$FIXTURE_GIT_SHA
  if compare_pin "$FIXTURE_GIT_SHA_B"; then exit 1; fi
  for phase in accept-a accept-b replay-a; do
    case "$phase" in
      accept-a|replay-a)
        FIXTURE_TAG=fixture-a
        FIXTURE_DEPLOY_REV=$FIXTURE_GIT_SHA
        ;;
      accept-b)
        FIXTURE_TAG=fixture-b
        FIXTURE_DEPLOY_REV=$FIXTURE_GIT_SHA_B
        ;;
    esac
    FIXTURE_EXPECTED_IMAGES="$PWD/$FIXTURE_TAG.images.json"
    git -C "$here" show "$FIXTURE_DEPLOY_REV:tools/assertion-memory-release/oci/coolify/bootstrap/hosted-git-compose.yaml" |
      awk '/image:/ {print $2}' | jq -Rn '[inputs] | {base:.[0],visual:.[1]}' > "$FIXTURE_EXPECTED_IMAGES"
    if test "$phase" = replay-a; then
      python3 "$here/hosted-release-receipt.py" verify "$FIXTURE_TAG" "$FIXTURE_DEPLOY_REV" "$FIXTURE_EXPECTED_IMAGES"
    fi
    compare_pin "$expected_previous"
    baseline=$(history | history_ids)
    # An incomplete send may never be inferred solely from an empty queue.
    if test "$phase" = accept-b; then
      if claim_deployment "$baseline" "$FIXTURE_DEPLOY_REV"; then exit 1; fi
    fi
    if test "$expected_previous" != "$FIXTURE_DEPLOY_REV"; then
      "$temp/browser/bin/python" "$here/hosted-fixture.py" pin "http://$ip:8080"
    fi
    test "$(read_pin)" = "$FIXTURE_DEPLOY_REV"
    echo "Application $uuid pinned to $FIXTURE_DEPLOY_REV before webhook"
    if test "$phase" = accept-b; then
      # Stop after the PATCH client exits. The runner still owns the lane lock
      # and knows the webhook client has not been started.
      test "$(history | history_ids)" = "$baseline"
      FIXTURE_TAG=fixture-a FIXTURE_DEPLOY_REV="$FIXTURE_GIT_SHA" \
        FIXTURE_EXPECTED_IMAGES="$PWD/fixture-a.images.json" bash "$here/hosted-git-observe.sh"
      echo "After PATCH interruption: pin B, both runtime images still A; safe to send exactly once"
    fi
    # The sidecar need only attach to the egress bridge once per recipient.
    if test -f git-sidecar-attached; then
      "$temp/browser/bin/python" "$here/hosted-fixture.py" start "http://$ip:8080"
    else
      verify_target start
      touch git-sidecar-attached
    fi
    test "$(cat deploy.uuid)" = "$uuid"
    if test "$phase" = accept-b; then
      # Discard the sender's confirmation; recovery may use only the history
      # and the pre-send baseline held under this lane's exclusive lock.
      rm deployment.uuid
      recovered=$(claim_deployment "$baseline" "$FIXTURE_DEPLOY_REV")
      deployment=$(jq -er .deployment_uuid <<< "$recovered")
      printf 'Lost webhook confirmation: reclaimed same deployment with status=%s; no second POST\n' "$(jq -r .status <<< "$recovered")"
    else
      deployment=$(cat deployment.uuid)
    fi
    [[ "$deployment" =~ ^[a-z0-9]{20,32}$ ]]
    for attempt in $(seq 1 75); do
      row=$("${dst[@]}" exec -T postgres psql -X -At -U coolify -d coolify \
        -c "SELECT status || '|' || commit FROM application_deployment_queues WHERE deployment_uuid='$deployment'")
      case "$row" in finished\|*) break ;; failed\|*|cancelled\|*) echo "Coolify deployment terminal state: ${row%%|*}"; break ;; esac
      sleep 2
    done
    if test "$row" != "finished|$FIXTURE_DEPLOY_REV"; then
      printf 'Observed queue state and commit: %s\n' "$row"
      "${dst[@]}" exec -T postgres psql -X -At -U coolify -d coolify \
        -c "SELECT logs FROM application_deployment_queues WHERE deployment_uuid='$deployment'" |
        python3 -c 'import json, re, sys
raw = sys.stdin.read().strip()
for entry in json.loads(raw):
    text = str(entry.get("output", ""))
    if not re.search(r"error|fail|not found|starting|pulling|cloning|importing", text, re.I):
        continue
    # Publish only approved diagnostic atoms, never free-form logs or commands.
    for pattern in (
        r"(?i)network [a-z0-9_.-]{1,50} not found",
        r"(?i)(?:git|docker|docker-compose|bash|curl|openssl|tar|sudo|jq): (?:command )?not found",
        r"(?i)no such (?:container|image|network|file or directory)",
        r"(?i)fatal: (?:repository|reference|remote branch|not a git repository)",
        r"(?i)compose file (?:not found|is missing)",
        r"(?i)could not (?:resolve host|read username|find)",
        r"(?i)(?:manifest unknown|permission denied|not a valid object name|does not exist|host key verification failed|invalid reference format|could not open a connection)",
        r"(?i)(?:starting new application|starting deployment|preparing container|cloning repository|importing|pulling images|deployment failed|building docker image|docker compose)",
    ):
        for match in re.findall(pattern, text):
            print("Deployment diagnostic:", match[:100])'
      exit 1
    fi
    echo "Coolify queue recorded successful exact Git revision $FIXTURE_DEPLOY_REV"
    bash "$here/hosted-git-observe.sh"
    test "$(read_pin)" = "$FIXTURE_DEPLOY_REV"
    expected_previous=$FIXTURE_DEPLOY_REV
    if test "$phase" = accept-b; then
      test ! -e fixture-b.accepted.json
      # Resume after successful runtime observation but before receipt creation.
      recovered=$(claim_deployment "$baseline" "$FIXTURE_DEPLOY_REV")
      jq -e --arg id "$deployment" '.deployment_uuid == $id and .status == "finished"' <<< "$recovered" >/dev/null
      bash "$here/hosted-git-observe.sh"
      test "$(read_pin)" = "$FIXTURE_DEPLOY_REV"
      receipt_history=$(history | history_ids)
      test "$receipt_history" = "$(jq -c --arg id "$deployment" '. + [$id] | sort' <<< "$baseline")"
      echo "Finished without receipt: matching revision, two live digests and health re-observed; receipt only"
    fi
    if test "$phase" = replay-a; then
      python3 "$here/hosted-release-receipt.py" verify-replay "$FIXTURE_TAG" "$FIXTURE_DEPLOY_REV" "$FIXTURE_EXPECTED_IMAGES"
    else
      python3 "$here/hosted-release-receipt.py" record "$FIXTURE_TAG" "$FIXTURE_DEPLOY_REV" "$FIXTURE_EXPECTED_IMAGES"
      if test "$phase" = accept-b; then
        test "$(history | history_ids)" = "$receipt_history"
        echo "B receipt saved; API history proves exactly one deployment added"
      fi
    fi
  done
  exit
fi
verify_target start
"${dst[@]}" up -d --wait --wait-timeout 90
verify_target verify
test "$c" = "$("${dst[@]}" ps -q coolify)"
echo "Repeat kept the restored server UUID, DNS name and service UUID; no second deployment"
