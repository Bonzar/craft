#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Bonzar/craft && "$GITHUB_REF" == refs/heads/main &&
   "$GITHUB_REF_PROTECTED" == true && "$GITHUB_EVENT_NAME" == workflow_dispatch ]]
[[ "$PR_NUMBER" =~ ^[1-9][0-9]{0,8}$ && "$FAILED_RUN" =~ ^[1-9][0-9]{0,15}$ &&
   "$SOURCE_SHA" =~ ^[a-f0-9]{40}$ && "$EXPECTED_HEAD" =~ ^[a-f0-9]{40}$ &&
   "$DRAFT_RELEASE_ID" =~ ^[1-9][0-9]{0,15}$ && "$GITHUB_SHA" =~ ^[a-f0-9]{40}$ ]]
case "$PRODUCT:$COMPONENT:$SOURCE_PATH" in
  base:assertion-memory:prototypes/assertion_memory|visual:assertion-memory-visual:tools/assertion-memory-visual) ;;
  *) exit 1 ;;
esac
[[ "$RELEASE_TAG" =~ ^${COMPONENT}-v[0-9]+\.[0-9]+\.[0-9]+$ ]]
cd "$GITHUB_WORKSPACE"
dir="$(mktemp -d)"
trap 'rm -rf "$dir"' EXIT
api="repos/$GITHUB_REPOSITORY"
git merge-base --is-ancestor "$SOURCE_SHA" "$GITHUB_SHA"
gh api "$api/pulls/$PR_NUMBER" > "$dir/pr.json"
gh api "$api/actions/runs/$FAILED_RUN" > "$dir/run.json"
gh api --paginate --slurp "$api/actions/runs/$FAILED_RUN/attempts/1/jobs?per_page=100" > "$dir/jobs.json"
python3 -B tools/assertion-memory-release/oci/verify-predraft-run.py \
  "$dir" "$PR_NUMBER" "$FAILED_RUN" "$SOURCE_SHA" "$EXPECTED_HEAD" "$PRODUCT" "$COMPONENT" "$SOURCE_PATH" --published

gh api "$api/releases/tags/$RELEASE_TAG" > "$dir/release.json"
marker="<!-- craft-release-recovery-v1 pr=$PR_NUMBER head=$EXPECTED_HEAD source=$SOURCE_SHA run=$FAILED_RUN -->"
asset="$(jq -er --arg tag "$RELEASE_TAG" --arg sha "$SOURCE_SHA" --arg id "$DRAFT_RELEASE_ID" --arg marker "$marker" '
  select(.immutable == true and .draft == false and .prerelease == false and .published_at != null and
    .tag_name == $tag and .target_commitish == $sha and (.id | tostring) == $id and
    .author.login == "github-actions[bot]" and (.body | split("\n") | .[0]) == $marker) |
  [.assets[] | select(.name == "craft-oci-receipt.json" and .state == "uploaded")] |
  select(length == 1) | .[0].id
' "$dir/release.json")"
[[ "$asset" =~ ^[1-9][0-9]{0,15}$ ]] || exit 1
receipt="$dir/craft-oci-receipt.json"
gh api "$api/releases/assets/$asset" -H 'Accept: application/octet-stream' > "$receipt"
jq -e --arg tag "$RELEASE_TAG" --arg sha "$SOURCE_SHA" --arg repo "$GITHUB_REPOSITORY" \
  --arg product "$PRODUCT" --arg id "$DRAFT_RELEASE_ID" '
    .schema_version == 1 and .repo == $repo and .product == $product and
    (.draft_release_id | tostring) == $id and .release_tag == $tag and .source_sha == $sha and
    .anonymous_pull == "PASS" and (.image_digest | test("^sha256:[a-f0-9]{64}$")) and
    (.image_digest as $digest | .image | endswith("@" + $digest))
  ' "$receipt" >/dev/null
gh attestation verify "$receipt" --repo "$GITHUB_REPOSITORY" \
  --signer-workflow Bonzar/craft/.github/workflows/release-craft-service.yml \
  --signer-digest "$GITHUB_SHA" --source-ref refs/heads/main --deny-self-hosted-runners >/dev/null
bash tools/assertion-memory-release/oci/verify-final-release.sh "$RELEASE_TAG" "$SOURCE_SHA" "$receipt" "$DRAFT_RELEASE_ID" >/dev/null

# Stock Release Please status bookkeeping, strictly after sealed receipt
# verification. Add tagged first, so interruption cannot leave no label.
labels="$api/issues/$PR_NUMBER/labels"
has_label() {
  jq -e --arg label "$1" 'any(.labels[]; .name == $label)' "$dir/pr.json" >/dev/null
}
if ! has_label 'autorelease: tagged'; then
  gh api --method POST "$labels" -f 'labels[]=autorelease: tagged' >/dev/null
  gh api "$api/pulls/$PR_NUMBER" > "$dir/pr.json"
  has_label 'autorelease: tagged'
fi
if has_label 'autorelease: pending'; then
  gh api --method DELETE "$labels/autorelease%3A%20pending" >/dev/null
  gh api "$api/pulls/$PR_NUMBER" > "$dir/pr.json"
fi
jq -e --arg sha "$SOURCE_SHA" --arg head "$EXPECTED_HEAD" '
  .merged == true and .merge_commit_sha == $sha and .head.sha == $head and
  any(.labels[]; .name == "autorelease: tagged") and all(.labels[]; .name != "autorelease: pending")
' "$dir/pr.json" >/dev/null
printf 'Recovered release %s: immutable receipt verified and PR #%s status confirmed.\n' \
  "$RELEASE_TAG" "$PR_NUMBER" >> "$GITHUB_STEP_SUMMARY"
