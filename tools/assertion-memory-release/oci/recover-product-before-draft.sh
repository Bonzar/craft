#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Bonzar/craft && "$GITHUB_REF" == refs/heads/main &&
   "$GITHUB_REF_PROTECTED" == true && "$GITHUB_EVENT_NAME" == workflow_dispatch && "$GITHUB_RUN_ATTEMPT" == 1 ]]
[[ "$PR_NUMBER" =~ ^[1-9][0-9]{0,8}$ && "$FAILED_RUN" =~ ^[1-9][0-9]{0,15}$ &&
   "$SOURCE_SHA" =~ ^[a-f0-9]{40}$ && "$EXPECTED_HEAD" =~ ^[a-f0-9]{40}$ ]]
case "$PRODUCT:$COMPONENT:$SOURCE_PATH" in
  base:assertion-memory:prototypes/assertion_memory|visual:assertion-memory-visual:tools/assertion-memory-visual) ;;
  *) exit 1 ;;
esac
cd "$GITHUB_WORKSPACE"
dir="$(mktemp -d)"
trap 'rm -rf "$dir"' EXIT
git merge-base --is-ancestor "$SOURCE_SHA" "$GITHUB_SHA"
manifest=".github/release-services/$PRODUCT/manifest.json"
version() {
  git show "$1:$manifest" |
    jq -er --arg path "$SOURCE_PATH" '.[$path] | select(type == "string" and test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))'
}
release_version="$(version "$SOURCE_SHA")"
current_version="$(version "$GITHUB_SHA")"
[[ "$release_version" == "$current_version" ]] || exit 1
RELEASE_TAG="$COMPONENT-v$release_version"

# Revalidate protected PR identity and exact original attempt under the
# existing per-product concurrency group immediately before writing.
api="repos/$GITHUB_REPOSITORY"
gh api "$api/pulls/$PR_NUMBER" > "$dir/pr.json"
gh api --paginate "$api/pulls/$PR_NUMBER/files?per_page=100" > "$dir/files.json"
jq -es --arg manifest "$manifest" --arg notes "$SOURCE_PATH/CHANGELOG.md" '
  ([.[][] | .filename] | sort == ([$manifest, $notes] | sort)) and
  all(.[][]; .status == "modified")
' "$dir/files.json" >/dev/null
jq -e --arg title "chore(main): release $COMPONENT $release_version" '.title == $title' "$dir/pr.json" >/dev/null
gh api "$api/actions/runs/$FAILED_RUN" > "$dir/run.json"
gh api --paginate --slurp "$api/actions/runs/$FAILED_RUN/attempts/1/jobs?per_page=100" > "$dir/jobs.json"
python3 -B tools/assertion-memory-release/oci/verify-predraft-run.py \
  "$dir" "$PR_NUMBER" "$FAILED_RUN" "$SOURCE_SHA" "$EXPECTED_HEAD" "$PRODUCT" "$COMPONENT" "$SOURCE_PATH"

# Positive no-tag proof; never treat missing credentials or server failure as absence.
if gh api --include "$api/git/ref/tags/$RELEASE_TAG" > "$dir/ref" 2>/dev/null; then
  echo "Release ref already exists" >&2
  exit 1
fi
head -n 1 "$dir/ref" | grep -Eq '^HTTP/[^ ]+ 404( |$)'
gh api --paginate --slurp "$api/releases?per_page=100" > "$dir/releases.json"
existing="${EXISTING_DRAFT_ID:-}"
[[ -z "$existing" || "$existing" =~ ^[1-9][0-9]{0,15}$ ]] || exit 1
marker="<!-- craft-release-recovery-v1 pr=$PR_NUMBER head=$EXPECTED_HEAD source=$SOURCE_SHA run=$FAILED_RUN -->"
jq -e --arg tag "$RELEASE_TAG" --arg id "$existing" '
  type == "array" and length > 0 and all(.[]; type == "array") and
  all(.[][]; type == "object" and (.tag_name | type == "string")) and
  ([.[][] | select(.tag_name == $tag)] |
    if $id == "" then length == 0
    else length == 1 and (.[0].id | tostring) == $id and .[0].draft == true
    end)
' "$dir/releases.json" >/dev/null

printf '### Authorized pre-draft recovery\n- Actor: %s\n- Product: %s\n- Original PR: #%s\n- Validator head: %s\n- Protected source: %s\n- Failed closure run: %s\n' \
  "$GITHUB_ACTOR" "$PRODUCT" "$PR_NUMBER" "$EXPECTED_HEAD" "$SOURCE_SHA" "$FAILED_RUN" >> "$GITHUB_STEP_SUMMARY"
if [[ -n "$existing" ]]; then
  # Reuse only the existing workflow-authored recovery draft. Never POST here.
  gh api "$api/releases/$existing" |
    jq -e --arg id "$existing" --arg tag "$RELEASE_TAG" --arg src "$SOURCE_SHA" --arg marker "$marker" '
      (.id | tostring) == $id and .tag_name == $tag and .target_commitish == $src and .draft == true and
      .prerelease == false and .published_at == null and .author.login == "github-actions[bot]" and
      (.body | split("\n") | .[0]) == $marker and (.assets | type == "array" and length == 0)
    ' >/dev/null
  DRAFT_RELEASE_ID="$existing"
else
  # One draft request, never a direct tag or publishing request. An ambiguous
  # write stops; the same-tag absence guard forbids retrying creation blindly.
  {
    printf '%s\n\n' "$marker"
    printf 'Recovery of reviewed release PR #%s at %s. Original closure run: https://github.com/%s/actions/runs/%s.\n\n' \
      "$PR_NUMBER" "$SOURCE_SHA" "$GITHUB_REPOSITORY" "$FAILED_RUN"
    jq -er '.body | select(type == "string" and length > 0)' "$dir/pr.json"
  } > "$dir/notes"
  jq -n --arg tag "$RELEASE_TAG" --arg sha "$SOURCE_SHA" --rawfile body "$dir/notes" \
    '{tag_name:$tag,target_commitish:$sha,name:$tag,body:$body,draft:true,prerelease:false,make_latest:"false"}' > "$dir/create.json"
  DRAFT_RELEASE_ID="$(gh api --method POST "$api/releases" --input "$dir/create.json" |
    jq -er --arg tag "$RELEASE_TAG" --arg sha "$SOURCE_SHA" '
      select(.tag_name == $tag and .target_commitish == $sha and .draft == true and
        .prerelease == false and .published_at == null) | .id | select(type == "number")')"
fi
export SOURCE_SHA RELEASE_TAG DRAFT_RELEASE_ID
printf '%s\n' "- Draft release ID: $DRAFT_RELEASE_ID" >> "$GITHUB_STEP_SUMMARY"
bash tools/assertion-memory-release/oci/require-draft.sh >/dev/null
printf 'created=true\ndraft=true\ntag=%s\nsha=%s\nid=%s\n' "$RELEASE_TAG" "$SOURCE_SHA" "$DRAFT_RELEASE_ID" >> "$GITHUB_OUTPUT"
