#!/usr/bin/env bash
set -euo pipefail
mode=${1:-retry}
[[ "$mode" == retry || "$mode" == promotion ]]
if [[ "$mode" == retry ]]; then
  [[ "${GITHUB_RUN_ATTEMPT:-}" =~ ^([2-9]|[1-9][0-9]+)$ &&
     "${GITHUB_EVENT_NAME:-}" == pull_request && "${SOURCE_SHA:-}" == "${GITHUB_SHA:-}" ]]
else
  [[ "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ && "${GITHUB_EVENT_NAME:-}" == workflow_run ]]
fi
[[ "${GITHUB_REPOSITORY:-}" == Bonzar/craft &&
   "${GITHUB_REF:-}" == refs/heads/main &&
   "${GITHUB_REF_PROTECTED:-}" == true &&
   "${SOURCE_SHA:-}" =~ ^[a-f0-9]{40}$ &&
   "${ORIGINAL_RELEASE_ID:-}" =~ ^[1-9][0-9]*$ &&
   "${RELEASE_TAG:-}" =~ ^assertion-memory-visual-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ &&
   "${IMAGE:-}" =~ ^ghcr[.]io/bonzar/assertion-memory-visual@sha256:[a-f0-9]{64}$ ]] || exit 1
umask 077
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
release=$(gh api "repos/Bonzar/craft/releases/tags/$RELEASE_TAG")
row=$(jq -er --arg tag "$RELEASE_TAG" --arg source "$SOURCE_SHA" --arg id "$ORIGINAL_RELEASE_ID" '
  select(.tag_name==$tag and .target_commitish==$source and (.id|tostring)==$id and
         .immutable==true and .draft==false and .prerelease==false and .published_at!=null) |
  [.assets[] | select(.name=="craft-oci-receipt.json" and .state=="uploaded")] |
  select(length==1) | .[0] | [.id,.digest] | @tsv' <<< "$release")
IFS=$'\t' read -r asset digest <<< "$row"
[[ "$asset" =~ ^[1-9][0-9]*$ && "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || exit 1
receipt="$dir/craft-oci-receipt.json"
gh api "repos/Bonzar/craft/releases/assets/$asset" -H 'Accept: application/octet-stream' > "$receipt"
[[ "sha256:$(sha256sum "$receipt" | cut -d ' ' -f1)" == "$digest" ]] || exit 1
jq -e --arg tag "$RELEASE_TAG" --arg source "$SOURCE_SHA" --arg id "$ORIGINAL_RELEASE_ID" --arg image "$IMAGE" '
  .schema_version==1 and .repo=="Bonzar/craft" and .product=="visual" and
  .release_tag==$tag and .source_sha==$source and (.draft_release_id|tostring)==$id and
  .image==$image and .image==("ghcr.io/bonzar/assertion-memory-visual@"+.image_digest) and .anonymous_pull=="PASS"
' "$receipt" >/dev/null
# The pinned, successfully promoted original run already verified OCI provenance.
# The immutable receipt above proves this retry is still delivering those precise bytes.
if [[ "$mode" == promotion ]]; then
  gh attestation verify "$receipt" --repo Bonzar/craft --deny-self-hosted-runners \
    --signer-workflow Bonzar/craft/.github/workflows/release-craft-service.yml \
    --signer-digest "$SOURCE_SHA" --source-digest "$SOURCE_SHA" --source-ref refs/heads/main >/dev/null
fi
