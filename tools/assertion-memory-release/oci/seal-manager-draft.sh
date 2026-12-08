#!/usr/bin/env bash
# Existing Release Please finalization; manager is an archive, not a deployment.
set -euo pipefail
# The manager release is admitted only by the protected main push workflow.
if ! [[ $# == 1 && "${PRODUCT:-}" == manager && "${GITHUB_REPOSITORY:-}" == Bonzar/craft &&
        "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_REF_PROTECTED:-}" == true &&
        "${GITHUB_EVENT_NAME:-}" == push && "${GITHUB_RUN_ATTEMPT:-}" == 1 &&
        "${GITHUB_SHA:-}" =~ ^[a-f0-9]{40}$ && "$GITHUB_SHA" == "${SOURCE_SHA:-}" ]]; then
  echo "Manager archive finalization requires a first protected main push for the exact release commit." >&2
  exit 1
fi
[[ "$(gh api repos/Bonzar/craft --jq .private)" == false ]] || exit 1
# Only the repository-scoped manager policy job can supply this proof in Actions;
# the token itself never leaves that read-only job.
[[ "${MANAGER_IMMUTABLE_POLICY_VERIFIED:-}" == true ]] || { echo "Manager immutable policy was not verified." >&2; exit 1; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
name=craft-platform-manager-linux-amd64.tar.gz
archive="$1/$name"
receipt="$1/craft-oci-receipt.json"
umask 077
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
hash=$(sha256sum "$archive" | cut -d ' ' -f1)
jq -e --arg sha "$SOURCE_SHA" --arg tag "$RELEASE_TAG" --arg id "$DRAFT_RELEASE_ID" \
   --arg name "$name" --arg hash "$hash" '
   .repo == "Bonzar/craft" and .product == "manager" and
   .source_sha == $sha and .release_tag == $tag and
   (.draft_release_id | tostring) == $id and .asset == $name and .transfer_sha256 == $hash' "$receipt" >/dev/null
for subject in "$archive" "$receipt"; do
  gh attestation verify "$subject" --repo Bonzar/craft \
    --signer-workflow Bonzar/craft/.github/workflows/release-craft-service.yml \
    --signer-digest "$GITHUB_SHA" --source-ref refs/heads/main --deny-self-hosted-runners
done
bash "$here/require-draft.sh" > "$temp/draft"
jq -e '.assets | length == 0' "$temp/draft" >/dev/null
printf 'Authorization: Bearer %s\n' "$GH_TOKEN" > "$temp/auth"
url="https://uploads.github.com/repos/Bonzar/craft/releases/$DRAFT_RELEASE_ID/assets?name=$name"
uploaded=$(curl --disable --fail --silent --show-error --max-time 180 --proto '=https' \
   --header @"$temp/auth" --header 'Content-Type: application/gzip' --data-binary @"$archive" "$url")
asset=$(jq -er --arg name "$name" --arg digest "sha256:$hash" '
   select(.name == $name and .digest == $digest and .state == "uploaded") | .id' <<< "$uploaded")
[[ "$asset" =~ ^[1-9][0-9]*$ ]] || exit 1
# Validate the stored bytes, not just the upload response.
stored=$(gh api "repos/Bonzar/craft/releases/assets/$asset" -H 'Accept: application/octet-stream' | sha256sum | cut -d ' ' -f1)
[[ "$stored" == "$hash" ]] || exit 1
bash "$here/seal-draft.sh" "$receipt"
gh api "repos/Bonzar/craft/releases/tags/$RELEASE_TAG" |
  jq -e --arg id "$DRAFT_RELEASE_ID" --arg asset "$asset" --arg name "$name" --arg digest "sha256:$hash" '
    (.id|tostring) == $id and .immutable == true and
    ([.assets[] | select((.id|tostring) == $asset and .name == $name and .state == "uploaded" and .digest == $digest)] | length == 1)' >/dev/null
# Intentionally no auth/credential config; public identity is verified by bytes.
for file in "$archive" "$receipt"; do
  expected=$(sha256sum "$file" | cut -d ' ' -f1)
  public=$(curl --disable --fail --silent --show-error --location --max-time 180 \
     --proto '=https' --proto-redir '=https' \
     "https://github.com/Bonzar/craft/releases/download/$RELEASE_TAG/${file##*/}" | sha256sum | cut -d ' ' -f1)
  [[ "$public" == "$expected" ]] || exit 1
done
