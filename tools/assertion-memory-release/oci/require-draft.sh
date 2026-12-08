#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_REPOSITORY == Bonzar/craft ]]
[[ "$DRAFT_RELEASE_ID" =~ ^[1-9][0-9]{0,15}$ && "$SOURCE_SHA" =~ ^[a-f0-9]{40}$ ]]
case "$PRODUCT" in
  base) prefix=assertion-memory ;;
  visual) prefix=assertion-memory-visual ;;
  manager) prefix=craft-platform-manager ;;
  *) exit 1 ;;
esac
[[ "$RELEASE_TAG" =~ ^${prefix}-v[0-9]+\.[0-9]+\.[0-9]+$ ]]
gh api "repos/$GITHUB_REPOSITORY/releases/$DRAFT_RELEASE_ID" |
  jq -e --arg id "$DRAFT_RELEASE_ID" --arg tag "$RELEASE_TAG" --arg sha "$SOURCE_SHA" '
    select((.id|tostring) == $id and .tag_name == $tag and .target_commitish == $sha and
           .draft == true and .prerelease == false and .published_at == null and
           all(.assets[]; .name != "craft-oci-receipt.json"))'
# Only a positively identified 404 means the tag has not been finalized.
response=$(mktemp)
trap 'rm -f "$response"' EXIT
if gh api --include "repos/$GITHUB_REPOSITORY/git/ref/tags/$RELEASE_TAG" > "$response" 2>/dev/null; then
  echo "Release tag already exists; no OCI write" >&2
  exit 1
fi
head -n 1 "$response" | grep -Eq '^HTTP/[^ ]+ 404( |$)'
