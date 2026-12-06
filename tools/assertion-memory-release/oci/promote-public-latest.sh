#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Bonzar/craft && "$GITHUB_REF" == refs/heads/main ]]
case "$GITHUB_EVENT_NAME" in
  pull_request) ;;
  push)
    jq -e '.before == "752569b5015abb503ebae65be8fce1330fb12740"' "$GITHUB_EVENT_PATH" >/dev/null
    [[ "$BASE_TAG" == assertion-memory-v9.1.32 && "$VISUAL_TAG" == assertion-memory-visual-v7.0.4 &&
       "$BASE_SHA" == 6c5ec13193b4f9c0c514e359c7ff18268af42899 && "$VISUAL_SHA" == "$BASE_SHA" ]]
    ;;
  *) exit 1 ;;
esac
[[ -n "$BASE_IMAGE" && -n "$VISUAL_IMAGE" ]]
here=$(cd -- "$(dirname -- "$0")" && pwd)
umask 077
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
export DOCKER_CONFIG="$temp/docker"
mkdir "$DOCKER_CONFIG"
validate_release() {
  local product=$1 tag=$2 sha=$3 ref=$4 release asset latest digest id
  release=$(gh api "repos/Bonzar/craft/releases/tags/$tag")
  asset=$(jq -er --arg tag "$tag" '
    select(.draft == false and .prerelease == false and .tag_name == $tag) |
    [.assets[] | select(.name == "craft-oci-receipt.json" and .state == "uploaded")] |
    select(length == 1) | .[0] | [.id,.digest] | @tsv' <<< "$release")
  IFS=$'\t' read -r id digest <<< "$asset"
  [[ "$id" =~ ^[1-9][0-9]*$ && "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
  mkdir "$temp/$product"
  local receipt="$temp/$product/craft-oci-receipt.json"
  gh api "repos/Bonzar/craft/releases/assets/$id" -H 'Accept: application/octet-stream' > "$receipt"
  [[ "sha256:$(sha256sum "$receipt" | cut -d ' ' -f1)" == "$digest" ]]
  jq -e --arg product "$product" --arg tag "$tag" --arg sha "$sha" --arg ref "$ref" '
    .product == $product and .release_tag == $tag and .source_sha == $sha and .image == $ref and
    .repo == "Bonzar/craft" and .anonymous_pull == "PASS"' "$receipt" >/dev/null
  bash "$here/verify-final-release.sh" "$tag" "$sha" "$receipt"
  bash "$here/verify-public-release-image.sh" "$product" "$ref" "$sha" "$tag"
  # Both product versions must still be the newest stable released versions.
  latest=$(gh api --paginate 'repos/Bonzar/craft/releases?per_page=100' --jq     '.[] | select(.draft == false and .prerelease == false) | .tag_name' |
    awk -v prefix="${tag%-v*}-v" 'index($0,prefix)==1 && substr($0,length(prefix)+1) ~ /^[0-9]+\.[0-9]+\.[0-9]+$/' | sort -V | tail -1)
  [[ "$latest" == "$tag" ]]
}
validate_release base "$BASE_TAG" "$BASE_SHA" "$BASE_IMAGE"
validate_release visual "$VISUAL_TAG" "$VISUAL_SHA" "$VISUAL_IMAGE"
printf '%s\n' "$GH_TOKEN" | docker login ghcr.io --username "$GITHUB_ACTOR" --password-stdin
# Preflight both version names before making any registry change.
images=("$BASE_IMAGE" "$VISUAL_IMAGE")
versions=("${BASE_TAG##*-v}" "${VISUAL_TAG##*-v}")
version_exists=()
for i in 0 1; do
  image=${images[i]}
  version=${versions[i]}
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
  target="${image%@*}:$version"
  if observed=$(docker buildx imagetools inspect "$target" --format '{{json .Manifest}}' 2>"$temp/inspect-error"); then
    [[ "$(jq -er .digest <<< "$observed")" == "${image##*@}" ]]
    version_exists+=(true)
  else
    grep -Eq '(: not found|manifest unknown)$' "$temp/inspect-error"
    version_exists+=(false)
  fi
done

for i in 0 1; do
  image=${images[i]}
  target="${image%@*}:${versions[i]}"
  if [[ "${version_exists[i]}" == false ]]; then
    docker buildx imagetools create --prefer-index=false --tag "$target" "$image"
  fi
  observed=$(docker buildx imagetools inspect "$target" --format '{{json .Manifest}}' | jq -er .digest)
  [[ "$observed" == "${image##*@}" ]]
done

for image in "$BASE_IMAGE" "$VISUAL_IMAGE"; do
  # A single exact sha256 source is copied as a registry alias, without a rebuild.
  name=${image%@*}
  docker buildx imagetools create --prefer-index=false --tag "$name:latest" "$image"
  observed=$(docker buildx imagetools inspect "$name:latest" --format '{{json .Manifest}}' | jq -er .digest)
  [[ "$image" == *"@$observed" ]]
done
