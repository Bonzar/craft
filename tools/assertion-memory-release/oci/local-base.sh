#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $# == 2 && $1 =~ ^[0-9a-f]{40}$ ]] || { echo 'Usage: bash local-base.sh EXACT_COMMIT PRIVATE_INPUT_JSON' >&2; exit 2; }
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
source_sha=$(git -C "$repo" rev-parse --verify "$1^{commit}")
[[ $source_sha == "$1" ]]
input=$(realpath -e -- "$2")
[[ $(stat -c '%u:%a' "$input") == "$(id -u):600" && -f $input ]]
mapfile -t approved < <(python3 - "$input" <<'PY'
import json, pathlib, sys
p = json.load(open(sys.argv[1]))
for key in ("approved_vless_profile", "approved_codex_home"):
    if p.get(key):
        value = pathlib.Path(p[key]).resolve(strict=True)
        if any(c in str(value) for c in "\r\n,"):
            raise SystemExit("Unsupported approved input path")
        print(value)
    else:
        print("")
PY
)
[[ ${#approved[@]} == 2 && -f ${approved[0]} && -d ${approved[1]} && -f ${approved[1]}/auth.json ]] ||
  { echo 'Live smoke requires an authorized VLESS profile and a separate approved Codex home' >&2; exit 3; }
[[ $(stat -c '%u:%a' "${approved[0]}") == '10000:600' ]] ||
  { echo 'VLESS input must be owner-readable only by the Base UID 10000' >&2; exit 3; }
docker_root=$(docker info --format '{{.DockerRootDir}}')
test -n "$docker_root"
# Account for the payload, saved image and fresh VFS copies before building locally.
available=$(df -Pm "${TMPDIR:-/tmp}" "$docker_root" | awk 'NR>1 && (!min || $4<min) {min=$4} END {print min+0}')
[[ $available -ge 4096 ]] ||
  { printf 'Insufficient local scratch disk: %s MiB available; require 4096 MiB\n' "$available" >&2; exit 4; }
work=$(mktemp -d)
suffix=${work##*.}
suffix=${suffix,,}
service=craft-local-base-$suffix
export SOURCE_SHA="$source_sha"
export RELEASE_TAG=assertion-memory-v0.0.0
export IMAGE_TAG="$service:local"
export GITHUB_OUTPUT="$work/outputs"
container_id=
volume_id=
cleanup() {
  if [[ -n $container_id ]]; then docker container rm -f "$container_id" >/dev/null 2>&1 || true; fi
  if [[ -n $volume_id ]]; then docker volume rm "$volume_id" >/dev/null 2>&1 || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
git clone --quiet --shared --no-checkout "$repo" "$work/src"
git -C "$work/src" remote remove origin
git -C "$work/src" checkout --quiet --detach "$SOURCE_SHA"
git -C "$work/src" tag "$RELEASE_TAG" "$SOURCE_SHA"
recipes="$work/src/tools/assertion-memory-release/oci"
recipe=$(jq -er '[.[] | select(.product=="base")] | select(length==1) | .[0].dockerfile' "$work/src/.github/release-services/catalog.json")
[[ "$recipe" =~ ^[a-zA-Z0-9_/.-]+$ && "$recipe" != *..* ]]
(cd "$work/src"; bash "$recipes/pack-image.sh" "$work/src/$recipe" "$work/pack" base)
bash "$recipes/audit-saved-image.sh" "$work/pack/output/image.tar.gz"
expected=$(docker image inspect "$IMAGE_TAG" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
[[ $expected == "$SOURCE_SHA" ]]
volume_id=$(docker volume create "$service")
docker run --rm --network none --user 0:0 -v "$service:/state" --entrypoint python "$IMAGE_TAG" -c '
import json, os, pathlib, secrets
root=pathlib.Path("/state")
config={"stage":"test","state_directory":"/state","public_origin":"https://craft-local.example.invalid","browser_port":8891,"private_port":8893,"private_token_file":"/state/mcp-token","service":{"provider":"codex","command":["/opt/craft/codex-via-vless.sh"],"model":"gpt-6.2-sol"}}
os.chown(root,10000,10000)
root.chmod(0o700)
for name, data in {"base.json":json.dumps(config),"owner-password":"A!a9"+secrets.token_hex(32),"mcp-token":secrets.token_hex(32)}.items():
    path=root/name
    with open(path,"x",encoding="ascii") as f:
        f.write(data)
        os.fchmod(f.fileno(),0o600)
        os.fchown(f.fileno(),10000,10000)
'
container_id=$(docker run --detach --name "$service" --cap-drop ALL --security-opt no-new-privileges \
  -v "$service:/state" \
  --mount "type=bind,source=${approved[0]},target=/run/craft-private/xray.json,readonly" \
  --mount "type=bind,source=${approved[1]},target=/run/codex-home,readonly" \
  -e CRAFT_BASE_VLESS=1 -e CODEX_HOME=/run/codex-home -e ASSERTION_RUNTIME_CONFIG=/state/base.json "$IMAGE_TAG")
for attempt in {1..30}; do
  if docker exec "$service" python -c 'import urllib.request; urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8891/api/v1/health",headers={"Host":"craft-local.example.invalid"}),timeout=2)' 2>/dev/null; then break; fi
  sleep 1
done
docker exec "$service" python -c 'import urllib.request; r=urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8891/api/v1/health",headers={"Host":"craft-local.example.invalid"}),timeout=5); print("Base health",r.status)'
docker exec -i "$service" python - < "$recipes/base-vless/local-live-smoke.py"
