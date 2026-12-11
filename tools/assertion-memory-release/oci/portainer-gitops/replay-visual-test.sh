#!/usr/bin/env bash
# Executed only by the protected Visual TEST replay job.
set -euo pipefail
[[ $# == 1 && "${GITHUB_REPOSITORY:-}" == Bonzar/craft &&
   "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_REF_PROTECTED:-}" == true &&
   "${GITHUB_EVENT_NAME:-}" == workflow_dispatch && "${GITHUB_RUN_ATTEMPT:-}" == 1 &&
   "${TEST_GITOPS_READY:-}" == true ]] || exit 1
tag=$1
[[ "$tag" =~ ^assertion-memory-visual-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || exit 1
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
  select(.schema_version==1 and .repo=="Bonzar/craft" and .product=="visual" and
         .release_tag==$tag and .source_sha==$source and .draft_release_id==$id and
         .anonymous_pull=="PASS" and .image==("ghcr.io/bonzar/assertion-memory-visual@"+.image_digest))
  | .image' "$receipt")
[[ "$image" =~ ^ghcr[.]io/bonzar/assertion-memory-visual@sha256:[a-f0-9]{64}$ ]] || exit 1
bash "$here/../verify-final-release.sh" "$tag" "$source" "$receipt" "$release_id"
gh attestation verify "oci://$image" --repo Bonzar/craft --deny-self-hosted-runners \
  --signer-workflow Bonzar/craft/.github/workflows/prepare-craft-release-image.yml \
  --signer-digest "$source" --source-digest "$source" --source-ref refs/heads/main >/dev/null
bash "$here/../verify-public-release-image.sh" visual "$image" "$source" "$tag"
latest=$(gh api --paginate 'repos/Bonzar/craft/releases?per_page=100' --jq   '.[] | select(.immutable==true and .draft==false and .prerelease==false) | .tag_name' |
  awk '/^assertion-memory-visual-v[0-9]+\.[0-9]+\.[0-9]+$/' | sort -V | tail -1)
[[ "$latest" == "$tag" ]] || exit 1
auth=$(printf 'x-access-token:%s' "${GH_TOKEN:?}" | base64 | tr -d '\n')
echo "::add-mask::$auth"
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \
  GIT_CONFIG_VALUE_0="Authorization: Basic $auth" \
  python3 -B "$here/advance.py" visual "$tag" "$source" "$image"
