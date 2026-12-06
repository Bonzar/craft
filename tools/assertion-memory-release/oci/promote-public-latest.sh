#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Bonzar/craft && "$GITHUB_REF" == refs/heads/main ]]
[[ "$GITHUB_EVENT_NAME" == pull_request && "$GITHUB_RUN_ATTEMPT" == 1 ]]
case "$PRODUCT" in
  base) package=assertion-memory ;;
  visual) package=assertion-memory-visual ;;
  *) exit 1 ;;
esac
[[ "$RELEASE_TAG" =~ ^$package-v[0-9]+\.[0-9]+\.[0-9]+$ &&
   "$IMAGE" =~ ^ghcr[.]io/bonzar/$package@sha256:[a-f0-9]{64}$ &&
   "$SOURCE_SHA" =~ ^[a-f0-9]{40}$ ]]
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
  # The product version must still be the newest stable release for this package.
  latest=$(gh api --paginate 'repos/Bonzar/craft/releases?per_page=100' --jq     '.[] | select(.draft == false and .prerelease == false) | .tag_name' |
    awk -v prefix="${tag%-v*}-v" 'index($0,prefix)==1 && substr($0,length(prefix)+1) ~ /^[0-9]+\.[0-9]+\.[0-9]+$/' | sort -V | tail -1)
  [[ "$latest" == "$tag" ]]
}
validate_release "$PRODUCT" "$RELEASE_TAG" "$SOURCE_SHA" "$IMAGE"
printf '%s\n' "$GH_TOKEN" | docker login ghcr.io --username "$GITHUB_ACTOR" --password-stdin
name=${IMAGE%@*}
digest=${IMAGE##*@}
version=${RELEASE_TAG##*-v}
target="$name:$version"
if observed=$(docker buildx imagetools inspect "$target" --format '{{json .Manifest}}' 2>"$temp/inspect-error"); then
  [[ "$(jq -er .digest <<< "$observed")" == "$digest" ]]
else
  grep -Eq '(: not found|manifest unknown)$' "$temp/inspect-error"
  docker buildx imagetools create --prefer-index=false --tag "$target" "$IMAGE"
fi
observed=$(docker buildx imagetools inspect "$target" --format '{{json .Manifest}}' | jq -er .digest)
[[ "$observed" == "$digest" ]]
docker buildx imagetools create --prefer-index=false --tag "$name:latest" "$IMAGE"
observed=$(docker buildx imagetools inspect "$name:latest" --format '{{json .Manifest}}' | jq -er .digest)
[[ "$observed" == "$digest" ]]
