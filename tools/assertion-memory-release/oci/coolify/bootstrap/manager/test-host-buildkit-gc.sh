#!/usr/bin/env bash
set -euo pipefail
policy=$(cd "$(dirname "$0")" && pwd)/host-buildkit-gc.json
image=docker@sha256:7cf9bd36769c77fbcdad6eb3d272dff7036ce951202b264ff24918e361d68671
scratch=$(mktemp -d)
container=''
cleanup() {
    if [[ -n $container ]]; then docker rm -fv "$container" >/dev/null; fi
    rm -rf -- "$scratch"
}
trap cleanup EXIT

docker run --rm --network none --entrypoint dockerd \
    --mount "type=bind,src=$policy,dst=/policy.json,readonly" \
    "$image" --validate --config-file=/policy.json
# Lower only cache size thresholds to exercise real collection with small test data.
jq '.builder.gc.policy[0] |= (.reservedSpace="4MiB" | .maxUsedSpace="16MiB")' \
    "$policy" > "$scratch/pressure.json"
container=$(docker run -d --network none --privileged --tmpfs /var/lib/docker:rw,size=7g \
    --mount "type=bind,src=$scratch/pressure.json,dst=/policy.json,readonly" \
    --entrypoint dockerd "$image" --config-file=/policy.json \
    --host=unix:///var/run/docker.sock --bridge=none --iptables=false --ip6tables=false \
    --ip-forward=false --ip-masq=false)
for ((i=0; i<25; i++)); do
    if docker exec "$container" docker info --format '{{.ServerVersion}} {{.Driver}}' > "$scratch/engine" 2>/dev/null; then break; fi
    sleep 1
done
[[ $(<"$scratch/engine") == '29.10.1 overlayfs' ]]
docker exec "$container" docker buildx inspect default > "$scratch/builder"
grep -Eq '^Driver:[[:space:]]+docker$' "$scratch/builder"
grep -Fq 'BuildKit version: v0.35.1' "$scratch/builder"
docker exec -i "$container" sh -s <<'FIXTURE'
set -eu
cd "$(mktemp -d)"
printf 'FROM scratch\nCOPY keep /keep\nCMD ["/fixture"]\n' > Dockerfile
printf preserved > keep
docker build --provenance=false -q -t fixture:preserved .
docker volume create fixture-preserved
docker create --name fixture-preserved \
    --mount source=fixture-preserved,target=/data,volume-nocopy fixture:preserved >/dev/null
keeper=$(docker image inspect -f '{{.Id}}' fixture:preserved)
printf 'FROM scratch\nCOPY private /pressure\n' > Dockerfile
for round in 1 2 3; do
    dd if=/dev/urandom of=private bs=1M count=24 status=none
    docker build --output type=cacheonly . >/dev/null
done
for attempt in $(seq 1 20); do
    docker buildx du --format json > cache.ndjson
    if ! grep -Fq 'COPY private /pressure' cache.ndjson; then break; fi
    sleep 4
done
if grep -Fq 'COPY private /pressure' cache.ndjson; then
    echo 'BuildKit did not collect the private pressure records' >&2
    exit 1
fi
grep -F 'COPY keep /keep' cache.ndjson | grep -Fq '"Shared":true'
test "$(docker image inspect -f '{{.Id}}' fixture:preserved)" = "$keeper"
test "$(docker inspect -f '{{.Image}}' fixture-preserved)" = "$keeper"
test "$(docker volume inspect -f '{{.Name}}' fixture-preserved)" = fixture-preserved
echo 'BuildKit collected private records and retained the shared record, image, container and volume'
FIXTURE
