#!/usr/bin/env bash
set -euo pipefail
# Called from a verified detached source tree. Recipes come from the workflow checkout.
[[ $# == 3 ]]
dockerfile=$1
work=$2
product=$3
[[ $(git rev-parse HEAD) == "$SOURCE_SHA" ]]
mkdir -p "$work/context/payload" "$work/output"
export GITHUB_EVENT_NAME=release GITHUB_REF_NAME="$RELEASE_TAG" GITHUB_REF="refs/tags/$RELEASE_TAG" GITHUB_SHA="$SOURCE_SHA"
case "$product" in
  base)
    python3 -m pip install --disable-pip-version-check --only-binary=:all: \
      -r prototypes/assertion_memory/requirements-mcp.txt -r prototypes/assertion_memory/requirements-browser-api.txt
    PYTHONPATH="$PWD" python3 tools/assertion-memory-qa/synthetic_fixture.py "$work/fictional.sqlite3"
    PYTHONPATH="$PWD" python3 tools/assertion-memory-qa/smoke_local.py "$work/fictional.sqlite3"
    tools/assertion-memory-qa/build-release.sh "$work/packaged"
    archive="$work/packaged/assertion-memory-qa-$SOURCE_SHA.tar.gz"
    tar --no-same-owner --no-same-permissions -xzf "$archive" -C "$work/context/payload"
    [[ $(cat "$work/context/payload/BASE_RELEASE_TAG") == "$RELEASE_TAG" ]]
    [[ $(cat "$work/context/payload/REVISION") == "$SOURCE_SHA" ]]
    ;;
  visual)
    npm --prefix tools/assertion-memory-visual/frontend ci --no-audit --no-fund
    python3 -B tools/assertion-memory-visual/test_asset_origin.py
    node --test tools/assertion-memory-visual/test_queue_dashboard.mjs
    archive="$work/visual.tar"
    node tools/assertion-memory-visual/build-archive.mjs tools/assertion-memory-visual "$archive" > "$work/receipt.json"
    PYTHONPATH=tools/assertion-memory-release python3 -B tools/assertion-memory-visual/visual_assemble.py "$archive" "$work/receipt.json"
    release=$(jq -er '.release | select(test("^[a-f0-9]{64}$"))' "$work/receipt.json")
    mkdir -p "$work/context/payload/releases/$release"
    tar --no-same-owner --no-same-permissions -xf "$archive" -C "$work/context/payload/releases/$release"
    ln -s "releases/$release" "$work/context/payload/current"
    install -m 0644 tools/assertion-memory-visual/asset-origin.py "$work/context/payload/"
    ;;
  manager)
    manager=tools/assertion-memory-release/oci/coolify/bootstrap/manager
    context=tools/assertion-memory-release/oci
    recipe="$context/coolify/bootstrap/manager/Dockerfile"
    cmp -- "$dockerfile" "$recipe"
    bash -n "$manager/start.sh"
    sh -n "$manager/manager.sh"
    PYTHONPATH="$context/portainer-gitops" python3 -B "$manager/test-inner-dns.py"
    python3 -B "$manager/test-manager-egress.py"
    python3 -B "$manager/test_render_test_lane.py"
    python3 -B "$manager/test-native-gate-layout.py"
    python3 -B "$manager/test-vpc-rollout-policy.py"
    python3 -B "$manager/gitops/test_manager_gitops.py"
    python3 -B -m unittest discover -s "$context/portainer-gitops" -p test_gitops.py
    python3 -B "$manager/verify-release-inputs.py"
    # Stage only reviewed source files (never instance config), and use
    # their deterministic checked byte-list as the common payload identity.
    archive="$manager/release-inputs.sha256"
    while read -r hash path; do
      test -n "$hash" && test -f "$context/$path"
      install -D -m 0644 "$context/$path" "$work/context/payload/$path"
    done < "$archive"
    dockerfile="$work/context/payload/coolify/bootstrap/manager/Dockerfile"
    ;;
  *) exit 1 ;;
esac
payload_sha256=$(sha256sum "$archive" | cut -d ' ' -f1)
build_args=()
build_context="$work/context"
if [[ "$product" == base ]]; then
  build_args=(--build-arg "RELEASE_TAG=$RELEASE_TAG" --build-arg "PAYLOAD_SHA256=$payload_sha256")
elif [[ "$product" == manager ]]; then
  build_args=(--provenance=false)
  build_context="$work/context/payload"
fi
docker build --platform linux/amd64 --tag "$IMAGE_TAG" "${build_args[@]}" \
  --label "org.opencontainers.image.revision=$SOURCE_SHA" \
  --label "org.opencontainers.image.version=$RELEASE_TAG" \
  --label "io.github.bonzar.craft.payload.sha256=$payload_sha256" \
  --file "$dockerfile" "$build_context"
if [[ "$product" == base ]]; then
  docker run --rm --network none --read-only --entrypoint python3 "$IMAGE_TAG" -c \
    'from prototypes.assertion_memory import portable_runtime; from prototypes.assertion_memory.browser_api import app'
elif [[ "$product" == manager ]]; then
  # The source release smoke never starts the privileged manager or Docker.
  [[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{json .Config.Entrypoint}}' "$IMAGE_TAG")" == 'linux/amd64 ["/usr/local/bin/craft-manager"]' ]]
  docker run --rm --network none --read-only --entrypoint python3 "$IMAGE_TAG" -c     '
import runpy, sys
from pathlib import Path
sys.path.insert(0, "/usr/local/lib/craft-manager/gitops")
from network_config import inner_dns
assert inner_dns({}) == ()
root = Path("/usr/local/share/craft-manager/bootstrap")
for path in ("compose.base-test-one-call.yaml", "manager/start.sh", "manager/portainer-manifest.json",
             "manager/host-buildkit-gc.json"):
    assert (root / path).is_file()
lane = runpy.run_path(str(root / "manager/render-test-lane.py"))
assert lane["upstream"]("https://test.private.invalid:443", allow_verified_https=True).scheme == "https"
assert (lane["stage_port"]("test"), lane["stage_port"]("prod")) == (8443, 8444)
assert (root / "manager/native-gate-layout.py").is_file()
'
  docker run --rm --network none --read-only --entrypoint /opt/craft-manager-gate/bin/python "$IMAGE_TAG" -B -c '
import runpy
from pathlib import Path
gateway = Path("/usr/local/lib/craft-manager/native-gate/gateway.py")
assert gateway.is_file() and not gateway.is_symlink()
runpy.run_path(str(gateway))
'
  # Protocol tests use the gateway shipped in the image and only temporary Unix sockets.
  docker run --rm -i --network none --read-only --tmpfs /tmp \
    -e PYTHONPATH=/usr/local/lib/craft-manager/native-gate \
    --entrypoint /opt/craft-manager-gate/bin/python "$IMAGE_TAG" -B - < "$manager/native-gate/test_gateway.py"
  # Only a synthetic provider and two Unix clients; no live mounts, network or Docker socket.
  docker run --rm --network none --privileged \
    --mount "type=bind,src=$(pwd)/$manager/test-native-gate-container.py,dst=/test-native-gate-container.py,readonly" \
    --entrypoint /opt/craft-manager-gate/bin/python "$IMAGE_TAG" -B /test-native-gate-container.py isolated-container
  # Real local IPv4 reply paths with a synthetic Gateway and both installed native lanes.
  docker run --rm --network none --privileged \
    --mount "type=bind,src=$(pwd)/$manager,dst=/proof-source,readonly" \
    --entrypoint python3 "$IMAGE_TAG" -I -B /proof-source/test-vpc-release-topology.py \
    --native-fixture /proof-source/test-native-gate-container.py
  bash "$manager/test-manager-cold-bootstrap.sh" "$IMAGE_TAG"
else
  docker run --rm --network none --read-only --entrypoint python3 "$IMAGE_TAG" -c \
    'from pathlib import Path; import runpy; p=runpy.run_path("asset-origin.py"); root=Path("/var/lib/assertion-memory-visual/test"); key=p["current_release"](root); assert p["manifest"](root,key)'
fi
if [[ "$product" == visual ]]; then
  docker run --rm --network none --read-only --entrypoint python3 "$IMAGE_TAG" -c '
import json, runpy, threading, urllib.error, urllib.request
from pathlib import Path
implementation = runpy.run_path("asset-origin.py")
token = "a" * 64
root = Path("/var/lib/assertion-memory-visual/test")
with implementation["make_server"](root, token, 0) as server:
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/memory-visual-test-read"
        def call(auth=None):
            headers = {"Content-Type": "application/json"}
            if auth: headers["Authorization"] = "Bearer " + auth
            request = urllib.request.Request(endpoint, data=json.dumps({"op": "current"}).encode("ascii"), headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=4) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as error:
                return error.code, None
        assert call()[0] == 401 and call("b" * 64)[0] == 401
        assert call(token) == (200, {"digest": implementation["current_release"](root)})
    finally:
        server.shutdown()
        thread.join()
'
fi
docker save "$IMAGE_TAG" | gzip -n > "$work/output/image.tar.gz"
transfer_sha256=$(sha256sum "$work/output/image.tar.gz" | cut -d ' ' -f1)
printf 'payload_sha256=%s\ntransfer_sha256=%s\n' "$payload_sha256" "$transfer_sha256" >> "$GITHUB_OUTPUT"
