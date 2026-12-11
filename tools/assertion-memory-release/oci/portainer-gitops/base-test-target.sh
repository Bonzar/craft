#!/usr/bin/env bash
# Fixed, read-only API contract for the existing Base TEST target.
set -euo pipefail
[[ $# == 0 && "${GITHUB_REPOSITORY:-}" == Bonzar/craft ]] || exit 1
encoded=delivery%2Fportainer%2Fbase-test
api="repos/Bonzar/craft"
gh api "$api/branches/$encoded" | jq -e '
  .name == "delivery/portainer/base-test" and .protected == true and
  (.commit.sha | test("^[0-9a-f]{40}$"))' >/dev/null
gh api --paginate --slurp "$api/rules/branches/$encoded?per_page=100" | jq -e '
  length > 0 and all(.[]; type == "array") and
  ((add | map(.type)) | index("deletion") != null and index("non_fast_forward") != null)' >/dev/null
