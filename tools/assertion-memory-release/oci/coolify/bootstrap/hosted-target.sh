#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$1
origin=$2
ip=$3
image=docker.io/library/nginx@sha256:7fc0fb4af7bf006aeb31aea88069976060f8f0a0a86b667126742cc17f4e31ae
test -n "${GITHUB_ACTIONS:-}" && test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test -x /usr/sbin/sshd || { echo 'Hosted runner prerequisite missing: /usr/sbin/sshd'; exit 1; }
test ! -e /data/coolify
echo 'Starting separate hosted Docker target acceptance'
gateway=$(docker network inspect coolify-smoke-target_front --format '{{(index .IPAM.Config 0).Gateway}}')
[[ "$gateway" =~ ^[0-9.]+$ && "$ip" =~ ^[0-9.]+$ ]]
test -z "$(ss -H -ltn '( sport = :22225 )')"
mkdir -m 700 ssh
ssh-keygen -q -t ed25519 -N "" -f ssh/host
ssh-keygen -q -t ed25519 -N "" -f ssh/client
printf 'restrict,from="%s" %s\n' "$ip" "$(cat ssh/client.pub)" > ssh/authorized_keys
cat >ssh/sshd_config <<CONFIG
AddressFamily inet
ListenAddress $gateway
Port 22225
HostKey $PWD/ssh/host
PidFile $PWD/ssh/pid
AuthorizedKeysFile $PWD/ssh/authorized_keys
StrictModes no
AllowUsers root
PermitRootLogin prohibit-password
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
DisableForwarding yes
PermitTTY no
PermitUserEnvironment no
UsePAM no
CONFIG
cleanup() {
  local rc=$?
  trap - EXIT
  if test -r ssh/pid; then sudo kill "$(cat ssh/pid)" 2>/dev/null || :; fi
  if test -f deploy.uuid; then
    local uuid
    uuid=$(cat deploy.uuid)
    if [[ "$uuid" =~ ^[a-z0-9]{20,32}$ ]]; then
      docker rm -f "proof-$uuid" >/dev/null 2>&1 || :
      docker network rm "$uuid" >/dev/null 2>&1 || :
    fi
  fi
  rm -rf ssh
  return "$rc"
}
trap cleanup EXIT
sudo install -d -m 0755 /run/sshd
sudo /usr/sbin/sshd -t -f "$PWD/ssh/sshd_config"
sudo /usr/sbin/sshd -f "$PWD/ssh/sshd_config" -E "$PWD/ssh/sshd.log"
python3 - "$gateway" "$image" <<'PY'
import json,sys
from pathlib import Path
Path('target.json').write_text(json.dumps(dict(gateway=sys.argv[1],image=sys.argv[2])))
PY
"$PWD/browser/bin/python" "$here/hosted-fixture.py" deploy "$origin"
container="proof-$(cat deploy.uuid)"
for attempt in $(seq 1 55); do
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
printf 'Deployed pinned fixture: image identity matches, private HTTP %s, published ports none\n' "$status"
