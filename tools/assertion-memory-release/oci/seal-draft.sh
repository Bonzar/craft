#!/usr/bin/env bash
set -euo pipefail
# The workflow token does not have repository Administration read.
: "${IMMUTABILITY_READ_TOKEN:?immutable releases cannot be verified}"
GH_TOKEN="$IMMUTABILITY_READ_TOKEN" gh api repos/Bonzar/craft/immutable-releases --jq .enabled | grep -Fxq true
unset IMMUTABILITY_READ_TOKEN
receipt=$1
bash "$(dirname "$0")/require-draft.sh" >/dev/null
umask 077
auth=$(mktemp)
trap 'rm -f "$auth"' EXIT
printf 'Authorization: Bearer %s\n' "$GH_TOKEN" > "$auth"
digest="sha256:$(sha256sum "$receipt" | cut -d ' ' -f1)"
asset=$(curl --disable --fail --silent --show-error --max-time 30 --proto '=https' \
  --header @"$auth" --header 'Content-Type: application/json' --data-binary @"$receipt" \
  "https://uploads.github.com/repos/Bonzar/craft/releases/$DRAFT_RELEASE_ID/assets?name=craft-oci-receipt.json")
jq -e --arg digest "$digest" '.state == "uploaded" and .digest == $digest' <<< "$asset" >/dev/null
gh api "repos/Bonzar/craft/releases/$DRAFT_RELEASE_ID" |
  jq -e --arg digest "$digest" --arg tag "$RELEASE_TAG" --arg sha "$SOURCE_SHA" '
    .draft == true and .tag_name == $tag and .target_commitish == $sha and
    ([.assets[] | select(.name == "craft-oci-receipt.json" and .state == "uploaded" and .digest == $digest)] | length == 1)' >/dev/null
# Recheck the tag without creating or moving a remote ref.
remote=$(git ls-remote --exit-code origin "refs/tags/$RELEASE_TAG") && exit 1
[[ $? == 2 && -z "$remote" ]]
gh api --method PATCH "repos/Bonzar/craft/releases/$DRAFT_RELEASE_ID" -F draft=false |
  jq -e --arg tag "$RELEASE_TAG" '.draft == false and .immutable == true and .tag_name == $tag' >/dev/null
git fetch --no-tags origin "refs/tags/$RELEASE_TAG"
[[ $(git rev-parse 'FETCH_HEAD^{commit}') == "$SOURCE_SHA" ]]
