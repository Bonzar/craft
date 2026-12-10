#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CRAFT_MANAGER_CONFIG_FILE:?path to the closed manager JSON}"
digest=0896b627101b651102f4890968a39f6c245f05bf64f028f4723258cc831e2b3e
id=sha256:61c85c01de8f04200a01a42dadf9a23ff9961ee37bb12fdb6d6634034e4cb902
printf '%s  %s\n' "$digest" manager/portainer-manifest.json | sha256sum -c - >/dev/null
# The exact manifest digest seals its config digest; Docker verifies the
# fixed config ID and architecture before use, so the host needs no jq.

compose_files=(-f compose.base-test-one-call.yaml)
manager_build=(--build)
override=''
lane_dir=''
stages=()
test_enabled=false
prod_enabled=false
for flag in "$@"; do
    case "$flag" in
        --test-lane) ! "$test_enabled" || exit 2; test_enabled=true ;;
        --prod-lane) ! "$prod_enabled" || exit 2; prod_enabled=true ;;
        *) exit 2 ;;
    esac
done
if "$test_enabled"; then stages+=(test); fi
if "$prod_enabled"; then
    stages+=(prod)
    if ! "$test_enabled"; then
        # PROD-only is supported for a genuinely PROD-only config, never
        # as a way to omit an existing TEST mount or browser route.
        python3 -B -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit("Configured TEST requires explicit --test-lane with PROD" if "test" in d or "test_lane" in d else None)' "$CRAFT_MANAGER_CONFIG_FILE"
    fi
fi
cleanup_override() {
    if [[ -n $override ]]; then rm -f -- "$override"; fi
    if [[ -n $lane_dir ]]; then rm -rf -- "$lane_dir"; fi
}
trap cleanup_override EXIT
archive=${CRAFT_PORTAINER_ARCHIVE:-}
if [[ -n $archive ]]; then
    : "${CRAFT_PORTAINER_ARCHIVE_SHA256:?trusted transfer checksum}"
    [[ $CRAFT_PORTAINER_ARCHIVE_SHA256 =~ ^[a-f0-9]{64}$ ]]
    test "$(sha256sum < "$archive" | cut -d' ' -f1)" = "$CRAFT_PORTAINER_ARCHIVE_SHA256"
fi
if ! "$test_enabled" && ! "$prod_enabled"; then
    python3 -B -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit("Manager-owned native gateway requires explicit runtime lanes" if "native_gate" in d else None)' "$CRAFT_MANAGER_CONFIG_FILE"
fi
if "$test_enabled" || "$prod_enabled"; then
    lane_dir=$(mktemp -d)
    # Validate every explicit lane before touching generated config or Docker.
    for stage in "${stages[@]}"; do
        python3 -B manager/render-test-lane.py --stage "$stage" "$CRAFT_MANAGER_CONFIG_FILE" \
            "$lane_dir/$stage.compose.json" "$lane_dir/$stage.owner-https.conf"
        compose_files+=(-f "$lane_dir/$stage.compose.json")
    done
fi
manager_ref=${CRAFT_MANAGER_PREBUILT_IMAGE:-}
manager_archive=${CRAFT_MANAGER_PREBUILT_ARCHIVE:-}
if [[ -n $manager_archive ]]; then
    : "${CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256:?verified signed release archive checksum}"
    [[ $CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256 =~ ^[a-f0-9]{64}$ ]]
    [[ -n $manager_ref && -n $archive ]] || exit 1
    test "$(sha256sum < "$manager_archive" | cut -d' ' -f1)" = "$CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256"
fi
if [[ -n $manager_ref ]]; then
    : "${CRAFT_MANAGER_PREBUILT_ID:?expected verified local manager image ID}"
    [[ $manager_ref =~ ^(ghcr\.io/bonzar/)?craft-platform-manager(:[A-Za-z0-9_.-]+|@sha256:[a-f0-9]{64})$ ]]
    [[ $CRAFT_MANAGER_PREBUILT_ID =~ ^sha256:[a-f0-9]{64}$ ]]
    if [[ -n $manager_archive ]]; then
        # Both sealed archive checks ran above. No instance changes before
        # selecting and verifying the exact loaded linux/amd64 image.
        docker load --input "$manager_archive" >/dev/null
    fi
    test "$(docker image inspect --platform linux/amd64 --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$manager_ref")" = "$CRAFT_MANAGER_PREBUILT_ID linux/amd64"
    if [[ -n $lane_dir ]]; then
        test "$(docker image inspect --platform linux/amd64 --format '{{index .Config.Labels "io.github.bonzar.craft.test-lane-contract"}}' "$manager_ref")" = 1 || {
            echo 'TEST lane requires a verified manager image with lane contract 1' >&2
            exit 1
        }
    fi
    if "$prod_enabled"; then
        test "$(docker image inspect --platform linux/amd64 --format '{{index .Config.Labels "io.github.bonzar.craft.prod-lane-contract"}}' "$manager_ref")" = 1 || {
            echo 'PROD lane requires a verified manager image with PROD lane contract 1' >&2; exit 1;
        }
    fi
    override=$(mktemp)
    chmod 0600 "$override"
    printf 'services:\n  manager:\n    image: "%s"\n    platform: linux/amd64\n    pull_policy: never\n' "$manager_ref" > "$override"
    compose_files+=(-f "$override")
    manager_build=(--no-build --pull never)
fi
compose() { docker compose "${compose_files[@]}" "$@"; }
source_docker() {
    if [[ -n ${CRAFT_PORTAINER_SOURCE_CONTAINER:-} ]]; then
        docker exec "$CRAFT_PORTAINER_SOURCE_CONTAINER" docker --host=unix:///private/docker.sock "$@"
    else
        docker "$@"
    fi
}
if test -n "$lane_dir"; then
    # For an in-place upgrade to Manager-owned native sockets, republishing a
    # different browser ingress must not be part of that same change.
    existing=false
    existing_manager=$(compose ps --all -q manager)
    if test -n "$existing_manager"; then existing=true; fi
    python3 -B - "$CRAFT_MANAGER_CONFIG_FILE" "$lane_dir" "$existing" "${stages[@]}" <<'PY_GATE'
from pathlib import Path
import runpy
import sys
prepare = runpy.run_path("manager/native-gate-layout.py")["prepare"]
try:
    prepare(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] == "true", sys.argv[4:])
except (ValueError, OSError) as error:
    # Do not print paths/ingress material from filesystem exceptions.
    message = str(error) if type(error) is ValueError else "Manager native gateway inputs inaccessible"
    raise SystemExit(message) from None
PY_GATE
    for stage in "${stages[@]}"; do
        if "$existing" && cmp -s "$(dirname "$CRAFT_MANAGER_CONFIG_FILE")/runtime-$stage/ingress-tls/nginx.conf" "$lane_dir/$stage.owner-https.conf"; then continue; fi
        python3 -B manager/render-test-lane.py --stage "$stage" --publish-ingress "$CRAFT_MANAGER_CONFIG_FILE" "$lane_dir/$stage.owner-https.conf"
    done
fi
compose up -d "${manager_build[@]}"
if [[ -n $manager_ref ]]; then
    running=$(compose ps -q manager)
    # Containerd-backed Docker reports the multi-platform index in .Image.
    # Its selected manifest agrees with image inspect --platform.
    actual=$(docker inspect -f '{{with .ImageManifestDescriptor}}{{.Digest}}{{end}}' "$running" 2>/dev/null || :)
    if [[ -z $actual ]]; then
        actual=$(docker inspect -f '{{.Image}}' "$running")
    fi
    test "$actual" = "$CRAFT_MANAGER_PREBUILT_ID"
fi
for ((n=0; n<45; n++)); do
    if compose exec -T manager /usr/local/bin/craft-manager engine-ready </dev/null 2>/dev/null; then break; fi
    sleep 1
done
compose exec -T manager /usr/local/bin/craft-manager engine-ready </dev/null
if ! compose exec -T manager /usr/local/bin/craft-manager image-ready </dev/null; then
    if [[ -n $archive ]]; then
        compose exec -T manager /usr/local/bin/craft-manager load-portainer < "$archive"
    else
        image=portainer/portainer-ce@sha256:$digest
        test "$(source_docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image")" = "$id linux/amd64"
        source_docker image save "$id" | compose exec -T manager /usr/local/bin/craft-manager load-portainer
    fi
fi
compose up -d --no-build --wait --wait-timeout 90
compose exec -T manager /usr/local/bin/craft-manager configure-gitops </dev/null
