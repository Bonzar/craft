#!/usr/bin/env bash
set -euo pipefail
[[ "${VISUAL_TEST_ORIGIN:-}" =~ ^https://[a-z0-9]+\.[a-z0-9]+\.apigw\.yandexcloud\.net$ &&
   "${IMAGE:-}" =~ ^ghcr[.]io/bonzar/assertion-memory-visual@sha256:[a-f0-9]{64}$ &&
   "${RELEASE_TAG:-}" =~ ^assertion-memory-visual-v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
umask 077
scratch=$(mktemp -d)
container=
cleanup() {
  if [[ -n "$container" ]]; then docker rm "$container" >/dev/null; fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
docker pull --platform linux/amd64 "$IMAGE" >/dev/null
container=$(docker create --network none --read-only --platform linux/amd64 "$IMAGE")
docker cp -L "$container:/opt/craft/visual/current/manifest.json" "$scratch/manifest.json"
expected=$(sha256sum "$scratch/manifest.json" | cut -d ' ' -f1)
[[ "$expected" =~ ^[a-f0-9]{64}$ ]]
row=$(jq -er '
  to_entries | map(select(.key|test("^assets/index-[A-Za-z0-9_-]+\\.js$"))) |
  select(length==1) | .[0] | [.key,.value] | @tsv' "$scratch/manifest.json")
IFS=$'\t' read -r asset asset_hash <<< "$row"
[[ "$asset" =~ ^assets/index-[A-Za-z0-9_-]+\.js$ && "$asset_hash" =~ ^[a-f0-9]{64}$ ]]
request() {
  curl --disable --fail --silent --show-error --proto '=https' --connect-timeout 4 --max-time 8 \
    --max-filesize 2500000 -H 'Cache-Control: no-cache' "$1" -o "$2"
}
for ((n=0; n<40; n++)); do
  if request "$VISUAL_TEST_ORIGIN/visual" "$scratch/entry" &&
     grep -Fq "/visual/$expected/$asset" "$scratch/entry" &&
     grep -Fq "$RELEASE_TAG" "$scratch/entry" &&
     request "$VISUAL_TEST_ORIGIN/visual/$expected/$asset" "$scratch/asset" &&
     [[ "$(sha256sum "$scratch/asset" | cut -d ' ' -f1)" == "$asset_hash" ]]; then
    echo "Visual TEST serves the expected immutable asset bundle."
    exit 0
  fi
  sleep 10
done
echo '::error::Visual TEST did not serve the exact release before the deadline; PROD was not touched.'
exit 1
