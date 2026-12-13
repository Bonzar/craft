#!/usr/bin/env bash
# Verify only: no release build, branch write, or environment action.
set -euo pipefail
[[ $# == 1 && "${GITHUB_REPOSITORY:-}" == Bonzar/craft &&
   "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_REF_PROTECTED:-}" == true ]] || exit 1
case "${GITHUB_EVENT_NAME:-}" in
  workflow_run)
    [[ "${GITHUB_RUN_ATTEMPT:-}" == 1 ||
       ( "${GITHUB_JOB:-}" == promote_base_prod && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ) ]] || exit 1 ;;
  workflow_dispatch) [[ "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ]] || exit 1 ;;
  pull_request) [[ "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ]] || exit 1 ;;
  *) exit 1 ;;
esac
tag=$1
[[ "$tag" =~ ^assertion-memory-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
umask 077
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
receipt="$dir/craft-oci-receipt.json"
release=$(gh api "repos/Bonzar/craft/releases/tags/$tag")
row=$(jq -er --arg tag "$tag" '
  select(.tag_name==$tag and .immutable==true and .draft==false and
         .prerelease==false and .published_at!=null) |
  ([.assets[]|select(.name=="craft-oci-receipt.json" and .state=="uploaded")]
    | select(length==1) | .[0]) as $asset |
  [.id,.target_commitish,$asset.id,$asset.digest] | @tsv' <<< "$release")
IFS=$'\t' read -r release_id source asset_id digest <<< "$row"
[[ "$release_id" =~ ^[1-9][0-9]*$ && "$source" =~ ^[a-f0-9]{40}$ &&
   "$asset_id" =~ ^[1-9][0-9]*$ && "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || exit 1
gh api "repos/Bonzar/craft/releases/assets/$asset_id" -H 'Accept: application/octet-stream' > "$receipt"
[[ "sha256:$(sha256sum "$receipt" | cut -d ' ' -f1)" == "$digest" ]] || exit 1
gh attestation verify "$receipt" --repo Bonzar/craft --deny-self-hosted-runners \
  --signer-workflow Bonzar/craft/.github/workflows/release-craft-service.yml \
  --signer-digest "$source" --source-digest "$source" --source-ref refs/heads/main >/dev/null
image=$(jq -er --arg tag "$tag" --arg source "$source" --argjson id "$release_id" '
  select(.schema_version==1 and .repo=="Bonzar/craft" and .product=="base" and
         .release_tag==$tag and .source_sha==$source and .draft_release_id==$id and
         .anonymous_pull=="PASS" and .image==("ghcr.io/bonzar/assertion-memory@"+.image_digest))
  | .image' "$receipt")
[[ "$image" =~ ^ghcr[.]io/bonzar/assertion-memory@sha256:[a-f0-9]{64}$ ]] || exit 1
# PG75 evidence is accepted only from the ordinary Base TEST deliver job.
case "${CRAFT_BASE_STORAGE_PROFILE:-stock}" in
  stock)
    jq -e 'has("storage_profile_test") | not' "$receipt" >/dev/null
    ;;
  pg75-test)
    [[ "$GITHUB_EVENT_NAME" == pull_request && "${GITHUB_JOB:-}" == deliver_test_git ]] || exit 1
    jq -e '
      . as $base | .storage_profile_test |
      type=="object" and .schema_version==1 and .product=="base" and .stage=="test" and
      .profile=="scoped_update" and .qualification=="live-postgresql-pass" and .ledger_version==75 and
      .source_sha==$base.source_sha and .image_digest==$base.image_digest and
      .payload_sha256==$base.payload_sha256 and
      ([.payload_manifest_sha256, .ledger_sha256, .observed_seal_sha256, .native_evaluation_sha256] |
       all(type=="string" and test("^[0-9a-f]{64}$")))' "$receipt" >/dev/null
    ;;
  *) exit 1 ;;
esac
bash "$here/../verify-final-release.sh" "$tag" "$source" "$receipt" "$release_id" >&2
gh attestation verify "oci://$image" --repo Bonzar/craft --deny-self-hosted-runners \
  --signer-workflow Bonzar/craft/.github/workflows/prepare-craft-release-image.yml \
  --signer-digest "$source" --source-digest "$source" --source-ref refs/heads/main >/dev/null
bash "$here/../verify-public-release-image.sh" base "$image" "$source" "$tag" >&2
# The GitHub default/latest label may refer to another component. Select one
# unique highest published immutable Base version across all complete pages.
latest=$(gh api --paginate --slurp 'repos/Bonzar/craft/releases?per_page=100' |
  jq -er '
    if type!="array" or length==0 or any(.[]; type!="array")
      then error("invalid release pages") else add end |
    map(select(.immutable==true and .draft==false and .prerelease==false and
      .published_at!=null and ((.tag_name // "") |
        test("^assertion-memory-v(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)$")))) |
    if length==0 or (length != (unique_by(.tag_name) | length))
      then error("missing or ambiguous Base release list")
      else sort_by(.tag_name | ltrimstr("assertion-memory-v") | split(".") | map([length,.])) | last | .tag_name end')
[[ "$latest" == "$tag" ]] || exit 1
printf '%s	%s	%s	%s
' "$release_id" "$source" "$image" "$digest"
