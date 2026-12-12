#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 && $1 == craft-platform-manager:* ]]
image=$1
bootstrap=$(cd -- "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d)
umask 077
export CRAFT_MANAGER_CONFIG_FILE="$scratch/manager.json"
export COMPOSE_PROJECT_NAME="craft-manager-cold-ci-$(openssl rand -hex 8)"
compose=(docker compose -f "$bootstrap/compose.base-test-one-call.yaml")
cleanup() {
    "${compose[@]}" down -v --timeout 10 >/dev/null || :
    rm -rf -- "$scratch"
}
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=portainer.craft.internal \
    -addext subjectAltName=DNS:portainer.craft.internal -keyout "$scratch/key.pem" -out "$scratch/chain.pem" > /dev/null 2>&1
python3 -B - "$scratch" <<'PY'
from pathlib import Path
import json, secrets, sys
root = Path(sys.argv[1])
chain = (root / "chain.pem").read_text()
(root / "manager.json").write_text(json.dumps(dict(server_ca=chain, server_chain=chain,
    server_key=(root / "key.pem").read_text(), admin_password=secrets.token_urlsafe(32))))
PY
portainer=portainer/portainer-ce@sha256:0896b627101b651102f4890968a39f6c245f05bf64f028f4723258cc831e2b3e
docker pull --platform linux/amd64 "$portainer"
[[ "$(docker image inspect --platform linux/amd64 --format '{{.Os}}/{{.Architecture}}' "$portainer")" == linux/amd64 ]]
export CRAFT_PORTAINER_ARCHIVE="$scratch/portainer.tar"
docker image save "$portainer" > "$CRAFT_PORTAINER_ARCHIVE"
export CRAFT_PORTAINER_ARCHIVE_SHA256
CRAFT_PORTAINER_ARCHIVE_SHA256=$(sha256sum < "$CRAFT_PORTAINER_ARCHIVE" | cut -d' ' -f1)
export CRAFT_MANAGER_PREBUILT_IMAGE="$image" CRAFT_MANAGER_PREBUILT_ID
CRAFT_MANAGER_PREBUILT_ID=$(docker image inspect --platform linux/amd64 --format '{{.Id}}' "$image")
docker buildx du --builder default --format '{{.ID}}' | LC_ALL=C sort -u > "$scratch/cache-before"
# Read-back uses the same release installer a VM normally calls, no network or lane config on the test runtime.
bash "$bootstrap/manager/start.sh"
outer=$("${compose[@]}" ps -q manager)
readback=$("${compose[@]}" exec -T manager /usr/local/bin/craft-manager accept)
[[ -n "$outer" && -n "$readback" ]]
[[ "$(docker inspect -f '{{.State.Health.Status}}' "$outer")" == healthy ]]
[[ "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$outer")" == 0 ]]
bash "$bootstrap/manager/start.sh"
[[ "$("${compose[@]}" ps -q manager)" == "$outer" ]]
[[ "$("${compose[@]}" exec -T manager /usr/local/bin/craft-manager accept)" == "$readback" ]]
docker buildx du --builder default --format '{{.ID}}' | LC_ALL=C sort -u > "$scratch/cache-after"
test -z "$(LC_ALL=C comm -13 "$scratch/cache-before" "$scratch/cache-after")"
echo 'Exact stock Manager cold and repeat bootstrap passed with no new default-builder cache records'
