#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Bonzar/craft ]]
tag=$1
sha=$2
receipt=$3
id=${4:-}
[[ "$tag" =~ ^(assertion-memory(-visual)?|craft-platform-manager)-v[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ "$sha" =~ ^[a-f0-9]{40}$ && ${receipt##*/} == craft-oci-receipt.json ]]
digest="sha256:$(sha256sum "$receipt" | cut -d ' ' -f1)"
asset=$(gh api "repos/Bonzar/craft/releases/tags/$tag" |
  jq -er --arg id "$id" --arg tag "$tag" --arg sha "$sha" --arg digest "$digest" '
    select(.draft == false and .prerelease == false and .published_at != null and
           .tag_name == $tag and .target_commitish == $sha and ($id == "" or (.id | tostring) == $id) and
           (($tag | startswith("craft-platform-manager-v") | not) or .immutable == true)) |
    [.assets[] | select(.name == "craft-oci-receipt.json" and .state == "uploaded" and .digest == $digest)] |
    select(length == 1) | .[0].id')
[[ "$asset" =~ ^[1-9][0-9]*$ ]]
download=$(mktemp)
trap 'rm -f "$download"' EXIT
gh api "repos/Bonzar/craft/releases/assets/$asset" -H 'Accept: application/octet-stream' > "$download"
cmp -s "$receipt" "$download"
git fetch --no-tags origin "refs/tags/$tag"
[[ $(git rev-parse 'FETCH_HEAD^{commit}') == "$sha" ]]
